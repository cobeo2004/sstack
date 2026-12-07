"""Persistent state for opt-in project crews."""
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import sstack_config as config
from sstack_dispatch import _flock
from sstack_worktree import primary_of


def _primary(root):
    try:
        return primary_of(Path(root)).resolve()
    except (subprocess.CalledProcessError, OSError, IndexError) as exc:
        raise config.ConfigError('crew needs a git repo') from exc


def repo_key(root):
    primary = _primary(root)
    path = str(primary)
    if os.name == 'nt':
        path = path.casefold()
    name = re.sub(r'[^a-zA-Z0-9_-]+', '-', primary.name).strip('-') or 'repo'
    return name + '-' + hashlib.sha256(path.encode('utf-8')).hexdigest()[:8]


def state_dir(root):
    return config.home_dir() / 'crew' / repo_key(root)


@contextlib.contextmanager
def locked(state):
    state = Path(state)
    state.mkdir(parents=True, exist_ok=True)
    with (state / 'crew.lock').open('a', encoding='utf-8') as f:
        _flock(f)
        yield


def read_roster(state):
    path = Path(state) / 'roster.json'
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'version': 1, 'members': {}}
    except (ValueError, UnicodeError) as exc:
        raise config.ConfigError(f'{path}: invalid roster: {exc}; restore it or delete it (members then need re-hiring)') from exc


def expire_hires(roster):
    changed = False
    for member in roster.get('members', {}).values():
        if member.get('status') == 'hiring' and time.time() - member.get('hired', 0) >= LAUNCH_TIMEOUT + 30:
            member['status'] = 'lost'
            changed = True
    return changed


def write_roster(state, roster):
    path = Path(state) / 'roster.json'
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(roster, indent=2) + '\n', encoding='utf-8')
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if os.name != 'nt' or attempt == 5:
                raise
            time.sleep(.05)


def append(state, event, max_mb):
    path = Path(state) / 'log.jsonl'
    if path.exists() and path.stat().st_size >= max_mb * 1024 * 1024:
        old = path.with_name(path.name + '.2')
        old.unlink(missing_ok=True)
        prev = path.with_name(path.name + '.1')
        if prev.exists():
            os.replace(prev, old)
        os.replace(path, prev)
    if path.exists() and path.stat().st_size:
        with path.open('rb+') as f:
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b'\n':
                f.write(b'\n')
    with path.open('a', encoding='utf-8') as f:
        f.write(json.dumps(event, ensure_ascii=False) + '\n')


LAUNCH_TIMEOUT = 60


def _events(state, warn=True, counts=None):
    path = Path(state) / 'log.jsonl'
    invalid = 0
    for p in (path.with_name(path.name + '.2'), path.with_name(path.name + '.1'), path):
        if p.exists():
            for line in p.read_bytes().splitlines():
                try:
                    event = json.loads(line.decode('utf-8'))
                    if not isinstance(event, dict):
                        raise ValueError('not an object')
                    yield event
                except ValueError:
                    invalid += 1
    if counts is not None:
        counts.append(invalid)
    if invalid and warn:
        print(f'sstack-crew: skipped {invalid} invalid log line(s)', file=sys.stderr)


def fold(state):
    messages = {}
    for event in _events(state):
        if event.get('event') == 'message' and event.get('id'):
            messages[event['id']] = dict(event)
        elif event.get('event') == 'status' and event.get('id') in messages:
            messages[event['id']].update(status=event.get('status'), error=event.get('error'), status_ts=event.get('ts'))
    return messages


def find_message(state, id):
    return fold(state).get(id)


def pair_count(state, a, b, now=None):
    now = time.time() if now is None else now
    def epoch(value):
        if isinstance(value, (int, float)):
            return value
        dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()
    return sum(1 for event in _events(state) if event.get('event') == 'message'
               and event.get('kind') != 'escalation' and {event.get('from'), event.get('to')} == {a, b}
               and now - 600 <= epoch(event['ts']) <= now)


NAME = re.compile(r'[a-z0-9][a-z0-9-]{0,31}\Z')


