"""Opt-in, verbatim scoped memory for sstack."""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import sstack_config as config
import sstack_crew as crew
import sstack_lessons as lessons
import sstack_wiki as wiki
from sstack_dispatch import LOCK_BYTE

ENTRY = re.compile(r'^### (\S+) \| ([^\n]+) \| (n-[0-9a-f]{8})\n', re.M)
COLLISION = re.compile(r'^### \S+ \| [^\n]+ \| n-[0-9a-f]{8}$', re.M)
REMEMBER_HEADER = re.compile(r'^## \d\d:\d\d \|', re.M)


REMEMBER_PLUGIN = 'remember@claude-plugins-official'
REMEMBER_FILES = ('identity.md', 'core-memories.md', 'today', 'now.md', 'recent.md', 'archive.md')
ENTRY_HEADER_TIMEOUT = 5


def remember_install():
    """remember's install as Claude Code records it: {'path', 'version'}, or None when absent."""
    try:
        data = json.loads((Path.home() / '.claude' / 'plugins' / 'installed_plugins.json').read_text(encoding='utf-8'))
        entries = [e for e in data['plugins'][REMEMBER_PLUGIN] if isinstance(e, dict) and e.get('installPath')]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not entries: return None
    entry = next((e for e in entries if e.get('scope') == 'user'), entries[0])
    path = Path(entry['installPath'])
    try:
        version = json.loads((path / '.claude-plugin' / 'plugin.json').read_text(encoding='utf-8')).get('version')
    except (OSError, ValueError, AttributeError):
        version = None
    return {'path': path, 'version': version if isinstance(version, str) else None}


