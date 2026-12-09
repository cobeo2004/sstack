"""Opt-in, verbatim scoped memory for sstack."""
import argparse
import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from dataclasses import dataclass, field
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

    def _replace(self):
        """Windows takeover (we hold the steal claim or `adopt/`): rename the stale dir away whole and
        mkdir a fresh one, so the stale owner's marker never sits in our dir and its late release()
        finds nothing of its own to remove. False when someone else made the fresh dir first."""
        stale = self.dir.with_name(f'{self.dir.name}.stale.{uuid.uuid4().hex[:12]}')
        try:
            os.rename(self.dir, stale)
        except OSError:
            return False
        try:
            os.mkdir(self.dir)
        except OSError:
            return False  # another acquirer saw the gap and owns the lock now
        finally:
            shutil.rmtree(stale, ignore_errors=True)
        return self._own_fresh()

    def _own_fresh(self):
        """Write our marker (and pid) into a dir we just made. False when it vanished meanwhile (a stale
        owner's release rmdir'd it while still empty): the caller polls again."""
        try:
            self._own()
        except OSError:
            with contextlib.suppress(OSError): (self.dir / self.marker).unlink()
            self._drop_rest()
            if not self.dir.exists(): return False
            raise
        return True

    def _clear_stale(self):
        """POSIX takeover keeps the dir, so drop the dead owner's markers: left in place they make
        our release's rmdir fail and every later writer wait out the adopt age."""
        for p in self.dir.glob('owner.sstack.*'):
            if p.name != self.marker:
                with contextlib.suppress(OSError): p.unlink()

    def _steal(self, seen):
        claim = self.dir / f'pid.stealing.{os.getpid()}'
        try:
            os.rename(self.dir / 'pid', claim)
        except OSError:
            return False  # someone else is stealing or released it
        if claim.read_text(encoding='utf-8').strip() != seen:
            os.rename(claim, self.dir / 'pid')  # it changed hands meanwhile: give it back
            return False
        if _is_windows():
            return self._replace()
        self._own()
        claim.unlink()
        self._clear_stale()
        return True

    def _adopt(self):
        try:
            os.mkdir(self.dir / 'adopt')
        except OSError:
            return False
        try:
            if (self.dir / 'pid').exists() or list(self.dir.glob('pid.stealing.*')): return False
            if _is_windows():
                return self._replace()
            self._own(pid_exclusive=True)
            self._clear_stale()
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
                if self._own_fresh(): return self
            if time.monotonic() >= deadline: raise TimeoutError(f'{self.dir} is held')
            time.sleep(.05)

    def release(self):
        """Remove only what is ours, never the dir's contents wholesale: our marker (gone means a
        successor replaced the dir, so stop), our POSIX pid file, then rmdir, which fails harmlessly
        when a successor's or remember's files are inside."""
        try:
            (self.dir / self.marker).unlink()
        except OSError:
            return
        self._drop_rest()

    def _drop_rest(self):
        if not _is_windows():
            try:
                if (self.dir / 'pid').read_text(encoding='utf-8').strip() == str(os.getpid()):
                    (self.dir / 'pid').unlink()
            except OSError:
                pass
        with contextlib.suppress(OSError): os.rmdir(self.dir)

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()


def remember_now():
    """Now in REMEMBER_TZ when it names a zone, else local: the clock remember's live writer uses."""
    tz = os.environ.get('REMEMBER_TZ')
    if tz:
        try:
            from zoneinfo import ZoneInfo
            return datetime.now(ZoneInfo(tz))
        except Exception:
            pass
    return datetime.now().astimezone()


def remember_today():
    """Today in REMEMBER_TZ when it names a zone, else local: the day remember's live writer uses."""
    return remember_now().date().isoformat()


class DayConsolidated(Exception):
    """remember has retired the day (today-<d>.done.md exists): its staging file must not come back."""


def staging_append(store, day, text, timeout=None):
    """Append one remember entry to <store>/today-<day>.md under staging.lock, the way remember's own
    staging append does: a blank line first when the file is non-empty, then the entry. The
    today-<day>.done.md check runs inside the lock, right before the append (DayConsolidated)."""
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day): raise ValueError(f'bad day {day!r}')
    if not REMEMBER_HEADER.match(text): raise ValueError('entry must start with "## HH:MM | <branch>"')
    path = Path(store) / f'today-{day}.md'
    with RememberLock(store, timeout=timeout):
        if (Path(store) / f'today-{day}.done.md').exists(): raise DayConsolidated(f'today-{day}.done.md exists')
        sep = '\n' if path.exists() and path.stat().st_size else ''
        with path.open('a', encoding='utf-8', newline='') as f:
            f.write(sep + text.rstrip('\n') + '\n')
    return path


# Secret scrub. The first 15 rules are gitleaks' (config/gitleaks.toml, MIT, Copyright (c) 2019
# Zachary Rice; notice in docs/THIRD_PARTY.md), translated from RE2: a leading `(?i)` becomes a scoped
# `(?i:…)` and every rule runs with re.ASCII. The last 3 are sstack's own. When a rule has a `secret`
# group (env-secret: whichever of secret/ysecret/jsecret matched; else group 1), only that group is
# replaced; otherwise the whole match is. A rule listed in SCRUB_NAMES redacts only when that check
# passes.
_END = r'''(?:[\x60'"\s;]|\\[nr]|$)'''
# env-secret has three forms, each with its own value rule. The name is one bounded identifier token
# (no nested repetition, so matching stays linear however long the line) and the name test runs in
# Python. A quoted value is taken whole, spaces included, to its closing quote or the end of the line.
# - `[export ]NAME=value` at a line start: the value is the quoted string or the whole non-space run.
# - `"NAME": value` (JSON) anywhere: an unquoted value stops at `,` `]` `}` too.
# - `[- ]NAME: value` (YAML) at a line start, only when the value is the last token on the line (an
#   optional ` # comment` may follow) and KEY/TOKEN/SECRET/PASSWORD is a word of the name (it starts
#   the name, follows `_` `-` `.`, or starts a camelCase word), so "Key: the main point" and
#   "Monkey: banana" are prose, not secrets.
_IDENT = r'[A-Za-z_][A-Za-z0-9_.-]{0,127}(?![A-Za-z0-9_.-])'
_QUOTED = r'''"(?:[^"\\\n]|\\.)*"?|'[^'\n]*'?'''
_ENV = (r'^[ \t]*(?:export[ \t]+)?(?P<name>' + _IDENT + r')[ \t]*=[ \t]*(?P<secret>' + _QUOTED + r'|\S+)'
        r'|^[ \t]*(?:-[ \t]+)?(?P<yname>' + _IDENT + r')[ \t]*:[ \t]*(?P<ysecret>' + _QUOTED + r'|\S+)'
        r'(?=(?:[ \t]+#[^\r\n]*)?[ \t]*\r?$)'
        r'|"(?P<jname>' + _IDENT + r')"[ \t]*:[ \t]*(?P<jsecret>' + _QUOTED + r'''|[^\s"',;}\]]+)''')
_REDACTED = re.compile(r'\[REDACTED:[a-z0-9-]+\]')
SECRET_NAME = re.compile(r'KEY|TOKEN|SECRET|PASSW(?:OR)?D', re.I)
_NAME_WORD = re.compile(r'(?:KEY|TOKEN|SECRET|PASSW(?:OR)?D)S?\d*', re.I)


def _secret_words(name):
    """True when KEY/TOKEN/SECRET/PASSWORD (plural, trailing digits allowed) is a whole word of name,
    split on `_` `-` `.` and camelCase: api_key, GITHUB_TOKEN, apiKey, password1; not Monkey, Keyboard."""
    words = re.findall(r'[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+', name)
    joined = []  # rejoin trailing digits/plural so 'password1' and 'TOKENS' stay one word
    for w in words:
        if joined and w.isdigit(): joined[-1] += w
        else: joined.append(w)
    return any(_NAME_WORD.fullmatch(w) for w in joined)


def _env_check(m):
    value = m.group('secret') or m.group('ysecret') or m.group('jsecret') or ''
    if _REDACTED.fullmatch(value.strip('"\'')): return False  # an earlier rule took the whole value
    if m.group('yname') is not None: return _secret_words(m.group('yname'))
    return bool(SECRET_NAME.search(m.group('name') or m.group('jname') or ''))


