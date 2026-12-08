"""sstack-hook session-start: the memory injection per harness (docs/spec/hooks.md, docs/spec/memory.md)."""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
import sstack_memory as M
from test_memory_remember import RememberEnv

HOOK = helpers.REPO / 'bin' / 'sstack-hook'
PAYLOADS = helpers.FIXTURES / 'payloads'
HARNESSES = ('claude', 'codex', 'cursor', 'pi')
REMEMBER_ORDER = ('identity-marker', 'core-marker', 'today-marker', 'now-marker', 'recent-marker', 'archive-marker')


class HookEnv(RememberEnv):
    def start(self, harness, memory='1', stdin=None, extra_env=None, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('T3CODE', 'SSTACK_', 'ORCA_', 'REMEMBER_'))}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONDONTWRITEBYTECODE='1')
        if memory is not None: env['SSTACK_MEMORY'] = memory
        env.update(extra_env or {})
        if stdin is None:
            stdin = (PAYLOADS / f'hook-{harness}-session-start.json').read_text(encoding='utf-8')
            stdin = stdin.replace('/repo', json.dumps(str(self.root))[1:-1])
        return subprocess.run([sys.executable, str(HOOK), 'session-start', '--harness', harness], input=stdin,
                              capture_output=True, text=True, encoding='utf-8', env=env, cwd=cwd or self.root, timeout=60)

    def context(self, harness, **kw):
        r = self.start(harness, **kw)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        if harness == 'cursor' and r.stdout:
            return json.loads(r.stdout)['additional_context']
        return r.stdout

    def bridged_with_today(self):
        store = self.bridged()
        (store / f'today-{M.remember_today()}.md').write_text('## 08:00 | main\ntoday-marker\n', encoding='utf-8')
        return store


