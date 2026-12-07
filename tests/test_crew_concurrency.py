import contextlib
import io
"""Crew logs remain valid with concurrent processes."""
import concurrent.futures
import json
from test_crew_cli import CrewCLITests
from test_dispatch import T3_CLI
import sstack_crew as crew


class CrewConcurrencyTests(CrewCLITests):
    def test_r22_concurrent_sends_are_whole_records(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state)
            for i in range(12):
                roster['members'][f'm{i}'] = {'id': f'thr-{i}', 'status': 'live', 'parent': 'captain', 'depth': 1}
            crew.write_roster(state, roster)
        before = (state / 'roster.json').read_bytes()
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(lambda i: self.run_crew('send', 'captain', 'hello', '--as', f'm{i}', **e), range(12)))
        self.assertTrue(all(r.returncode == 0 for r in results), [(r.returncode, r.stderr) for r in results])
        events = [json.loads(line) for line in (state / 'log.jsonl').read_text().splitlines()]
        self.assertEqual(len(events), 36)
        self.assertEqual((state / 'roster.json').read_bytes(), before)

    def test_r22_threaded_roster_and_rotation_remain_readable(self):
        import tempfile
        from pathlib import Path
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            failures = []
            def writer(number):
                try:
                    for n in range(30):
                        with crew.locked(state):
                            crew.write_roster(state, {'version': 1, 'members': {str(number): {'n': n}}})
                            crew.append(state, {'event': 'message', 'id': f'{number}-{n}', 'text': 'x' * 200}, .001)
                except Exception as exc:
                    failures.append(exc)
            threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
            for t in threads: t.start()
            for t in threads: t.join()
            self.assertFalse(failures)
            self.assertIsInstance(crew.read_roster(state)['members'], dict)
            for path in state.glob('log.jsonl*'):
                for line in path.read_text(encoding='utf-8').splitlines():
                    json.loads(line)

    def test_r28_fire_race_cannot_orphan_new_hire(self):
        import threading
        from types import SimpleNamespace
        from unittest import mock
        import os
        import sstack_ade as ade
        import sstack_config as C
        state = crew.state_dir(self.root)
        path = self.write(self.home / '.sstack', 'crew/members/lead.md', '---\nharness: codex\ncan_hire: true\n---\n')
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        with crew.locked(state):
            crew.write_roster(state, {'members': {'captain': {'id': 'c', 'status': 'live', 'depth': 0},
                               'lead': {'id': 'l', 'status': 'live', 'depth': 1, 'parent': 'captain', 'file': str(path)}}})
        entered, release = threading.Event(), threading.Event()
        adapter = {'name': 't3', 'toml': {'cli': {'path': '$T3CODE_CLI_PATH'}}, 'crew': {'kind': 'cli',
                   'hire': {'cmd': ['{cli}', 'thread', 'start', '--json', '.', '-']}}}
        errors = []
        def stop_call(a, name, id):
            entered.set(); release.wait(5)
            return {'member': name, 'tool': 'stop', 'args': {'id': id}}
        def fire():
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    crew._fire(state, adapter, SimpleNamespace(caller='captain', name='lead'))
            except Exception as exc: errors.append(exc)
        def hire():
            try:
                crew._hire(self.root, state, {'harness': {'codex': {}}}, C.crew({}, {}), adapter,
                           SimpleNamespace(name='eng', file=None, to='home', task=None, caller='lead'))
            except C.ConfigError: pass
            except Exception as exc: errors.append(exc)
        env = {'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        with mock.patch.dict(os.environ, env), mock.patch.object(ade, 'crew_stop_call', side_effect=stop_call):
            f = threading.Thread(target=fire); f.start(); self.assertTrue(entered.wait(3))
            h = threading.Thread(target=hire); h.start(); h.join(1)
            release.set(); f.join(5); h.join(5)
        self.assertFalse(errors)
        self.assertNotIn('eng', crew.read_roster(state)['members'])