SCRUB_RULES = [(name, re.compile(rx, re.ASCII | re.M)) for name, rx in (
    ('private-key', r'(?i:-----BEGIN[ A-Z0-9_-]{0,100}PRIVATE KEY(?: BLOCK)?-----[\s\S-]{64,}?KEY(?: BLOCK)?-----)'),
    ('jwt', r'\b(ey[a-zA-Z0-9]{17,}\.ey[a-zA-Z0-9\/\\_-]{17,}\.(?:[a-zA-Z0-9\/\\_-]{10,}={0,2})?)' + _END),
    ('aws-access-token', r'\b((?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16})\b'),
    ('github-pat', r'ghp_[0-9a-zA-Z]{36}'),
    ('github-fine-grained-pat', r'github_pat_\w{82}'),
    ('github-oauth', r'gho_[0-9a-zA-Z]{36}'),
    ('gitlab-pat', r'glpat-[\w-]{20}'),
    ('slack-bot-token', r'xoxb-[0-9]{10,13}-[0-9]{10,13}[a-zA-Z0-9-]*'),
    ('slack-webhook-url', r'(?:https?://)?hooks.slack.com/(?:services|workflows|triggers)/[A-Za-z0-9+/]{43,56}'),
    ('stripe-access-token', r'\b((?:sk|rk)_(?:test|live|prod)_[a-zA-Z0-9]{10,99})' + _END),
    ('anthropic-api-key', r'\b(sk-ant-api03-[a-zA-Z0-9_\-]{93}AA)' + _END),
    ('openai-api-key', r'\b(sk-(?:proj|svcacct|admin)-(?:[A-Za-z0-9_-]{74}|[A-Za-z0-9_-]{58})T3BlbkFJ'
                       r'(?:[A-Za-z0-9_-]{74}|[A-Za-z0-9_-]{58})\b|sk-[a-zA-Z0-9]{20}T3BlbkFJ[a-zA-Z0-9]{20})' + _END),
    ('gcp-api-key', r'\b(AIza[\w-]{35})' + _END),
    ('npm-access-token', r'(?i:\b(npm_[a-z0-9]{36})' + _END + ')'),
    ('huggingface-access-token', r'\b(hf_(?i:[a-z]{34}))' + _END),
    ('env-secret', _ENV),
    ('url-password', r'://[^/\s:@]+:([^/\s@]+)@'),
    ('bearer-token', r'''(?i:authorization)["']?[ \t]*[:=][ \t]*["']?(?i:bearer)[ \t]+([^\s"']+)'''),
)]
SCRUB_NAMES = {'env-secret': _env_check}
_SECRET_GROUPS = ('secret', 'ysecret', 'jsecret')


def scrub(text):
    """(text with every secret replaced by [REDACTED:<rule>], {rule: count})."""
    counts = {}
    for name, rx in SCRUB_RULES:
        groups = [g for g in _SECRET_GROUPS if g in rx.groupindex] or ([1] if rx.groups else [])
        check = SCRUB_NAMES.get(name)

        def sub(m, name=name, groups=groups, check=check):
            if check and not check(m): return m.group(0)
            counts[name] = counts.get(name, 0) + 1
            group = next((g for g in groups if m.group(g) is not None), None)
            if group is not None:
                return m.group(0)[:m.start(group) - m.start()] + f'[REDACTED:{name}]' + m.group(0)[m.end(group) - m.start():]
            return f'[REDACTED:{name}]'
        text = rx.sub(sub, text)
    return text, counts


def scrub_messages(messages):
    """`<role>: <text>` blocks, each body scrubbed on its own before the role prefix goes on, so a
    secret on a message's first line still sits at a line start for the line-anchored rules."""
    return '\n\n'.join(f'{role}: {scrub(text)[0]}' for role, text in messages)


def paths(root):
    base = config.home_dir() / 'memory'
    return {'base': base, 'repo': base / crew.repo_key(root) if root else None, 'lock': base / 'memory.lock'}


def enabled_layer(root):
    layer = 'default'
    for name, directory in config.layers(root):
        path = directory / 'config.toml'
        if path.is_file():
            table = tomllib.loads(path.read_text(encoding='utf-8')).get('memory', {})
            if isinstance(table, dict) and 'enabled' in table and not config.untrusted_layer(name, directory, root):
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
        commit = (wiki.head_commit(root) or '') if scope == 'repo' else None
        if prior is None:
            stamp = f'updated: {commit}\n' if scope == 'repo' else ''
            content = f'---\nsummary: {summary}\npaths: \n{stamp}---\n\n# {page}\n\n[Index](index.md)\n\n## From memory\n\n{addition}'
        else:
            content = prior
            if scope == 'repo' and commit:
                content = wiki.set_updated(content, commit)
            if re.search(r'^## From memory[ \t]*$', content, re.M):
                content = re.sub(r'(^## From memory[ \t]*\n)', lambda m: m.group(1) + '\n' + addition, content, count=1, flags=re.M)
            else:
                content = content.rstrip() + '\n\n## From memory\n\n' + addition
        try:
            _atomic_write(target, content)
            pages = wiki.load(directory)
            _atomic_write(index, wiki.render_index(pages, wiki.stale_names(pages, root if scope == 'repo' else None)))
            errors, _ = wiki.lint(directory, scope, root)
            errors = [e for e in errors if e.startswith((f'{page}.md:', 'index.md:'))]
            if errors: raise config.ConfigError('wiki lint failed: ' + '; '.join(errors))
            updated = entry[:match.end()] + f'→ promoted to {scope} wiki page {page}\n\n'
            _atomic_write(path, original.replace(entry, updated, 1))
            if scope == 'global':
                wiki.commit_global(f'promote {ident} to {page}.md')
        except Exception:
            for dest, old in ((target, prior), (index, old_index)):
                if old is None: dest.unlink(missing_ok=True)
                else: _atomic_write(dest, old)
            raise


# ---- transcript adapters --------------------------------------------------------------

SOURCES = ('t3', 'claude', 'codex', 'cursor', 'pi')
T3_MESSAGES = 100000  # `thread show --messages N`: large enough for the whole thread


@dataclass
class Session:
    source: str
    id: str
    cwd: str | None
    day: str
    messages: list = field(default_factory=list)  # [(role, text)] since `since`, user/assistant only
    marker: str = ''  # message_marker of the whole transcript, `since` or not
    full: list = field(default_factory=list)  # [(role, text, day)]: every message, oldest first


def _prefix_hash(messages):
    h = hashlib.sha256()
    for role, text, *_ in messages:
        h.update(json.dumps([role, text], ensure_ascii=False).encode('utf-8') + b'\n')
    return h.hexdigest()[:16]


def message_marker(messages):
    """`<count>:<sha256 of those first count messages>`: how far a source has been read, for the ledger."""
    return f'{len(messages)}:{_prefix_hash(messages)}'


def resume_at(messages, marker):
    """(index of the first message a ledger marker has not seen, rewritten). No marker: (0, False). The
    marker's count is trusted only when the hash of that many leading messages still matches; when it
    does not (the transcript was rewritten or is shorter), every message counts as new: (0, True)."""
    count, _, digest = (marker or '').partition(':')
    if not count.isdigit() or not digest: return 0, bool(marker)
    n = int(count)
    if n <= len(messages) and _prefix_hash(messages[:n]) == digest: return n, False
    return 0, True


def _day(stamp, fallback):
    """Local date of an ISO-8601 string or epoch milliseconds; `fallback` when neither parses."""
    try:
        if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
            return datetime.fromtimestamp(stamp / 1000).astimezone().date().isoformat()
        if isinstance(stamp, str) and stamp:
            return datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone().date().isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return fallback


def _mtime_day(path):
    return datetime.fromtimestamp(Path(path).stat().st_mtime).astimezone().date().isoformat()


def _text(content):
    """The plain text of a message's content: a string, or the text blocks of a block list."""
    if isinstance(content, str): return content.strip()
    if isinstance(content, list):
        return '\n'.join(b['text'].strip() for b in content if isinstance(b, dict) and isinstance(b.get('text'), str)
                         and b.get('type') in ('text', 'input_text', 'output_text') and b['text'].strip())
    return ''


def _jsonl(path):
    """[(line number, dict)] from a JSONL file. Bad lines (a half-written last line) are skipped; a file
    with no JSON object at all is an unknown format."""
    rows = []
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f, 1):
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict): rows.append((n, obj))
    if not rows: raise ValueError('unknown format')
    return rows