class SessionStart(HookEnv):
    def test_claude_codex_notes_only(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        M.note(self.root, 'global-note-marker', scope='global', author='t')
        for harness in ('claude', 'codex'):
            with self.subTest(harness):
                out = self.context(harness)
                self.assertTrue(out.startswith('## sstack memory\n'))
                self.assertIn('project-note-marker', out)
                self.assertIn('global-note-marker', out)
                for marker in REMEMBER_ORDER:
                    self.assertNotIn(marker, out)  # remember loads itself on Claude/Codex

    def test_pi_includes_remember_files_in_order(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        out = self.context('pi')
        positions = [out.index(m) for m in ('project-note-marker',) + REMEMBER_ORDER]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('done-marker', out)  # a .done.md day is never loaded

    def test_cursor_json_additional_context(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        r = self.start('cursor')
        data = json.loads(r.stdout)
        self.assertEqual(set(data), {'additional_context'})
        self.assertIn('project-note-marker', data['additional_context'])
        self.assertIn('identity-marker', data['additional_context'])

    def test_remember_files_need_the_bridge(self):
        self.make_store()  # no remember install: bridge off
        M.note(self.root, 'project-note-marker', author='t')
        out = self.context('pi')
        self.assertIn('project-note-marker', out)
        self.assertNotIn('identity-marker', out)

    @unittest.skipUnless(helpers.can_symlink(), helpers.NO_SYMLINK)
    def test_refuses_symlinked_and_tracked(self):
        store = self.bridged_with_today()
        (store / 'now.md').unlink()
        (self.root / 'elsewhere.md').write_text('now-marker via symlink\n', encoding='utf-8')
        (store / 'now.md').symlink_to(self.root / 'elsewhere.md')
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', '.remember/identity.md'], check=True)
        out = self.context('pi')
        self.assertNotIn('now-marker', out)
        self.assertNotIn('identity-marker', out)
        self.assertIn('core-marker', out)

    def test_within_budget(self):
        self.bridged_with_today()
        self.write(self.home, '.sstack/config.toml',
                   (self.home / '.sstack/config.toml').read_text(encoding='utf-8') + '\n[memory]\ninject_max_kb = 1\n')
        for i in range(30):
            M.note(self.root, f'note {i} ' + 'x' * 100, author='t')
        for harness in HARNESSES:
            with self.subTest(harness):
                out = self.context(harness)
                self.assertLessEqual(len(out.encode('utf-8')), 1024)
                self.assertIn('more entries: sstack-memory recall', out)
                self.assertIn('note 29 ', out)  # newest first

    def test_never_nonzero(self):
        M.note(self.root, 'project-note-marker', author='t')
        for name, env, stdin in (('bad env', {'SSTACK_MEMORY': 'maybe'}, None), ('not json', {}, 'not json'),
                                 ('a list', {}, '[]')):
            for harness in HARNESSES:
                with self.subTest(name, harness=harness):
                    r = self.start(harness, stdin=stdin, extra_env=env)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        for harness in HARNESSES:  # an empty payload falls back to the hook's cwd
            with self.subTest('empty', harness=harness):
                self.assertEqual(self.start(harness, stdin='').returncode, 0)

    def test_bad_config_prints_nothing(self):
        M.note(self.root, 'project-note-marker', author='t')
        self.write(self.root, '.sstack/config.toml', '[memory]\ninject_max_kb = "x"\n')
        self.write(self.home, '.sstack/repos.txt', f'{self.root}\n')
        for harness in HARNESSES:
            r = self.start(harness)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_bridge_child_prints_nothing(self):
        M.note(self.root, 'project-note-marker', author='t')
        r = self.start('pi', extra_env={'SSTACK_MEMORY_BRIDGE': '1'})
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_no_notes_prints_nothing(self):
        for harness in HARNESSES:
            self.assertEqual(self.context(harness), '')

    def test_no_wiki_in_injection(self):
        M.note(self.root, 'project-note-marker', author='t')
        self.write(self.root, '.sstack/wiki/topic.md', '---\nsummary: s\npaths: \nupdated: \n---\n\n# topic\n\nwiki-marker\n')
        self.write(self.root, '.sstack/wiki/lessons.md', '# Lessons\n\n- L1 [accepted] lesson-marker\n')
        out = self.context('pi')
        self.assertIn('project-note-marker', out)
        self.assertNotIn('wiki-marker', out)
        self.assertNotIn('lesson-marker', out)

    def test_outside_a_repo_shows_global(self):
        M.note(None, 'global-note-marker', scope='global', author='t')
        M.note(self.root, 'project-note-marker', author='t')
        for harness in HARNESSES:
            with self.subTest(harness):
                out = self.context(harness, stdin='{}', cwd=self.home)
                self.assertIn('global-note-marker', out)
                self.assertNotIn('project-note-marker', out)


class MemoryOff(HookEnv):
    def test_every_harness_silent_when_off(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        for memory in ('0', None):  # SSTACK_MEMORY=0, and the default config
            for harness in HARNESSES:
                with self.subTest(memory=memory, harness=harness):
                    r = self.start(harness, memory=memory)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        self.assertEqual(sorted(p.name for p in (self.root / '.remember').iterdir()),
                         sorted(p.name for p in (helpers.FIXTURES / 'memory/store/.remember').iterdir())
                         + [f'today-{M.remember_today()}.md'])


PI_TRANSCRIPT = helpers.FIXTURES / 'memory' / 'transcripts' / 'pi' / '--repo--' / '2026-11-30T03-00-00-000Z_pi-1.jsonl'


class Bridge(HookEnv):
    """The pi/cursor session-end bridge; the foreground half runs in-process with dispatch stubbed."""

    def setUp(self):
        super().setUp()
        self.transcript = self.write(self.home, 'pi-session.jsonl',
                                     PI_TRANSCRIPT.read_text(encoding='utf-8').replace('"/repo"', json.dumps(str(self.root))))
        self.calls = []
        self.write(self.home, '.sstack/repos.txt', f'{self.root}\n')  # the bridge dispatches only in a trusted repo

    def payload(self, harness='pi', **kw):
        return {'harness': harness, 'cwd': str(self.root), 'transcript': str(self.transcript), 'session_id': 's1', **kw}

    def dispatch(self, summary='SUMMARY: worked on the bridge-summary-marker', code=0):
        def fake(argv):
            report = Path(argv[argv.index('--report') + 1])
            self.calls.append({'argv': argv, 'cwd': os.getcwd(),
                               'env': {k: os.environ.get(k) for k in M.BRIDGE_GUARD},
                               'transcript': (report.parent / 'transcript.txt').read_text(encoding='utf-8')})
            if summary is not None: report.write_text(f'# report\n\n{summary}\n', encoding='utf-8')
            return code
        return mock.patch('sstack_dispatch.main', side_effect=fake)

    def today(self, store):
        path = store / f'today-{M.remember_today()}.md'
        return path.read_text(encoding='utf-8') if path.exists() else None

    def log(self):
        path = M.paths(self.root)['repo'] / 'bridge.log'
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def test_one_entry_under_staging_lock(self):
        store = self.bridged()
        acquire = M.RememberLock.acquire
        with self.dispatch(), mock.patch.object(M.RememberLock, 'acquire', autospec=True, side_effect=acquire) as lock:
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertEqual(lock.call_count, 1)
        self.assertEqual(lock.call_args.args[0].dir, store / 'tmp' / 'staging.lock')
        self.assertFalse((store / 'tmp' / 'staging.lock').exists())  # released
        text = self.today(store)
        self.assertRegex(text, r'\A## \d\d:\d\d \| (main|master)\nworked on the bridge-summary-marker\n\Z')
        call = self.calls[0]
        self.assertEqual(call['argv'][0], 'scout')
        self.assertEqual(call['argv'][-2:], ['--via', 'headless'])
        self.assertEqual(Path(call['cwd']).resolve(), self.root)
        self.assertEqual(call['env'], M.BRIDGE_GUARD)  # the child neither bridges, reflects nor saves remember
        self.assertIn('user: pi-user-marker', call['transcript'])
        self.assertNotIn('pi-abandoned-marker', call['transcript'])
        for k in M.BRIDGE_GUARD: self.assertNotIn(k, os.environ)  # restored for the caller
        self.assertIn('appended 2 messages', self.log())

    def test_appends_after_existing_entry(self):
        store = self.bridged()
        (store / f'today-{M.remember_today()}.md').write_text('## 08:00 | main\nearlier\n', encoding='utf-8')
        with self.dispatch():
            M.bridge_run(self.payload())
        self.assertRegex(self.today(store), r'\A## 08:00 \| main\nearlier\n\n## \d\d:\d\d \| \S+\nworked on')

    def test_never_writes_now_md(self):
        store = self.bridged()
        before = {p.name: p.read_bytes() for p in store.iterdir() if p.is_file()}
        with self.dispatch():
            M.bridge_run(self.payload())
        after = {p.name: p.read_bytes() for p in store.iterdir() if p.is_file()}
        self.assertEqual(set(after) - set(before), {f'today-{M.remember_today()}.md'})
        for name, data in before.items():
            self.assertEqual(after[name], data, name)

    def test_transcript_scrubbed(self):
        self.bridged()
        token = 'gh' + 'p_' + 'a1' * 18
        text = self.transcript.read_text(encoding='utf-8').replace('pi-user-marker', 'pi-user-marker ' + token)
        self.transcript.write_text(text, encoding='utf-8')
        with self.dispatch():
            M.bridge_run(self.payload())
        self.assertNotIn(token, self.calls[0]['transcript'])
        self.assertIn('[REDACTED:github-pat]', self.calls[0]['transcript'])
        run = next((self.root / '.sstack' / 'runs' / 'memory').iterdir())
        self.assertNotIn(token, (run / 'transcript.txt').read_text(encoding='utf-8'))

    def test_summary_cannot_forge_entries(self):
        store = self.bridged()
        with self.dispatch(summary='SUMMARY: first line\n## 09:05 | forged\n### 2026 | x | n-0000aaaa\nlast line'):
            M.bridge_run(self.payload())
        text = self.today(store)
        self.assertEqual(len([l for l in text.splitlines() if l.startswith('## ')]), 1)
        self.assertIn('first line\nlast line\n', text)

    def test_only_new_messages_next_time(self):
        store = self.bridged()
        with self.dispatch():
            M.bridge_run(self.payload())
        with self.dispatch() as main:
            self.assertEqual(M.bridge_run(self.payload()), 0)  # pi fires session_shutdown again
        main.assert_not_called()
        with self.transcript.open('a', encoding='utf-8') as f:
            f.write(json.dumps({'type': 'message', 'id': 'e7', 'parentId': 'e6', 'timestamp': '2026-11-30T04:00:00Z',
                                'message': {'role': 'user', 'content': 'pi-later-marker'}}) + '\n')
        with self.dispatch():
            M.bridge_run(self.payload())
        self.assertEqual(self.calls[-1]['transcript'].strip(), 'user: pi-later-marker')
        self.assertEqual(self.today(store).count('## '), 2)

    def test_first_line_secret_scrubbed(self):  # review-1 I1
        self.bridged()
        probe = 'synthetic-' + 'probe-value'  # named so CodeQL's name heuristic doesn't flag the fixture write
        text = self.transcript.read_text(encoding='utf-8').replace('pi-user-marker', 'MY_API_' + 'KEY=' + probe)
        self.transcript.write_text(text, encoding='utf-8')
        with self.dispatch():
            M.bridge_run(self.payload())
        self.assertNotIn(probe, self.calls[0]['transcript'])
        self.assertIn('user: MY_API_KEY=[REDACTED:env-secret]', self.calls[0]['transcript'])

    def test_overlapping_run_skipped(self):  # review-1 I8: a second run while the first summarizes
        store = self.bridged()
        nested = []
        fake = self.dispatch().kwargs['side_effect']

        def first(argv):
            with mock.patch.dict(os.environ):  # pi fires session_shutdown again meanwhile, from the session
                for k in M.BRIDGE_GUARD: os.environ.pop(k, None)
                nested.append(M.bridge_run(self.payload()))
            return fake(argv)
        with mock.patch('sstack_dispatch.main', side_effect=first):
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertEqual(nested, [0])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.today(store).count('## '), 1)
        self.assertIn('skipped: already running', self.log())
        self.assertEqual(list((M.paths(self.root)['repo'] / 'bridge-claims').iterdir()), [])  # released

    def test_offset_moved_during_dispatch_no_append(self):  # I8: re-check under the offset lock
        store = self.bridged()
        fake = self.dispatch().kwargs['side_effect']
        offsets = M.paths(self.root)['repo'] / 'bridge.json'

        def racing(argv):
            offsets.write_text(json.dumps({str(self.transcript.resolve()): 99}), encoding='utf-8')
            return fake(argv)
        with mock.patch('sstack_dispatch.main', side_effect=racing):
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertIsNone(self.today(store))
        self.assertIn('offset moved', self.log())

    def test_staging_append_outside_memory_lock(self):  # review-2 Opus F4
        store = self.bridged()
        real, held = M.staging_append, []

        def append(*args, **kw):
            with M.paths(self.root)['lock'].open('a', encoding='utf-8') as f:
                try:
                    M._try_flock(f, timeout=0)
                    held.append(False)
                except TimeoutError:
                    held.append(True)
            return real(*args, **kw)
        with self.dispatch(), mock.patch.object(M, 'staging_append', side_effect=append):
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertEqual(held, [False])
        self.assertEqual(self.today(store).count('## '), 1)
        self.assertTrue(json.loads((M.paths(self.root)['repo'] / 'bridge.json').read_text(encoding='utf-8')))

    def test_offset_moved_during_append_not_advanced(self):  # F4: the second lock re-checks before advancing
        store = self.bridged()
        offsets = M.paths(self.root)['repo'] / 'bridge.json'
        real = M.staging_append

        def append(*args, **kw):
            path = real(*args, **kw)
            offsets.write_text(json.dumps({str(self.transcript.resolve()): 99}), encoding='utf-8')
            return path
        with self.dispatch(), mock.patch.object(M, 'staging_append', side_effect=append):
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertEqual(json.loads(offsets.read_text(encoding='utf-8')), {str(self.transcript.resolve()): 99})
        self.assertIn('offset moved after the append', self.log())

    def test_stale_claim_taken_over(self):  # I8: a dead run's claim never blocks the bridge
        store = self.bridged()
        claim = M._claim_path(self.root, str(self.transcript.resolve()))
        claim.parent.mkdir(parents=True, exist_ok=True)
        dead = subprocess.Popen([sys.executable, '-c', 'pass']); dead.wait()
        claim.write_text(f'{dead.pid} old', encoding='utf-8')
        if os.name != 'nt':
            with self.dispatch():
                self.assertEqual(M.bridge_run(self.payload()), 0)
            self.assertEqual(self.today(store).count('## '), 1)
            (store / f'today-{M.remember_today()}.md').unlink()
            (M.paths(self.root)['repo'] / 'bridge.json').unlink()
        claim.write_text(f'{os.getpid()} live', encoding='utf-8')  # a live pid: Windows checks age only
        with mock.patch.object(M, '_is_windows', return_value=True), self.dispatch() as main:
            self.assertEqual(M.bridge_run(self.payload()), 0)
        main.assert_not_called()
        t = time.time() - 601
        os.utime(claim, (t, t))
        with mock.patch.object(M, '_is_windows', return_value=True), self.dispatch():
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertEqual(self.today(store).count('## '), 1)

    def test_no_transcript_logged(self):
        self.bridged()
        with mock.patch.object(M, '_popen') as popen:
            self.assertEqual(M.bridge_spawn(self.payload(transcript=None)), 0)
            self.assertEqual(M.bridge_spawn(self.payload(transcript=str(self.home / 'gone.jsonl'))), 0)
        popen.assert_not_called()
        self.assertEqual(self.log().count('skipped: no transcript'), 2)

    def test_bridge_off_reason_logged(self):
        self.make_store()  # remember not installed
        with mock.patch.object(M, '_popen') as popen:
            M.bridge_spawn(self.payload())
        popen.assert_not_called()
        self.assertIn('skipped: bridge off (remember not installed)', self.log())

    def test_untrusted_repo_never_dispatches(self):  # Codex security review: the repo's harness argv would run
        self.bridged()
        (self.home / '.sstack' / 'repos.txt').unlink()
        with mock.patch.object(M, '_popen') as popen:
            M.bridge_spawn(self.payload())
        popen.assert_not_called()
        with self.dispatch() as main:
            M.bridge_run(self.payload())
        main.assert_not_called()
        self.assertIn('skipped: repo not in ~/.sstack/repos.txt', self.log())

    def test_dispatch_failure_writes_nothing(self):
        store = self.bridged()
        for kw in ({'code': 1}, {'summary': None}, {'summary': 'no summary block here'}):
            with self.subTest(**kw), self.dispatch(**kw):
                self.assertEqual(M.bridge_run(self.payload()), 2)
            self.assertIsNone(self.today(store))
            self.assertFalse((M.paths(self.root)['repo'] / 'bridge.json').exists())  # offset unchanged
        with self.dispatch():  # the next session end retries the same messages
            self.assertEqual(M.bridge_run(self.payload()), 0)
        self.assertIn('user: pi-user-marker', self.calls[-1]['transcript'])
        self.assertIsNotNone(self.today(store))

    def test_lock_timeout_keeps_offset(self):
        store = self.bridged()
        held = store / 'tmp' / 'staging.lock'
        held.mkdir(parents=True)
        (held / 'pid').write_text(str(os.getpid()), encoding='utf-8')  # a live holder
        with self.dispatch(), mock.patch.object(M, 'LOCK_WAIT', 0.2):
            self.assertEqual(M.bridge_run(self.payload()), 2)
        self.assertIsNone(self.today(store))
        self.assertFalse((M.paths(self.root)['repo'] / 'bridge.json').exists())
        self.assertIn('staging append failed', self.log())

    def test_claude_codex_no_bridge(self):
        self.bridged()
        with mock.patch.object(M, '_popen') as popen, self.dispatch() as main:
            for harness in ('claude', 'codex'):
                self.assertEqual(M.bridge_spawn(self.payload(harness)), 0)
                self.assertEqual(M.bridge_run(self.payload(harness)), 0)
        popen.assert_not_called()
        main.assert_not_called()
        self.assertEqual(self.log(), '')

    def test_off_does_nothing(self):
        self.bridged()
        os.environ['SSTACK_MEMORY'] = '0'
        with mock.patch.object(M, '_popen') as popen, self.dispatch() as main:
            self.assertEqual(M.bridge_spawn(self.payload()), 0)
            self.assertEqual(M.bridge_run(self.payload()), 0)
        popen.assert_not_called()
        main.assert_not_called()
        self.assertFalse((self.home / '.sstack' / 'memory').exists())

    def test_detaches(self):
        self.bridged()
        with mock.patch.object(M, '_popen') as popen:
            self.assertEqual(M.bridge_spawn(self.payload()), 0)
        args, kw = popen.call_args
        self.assertEqual(args[0][1:], [str(helpers.REPO / 'bin' / 'sstack-memory'), 'bridge', '--foreground'])
        self.assertEqual((kw['stdout'], kw['stderr']), (subprocess.DEVNULL, subprocess.DEVNULL))
        written = json.loads(popen.return_value.stdin.write.call_args.args[0])
        self.assertEqual(written, self.payload())
        popen.return_value.stdin.close.assert_called_once()
        popen.return_value.wait.assert_not_called()  # pi's exit never waits on the summarizer

    def test_hook_session_end_logs_and_stays_quiet(self):
        self.bridged()
        env = {k: v for k, v in os.environ.items() if not k.startswith(('T3CODE', 'SSTACK_', 'ORCA_', 'REMEMBER_'))}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), SSTACK_MEMORY='1', PYTHONDONTWRITEBYTECODE='1')
        stdin = json.dumps({'cwd': str(self.root)})  # pi --no-session: no session_file
        r = subprocess.run([sys.executable, str(HOOK), 'session-end', '--harness', 'pi'], input=stdin, capture_output=True,
                           text=True, encoding='utf-8', env=env, cwd=self.root, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (0, ''))
        self.assertIn('sstack memory bridge: skipped: no transcript', r.stderr)
        self.assertIn('skipped: no transcript', self.log())
        env['SSTACK_MEMORY'] = '0'
        r = subprocess.run([sys.executable, str(HOOK), 'session-end', '--harness', 'pi'], input=stdin, capture_output=True,
                           text=True, encoding='utf-8', env=env, cwd=self.root, timeout=60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', 'reflect: skipped (no transcript)\n'))

    def test_cli_bridge_bad_payload(self):
        for stdin in ('not json', '[]'):
            with mock.patch('sys.stdin') as fake:
                fake.read.return_value = stdin
                self.assertEqual(M.main(['bridge', '--foreground']), 0)


if __name__ == '__main__':
    unittest.main()