def entry_header_ere(path):
    """The entry-header ERE the installed remember prints, or None on any failure."""
    try:
        r = subprocess.run([sys.executable, '-B', '-m', 'pipeline.entry_header', '--ere', 'entry'], cwd=path,
                           capture_output=True, text=True, encoding='utf-8', errors='replace',
                           timeout=ENTRY_HEADER_TIMEOUT, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def _slug_record(path):
    try:
        lines = path.read_text(encoding='utf-8').splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    return dict(line.split('=', 1) for line in lines if '=' in line)


def _same_repo(project_dir, primary):
    """True when remember's project_dir is the primary checkout or one of its worktrees."""
    if not project_dir: return False
    path = Path(project_dir)
    try:
        if path.resolve() == primary: return True
        return path.is_dir() and crew._primary(path) == primary
    except (OSError, config.ConfigError):
        return False


def store(root):
    """(store dir, None) from remember's own session-slug record, or (None, reason). sstack never
    computes remember's slug: it only reads the record remember wrote."""
    primary = crew._primary(root)
    home = Path.home() / '.remember'
    if (home / 'config.json').is_file():
        candidates = sorted(home.glob('*/tmp/session-slug'))
        if not candidates: return None, 'no remember session-slug record (external mode)'
    else:
        candidates = [primary / '.remember' / 'tmp' / 'session-slug']
        if not candidates[0].is_file(): return None, 'no remember session-slug record'
    reason = 'remember session-slug record is for another project'
    for path in candidates:
        rec = _slug_record(path)
        if rec is None: continue
        if rec.get('format') != '1' or rec.get('status') != 'ok':
            if _same_repo(rec.get('project_dir'), primary):
                reason = f"remember session-slug record not usable (format={rec.get('format')}, status={rec.get('status')})"
            continue
        if _same_repo(rec.get('project_dir'), primary):
            return path.parent.parent, None
    return None, reason


def bridge_state(root):
    """{'on', 'store', 'version', 'reason'}: whether sstack may read and write remember's store."""
    state = {'on': False, 'store': None, 'version': None, 'reason': None}
    try:
        if not config.memory(config.load(root))['enabled']:
            return {**state, 'reason': 'memory off'}
    except (config.ConfigError, tomllib.TOMLDecodeError) as e:
        return {**state, 'reason': f'bad config: {e}'}
    if root is None: return {**state, 'reason': 'not in a git repo'}
    install = remember_install()
    if install is None: return {**state, 'reason': 'remember not installed'}
    state['version'] = install['version']
    if not install['version'] or not re.fullmatch(r'0\.43\.\d+', install['version']):
        return {**state, 'reason': f"remember {install['version'] or 'version unknown'} is not 0.43.x"}
    ere = entry_header_ere(install['path'])
    if ere is None: return {**state, 'reason': 'remember entry_header check failed'}
    try:
        if not re.search(ere, '## 09:05 | b'): return {**state, 'reason': 'remember entry header does not match'}
    except re.error:
        return {**state, 'reason': 'remember entry header does not match'}
    try:
        path, reason = store(root)
    except config.ConfigError as e:
        return {**state, 'reason': str(e)}
    if path is None: return {**state, 'reason': reason}
    return {**state, 'on': True, 'store': path}


LOCK_WAIT = 10.0
ADOPT_AGE = 30.0  # remember adopts a lock dir with no pid file after 30 s
WINDOWS_STEAL_AGE = 600.0  # Windows never checks a pid: a numeric pid is stolen only by age


def _is_windows():
    return os.name == 'nt'


def _pid_alive(pid):
    if pid <= 0: return False
    try:
        os.kill(pid, 0)  # POSIX only: on Windows os.kill terminates the process
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class RememberLock:
    """remember's mkdir lock (<store>/tmp/<name>), followed by contract, not by code: the dir is the
    lock, POSIX owners write `pid`, Windows owners write no pid file, and our ownership marker is an
    `owner.sstack.<uuid>` file inside it. Takeover only as docs/spec/memory.md lists."""

    def __init__(self, store, name='staging.lock', timeout=None):
        self.dir = Path(store) / 'tmp' / name
        self.marker = 'owner.sstack.' + uuid.uuid4().hex
        self.timeout = LOCK_WAIT if timeout is None else timeout

    def _own(self, pid_exclusive=False):
        (self.dir / self.marker).write_text('', encoding='utf-8')
        if not _is_windows():
            with open(self.dir / 'pid', 'x' if pid_exclusive else 'w', encoding='utf-8') as f:
                f.write(str(os.getpid()))

    def _age(self):
        return time.time() - self.dir.stat().st_mtime

    def _steal(self, seen):
        claim = self.dir / f'pid.stealing.{os.getpid()}'
        try:
            os.rename(self.dir / 'pid', claim)
        except OSError:
            return False  # someone else is stealing or released it
        if claim.read_text(encoding='utf-8').strip() != seen:
            os.rename(claim, self.dir / 'pid')  # it changed hands meanwhile: give it back
            return False
        self._own()
        claim.unlink()
        return True

    def _adopt(self):
        try:
            os.mkdir(self.dir / 'adopt')
        except OSError:
            return False
        try:
            if (self.dir / 'pid').exists() or list(self.dir.glob('pid.stealing.*')): return False
            if _is_windows():
                with open(self.dir / self.marker, 'x', encoding='utf-8'): pass
            else:
                self._own(pid_exclusive=True)
            return True
        except OSError:
            return False
        finally:
            with contextlib.suppress(OSError): os.rmdir(self.dir / 'adopt')

    def _takeover(self):
        try:
            age = self._age()
            pid = (self.dir / 'pid').read_text(encoding='utf-8').strip() if (self.dir / 'pid').exists() else None
        except OSError:
            return False
        if pid is not None:
            if not pid.isdigit(): return False
            if _is_windows():
                return age >= WINDOWS_STEAL_AGE and self._steal(pid)
            return not _pid_alive(int(pid)) and self._steal(pid)
        if list(self.dir.glob('pid.stealing.*')) or age < ADOPT_AGE: return False
        return self._adopt()

    def acquire(self):
        self.dir.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                os.mkdir(self.dir)
            except FileExistsError:
                if self._takeover(): return self
            else:
                try:
                    self._own()
                except OSError:
                    shutil.rmtree(self.dir, ignore_errors=True)
                    raise
                return self
            if time.monotonic() >= deadline: raise TimeoutError(f'{self.dir} is held')
            time.sleep(.05)

    def release(self):
        if not (self.dir / self.marker).exists(): return
        if not _is_windows():
            try:
                if (self.dir / 'pid').read_text(encoding='utf-8').strip() != str(os.getpid()): return
            except OSError:
                return
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


def remember_today():
    """Today in REMEMBER_TZ when it names a zone, else local: the day remember's live writer uses."""
    tz = os.environ.get('REMEMBER_TZ')
    if tz:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(tz)).date().isoformat()
        except Exception:
            pass
    return datetime.now().astimezone().date().isoformat()