def _first(path, pick, limit=50):
    """The first non-None pick(obj) in a JSONL file's first `limit` lines (cheap repo matching)."""
    with open(path, encoding='utf-8') as f:
        for n, line in enumerate(f):
            if n >= limit: break
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            value = pick(obj) if isinstance(obj, dict) else None
            if value: return value
    return None


def parse_claude(path):
    rows = _jsonl(path)
    if not any(o.get('type') in ('user', 'assistant', 'summary', 'system') or 'sessionId' in o for _, o in rows):
        raise ValueError('unknown format')
    fallback = _mtime_day(path)
    cwd = next((o['cwd'] for _, o in rows if isinstance(o.get('cwd'), str)), None)
    ident = next((o['sessionId'] for _, o in rows if isinstance(o.get('sessionId'), str)), Path(path).stem)
    out = []
    for n, o in rows:
        m = o.get('message')
        if o.get('type') not in ('user', 'assistant') or o.get('isMeta') or not isinstance(m, dict): continue
        text = _text(m.get('content'))
        if text and m.get('role') in ('user', 'assistant'):
            out.append((n, m['role'], text, _day(o.get('timestamp'), fallback)))
    return cwd, ident, out


CODEX_CONTEXT = ('<environment_context>', '<user_instructions>', '<permissions instructions>')


def parse_codex(path):
    rows = _jsonl(path)
    meta = next((o.get('payload') for _, o in rows if o.get('type') == 'session_meta'), None)
    if not isinstance(meta, dict): raise ValueError('unknown format')
    fallback = _mtime_day(path)
    out = []
    for n, o in rows:
        p = o.get('payload')
        if o.get('type') != 'response_item' or not isinstance(p, dict) or p.get('type') != 'message': continue
        text = _text(p.get('content'))
        if p.get('role') in ('user', 'assistant') and text and not text.startswith(CODEX_CONTEXT):
            out.append((n, p['role'], text, _day(o.get('timestamp'), fallback)))
    ident = next((v for v in (meta.get('id'), meta.get('session_id')) if isinstance(v, str) and v), Path(path).stem)
    return meta.get('cwd'), ident, out


def parse_cursor(path):
    rows = _jsonl(path)
    if not any('role' in o for _, o in rows): raise ValueError('unknown format')
    day = _mtime_day(path)  # cursor transcripts carry no timestamps
    out = []
    for n, o in rows:
        m = o.get('message')
        text = _text(m.get('content') if isinstance(m, dict) else None)
        if o.get('role') in ('user', 'assistant') and text: out.append((n, o['role'], text, day))
    return None, Path(path).stem, out


def parse_pi(path):
    """pi session v3: a `session` header, then entries linked by parentId. Only the active branch
    counts: the chain from the last entry back to the root."""
    rows = _jsonl(path)
    head = rows[0][1]
    if head.get('type') != 'session': raise ValueError('unknown format')
    fallback = _mtime_day(path)
    entries = {o['id']: (n, o) for n, o in rows[1:] if isinstance(o.get('id'), str)}
    leaf = next((o['id'] for _, o in reversed(rows[1:]) if isinstance(o.get('id'), str)), None)
    chain, seen = [], set()
    while isinstance(leaf, str) and leaf in entries and leaf not in seen:
        seen.add(leaf)
        chain.append(entries[leaf])
        leaf = entries[leaf][1].get('parentId')
    out = []
    for n, o in reversed(chain):
        m = o.get('message')
        if o.get('type') != 'message' or not isinstance(m, dict) or m.get('role') not in ('user', 'assistant'): continue
        text = _text(m.get('content'))
        if text: out.append((n, m['role'], text, _day(o.get('timestamp') or m.get('timestamp'), fallback)))
    ident = head.get('id')
    return head.get('cwd'), ident if isinstance(ident, str) and ident else Path(path).stem, out


PARSERS = {'claude': parse_claude, 'codex': parse_codex, 'cursor': parse_cursor, 'pi': parse_pi}


def transcript_messages(harness, path):
    """[(line number, role, text, day)] of one transcript file, read by the harness's adapter."""
    return PARSERS[harness](path)[2]


def _checkouts(primary):
    """The primary checkout and its worktrees, as `git worktree list` knows them."""
    try:
        r = subprocess.run(['git', '-C', str(primary), 'worktree', 'list', '--porcelain'], capture_output=True, text=True,
                           encoding='utf-8', errors='replace', timeout=10, stdin=subprocess.DEVNULL)
        found = [Path(line[9:]) for line in r.stdout.splitlines() if line.startswith('worktree ')]
    except (OSError, subprocess.SubprocessError):
        found = []
    return [primary] + [p for p in found if p != primary]


def _matcher(root):
    """cwd → True when it is this repo: same primary checkout (worktrees included), or, for a cwd
    that is gone, one of the checkouts git still lists, or a path inside the primary."""
    primary = crew._primary(root)
    known = [str(p) for p in _checkouts(primary)]
    cache = {}

    def match(cwd):
        if not isinstance(cwd, str) or not cwd: return False
        if cwd not in cache:
            path = Path(cwd)
            try:
                if path.is_dir():
                    cache[cwd] = crew._primary(path) == primary
                else:
                    cache[cwd] = cwd in known or path.is_relative_to(primary)
            except (config.ConfigError, OSError):
                cache[cwd] = False
        return cache[cwd]
    return match


def cursor_slug(path):
    """Cursor's project folder name for a checkout: runs of non-alphanumerics become one `-`."""
    return re.sub(r'[^A-Za-z0-9]+', '-', str(path)).strip('-')


def _session(source, ident, cwd, rows, since):
    kept = [r for r in rows if since is None or r[3] >= since]
    if not kept: return None
    full = [(role, text, day) for _, role, text, day in rows]
    return Session(source, ident, cwd if isinstance(cwd, str) else None, max(r[3] for r in kept),
                   [(role, text) for _, role, text, _ in kept], message_marker(full), full)


def _t3_cli():
    path = os.environ.get('T3CODE_CLI_PATH') or shutil.which('t3') or str(Path.home() / '.t3' / 'bin' / 't3')
    return path if Path(path).is_file() else None


def _t3_json(cli, *args):
    r = subprocess.run([cli, *args, '--json'], capture_output=True, text=True, encoding='utf-8', errors='replace',
                       timeout=60, stdin=subprocess.DEVNULL)
    if r.returncode: raise ValueError((r.stderr.strip() or f'exit {r.returncode}').splitlines()[-1])
    return json.loads(r.stdout)


def _t3_sessions(root, since, thread, skipped):
    cli = _t3_cli()
    if cli is None:
        skipped.append(('t3', 't3 CLI not found'))
        return []
    try:
        threads = [{'threadId': thread}] if thread else _t3_json(cli, 'thread', 'list', '--project', str(crew._primary(root)))
        if not isinstance(threads, list): raise ValueError('unknown format')
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        skipped.append(('t3 thread list', str(e)))
        return []
    out = []
    for item in threads:
        ident = item.get('threadId') if isinstance(item, dict) else None
        if not isinstance(ident, str): continue
        if since and not thread and _day(item.get('updatedAt'), since) < since: continue
        try:
            data = _t3_json(cli, 'thread', 'show', ident, '--messages', str(T3_MESSAGES))
            if not isinstance(data, dict): raise ValueError('unknown format')
            info, messages = data.get('thread'), data.get('messages')
            info = {} if info is None else info
            if not isinstance(info, dict) or not isinstance(messages, list): raise ValueError('unknown format')
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            skipped.append((f't3 thread {ident}', str(e)))
            continue
        day = _day(info.get('updatedAt') or item.get('updatedAt'), datetime.now().astimezone().date().isoformat())
        rows = [(i, m['role'], m['text'].strip(), day) for i, m in enumerate(messages, 1)
                if isinstance(m, dict) and m.get('role') in ('user', 'assistant') and isinstance(m.get('text'), str)
                and m['text'].strip()]
        worktree = info.get('worktreePath')
        session = _session('t3', ident, worktree if isinstance(worktree, str) else None, rows, since)
        if session: out.append(session)
    return out