def _check_name(name, path):
    if not NAME.fullmatch(name) or name in ('all', 'idle'):
        raise config.ConfigError(f'{path}: name: invalid or reserved name {name!r}')


def parse_member(path, name=None):
    path = Path(path)
    name = name or path.stem
    _check_name(name, path)
    lines = path.read_text(encoding='utf-8').splitlines()
    if not lines or lines[0].strip() != '---':
        raise config.ConfigError(f'{path}: frontmatter: missing opening ---')
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == '---')
    except StopIteration:
        raise config.ConfigError(f'{path}: frontmatter: missing closing ---') from None
    member = {'path': path, 'name': name, 'body': '\n'.join(lines[end + 1:]), 'can_hire': False}
    seen = set()
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition(':')
        key, value = key.strip(), value.strip()
        if not sep or key not in ('harness', 'model', 'skill', 'can_hire') or key in seen:
            raise config.ConfigError(f'{path}: {key or "frontmatter"}: unknown or repeated field')
        seen.add(key)
        if not value:
            raise config.ConfigError(f'{path}: {key}: value is required')
        if key == 'can_hire':
            if value not in ('true', 'false'):
                raise config.ConfigError(f'{path}: can_hire: expected true or false')
            member[key] = value == 'true'
        else:
            member[key] = value.strip('"\'')
            if not member[key]:
                raise config.ConfigError(f'{path}: {key}: value is required')
    if 'harness' not in member and name != 'captain':
        raise config.ConfigError(f'{path}: harness: required')
    return member


def member_paths(root):
    own = Path(root) / '.sstack' / 'crew' / 'members'
    if not own.is_dir():
        own = config._primary(Path(root)) / '.sstack' / 'crew' / 'members'
    return [config.home_dir() / 'crew' / 'members', own]


def resolve_member(root, name):
    _check_name(name, name)
    home, repo = member_paths(root)
    for directory in ([repo, home] if config.trusted(Path(root)) else [home]):
        path = directory / (name + '.md')
        if path.is_file():
            return path
    raise config.ConfigError(f'{name}: file: member file not found')


def resolve_captain(root):
    home, repo = member_paths(root)
    local = Path(root) / '.sstack' / 'local' / 'crew' / 'members'
    for directory in (local, *( [repo] if config.trusted(Path(root)) else [] ), home):
        path = directory / 'captain.md'
        if path.is_file():
            return path
    raise config.ConfigError('captain: file: member file not found; run sstack-crew init')


def descendants(members, root, visited=None):
    visited = set() if visited is None else visited
    if root in visited:
        return []
    visited.add(root)
    result = []
    for name, member in members.items():
        if member.get('parent') == root:
            result.extend(descendants(members, name, visited))
    return result + [root]


def member_depth(members, name, seen=None):
    seen = set() if seen is None else seen
    if name in seen or name not in members:
        raise config.ConfigError(f'{name}: invalid roster parent chain')
    seen.add(name)
    parent = members[name].get('parent')
    return 0 if parent is None else member_depth(members, parent, seen) + 1


def _hiring_ancestor(members, name):
    """A re-parent launch moves the subtree before it is confirmed; hires under it wait so a
    rollback cannot leave a new member past max_depth."""
    seen = set()
    parent = members.get(name, {}).get('parent')
    while parent is not None and parent not in seen and parent in members:
        if members[parent].get('status') == 'hiring':
            return parent
        seen.add(parent)
        parent = members[parent].get('parent')
    return None


def validate(cfg, adapter, member):
    path, harness = member['path'], member.get('harness')
    if harness is not None and harness not in cfg.get('harness', {}):
        raise config.ConfigError(f'{path}: harness: unknown or disabled {harness!r}')
    skill = member.get('skill')
    if skill and skill != 'none':
        skills = Path(__file__).resolve().parent.parent / 'skills'
        if not NAME.fullmatch(skill) or not (skills / skill / 'SKILL.md').is_file():
            raise config.ConfigError(f'{path}: skill: unknown {skill!r}')
    model = member.get('model')
    known = set(adapter.get('models', {}).get(harness, {}))
    def collect(item):
        if isinstance(item, dict):
            if item.get('harness') == harness and isinstance(item.get('model'), str):
                known.add(item['model'])
            for value in item.values():
                collect(value)
        elif isinstance(item, list):
            for value in item:
                collect(value)
    collect(cfg.get('role', {})); collect(cfg.get('tier', {}))
    return [f'{path}: model: unknown {model!r}'] if model and model not in known else []