def staging_append(store, day, text, timeout=None):
    """Append one remember entry to <store>/today-<day>.md under staging.lock, the way remember's own
    staging append does: a blank line first when the file is non-empty, then the entry."""
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day): raise ValueError(f'bad day {day!r}')
    if not REMEMBER_HEADER.match(text): raise ValueError('entry must start with "## HH:MM | <branch>"')
    path = Path(store) / f'today-{day}.md'
    with RememberLock(store, timeout=timeout):
        sep = '\n' if path.exists() and path.stat().st_size else ''
        with path.open('a', encoding='utf-8', newline='') as f:
            f.write(sep + text.rstrip('\n') + '\n')
    return path


def paths(root):
    base = config.home_dir() / 'memory'
    return {'base': base, 'repo': base / crew.repo_key(root) if root else None, 'lock': base / 'memory.lock'}


def enabled_layer(root):
    layer = 'default'
    for name, directory in config.layers(root):
        path = directory / 'config.toml'
        if path.is_file():
            table = tomllib.loads(path.read_text(encoding='utf-8')).get('memory', {})
            if isinstance(table, dict) and 'enabled' in table and (name != 'repo' or config.trusted(root)):
                layer = name
    return 'environment' if 'SSTACK_MEMORY' in os.environ else layer


def scope_path(root, scope):
    p = paths(root)
    if scope == 'global': return p['base'] / 'global.md'
    if root is None: raise config.ConfigError('repo scope needs a git repo')
    if scope in ('project', 'crew'): return p['repo'] / (scope + '.md')
    if scope.startswith('member:') and crew.NAME.fullmatch(scope[7:]) and scope[7:] not in ('all', 'idle'):
        return p['repo'] / ('member-' + scope[7:] + '.md')
    raise config.ConfigError(f'invalid scope {scope!r}')


def _try_flock(f, timeout=10):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if os.name == 'nt':
                import msvcrt
                f.seek(LOCK_BYTE); msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline: raise TimeoutError('memory lock timeout')
            time.sleep(.05)


@contextlib.contextmanager
def locked(root):
    path = paths(root)['lock']
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        _try_flock(f)
        yield


def _atomic_write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as f: f.write(text)
        for attempt in range(6):
            try:
                os.replace(name, path)
                break
            except PermissionError:
                if os.name != 'nt' or attempt == 5: raise
                time.sleep(.05)
    finally:
        Path(name).unlink(missing_ok=True)


def _entries(text):
    matches = list(ENTRY.finditer(text))
    return [text[m.start():matches[i + 1].start() if i + 1 < len(matches) else len(text)]
            for i, m in enumerate(matches)]


def _author():
    for env, prefix in (('T3CODE_THREAD_ID', 't3:'), ('ORCA_AGENT_SESSION_ID', 'orca:')):
        if os.environ.get(env): return prefix + os.environ[env][:8]
    return os.environ.get('SSTACK_HARNESS') or 'user'