def sessions(root, sources=SOURCES, since=None, thread=None):
    """([Session], [(path, reason)]) for this repo from each source's transcripts. `since` is an ISO
    date (messages before it are dropped); `thread` keeps one session id. An unreadable or unknown
    file is reported in the skipped list, never raised."""
    home, match, primary = Path.home(), _matcher(root), crew._primary(root)
    out, skipped = [], []
    files = []
    if 'claude' in sources:
        files += [('claude', p) for p in sorted((home / '.claude' / 'projects').glob('*/*.jsonl'))]
    if 'codex' in sources:
        files += [('codex', p) for p in sorted((home / '.codex' / 'sessions').rglob('rollout-*.jsonl'))]
    if 'pi' in sources:
        files += [('pi', p) for p in sorted((home / '.pi' / 'agent' / 'sessions').glob('*/*.jsonl'))]
    if 'cursor' in sources:
        for checkout in _checkouts(primary):
            folder = home / '.cursor' / 'projects' / cursor_slug(checkout) / 'agent-transcripts'
            if folder.is_dir():
                files += [('cursor', p) for p in sorted(folder.rglob('*')) if p.is_file()]
    pick = {'claude': lambda o: o.get('cwd'),
            'codex': lambda o: o.get('type') == 'session_meta' and isinstance(o.get('payload'), dict) and o['payload'].get('cwd'),
            'pi': lambda o: o.get('type') == 'session' and o.get('cwd')}
    for source, path in files:
        try:
            if path.suffix != '.jsonl': raise ValueError('unknown format')
            if since and _mtime_day(path) < since: continue
            if source in pick:
                cwd = _first(path, pick[source])
                if cwd is not None and not match(cwd): continue
            cwd, ident, rows = PARSERS[source](path)
            if source != 'cursor' and not match(cwd): continue
        except (OSError, UnicodeDecodeError) as e:
            skipped.append((str(path), f'unreadable: {e.__class__.__name__}'))
            continue
        except ValueError as e:
            skipped.append((str(path), str(e)))
            continue
        except (TypeError, AttributeError, KeyError) as e:  # a field of an unexpected type: skip the file
            skipped.append((str(path), f'malformed: {e.__class__.__name__}: {e}'))
            continue
        if thread and ident != thread: continue
        session = _session(source, ident, cwd, rows, since)
        if session: out.append(session)
    if 't3' in sources:
        out += _t3_sessions(root, since, thread, skipped)
    return out, skipped


# ---- session-end bridge: pi/Cursor sessions into remember's staging file --------------

OFF = 'memory off: set [memory] enabled = true'
BRIDGE_HARNESSES = ('pi', 'cursor')
_popen = subprocess.Popen  # test seam: patching subprocess.Popen itself would break every git call
BRIDGE_GUARD = {'SSTACK_MEMORY_BRIDGE': '1', 'SSTACK_REFLECT': '1', 'REMEMBER_NESTED_SUMMARIZER': '1'}
BIN = Path(__file__).resolve().parent.parent / 'bin' / 'sstack-memory'
SUMMARY = re.compile(r'^SUMMARY:[ \t]*(.*)', re.M | re.S)
PANEL_OK = re.compile(r': exit 0 → (.+)$', re.M)  # sstack_dispatch's panel index line
BRIDGE_BRIEF = """# sstack memory bridge

Summarize one {harness} coding session for this project's session memory. The session's messages,
with secrets already redacted, are in {transcript}.

Write 2-5 plain sentences: what was worked on, the decisions made, and what is left in progress,
naming files where they matter. Never repeat a secret or a `[REDACTED:…]` marker, and start no line
with `#`. Put the summary after a line that starts with `SUMMARY:` (it may start on that line).
Change nothing in the repo.
"""


def bridge_log(root, message, echo=True):
    """One line in <memory>/<repo>/bridge.log (and stderr): why the bridge did or skipped something."""
    line = f"{datetime.now().astimezone().isoformat(timespec='seconds')} {message}"
    if echo: print(f'sstack memory bridge: {message}', file=sys.stderr)
    try:
        path = paths(root)['repo'] / 'bridge.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as f: f.write(line + '\n')
    except OSError:
        pass


UNTRUSTED_DISPATCH = ('repo not in ~/.sstack/repos.txt, and a headless dispatch here would run its .sstack harness '
                      'and role settings; add the repo there to trust it')


def _bridge_ready(n):
    """(root, bridge state) when the bridge should run for this normalized hook payload, else None
    (after logging the reason, except when memory is off: then it does nothing at all)."""
    if n.get('harness') not in BRIDGE_HARNESSES or os.environ.get('SSTACK_MEMORY_BRIDGE'): return None
    root = config.git_root(Path(n.get('cwd') or os.getcwd()))
    if root is None: return None
    try:
        if not config.memory(config.load(root))['enabled']: return None
    except (config.ConfigError, tomllib.TOMLDecodeError):
        return None
    if not config.trusted(root):  # dispatch would run the repo's own [harness] argv and roles, unasked
        bridge_log(root, f'skipped: {UNTRUSTED_DISPATCH}')
        return None
    state = bridge_state(root)
    if not state['on']:
        bridge_log(root, f"skipped: bridge off ({state['reason']})")
        return None
    transcript = n.get('transcript')
    if not transcript or not Path(transcript).is_file():
        bridge_log(root, 'skipped: no transcript')
        return None
    return root, state


def bridge_spawn(n):
    """The hook-side half: quick checks here, then the summarizer runs detached so the harness's
    exit never waits on a model call."""
    if _bridge_ready(n) is None: return 0
    from sstack_ade import NEW_GROUP
    payload = {k: n.get(k) for k in ('harness', 'cwd', 'transcript', 'session_id')}
    proc = _popen([sys.executable, str(BIN), 'bridge', '--foreground'], stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                            errors='replace', **NEW_GROUP)
    proc.stdin.write(json.dumps(payload))
    proc.stdin.close()
    return 0