OFF = ('sstack-crew: crew is off; set [crew] enabled = true (or SSTACK_CREW=1), '
       'see docs/guide/crew.md')


def _parser():
    import argparse
    parser = argparse.ArgumentParser(prog='sstack-crew')
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('status', 'roster'):
        p = sub.add_parser(name); p.add_argument('--json', action='store_true')
    p = sub.add_parser('init'); group = p.add_mutually_exclusive_group()
    for layer in ('home', 'repo', 'local'):
        group.add_argument('--' + layer, action='store_const', const=layer, dest='layer')
    p.set_defaults(layer='local')
    p = sub.add_parser('captain'); p.add_argument('--takeover', action='store_true')
    p = sub.add_parser('hire'); p.add_argument('name'); p.add_argument('--file'); p.add_argument('--to', choices=('home', 'repo'), default='home'); p.add_argument('--task')
    p.add_argument('--as', dest='caller')
    p = sub.add_parser('send'); p.add_argument('to'); p.add_argument('text'); p.add_argument('--as', dest='caller')
    p = sub.add_parser('resend'); p.add_argument('id'); p.add_argument('--as', dest='caller'); p.add_argument('--force', action='store_true')
    p = sub.add_parser('fire'); p.add_argument('name'); p.add_argument('--as', dest='caller')
    p = sub.add_parser('disband'); p.add_argument('--as', dest='caller')
    return parser


def _current_id():
    return os.environ.get('T3CODE_THREAD_ID') or os.environ.get('ORCA_AGENT_SESSION_ID')


def _identity(roster, asserted=None):
    members = roster.get('members', {})
    identity = asserted or next((name for name, m in members.items() if m.get('id') == _current_id() and _current_id()), None)
    if not identity or identity not in members:
        raise config.ConfigError('who are you? pass --as <name>')
    return identity


def _enabled_layer(root):
    import tomllib
    layer = 'default'
    for name, directory in config.layers(root):
        p = directory / 'config.toml'
        if p.is_file():
            data = tomllib.loads(p.read_text(encoding='utf-8'))
            if isinstance(data.get('crew'), dict) and 'enabled' in data['crew']:
                if name != 'repo' or config.trusted(root):
                    layer = name
    return 'environment' if 'SSTACK_CREW' in os.environ else layer


def _init(root, layer, adapter):
    import shutil
    import tomllib
    target = dict(config.layers(root))[layer] / 'config.toml'
    target.parent.mkdir(parents=True, exist_ok=True)
    text = target.read_text(encoding='utf-8') if target.exists() else ''
    if 'crew' not in tomllib.loads(text):
        with target.open('a', encoding='utf-8') as f:
            f.write(('\n' if text and not text.endswith('\n') else '') + '\n[crew]\nenabled = true\nstart = "manual"\n')
        print(f'write {target}')
    else:
        print(f'keep {target}')
    members = config.home_dir() / 'crew/members'; members.mkdir(parents=True, exist_ok=True)
    for name in ('captain.md', 'example.md.sample'):
        dst = members / name
        if not dst.exists():
            shutil.copyfile(config.TEMPLATE / 'crew/members' / name, dst)
            print(f'copy {dst}')
        else:
            print(f'keep {dst}')
    if layer == 'repo' and not config.trusted(root):
        print('WARN: untrusted repo [crew] is ignored; add the repo to ~/.sstack/repos.txt')
    if subprocess.run(['git', '-C', str(root), 'check-ignore', '-q', '.sstack/local/'], capture_output=True).returncode:
        print('advice: add .sstack/local/ to .gitignore')
    if adapter and adapter.get('name') == 'orca':
        import sstack_ade as ade
        state = state_dir(root) / 'hook'; state.mkdir(parents=True, exist_ok=True)
        r = ade.crew_hook(adapter, 'crew-probe', {}, state, os.environ, 10)
        if r is None or r.returncode:
            print('WARN: enable orchestration in Settings → Experimental: https://orca.dev/docs/cli/orchestration')
    if not adapter:
        print('WARN: no ADE with crew capability detected')
    print('next: /crew')
    return 0