def note(root, text, scope='project', replace=False, author=None, max_kb=None):
    path = scope_path(root, scope)
    if COLLISION.search(text) or REMEMBER_HEADER.search(text):
        raise config.ConfigError('note contains a reserved entry header')
    author = author or _author()
    if '\n' in author or '\r' in author or ' | ' in author:
        raise config.ConfigError('invalid author')
    now = datetime.now().astimezone()
    stamp = now.isoformat(timespec='microseconds')
    ident = 'n-' + hashlib.sha256(f'{stamp}|{author}|{text}'.encode()).hexdigest()[:8]
    entry = f'### {stamp} | {author} | {ident}\n{text}\n\n'
    cap = (max_kb if max_kb is not None else config.memory(config.load(root))['memory_max_kb']) * 1024
    with locked(root):
        old = path.read_text(encoding='utf-8') if path.exists() else ''
        archive = path.with_suffix('.archive')
        if replace and old:
            _atomic_write(archive / ('replaced-' + now.strftime('%Y%m%d-%H%M%S-%f') + '.md'), old)
            old = ''
        entries = _entries(old) + [entry]
        moved = []
        while len(entries) > 1 and len(''.join(entries).encode()) > cap:
            moved.append(entries.pop(0))
        if moved:
            dest = archive / (now.date().isoformat() + '.md')
            previous = dest.read_text(encoding='utf-8') if dest.exists() else ''
            _atomic_write(dest, previous + ''.join(moved))
        _atomic_write(path, ''.join(entries))
    return ident


def show(root, scopes=None, max_kb=None, harness=None):
    scopes = scopes or ['project', 'global']
    budget = (max_kb if max_kb is not None else config.memory(config.load(root))['inject_max_kb']) * 1024
    if budget < 1: raise config.ConfigError('max-kb must be positive')
    entries = []
    for scope in scopes:
        path = scope_path(root, scope)
        if path.exists(): entries.extend(_entries(path.read_text(encoding='utf-8')))
    entries.sort(key=lambda e: ENTRY.match(e).group(1), reverse=True)
    if root is not None:
        history = paths(root)['repo'] / 'history'
        today = datetime.now().astimezone().date()
        for age in range(3):
            path = history / ((today - timedelta(days=age)).isoformat() + '.md')
            if path.is_file(): entries.append(path.read_text(encoding='utf-8'))
    if harness in ('pi', 'cursor') and root is not None:
        bridge = bridge_state(root)
        if bridge['on']: entries += remember_files(bridge['store'])
    out = '## sstack memory\n'
    for i, entry in enumerate(entries):
        remaining = len(entries) - i - 1
        pointer = f'… {remaining} more entries: sstack-memory recall\n' if remaining else ''
        if len((out + entry + pointer).encode('utf-8')) > budget:
            out += f'… {len(entries)-i} more entries: sstack-memory recall\n'
            break
        out += entry
    return out


def remember_files(store):
    """remember's files in the order remember loads them, as `### remember <name>` blocks. Like
    remember, it refuses symlinked files and files git tracks."""
    store = Path(store)
    names = [f'today-{remember_today()}.md' if n == 'today' else n for n in REMEMBER_FILES]
    try:
        r = subprocess.run(['git', '-C', str(store), 'ls-files', '-z', '--', *names], capture_output=True,
                           text=True, encoding='utf-8', errors='replace', timeout=10, stdin=subprocess.DEVNULL)
        tracked = set(r.stdout.split('\0')) if r.returncode == 0 else set()
    except (OSError, subprocess.SubprocessError):
        tracked = set(names)  # can't tell: refuse them all
    blocks = []
    for name in names:
        path = store / name
        if name in tracked or path.is_symlink() or not path.is_file(): continue
        try:
            text = path.read_text(encoding='utf-8').strip('\n')
        except (OSError, UnicodeDecodeError):
            continue
        if text: blocks.append(f'### remember {name}\n{text}\n\n')
    return blocks


def inject(root, harness):
    """What session-start prints: the notes (and remember's files on pi/cursor), or '' for nothing."""
    if os.environ.get('SSTACK_MEMORY_BRIDGE'): return ''
    if not config.memory(config.load(root))['enabled']: return ''
    text = show(root, None if root else ['global'], harness=harness)
    return '' if text == '## sstack memory\n' else text