def _offsets(root):
    try:
        data = json.loads((paths(root)['repo'] / 'bridge.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _branch(cwd):
    """The checkout's branch (unborn ones too), else the short commit when detached, else HEAD."""
    for args in (['symbolic-ref', '--quiet', '--short', 'HEAD'], ['rev-parse', '--short', 'HEAD']):
        try:
            r = subprocess.run(['git', '-C', str(cwd), *args], capture_output=True, text=True, encoding='utf-8',
                               errors='replace', timeout=10, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            break
        name = re.sub(r'\s+', ' ', r.stdout).strip() if r.returncode == 0 else ''
        if name: return name
    return 'HEAD'


def report_summary(report):
    """The text after `SUMMARY:` in a scout report (a panel's first exit-0 member's report), with
    lines that would read as a new remember or sstack entry header dropped; None when there is none."""
    text = Path(report).read_text(encoding='utf-8')
    if text.startswith('# scout panel'):
        members = [Path(p) for p in PANEL_OK.findall(text)]
        text = next((p.read_text(encoding='utf-8') for p in members if p.is_file()), '')
    m = SUMMARY.search(text)
    if not m: return None
    lines = [l.rstrip() for l in m.group(1).strip().splitlines()
             if not REMEMBER_HEADER.match(l) and not COLLISION.match(l) and not l.startswith('#')]
    summary = scrub('\n'.join(lines).strip())[0]
    return summary or None


def _run_dir(root):
    base = root / '.sstack' / 'runs' / 'memory'
    base.mkdir(parents=True, exist_ok=True)
    stem, n = time.strftime('%Y%m%d-%H%M%S'), 1
    while True:
        path = base / (stem if n == 1 else f'{stem}-{n}')
        try:
            path.mkdir()
            return path
        except FileExistsError:
            n += 1


CLAIM_STALE = 600.0  # a bridge claim older than 10 min is stale (its run died); POSIX also checks the pid


def _claim_path(root, key):
    return paths(root)['repo'] / 'bridge-claims' / (hashlib.sha256(key.encode('utf-8')).hexdigest()[:16] + '.claim')


def _claim_stale(path):
    try:
        age = time.time() - path.stat().st_mtime
        pid = path.read_text(encoding='utf-8').split(' ', 1)[0]
    except (OSError, UnicodeDecodeError):
        return True
    if age >= CLAIM_STALE: return True
    if _is_windows() or not pid.isdigit(): return False  # Windows: age only (no os.kill probe)
    return not _pid_alive(int(pid))


def bridge_claim(root, key):
    """The claim token when this run may bridge the session, else None (another run holds it). The
    claim is an O_EXCL file `<pid> <token>`, made and taken over only under the memory lock."""
    path, token = _claim_path(root, key), uuid.uuid4().hex
    path.parent.mkdir(parents=True, exist_ok=True)
    with locked(root):
        if path.exists():
            if not _claim_stale(path): return None
            path.unlink(missing_ok=True)
        with open(path, 'x', encoding='utf-8') as f: f.write(f'{os.getpid()} {token}')  # 'x' = O_EXCL
    return token


def bridge_unclaim(root, key, token):
    path = _claim_path(root, key)
    with contextlib.suppress(OSError), locked(root):
        if path.read_text(encoding='utf-8').split(' ', 1)[-1] == token: path.unlink()


def bridge_run(n):
    """The detached half: summarize the transcript's new messages with a headless scout and append
    one `## HH:MM | <branch>` entry to remember's today-<d>.md. One run per session at a time (the
    claim); the offset is re-read under the memory lock right before the append and saved only after
    it, so any failure leaves the messages for the next session end. Returns 0, or 2 when the
    dispatch or the staging append failed."""
    ready = _bridge_ready(n)
    if ready is None: return 0
    root, state = ready
    key = str(Path(n['transcript']).resolve())
    try:
        token = bridge_claim(root, key)
    except OSError as e:
        bridge_log(root, f'skipped: bridge claim failed ({e})', echo=False)
        return 2
    if token is None:
        bridge_log(root, 'skipped: already running', echo=False)
        return 0
    try:
        return _bridge_run(n, root, state, key)
    finally:
        bridge_unclaim(root, key, token)


def _bridge_run(n, root, state, key):
    transcript = Path(n['transcript'])
    with locked(root):
        first = start = _offsets(root).get(key, 0)
    try:
        rows = transcript_messages(n['harness'], transcript)
    except (OSError, UnicodeDecodeError, ValueError) as e:
        bridge_log(root, f'skipped: transcript unreadable ({e})')
        return 0
    start = start if isinstance(start, int) and start <= (rows[-1][0] if rows else 0) else 0  # a shorter file: read it whole
    new = [r for r in rows if r[0] > start]
    if not new:
        bridge_log(root, 'skipped: nothing new', echo=False)
        return 0
    text = scrub_messages([(role, body) for _, role, body, _ in new])
    run = _run_dir(root)
    (run / 'transcript.txt').write_text(text + '\n', encoding='utf-8')
    brief, report = run / 'brief.md', run / 'report.md'
    brief.write_text(BRIDGE_BRIEF.format(harness=n['harness'], transcript=run / 'transcript.txt'), encoding='utf-8')
    saved = {k: os.environ.get(k) for k in BRIDGE_GUARD}
    old_cwd = os.getcwd()
    os.environ.update(BRIDGE_GUARD)  # the scout's own session end must not bridge, reflect or save remember
    try:
        import sstack_dispatch
        os.chdir(root)
        code = sstack_dispatch.main(['scout', '--brief', str(brief), '--report', str(report),
                                     '--title', 'sstack memory bridge', '--via', 'headless'])
    except Exception as e:  # a crashed dispatch is a failed dispatch: keep the offset
        code = f'{e.__class__.__name__}: {e}'
    finally:
        os.chdir(old_cwd)
        for k, v in saved.items():
            if v is None: os.environ.pop(k, None)
            else: os.environ[k] = v
    summary = report_summary(report) if code == 0 and report.is_file() else None
    if summary is None:
        bridge_log(root, f'dispatch failed or gave no SUMMARY (exit {code}); offset kept', echo=False)
        return 2
    day = remember_today()
    entry = f"## {remember_now().strftime('%H:%M')} | {_branch(n.get('cwd') or root)}\n{summary}"
    # The offset is checked under memory.lock, the staging append (which may wait on remember's
    # staging.lock) runs outside it so no other repo's writes stall behind it, and the offset is
    # advanced under memory.lock again only if still unchanged. The per-session claim serializes
    # bridge runs across the gap.
    try:
        with locked(root):
            if _offsets(root).get(key, 0) != first:
                bridge_log(root, 'skipped: offset moved while summarizing (another run appended)', echo=False)
                return 0
        staging_append(state['store'], day, entry)
    except (OSError, DayConsolidated) as e:
        bridge_log(root, f'staging append failed ({e}); offset kept', echo=False)
        return 2
    try:
        with locked(root):
            offsets = _offsets(root)
            if offsets.get(key, 0) != first:
                bridge_log(root, 'offset moved after the append (another run); offset left as is', echo=False)
                return 0
            offsets[key] = new[-1][0]
            _atomic_write(paths(root)['repo'] / 'bridge.json', json.dumps(offsets, indent=1, sort_keys=True) + '\n')
    except OSError as e:
        bridge_log(root, f'appended to today-{day}.md but the offset was not saved ({e}); '
                         'the next session end may bridge these messages again', echo=False)
        return 2
    bridge_log(root, f'appended {len(new)} messages to today-{day}.md', echo=False)
    return 0


# ---- backfill: past sessions → per-day scout summaries → remember or history ----

SINCE = re.compile(r'(\d+)([dwm])')
SINCE_DAYS = {'d': 1, 'w': 7, 'm': 30}
TODAY_REFUSED = 'today goes through the live bridge'
DISPATCH = Path(__file__).resolve().parent.parent / 'bin' / 'sstack-dispatch'
BACKFILL_BRIEF = """# sstack memory backfill {day}

Summarize the coding sessions of {day} for this project's session memory. Their messages, with
secrets already redacted, are in {extract}, one `## <source> <id>` section per session.

Write 3-8 plain sentences: what was worked on, the decisions made and why, and what was left in
progress, naming files where they matter. Never repeat a secret or a `[REDACTED:…]` marker, and
start no line with `#`. Put the summary after a line that starts with `SUMMARY:` (it may start on
that line). Change nothing in the repo.
"""


def since_day(spec, today):
    """The first day `--since Nd|Nw|Nm` keeps, counted back from `today` (an ISO date)."""
    m = SINCE.fullmatch(spec or '')
    if not m: raise config.ConfigError(f'invalid --since {spec!r} (Nd, Nw or Nm)')
    days = int(m.group(1)) * SINCE_DAYS[m.group(2)]
    return (datetime.fromisoformat(today).date() - timedelta(days=days)).isoformat()


def ledger(root):
    """The import ledger's rows, oldest first; bad lines are skipped."""
    rows = []
    try:
        with (paths(root)['repo'] / 'imported.jsonl').open(encoding='utf-8') as f:
            for line in f:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict): rows.append(row)
    except OSError:
        pass
    return rows


def new_messages(messages, marker):
    """The messages after the first `count` a ledger marker covers (all of them when it is absent or
    the transcript no longer starts with what it hashed)."""
    return list(messages[resume_at(messages, marker)[0]:])


def scout_model(root):
    """The scout route as the dry run prints it: `<harness>/<model> (<route>)`, `panel …` or `local`."""
    import sstack_route
    try:
        cfg = config.load(root)
        member, route, _ = sstack_route.pick(cfg, 'scout', None, [])
        if route == 'panel':
            members = config.resolve(cfg, 'scout') or []
            return 'panel ' + ', '.join(f"{m['harness']}/{m['model']}" for m in members) if members else 'local'
    except config.ConfigError as e:
        return f'unresolved ({e})'
    return f"{member['harness']}/{member['model']} ({route})" if member else 'local'


def ledger_scope(row):
    """The destination scope a ledger row's progress counts for: `member:<name>`, else `project`."""
    scope = row.get('scope')
    if isinstance(scope, str) and scope: return scope
    dest = row.get('dest')
    return dest if isinstance(dest, str) and dest.startswith('member:') else 'project'


def _destination(day, today, keep_days, bridge, scope):
    """(dest, why) for one day: the member scope, remember staging, or sstack's history. keep_days None:
    no age limit (the ingest-time re-check)."""
    if scope: return scope, ''
    if not bridge['on']: return 'history', f"bridge off: {bridge['reason']}"
    if day >= today: return 'history', 'today or later'
    if keep_days is not None and day < (datetime.fromisoformat(today).date() - timedelta(days=keep_days)).isoformat():
        return 'history', f'older than {keep_days} days'
    if (Path(bridge['store']) / f'today-{day}.done.md').exists():
        return 'history', f'today-{day}.done.md exists'
    return 'remember', ''


def backfill_plan(root, sources=SOURCES, since=None, thread=None, scope=None):
    """What a backfill would import: {today, since, days {d: {sessions [(Session, new)], dest, why}},
    stats {source: [sessions, messages, days]}, skipped, today_sessions}. Reads, never writes."""
    settings = config.memory(config.load(root))
    today = remember_today()
    first = since_day(since or settings['backfill_since'], today)
    if first >= today: raise config.ConfigError(f'--since {since} covers only today: {TODAY_REFUSED}')
    if scope is not None:
        if not scope.startswith('member:'): raise config.ConfigError('--scope must be member:<name>')
        scope_path(root, scope)  # validates the name
    found, skipped = sessions(root, sources, first, thread)
    target = scope or 'project'
    last = {}
    for row in ledger(root):
        if isinstance(row.get('source'), str) and isinstance(row.get('id'), str) and ledger_scope(row) == target:
            last[(row['source'], row['id'])] = row.get('marker')
    bridge = bridge_state(root)
    days, stats, today_sessions, rewritten = {}, {s: [0, 0, set()] for s in sources}, 0, []
    for session in found:
        if session.day >= today and scope is None:  # a member scope never goes to remember: today too
            today_sessions += 1
            continue
        start, changed = resume_at(session.full, last.get((session.source, session.id)))
        if changed: rewritten.append(f'{session.source} {session.id}')
        new = [(role, text) for role, text, d in session.full[start:] if d >= first]
        if not new: continue
        day = days.setdefault(session.day, {'sessions': []})
        day['sessions'].append((session, new))
        stat = stats.setdefault(session.source, [0, 0, set()])
        stat[0] += 1; stat[1] += len(new); stat[2].add(session.day)
    for d, day in days.items():
        day['dest'], day['why'] = _destination(d, today, settings['backfill_remember_days'], bridge, scope)
    return {'today': today, 'since': first, 'days': dict(sorted(days.items())), 'skipped': skipped,
            'stats': {s: (n, m, len(ds)) for s, (n, m, ds) in stats.items()}, 'today_sessions': today_sessions,
            'scope': scope, 'rewritten': rewritten, 'bases': last}


def extract_text(day_sessions):
    """One day's scrubbed extract: a `## <source> <id>` section of `<role>: <text>` per session."""
    parts = []
    for session, new in day_sessions:
        parts.append(f'## {session.source} {session.id}\n\n{scrub_messages(new)}\n')
    return '\n'.join(parts)


def backfill_dry_run(plan, root):
    if plan['scope']:
        lines = [f"backfill dry run: {plan['since']} .. {plan['today']} (today included: {plan['scope']} never goes to remember)"]
    else:
        lines = [f"backfill dry run: {plan['since']} .. {(datetime.fromisoformat(plan['today']).date() - timedelta(days=1)).isoformat()}"
                 f" (today excluded: {TODAY_REFUSED})"]
    lines += [f'{s}: {n} sessions, {m} messages, {d} days' for s, (n, m, d) in plan['stats'].items()]
    lines += [f'{ident}: transcript changed since the last import; all its messages count as new'
              for ident in plan.get('rewritten', [])]
    lines += [f'skipped: {path}: {why}' for path, why in plan['skipped']]
    chars = sum(len(extract_text(day['sessions'])) for day in plan['days'].values())
    lines.append(f'scout model: {scout_model(root)}')
    lines.append(f"estimate: ~{chars // 4} input tokens, {len(plan['days'])} scout calls (estimate)")
    for d, day in plan['days'].items():
        why = f" ({day['why']})" if day['why'] else ''
        lines.append(f"{d}: {len(day['sessions'])} sessions, {sum(len(n) for _, n in day['sessions'])} messages"
                     f" → {day['dest']}{why}")
    found = ', '.join(f"{cli} CLI: {'found' if shutil.which(cli) else 'missing'}" for cli in ('claude', 'codex'))
    lines.append(f'consolidation needs a Claude/Codex session start ({found})')
    return lines


def _backfill_dir(root):
    base = root / '.sstack' / 'runs'
    base.mkdir(parents=True, exist_ok=True)
    stem, n = 'memory-backfill-' + time.strftime('%Y%m%d-%H%M%S'), 1
    while True:
        path = base / (stem if n == 1 else f'{stem}-{n}')
        try:
            path.mkdir()
            return path
        except FileExistsError:
            n += 1


def backfill_write(plan, root):
    """--yes: the run dir with each day's extract and brief plus manifest.json; returns (run, [(day, argv)])."""
    run = _backfill_dir(root)
    manifest = {'days': {}, 'scope': plan['scope'], 'since': plan['since'], 'run_id': uuid.uuid4().hex}
    calls = []
    for d, day in plan['days'].items():
        folder = run / f'day-{d}'
        folder.mkdir()
        extract, brief, report = folder / 'extract.md', folder / 'brief.md', folder / 'report.md'
        extract.write_text(extract_text(day['sessions']), encoding='utf-8')
        brief.write_text(BACKFILL_BRIEF.format(day=d, extract=extract), encoding='utf-8')
        manifest['days'][d] = {'report': f'day-{d}/report.md', 'dest': day['dest'],
                               'sources': [{'source': s.source, 'id': s.id, 'marker': s.marker,
                                            'base': plan.get('bases', {}).get((s.source, s.id))} for s, _ in day['sessions']]}
        calls.append((d, ['scout', '--brief', str(brief), '--report', str(report), '--title', f'sstack memory backfill {d}']))
    (run / 'manifest.json').write_text(json.dumps(manifest, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return run, calls


def _run_dispatch(root, argv, log):
    """One headless scout dispatch as a child process (test seam); its output goes to `log`."""
    env = {**os.environ, **BRIDGE_GUARD}
    with open(log, 'w', encoding='utf-8') as out:
        try:
            return subprocess.run([sys.executable, str(DISPATCH), *argv], cwd=root, env=env, stdout=out,
                                  stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
        except OSError as e:
            out.write(f'{e}\n')
            return 2


def backfill_dispatch(root, run, calls):
    """--via headless: run every day's scout, at most rules.max_parallel at once. [(day, exit code)]."""
    from concurrent.futures import ThreadPoolExecutor
    import sstack_dispatch
    workers = max(1, sstack_dispatch.max_parallel(config.load(root)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [(d, pool.submit(_run_dispatch, root, argv + ['--via', 'headless'], run / f'day-{d}' / 'dispatch.log'))
                   for d, argv in calls]
        return [(d, f.result()) for d, f in futures]


def latest_run(root, name=None):
    base = root / '.sstack' / 'runs'
    if name:
        path = Path(name)
        path = path if path.is_absolute() or path.is_dir() else base / name
        if not (path / 'manifest.json').is_file(): raise config.ConfigError(f'no backfill manifest in {path}')
        return path
    runs = sorted(p for p in base.glob('memory-backfill-*') if (p / 'manifest.json').is_file())
    if not runs: raise config.ConfigError('no backfill run to ingest; run backfill --yes first')
    return runs[-1]


def last_backfill(root):
    """When the ledger last changed (ISO, local), or None."""
    try:
        stamp = (paths(root)['repo'] / 'imported.jsonl').stat().st_mtime if root else None
    except OSError:
        return None
    return datetime.fromtimestamp(stamp).astimezone().isoformat(timespec='seconds') if stamp else None


def _append_ledger(root, rows):
    with locked(root):
        path = paths(root)['repo'] / 'imported.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8', newline='') as f:
            for row in rows: f.write(json.dumps(row, sort_keys=True) + '\n')


def _write_history(root, day, text):
    with locked(root):
        path = paths(root)['repo'] / 'history' / f'{day}.md'
        old = path.read_text(encoding='utf-8') if path.exists() else ''
        sep = '' if not old or old.endswith('\n\n') else ('\n' if old.endswith('\n') else '\n\n')
        _atomic_write(path, old + sep + text + '\n\n')


INGEST_WAIT = 300  # a parallel ingest waits this long for the one running (each append may wait 10 s)


@contextlib.contextmanager
def ingest_lock(root):
    """sstack's own per-repo lock held for a whole --ingest, so parallel ingests run one after another."""
    path = paths(root)['repo'] / 'ingest.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as f:
        _try_flock(f, INGEST_WAIT)
        yield


def import_key(root, run, run_id, day, scope):
    """The idempotency key one ingested entry carries in its source line: the manifest's random run id
    (a manifest from before it: `<repo key>/<run dir name>`), day and scope."""
    return f'{run_id or crew.repo_key(root) + "/" + run.name}/{day}/{scope or "project"}'


def _holds_key(root, bridge, day, dest, key):
    """Whether an entry with this import key is already written where this day may have gone."""
    mark = f'(import {key})'
    places = [paths(root)['repo'] / 'history' / f'{day}.md']
    if dest.startswith('member:'):
        places.append(scope_path(root, dest))
        places += sorted(scope_path(root, dest).with_suffix('.archive').glob('*.md'))
    if bridge.get('store'):
        places += [Path(bridge['store']) / f'today-{day}.md', Path(bridge['store']) / f'today-{day}.done.md']
    for place in places:
        try:
            if mark in place.read_text(encoding='utf-8'): return True
        except (OSError, UnicodeDecodeError):
            continue
    return False


def ingest(root, run):
    """--ingest: each manifest day's summary into its destination, then the ledger. ([lines], exit code).
    The whole run holds the ingest lock. Each entry carries its import key, checked in the ledger and
    the destination first, so a retry after a crash between the write and the ledger only completes
    the ledger."""
    manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
    days = manifest.get('days') if isinstance(manifest, dict) else None
    if not isinstance(days, dict): raise ValueError(f'{run / "manifest.json"}: no days')
    scope = manifest.get('scope') if isinstance(manifest.get('scope'), str) else None
    run_id = manifest.get('run_id')
    run_id = run_id if isinstance(run_id, str) and re.fullmatch(r'[0-9a-f]{32}', run_id) else None
    with ingest_lock(root):
        return _ingest(root, run, days, scope, run_id)


_NO_BASE = object()


def _marker_count(marker):
    try:
        return int(marker.split(':', 1)[0]) if isinstance(marker, str) else None
    except ValueError:
        return None


def _covers(have, want, base=_NO_BASE):
    """Whether the ledger's marker `have` already covers a manifest source's marker `want`. `base` is
    the ledger marker the plan started from: if the ledger still holds it, nothing was imported since
    (a rewritten transcript included), so the source is new; if another run moved it on, that run
    covers this one when it counted at least as many messages. Manifests without a base: by count."""
    if have is None: return False
    if have == want: return True
    h, w = _marker_count(have), _marker_count(want)
    if h is None or w is None: return False
    if base is not _NO_BASE:
        return have != base and h >= w
    return h > w


def _ingest(root, run, days, scope, run_id=None):
    rows = ledger(root)
    target = scope or 'project'
    today, bridge, branch = remember_today(), bridge_state(root), _branch(root)
    lines, code = [], 0
    for d in sorted(days):
        entry = days[d]
        try:
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', d) or not isinstance(entry, dict): raise ValueError('bad manifest entry')
            report = Path(entry['report'])
            report = report if report.is_absolute() else run / report
            if not report.is_file():
                lines.append(f'{d}: skipped (no report at {report})'); continue
            summary = report_summary(report)
            if summary is None:
                lines.append(f'{d}: skipped (no SUMMARY: block in {report})'); continue
            sources = [s for s in entry.get('sources', []) if isinstance(s, dict)]
            dest = entry.get('dest') or 'history'
            if not isinstance(dest, str): raise ValueError('bad manifest entry')
            if dest == 'remember':
                dest = _destination(d, today, None, bridge, None)[0]  # re-check: done day, bridge, today
            digest = hashlib.sha256(summary.encode('utf-8')).hexdigest()
            key = import_key(root, run, run_id, d, scope)
            keys = [key] if run_id else [key, f'{run.name}/{d}/{scope or "project"}']  # pre-run-id key format
            # Idempotence is per source row: rows this entry already wrote (by key, or the older
            # day/sha/dest tuple) mean the summary is written; a source the ledger already covers
            # for this scope (another run imported the same messages) gets no row and no summary.
            mine = [r for r in rows if (r.get('key') in keys if r.get('key') else
                                        (r.get('day'), r.get('sha256'), r.get('dest')) == (d, digest, dest))]
            present = {(r.get('source'), r.get('id')) for r in mine}
            last = {}
            for r in rows:
                if ledger_scope(r) == target: last[(r.get('source'), r.get('id'))] = r.get('marker')
            missing = [s for s in sources if (s.get('source'), s.get('id')) not in present
                       and not _covers(last.get((s.get('source'), s.get('id'))), s.get('marker'), s.get('base', _NO_BASE))]
            if (mine and not missing) or (sources and not missing):
                lines.append(f'{d}: already imported' + ('' if mine else ' (its sessions are in the ledger)')); continue
            pointer = ', '.join(f"{s.get('source')}:{s.get('id')}" for s in sources)
            text = f"{summary}\n→ source {pointer or 'unknown'} (import {key})"
            completed = bool(mine) or any(_holds_key(root, bridge, d, dest, k) for k in keys)
            if completed:
                pass  # written by a run that died before its ledger rows: only the ledger is left
            elif dest == 'remember':
                try:
                    staging_append(bridge['store'], d, f'## 12:00 | {branch}\n{text}')
                except DayConsolidated:  # consolidated between the re-check and the lock
                    dest = 'history'
                    _write_history(root, d, text)
            elif dest.startswith('member:'):
                note(root, text, dest, author='backfill')
            elif dest == 'history':
                _write_history(root, d, text)
            else:
                raise ValueError(f'unknown destination {dest!r}')
            new_rows = [{'source': s.get('source'), 'id': s.get('id'), 'marker': s.get('marker'),
                         'day': d, 'sha256': digest, 'dest': dest, 'scope': target, 'key': key}
                        for s in missing] or [{'day': d, 'sha256': digest, 'dest': dest, 'scope': target, 'key': key}]
            _append_ledger(root, new_rows)
            rows += new_rows
            lines.append(f'{d}: {dest}' + (' (was written; ledger completed)' if completed else ''))
        except OSError as e:
            lines.append(f'{d}: write failed ({e}); not in the ledger'); code = 2
        except (ValueError, KeyError, TypeError, config.ConfigError) as e:
            lines.append(f'{d}: skipped ({e})')
    return lines, code


def backfill(root, a):
    """The `backfill` command. Returns the exit code."""
    if a.ingest is not None:
        try:
            lines, code = ingest(root, latest_run(root, a.ingest or None))
        except TimeoutError:
            print('sstack-memory: another backfill --ingest is still running; try again when it ends', file=sys.stderr)
            return 2
        print('\n'.join(lines) if lines else 'nothing to ingest')
        return code
    if a.via and not a.yes: raise config.ConfigError('--via headless needs --yes')
    if a.via and not config.trusted(root): raise config.ConfigError(f'--via headless refused: {UNTRUSTED_DISPATCH}')
    sources = a.source.split(',') if a.source else list(SOURCES)
    if not sources or set(sources) - set(SOURCES): raise config.ConfigError(f'invalid --source (choose from {",".join(SOURCES)})')
    plan = backfill_plan(root, sources, a.since, a.thread, a.scope)
    lines = backfill_dry_run(plan, root)
    if not plan['days']:
        print('\n'.join(lines + ['nothing new to import'])); return 0
    if not a.yes:
        print('\n'.join(lines + ['dry run: nothing written; add --yes to write the extracts and briefs'])); return 0
    run, calls = backfill_write(plan, root)
    lines.append(f'wrote {run}')
    if not a.via:
        lines += ['sstack-dispatch ' + ' '.join(shlex.quote(x) for x in argv[:-1]) + f' "{argv[-1]}"' for _, argv in calls]
        lines.append(f'then: sstack-memory backfill --ingest {run.name}')
        print('\n'.join(lines)); return 0
    print('\n'.join(lines), flush=True)
    results = backfill_dispatch(root, run, calls)
    failed = [d for d, c in results if c != 0]
    for d, c in results: print(f'{d}: dispatch exit {c}' + ('' if c == 0 else f' (see {run / f"day-{d}" / "dispatch.log"})'))
    print(f'then: sstack-memory backfill --ingest {run.name}')
    return 2 if failed else 0


# ---- init and the doctor check ---------------------------------------------------

HOOK = Path(__file__).resolve().parent.parent / 'bin' / 'sstack-hook'
REMEMBER_HINT = 'install the remember plugin (remember@claude-plugins-official) for session memory on Claude/Codex'
HARNESS_MARKS = {'claude': ('.claude', 'claude'), 'codex': ('.codex', 'codex'), 'pi': ('.pi', 'pi'),
                 'cursor': ('.cursor', 'cursor-agent')}
SNIPPETS = {  # printed by `init`, not by sstack-install; keep in step with skills/sstack/harness-notes/
    'claude': f"""claude: add to ~/.claude/settings.json under "hooks":
  "SessionStart": [{{"hooks": [{{"type": "command", "command": "{HOOK} session-start --harness claude"}}]}}]""",
    'codex': f"""codex: add to ~/.codex/hooks.json under "hooks" (needs hooks = true under [features] in ~/.codex/config.toml):
  "SessionStart": [{{"hooks": [{{"type": "command", "command": "{HOOK} session-start --harness codex"}}]}}]""",
    'pi': 'pi: already in the extension (defaults/hooks/pi-sstack.ts runs session-start before the first prompt)',
    'cursor': 'cursor: not wired (see skills/sstack/harness-notes/cursor.md); the sstack start step runs '
              'sstack-memory show --harness cursor',
}


def harnesses_found():
    """Harnesses this machine has: a config dir in HOME or the CLI on PATH."""
    return [h for h, (folder, cli) in HARNESS_MARKS.items() if (Path.home() / folder).is_dir() or shutil.which(cli)]


def init(root, layer='local'):
    """Turn memory on in one config layer (never touching an existing [memory] table), then report
    remember and print the session-start snippet for each harness found. Returns the printed lines."""
    layers = dict(config.layers(root))
    if layer not in layers: raise config.ConfigError(f'--{layer} needs a git repo')
    path = layers[layer] / 'config.toml'
    text = path.read_text(encoding='utf-8') if path.is_file() else ''
    out = []
    if 'memory' in tomllib.loads(text):
        out.append(f'{path}: [memory] already set; left unchanged')
    else:
        sep = '' if not text else ('\n' if text.endswith('\n') else '\n\n')
        _atomic_write(path, text + sep + '[memory]\nenabled = true\n')
        out.append(f'{path}: wrote [memory] enabled = true')
    if layer == 'repo' and not config.trusted(root):
        out.append(f'note: the repo layer counts only for repos listed in {config.home_dir() / "repos.txt"}')
    install = remember_install()
    if install is None:
        out.append(f'remember: not installed; {REMEMBER_HINT}')
    else:
        out.append(f"remember: {install['version'] or 'version unknown'} at {install['path']}")
        state = bridge_state(root)
        out.append(f"bridge: on (store {state['store']})" if state['on'] else f"bridge: off ({state['reason']})")
    found = harnesses_found()
    out.append('session-start hooks:' if found else 'session-start hooks: no harness found')
    out += [SNIPPETS[h] for h in found]
    return out


def remember_start_hook(install):
    """True when a Claude or Codex session start will run remember (and so consolidate staging)."""
    if install is None: return False
    try:
        settings = json.loads((Path.home() / '.claude' / 'settings.json').read_text(encoding='utf-8'))
        claude = (install['path'] / 'hooks' / 'hooks.json').is_file() and settings.get('enabledPlugins', {}).get(REMEMBER_PLUGIN) is True
    except (OSError, ValueError, AttributeError):
        claude = False
    try:
        codex = 'remember' in (Path.home() / '.codex' / 'hooks.json').read_text(encoding='utf-8')
    except OSError:
        codex = False
    return claude or codex


def waiting_staging(path):
    """remember staging files a consolidation would pick up: past today-<d>.md files, not .done.md."""
    today = f'today-{remember_today()}.md'
    return sorted(p for p in Path(path).glob('today-*.md') if not p.name.endswith('.done.md') and p.name != today)


def doctor_check(root):
    """(detail, [warnings]) for sstack-doctor's `memory` check. A bad [memory] raises ConfigError."""
    cfg = config.load(root)
    options = config.memory(cfg)
    warnings = []
    dirs = dict(config.layers(root))
    if dirs.get('repo') and (path := dirs['repo'] / 'config.toml').is_file():
        if 'memory' in config._read(path) and not config.trusted(root):
            warnings.append(f'ignored: {path} [memory]; add the repo to {config.home_dir() / "repos.txt"}')
    if dirs.get('local') and (path := dirs['local'] / 'config.toml').is_file():
        if 'memory' in config._read(path) and config.untrusted_layer('local', dirs['local'], root):
            warnings.append(f'ignored: {path} [memory]: {config.ignored_why(path, root)}')
    if not options['enabled']:
        return 'off', warnings
    install = remember_install()
    state = bridge_state(root)
    if install is None:
        warnings.append(f'remember not installed: {REMEMBER_HINT}')
    elif not state['on']:
        warnings.append(f"bridge off: {state['reason']}")
    store_path = state['store']
    if store_path is None and install is not None and root is not None:
        try:
            store_path = store(root)[0]
        except config.ConfigError:
            store_path = None
    if store_path is not None and (waiting := waiting_staging(store_path)) and not remember_start_hook(install):
        warnings.append(f'{len(waiting)} remember staging file(s) wait in {store_path}, but no Claude/Codex '
                        'SessionStart hook for remember is installed, so consolidation will not run')
    kb = lambda n: f'{n / 1024:.1f}'
    notes = len(inject(root, 'claude').encode('utf-8'))
    remember = sum(len(b.encode('utf-8')) for b in remember_files(state['store'])) if state['on'] else 0
    lessons_bytes = sum(len(item.line().encode('utf-8')) + 1 for scope in ('repo', 'global')
                        for item in lessons.accepted(lessons.lessons_path(scope, root)) if root or scope == 'global')
    version = (install['version'] or 'version unknown') if install else 'absent'
    bridge = 'on' if state['on'] else f"off: {state['reason']}"
    detail = (f'on ({enabled_layer(root)}); remember {version}; store {state["store"] or "none"}; bridge {bridge}; '
              f'inject KB notes={kb(notes)} remember={kb(remember)} lessons={kb(lessons_bytes)}')
    return detail, warnings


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
    i = sub.add_parser('init'); g = i.add_mutually_exclusive_group()
    for flag in ('local', 'repo', 'home'): g.add_argument('--' + flag, dest='layer', action='store_const', const=flag)
    b = sub.add_parser('bridge'); b.add_argument('--foreground', action='store_true')
    f = sub.add_parser('backfill'); f.add_argument('--since'); f.add_argument('--source'); f.add_argument('--thread'); f.add_argument('--scope')
    f.add_argument('--yes', action='store_true'); f.add_argument('--ingest', nargs='?', const=''); f.add_argument('--via', choices=('headless',))
    p = sub.add_parser('promote'); p.add_argument('id'); p.add_argument('--page', required=True); p.add_argument('--wiki', choices=('repo', 'global'), default='repo'); p.add_argument('--create', action='store_true'); p.add_argument('--summary'); p.add_argument('--yes', action='store_true')
    return parser


def main(argv=None):
    a = _parser().parse_args(argv)
    if a.cmd == 'bridge':  # internal: the hook's payload on stdin; never fails the session
        try:
            payload = json.loads(sys.stdin.read() or '{}')
        except ValueError:
            return 0
        if not isinstance(payload, dict): return 0
        return bridge_run(payload) if a.foreground else bridge_spawn(payload)
    root = config.git_root(Path.cwd())
    try:
        if a.cmd == 'init':  # runs while memory is off: it is how memory gets turned on
            print('\n'.join(init(root, a.layer or 'local')))
            return 0
        settings = config.memory(config.load(root))
        if not settings['enabled']:
            print(OFF)
            return 3
        if root is None and not (a.cmd == 'status' or a.cmd == 'note' and a.scope == 'global' or a.cmd == 'show' and a.scopes and all(s == 'global' for s in a.scopes)):
            raise config.ConfigError('memory needs a git repo for repo scopes')
        if a.cmd == 'status':
            base = paths(root)
            scopes = {p.stem: p.stat().st_size for p in sorted(base['repo'].glob('*.md'))} if root else {}
            global_path = base['base'] / 'global.md'
            if global_path.exists(): scopes['global'] = global_path.stat().st_size
            bridge = bridge_state(root)
            data = dict(enabled=True, layer=enabled_layer(root), store=str(bridge['store']) if bridge['store'] else None, bridge={'on': bridge['on'], 'version': bridge['version'], 'reason': bridge['reason']}, scopes=scopes, last_backfill=last_backfill(root))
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
        elif a.cmd == 'backfill': return backfill(root, a)
        return 0
    except (config.ConfigError, ValueError, tomllib.TOMLDecodeError) as e:
        print(f'sstack-memory: {e}', file=sys.stderr); return 1
    except OSError as e:
        print(f'sstack-memory: {e}', file=sys.stderr); return 2