def _escalate(state, options, text):
    import uuid
    event = {'event': 'message', 'id': 'm-' + uuid.uuid4().hex[:8], 'ts': time.time(),
             'from': 'crew', 'to': 'captain', 'text': text, 'group': None, 'kind': 'escalation'}
    append(state, event, options['log_max_mb'])
    append(state, {'event': 'status', 'id': event['id'], 'ts': time.time(), 'status': 'pending', 'error': None}, options['log_max_mb'])
    return event


class _HireCap(Exception):
    def __init__(self, event, captain):
        self.event, self.captain = event, captain


def _hire(root, state, cfg, options, adapter, args):
    import shutil
    import uuid
    import sstack_ade as ade
    _check_name(args.name, args.name)
    if args.name == 'captain':
        raise config.ConfigError('captain: name: reserved')
    if args.file:
        source = Path(args.file)
        target_dir = member_paths(root)[0 if args.to == 'home' else 1]
        target = target_dir / (args.name + '.md')
        if args.to == 'repo' and not config.trusted(Path(root)):
            raise config.ConfigError(f'{target}: file: untrusted repo member files are ignored')
        if args.to == 'home' and config.trusted(Path(root)):
            shadow = member_paths(root)[1] / (args.name + '.md')
            if shadow.is_file() and shadow.resolve() != target.resolve():
                raise config.ConfigError(f'{shadow}: file: shadows {target}')
        if target.exists() and target.read_bytes() != source.read_bytes():
            raise config.ConfigError(f'{target}: file: already exists and differs')
    path = target if args.file else resolve_member(root, args.name)
    member = parse_member(source if args.file else path, args.name)
    member['path'] = path
    for warning in validate(cfg, adapter['toml'], member):
        print('WARN ' + warning)
    with locked(state):
        roster = read_roster(state); members = roster['members']; caller = _identity(roster, args.caller)
        parent = members[caller]
        if parent.get('status') != 'live':
            raise config.ConfigError(f'{caller}: caller is not live')
        if _hiring_ancestor(members, caller):
            raise config.ConfigError(f'{caller}: an ancestor is being hired; retry after launch completes')
        if caller != 'captain':
            caller_file = parent.get('file')
            if not caller_file or not parse_member(Path(caller_file)).get('can_hire'):
                raise config.ConfigError(f'{caller}: can_hire: not allowed')
        if expire_hires(roster):
            write_roster(state, roster)
        old = members.get(args.name)
        if old and old.get('status') in ('live', 'hiring'):
            raise config.ConfigError(f'{args.name}: already live')
        if caller in descendants(members, args.name):
            raise config.ConfigError(f'{args.name}: hire would create a parent cycle')
        depth = member_depth(members, caller) + 1
        subtree = descendants(members, args.name) if old else [args.name]
        delta = depth - member_depth(members, args.name) if old else 0
        too_deep = depth > options['max_depth'] or any(
            member_depth(members, n) + delta > options['max_depth'] for n in subtree if n in members)
        if too_deep or sum(v.get('status') in ('live', 'hiring') for n, v in members.items() if n != 'captain') >= options['max_live']:
            event = _escalate(state, options, f'{caller}: hiring {args.name} exceeds a crew cap') if caller != 'captain' else None
            raise _HireCap(event, members.get('captain'))
        if args.file:
            target_dir.mkdir(parents=True, exist_ok=True)
            if not target.exists():
                shutil.copyfile(source, target)
        note_path = adapter.get('crew_note_path')
        note = note_path.read_text(encoding='utf-8') if note_path else ''
        tail = '\n'.join(json.dumps(e, ensure_ascii=False) for e in [e for e in _events(state) if args.name in (e.get('from'), e.get('to'))][-20:]) if old else ''
        skill = member.get('skill')
        skill_note = f"Read and follow {Path(__file__).resolve().parent.parent / 'skills' / skill / 'SKILL.md'}.\n" if skill and skill != 'none' else ''
        brief = (f"{member['body']}\n\n{skill_note}Name: {args.name}; crew: {repo_key(root)}; parent: {caller}; depth: {depth}.\n"
                 f"Report to {caller} with `sstack-crew send {caller} … --as {args.name}`. "
                 f"When the user writes directly, log it with `sstack-crew send captain … --as {args.name}`. "
                 "Dispatch your own children through sstack as usual; they are not crew. Nothing polls.\n\n"
                 f"{note}\n\n{args.task or ''}\n{tail}\n")
        briefs = state / 'briefs'; briefs.mkdir(parents=True, exist_ok=True)
        (briefs / (args.name + '.md')).write_text(brief, encoding='utf-8')
        token = uuid.uuid4().hex
        members[args.name] = {'id': None, 'address': None, 'ade': adapter['name'], 'parent': caller,
                              'depth': depth, 'status': 'hiring', 'file': str(path), 'hired': time.time(), 'token': token}
        for name in subtree:
            members[name]['depth'] = member_depth(members, name)
        write_roster(state, roster)
    result = {}
    r = None
    error = ''
    try:
        if ade.crew_kind(adapter) == 'cli':
            cmd = ade.crew_argv(adapter, 'hire', {**member, 'title': args.name}, os.environ)
            # No shell is used; Windows batch arguments are checked below.
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            r = subprocess.run(_crew_command(cmd), input=brief, text=True, capture_output=True, encoding='utf-8', errors='replace', timeout=LAUNCH_TIMEOUT)
        else:
            hook_state = state / 'hook'; hook_state.mkdir(parents=True, exist_ok=True)
            r = ade.crew_hook(adapter, 'crew-hire', {'name': args.name, 'member': {k: v for k, v in member.items() if k != 'path'}, 'brief': str(briefs / (args.name + '.md')), 'title': args.name}, hook_state, os.environ, LAUNCH_TIMEOUT)
        if r is not None:
            try:
                result = json.loads(r.stdout)
            except ValueError:
                error = 'crew hire returned invalid JSON'
            if not isinstance(result, dict):
                result = {}
                error = 'crew hire returned non-object JSON'
    except (OSError, subprocess.TimeoutExpired, ade.HookTimeout) as exc:
        error = str(exc) or 'crew hire timed out'
    id = result.get('threadId') or result.get('id')
    address = id if ade.crew_kind(adapter) == 'cli' else result.get('address')
    with locked(state):
        roster = read_roster(state)
        current = roster['members'].get(args.name)
        if current and current.get('token') == token:
            if r is not None and not r.returncode and id:
                current.update(id=id, address=address, status='live', hired=time.time())
                current.pop('token', None)
            else:
                if old:
                    roster['members'][args.name] = old
                    for name in descendants(roster['members'], args.name):
                        roster['members'][name]['depth'] = member_depth(roster['members'], name)
                else:
                    del roster['members'][args.name]
            write_roster(state, roster)
        else:
            error = 'crew hire reservation was lost'
    if error or r is None or r.returncode or not id:
        detail = (r.stderr or r.stdout).strip() if r is not None and r.returncode else ''
        print(detail or error or 'crew hire returned no id' if r is not None else error or 'crew hire failed', file=sys.stderr)
        return 2
    print(f'hired {args.name}: {id}')
    return 0