def recall(root, terms, sources=None):
    sources = set(sources or ('memory', 'history', 'ledger', 'wiki', 'lessons', 'remember'))
    base = paths(root); files = []
    if 'memory' in sources:
        for path in sorted(base['repo'].glob('*.md')) + sorted(base['base'].glob('global.md')):
            files.append(('memory:' + path.stem, path))
        for path in sorted(base['repo'].glob('*.archive/*.md')) + sorted(base['base'].glob('global.archive/*.md')):
            files.append(('memory:' + path.parent.stem, path))
    if 'history' in sources: files += [('history', p) for p in sorted((base['repo'] / 'history').glob('*.md'))]
    if 'ledger' in sources: files.append(('ledger', base['repo'] / 'imported.jsonl'))
    if 'wiki' in sources:
        for scope in ('repo', 'global'):
            files += [(f'wiki:{scope}:{name}', page.path) for name, page in wiki.load(wiki.wiki_dir(scope, root)).items() if name != 'lessons']
    if 'remember' in sources:
        bridge = bridge_state(root)
        if bridge['on']:
            files += [('remember:' + p.name, p) for p in sorted(bridge['store'].glob('*.md')) if not p.is_symlink()]
    hits = []
    for label, path in files:
        if path.is_file():
            for n, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                if all(term.casefold() in line.casefold() for term in terms):
                    hits.append(dict(source=label, path=str(path), line=n, text=line))
    if 'lessons' in sources:
        for scope in ('repo', 'global'):
            path = lessons.lessons_path(scope, root)
            for item in lessons.accepted(path):
                line = item.line()
                if all(term.casefold() in line.casefold() for term in terms):
                    number = next((n for n, s in enumerate(path.read_text(encoding='utf-8').splitlines(), 1) if s == line), 0)
                    hits.append(dict(source=f'lesson:{scope}:{item.id}', path=str(path), line=number, text=line))
    return hits


def promote(root, ident, page, scope='repo', create=False, summary=None, yes=False):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', page) or page in ('index', 'lessons'):
        raise config.ConfigError('invalid wiki page')
    with locked(root):
        base = paths(root)
        candidates = (sorted(base['repo'].glob('*.md')) + sorted(base['base'].glob('global.md'))
                      + sorted(base['repo'].glob('*.archive/*.md')) + sorted(base['base'].glob('global.archive/*.md')))
        found = None
        for path in candidates:
            original = path.read_text(encoding='utf-8')
            for entry in _entries(original):
                match = ENTRY.match(entry)
                if match.group(3) == ident:
                    found = (path, original, entry, match)
                    break
            if found: break
        if not found: raise config.ConfigError(f'no note {ident}')
        path, original, entry, match = found
        directory = wiki.wiki_dir(scope, root)
        target, index = directory / (page + '.md'), directory / 'index.md'
        prior = target.read_text(encoding='utf-8') if target.exists() else None
        old_index = index.read_text(encoding='utf-8') if index.exists() else None
        if prior is None and (not create or not summary or len(summary) > 120 or '\n' in summary):
            raise config.ConfigError('missing page: pass --create and --summary (at most 120 characters)')
        body = entry[match.end():].rstrip('\n')
        addition = f'- {match.group(1)[:10]} {body}\n'
        if not yes:
            print(f'Promote {ident} to {scope} wiki page {page}:\n{addition}', end='')
            return
        commit = wiki.head_commit(root) or ''
        if prior is None:
            content = f'---\nsummary: {summary}\npaths: \nupdated: {commit}\n---\n\n# {page}\n\n[Index](index.md)\n\n## From memory\n\n{addition}'
        else:
            content = prior
            if content.startswith('---\n'):
                end = content.find('\n---', 4)
                if end >= 0:
                    meta = content[:end]
                    meta = re.sub(r'^updated:.*$', 'updated: ' + commit, meta, flags=re.M) if re.search(r'^updated:', meta, re.M) else meta + '\nupdated: ' + commit
                    content = meta + content[end:]
            if re.search(r'^## From memory[ \t]*$', content, re.M):
                content = re.sub(r'(^## From memory[ \t]*\n)', lambda m: m.group(1) + '\n' + addition, content, count=1, flags=re.M)
            else:
                content = content.rstrip() + '\n\n## From memory\n\n' + addition
        try:
            _atomic_write(target, content)
            pages = wiki.load(directory)
            _atomic_write(index, wiki.render_index(pages, wiki.stale_names(pages, root if scope == 'repo' else None)))
            errors, _ = wiki.lint(directory, scope, root)
            if errors: raise config.ConfigError('wiki lint failed: ' + '; '.join(errors))
            updated = entry[:match.end()] + f'→ promoted to {scope} wiki page {page}\n\n'
            _atomic_write(path, original.replace(entry, updated, 1))
        except Exception:
            for dest, old in ((target, prior), (index, old_index)):
                if old is None: dest.unlink(missing_ok=True)
                else: _atomic_write(dest, old)
            raise


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(1, f'{self.prog}: error: {message}\n')


