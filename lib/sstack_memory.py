"""Opt-in, verbatim scoped memory for sstack."""
import argparse
import contextlib
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import tomllib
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
    out = '## sstack memory\n'
    for i, entry in enumerate(entries):
        remaining = len(entries) - i - 1
        pointer = f'… {remaining} more entries: sstack-memory recall\n' if remaining else ''
        if len((out + entry + pointer).encode('utf-8')) > budget:
            out += f'… {len(entries)-i} more entries: sstack-memory recall\n'
            break
        out += entry
    return out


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
            data = dict(enabled=True, layer=enabled_layer(root), store=None, bridge={'on': False, 'reason': 'remember integration not available'}, scopes=scopes, last_backfill=None)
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