def _crew_command(argv):
    import sstack_ade as ade
    cmd = ade.resolve(argv)
    # Windows runs batch files through cmd.exe even with shell=False.
    if os.name == 'nt' and cmd[0].lower().endswith(('.cmd', '.bat')):
        if any(any(c in arg for c in '"&|<>^%!\r\n') for arg in cmd[1:]):
            raise OSError('Unsafe argument for Windows batch command')
    return cmd


def _deliver(state, options, adapter, message, target):
    import sstack_ade as ade
    if ade.crew_kind(adapter) == 'cli':
        argv = ade.crew_argv(adapter, 'send', {'id': target['id']}, os.environ)
        try:
            # No shell is used; Windows batch arguments are checked above.
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
            r = subprocess.run(_crew_command(argv), input=message['text'], text=True, capture_output=True, encoding='utf-8', errors='replace', timeout=60)
            error = r.stderr.strip() or r.stdout.strip()
            ok = r.returncode == 0
        except (OSError, subprocess.TimeoutExpired) as exc:
            error, ok = str(exc), False
    else:
        hook = state / 'hook'; hook.mkdir(parents=True, exist_ok=True)
        try:
            r = ade.crew_hook(adapter, 'crew-send', {'address': target['address'], 'text': message['text']}, hook, os.environ, 60)
            ok = r is not None and r.returncode == 0
            error = (r.stderr.strip() or r.stdout.strip()) if r else 'crew hook unavailable'
        except (ade.HookTimeout, OSError) as exc:
            ok, error = False, str(exc) or 'crew hook timed out'
    with locked(state):
        append(state, {'event': 'status', 'id': message['id'], 'ts': time.time(),
                       'status': 'delivered' if ok else 'failed', 'error': None if ok else error}, options['log_max_mb'])
    if not ok:
        print(error or 'delivery failed', file=sys.stderr)
    return 0 if ok else 2