def _parser():
    parser = Parser(prog='sstack-memory')
    sub = parser.add_subparsers(dest='cmd', required=True, parser_class=Parser)
    s = sub.add_parser('status'); s.add_argument('--json', action='store_true')
    n = sub.add_parser('note'); n.add_argument('text'); n.add_argument('--scope', default='project'); n.add_argument('--replace', action='store_true'); n.add_argument('--as', dest='author')
    s = sub.add_parser('show'); s.add_argument('--scope', action='append', dest='scopes'); s.add_argument('--max-kb', type=int); s.add_argument('--harness', choices=('claude', 'codex', 'cursor', 'pi'))
    r = sub.add_parser('recall'); r.add_argument('terms', nargs='+'); r.add_argument('--source'); r.add_argument('--json', action='store_true')
    p = sub.add_parser('promote'); p.add_argument('id'); p.add_argument('--page', required=True); p.add_argument('--wiki', choices=('repo', 'global'), default='repo'); p.add_argument('--create', action='store_true'); p.add_argument('--summary'); p.add_argument('--yes', action='store_true')
    return parser


def main(argv=None):
    a = _parser().parse_args(argv)
    root = config.git_root(Path.cwd())
    try:
        settings = config.memory(config.load(root))
        if not settings['enabled']:
            print('memory off: set [memory] enabled = true')
            return 3
        if root is None and not (a.cmd == 'status' or a.cmd == 'note' and a.scope == 'global' or a.cmd == 'show' and a.scopes and all(s == 'global' for s in a.scopes)):
            raise config.ConfigError('memory needs a git repo for repo scopes')
        if a.cmd == 'status':
            base = paths(root)
            scopes = {p.stem: p.stat().st_size for p in sorted(base['repo'].glob('*.md'))} if root else {}
            global_path = base['base'] / 'global.md'
            if global_path.exists(): scopes['global'] = global_path.stat().st_size
            bridge = bridge_state(root)
            data = dict(enabled=True, layer=enabled_layer(root), store=str(bridge['store']) if bridge['store'] else None, bridge={'on': bridge['on'], 'version': bridge['version'], 'reason': bridge['reason']}, scopes=scopes, last_backfill=None)
            print(json.dumps(data) if a.json else '\n'.join(f'{k}: {v}' for k, v in data.items()))
        elif a.cmd == 'note':
            print(note(root, sys.stdin.read() if a.text == '-' else a.text, a.scope, a.replace, a.author, settings['memory_max_kb']))
        elif a.cmd == 'show':
            print(show(root, a.scopes, a.max_kb, a.harness), end='')
        elif a.cmd == 'recall':
            sources = a.source.split(',') if a.source else None
            if sources and set(sources) - {'memory', 'history', 'ledger', 'wiki', 'lessons', 'remember'}: raise config.ConfigError('invalid source')
            hits = recall(root, a.terms, sources)
            if a.json: print(json.dumps(hits, ensure_ascii=False))
            else:
                for hit in hits: print(f"{hit['source']}:{hit['path']}:{hit['line']}: {hit['text']}")
        elif a.cmd == 'promote': promote(root, a.id, a.page, a.wiki, a.create, a.summary, a.yes)
        return 0
    except (config.ConfigError, ValueError, tomllib.TOMLDecodeError) as e:
        print(f'sstack-memory: {e}', file=sys.stderr); return 1
    except OSError as e:
        print(f'sstack-memory: {e}', file=sys.stderr); return 2