def _send(state, options, adapter, args):
    import uuid
    text = sys.stdin.read() if args.text == '-' else args.text
    events = []
    with locked(state):
        roster = read_roster(state); members = roster['members']; sender = _identity(roster, args.caller)
        recipients = [n for n, m in members.items() if n != sender and m.get('status') == 'live'] if args.to == '@all' else [args.to]
        if not recipients:
            print('no live recipients', file=sys.stderr)
            return 7
        if sender in recipients:
            raise config.ConfigError('cannot send to yourself')
        if any(n not in members or members[n].get('status') != 'live' for n in recipients):
            print('target is lost or not on roster', file=sys.stderr)
            if args.to in members and members[args.to].get('status') == 'lost':
                print(f're-hire with sstack-crew hire {args.to}', file=sys.stderr)
            return 7
        capped = any(pair_count(state, sender, n) >= options['max_pair_messages'] for n in recipients)
        if capped:
            escalation = _escalate(state, options, f'{sender}: pair message cap reached')
            captain = members.get('captain')
        else:
            group = 'g-' + uuid.uuid4().hex[:8] if args.to == '@all' else None
            for name in recipients:
                event = {'event': 'message', 'id': 'm-' + uuid.uuid4().hex[:8], 'ts': time.time(), 'from': sender,
                         'to': name, 'text': text, 'group': group, 'kind': 'msg'}
                append(state, event, options['log_max_mb'])
                append(state, {'event': 'status', 'id': event['id'], 'ts': time.time(), 'status': 'pending', 'error': None}, options['log_max_mb'])
                events.append((event, members[name]))
    if capped:
        if captain and captain.get('status') == 'live':
            _deliver(state, options, adapter, escalation, captain)
        print('pair message cap refused')
        return 6
    result = 0
    for event, target in events:
        result = max(result, _deliver(state, options, adapter, event, target))
        print(event['id'])
    return result


def _resend(state, options, adapter, args):
    with locked(state):
        roster = read_roster(state); _identity(roster, args.caller)
        message = find_message(state, args.id)
        if message is None:
            raise config.ConfigError(f'{args.id}: rotated out or unknown')
        if message.get('status') not in ('pending', 'failed'):
            raise config.ConfigError(f'{args.id}: message already delivered')
        if message.get('status') == 'pending' and not args.force:
            started = message.get('status_ts') or message.get('ts', 0)
            if time.time() - started < 60:
                raise config.ConfigError(f'{args.id}: delivery may still be in progress; use --force to resend')
        target = roster['members'].get(message['to'])
        if not target or target.get('status') != 'live':
            print('target is lost or not on roster', file=sys.stderr)
            return 7
        append(state, {'event': 'status', 'id': message['id'], 'ts': time.time(), 'status': 'pending', 'error': None}, options['log_max_mb'])
    return _deliver(state, options, adapter, message, target)


def _roster(state, options, adapter, as_json):
    import sstack_ade as ade
    with locked(state):
        roster = read_roster(state)
        if expire_hires(roster):
            write_roster(state, roster)
    can_check = options['enabled'] and adapter and ade.crew_kind(adapter) != 'none'
    if can_check:
        for name, member in list(roster['members'].items()):
            if member.get('status') != 'live' or (name == 'captain' and
                    (member.get('id') == _current_id() or str(member.get('address', '')).startswith('orca_session_id:'))):
                continue
            try:
                if ade.crew_kind(adapter) == 'cli':
                    cmd = ade.crew_argv(adapter, 'show', {'id': member['id']}, os.environ)
                    # No shell is used; Windows batch arguments are checked above.
                    # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-tainted-env-args.dangerous-subprocess-use-tainted-env-args
                    r = subprocess.run(_crew_command(cmd), text=True, capture_output=True, encoding='utf-8', errors='replace', timeout=30)
                    marker = ade.crew_spec(adapter).get('show', {}).get('lost', '')
                    lost = bool(r.returncode and marker and marker in (r.stderr + r.stdout))
                else:
                    hook = state / 'hook'; hook.mkdir(parents=True, exist_ok=True)
                    r = ade.crew_hook(adapter, 'crew-show', {'id': member['id']}, hook, os.environ, 30)
                    lost = r is not None and r.returncode == 1
                if lost:
                    with locked(state):
                        current = read_roster(state)
                        existing = current['members'].get(name)
                        if existing and existing.get('id') == member['id']:
                            existing['status'] = 'lost'
                            write_roster(state, current)
            except (OSError, ade.HookTimeout, subprocess.TimeoutExpired):
                pass
        roster = read_roster(state)
    if as_json:
        print(json.dumps(roster))
    else:
        for name, member in roster['members'].items():
            print(f"{name}: {member.get('status', 'unknown')}")
        if not can_check:
            print('(not checked: crew off or unsupported ADE)')
    return 0


def _fire(state, adapter, args, disband=False):
    import sstack_ade as ade
    if not adapter or ade.crew_kind(adapter) == 'none':
        raise config.ConfigError('no ADE with crew capability detected')
    calls = []
    with locked(state):
        roster = read_roster(state)
        if expire_hires(roster):
            write_roster(state, roster)
        caller = _identity(roster, args.caller)
        if disband and caller != 'captain':
            raise config.ConfigError('disband requires captain')
        root = 'captain' if disband else args.name
        if root not in roster['members'] or (root == 'captain' and not disband):
            raise config.ConfigError('member not found or cannot fire captain')
        visited = set()
        names = descendants(roster['members'], root, visited)
        if disband:
            for name in roster['members']:
                names.extend(descendants(roster['members'], name, visited))
        if any(roster['members'][n].get('status') == 'hiring' for n in names):
            raise config.ConfigError('cannot fire while a member is hiring; retry after launch completes')
        for name in (n for n in names if n != 'captain'):
            member = roster['members'][name]
            if not member.get('id'):
                del roster['members'][name]
                write_roster(state, roster)
                continue
            if ade.crew_kind(adapter) == 'cli':
                calls.append(ade.crew_stop_call(adapter, name, member['id']))
            else:
                hook = state / 'hook'; hook.mkdir(parents=True, exist_ok=True)
                r = ade.crew_hook(adapter, 'crew-stop', {'id': member['id']}, hook, os.environ, 30)
                if r is None or r.returncode:
                    print((r.stderr or r.stdout) if r else 'crew stop failed', file=sys.stderr)
                    return 2
            del roster['members'][name]
            write_roster(state, roster)
        if disband:
            (state / 'roster.json').unlink(missing_ok=True)
    if calls:
        print(json.dumps({'ade': adapter['name'], 'action': 'fire', 'calls': calls}))
        return 4
    return 0

def main(argv=None):
    import sstack_ade as ade
    args = _parser().parse_args(argv)
    try:
        root = config.git_root(Path.cwd())
        if root is None:
            raise config.ConfigError('crew needs a git repo')
        cfg = config.load(root)
        options = config.crew(cfg)
        state = state_dir(root)
        roster = read_roster(state)
        members = roster.get('members', {})
        live = sum(m.get('status') == 'live' for n, m in members.items() if n != 'captain')
        if not options['enabled'] and args.command not in ('init', 'roster', 'fire', 'disband'):
            print(OFF + (f'; {live} live members: roster, fire and disband still work' if live else ''))
            return 3
        adapter, _ = ade.active(root, cfg, os.environ)
        if args.command == 'init':
            return _init(root, args.layer, adapter)
        if options['enabled'] and args.command != 'roster' and (not adapter or ade.crew_kind(adapter) == 'none'):
            print('sstack-crew: no ADE with crew capability detected')
            return 5
        if args.command == 'status':
            me = next((n for n, m in members.items() if _current_id() and m.get('id') == _current_id()), None)
            if not me and options['start'] == 'auto' and members.get('captain', {}).get('status') != 'live':
                me = 'captain'
            data = {'crew': 'on', 'layer': _enabled_layer(root), 'start': options['start'],
                    'ade': adapter['name'], 'you': me or 'none', 'live': live,
                    'lost': sum(m.get('status') == 'lost' for n, m in members.items() if n != 'captain')}
            if args.json:
                print(json.dumps(data))
            else:
                for key in ('crew', 'layer', 'start', 'ade', 'you'):
                    print(f'{key}: {data[key]}')
                print(f"members: {data['live']} live, {data['lost']} lost")
            return 0
        if args.command == 'captain':
            id = _current_id()
            if not id:
                raise config.ConfigError('no current ADE thread identity')
            path = resolve_captain(root)
            persona = parse_member(path)['body']
            with locked(state):
                roster = read_roster(state)
                current = roster['members'].get('captain', {})
                if current.get('status') == 'live' and current.get('id') != id and not args.takeover:
                    raise config.ConfigError('a live captain already exists; use --takeover')
                roster.update(version=1, repo=repo_key(root), path=str(_primary(root)))
                address = 'orca_session_id:' + id if os.environ.get('ORCA_AGENT_SESSION_ID') == id else id
                roster['members']['captain'] = {'id': id, 'address': address, 'ade': adapter['name'], 'parent': None,
                    'depth': 0, 'status': 'live', 'file': str(path), 'hired': time.time()}
                write_roster(state, roster)
            print('Captain persona:\n' + persona)
            note_path = adapter.get('crew_note_path')
            if note_path:
                print('Crew note:\n' + note_path.read_text(encoding='utf-8'))
            print(json.dumps(roster, indent=2))
            for event in list(_events(state))[-20:]:
                print(json.dumps(event, ensure_ascii=False))
            return 0
        if args.command == 'hire':
            try:
                return _hire(root, state, cfg, options, adapter, args)
            except _HireCap as cap:
                if cap.event and cap.captain and cap.captain.get('status') == 'live':
                    _deliver(state, options, adapter, cap.event, cap.captain)
                print('crew cap refused')
                return 6
        if args.command == 'send':
            return _send(state, options, adapter, args)
        if args.command == 'resend':
            return _resend(state, options, adapter, args)
        if args.command == 'roster':
            return _roster(state, options, adapter, args.json)
        if args.command in ('fire', 'disband'):
            return _fire(state, adapter, args, args.command == 'disband')
        raise config.ConfigError(f'{args.command}: not implemented')
    except ade.HookTimeout:
        print('sstack-crew: ADE call timed out', file=sys.stderr)
        return 2
    except (config.ConfigError, OSError, ValueError) as exc:
        print(f'sstack-crew: {exc}', file=sys.stderr)
        return 1
