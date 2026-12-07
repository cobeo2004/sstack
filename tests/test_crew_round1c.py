"""Crew review regressions."""
import contextlib
import io
import json
import os
import time
import unittest
from unittest import mock
from helpers import REPO
from test_crew_captain_fixes import CaptainFixes
import sstack_crew as crew
import sstack_doctor as doctor
import sstack_ade as ade


class Round1C(CaptainFixes):
    def test_model_keeps_provider_and_model(self):
        adapter = {'name': 't3', 'toml': {}, 'crew': {'hire': {'cmd': ['t3', '--provider', '{provider}', '--model', '{model}']}}}
        self.assertEqual(ade.crew_argv(adapter, 'hire', {'harness': 'codex', 'model': 'm'}, {}), ['t3', '--provider', 'codex', '--model', 'm'])

    def test_broadcast_without_recipients(self):
        e = self.env()
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        result = self.run_crew('send', '@all', 'hello', **e)
        self.assertEqual(result.returncode, 7)
        self.assertIn('recipient', result.stderr)

    def test_pending_resend_requires_force_until_timeout(self):
        e = self.env()
        self.run_crew('captain', **e)
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state)
            roster['members']['eng'] = {'id': 'x', 'status': 'live'}
            crew.write_roster(state, roster)
            crew.append(state, {'event':'message', 'id':'m-1', 'ts':time.time(), 'from':'captain', 'to':'eng', 'text':'hi'}, 1)
            crew.append(state, {'event':'status', 'id':'m-1', 'ts':time.time(), 'status':'pending'}, 1)
        r = self.run_crew('resend', 'm-1', **e)
        self.assertEqual(r.returncode, 1)
        self.assertIn('--force', r.stderr)
        self.assertEqual(self.run_crew('resend', 'm-1', '--force', **e).returncode, 0)

    def test_invalid_member_stem_warns_not_fails(self):
        self.write(self.home / '.sstack', 'crew/members/README.md', 'not a member')
        with mock.patch.dict(os.environ, {'SSTACK_CREW':'1', 'T3CODE_THREAD_ID':'captain-id'}):
            with self.assertRaisesRegex(doctor.Warn, 'README.md'):
                doctor._crew(self.root)

    def test_disabled_harness_crew_off_passes(self):
        self.write(self.home / '.sstack', 'harnesses/codex.toml', 'enabled = false\n')
        with mock.patch.dict(os.environ, {'SSTACK_CREW':'0'}):
            self.assertEqual(doctor._crew(self.root), 'off')

    def test_doctor_warns_torn_and_send_recovers(self):
        e = self.env()
        self.run_crew('captain', **e)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        state = crew.state_dir(self.root)
        (state / 'log.jsonl').write_text('{"event":')
        with mock.patch.dict(os.environ, e):
            with self.assertRaisesRegex(doctor.Warn, '1.*invalid log'):
                doctor._crew(self.root)
        self.assertEqual(self.run_crew('send', 'eng', 'hello', **e).returncode, 0)

    def test_fire_matches_fixture(self):
        e = self.env()
        self.run_crew('captain', **e)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        result = self.run_crew('fire', 'eng', **e)
        self.assertEqual(result.returncode, 4)
        self.assertEqual(json.loads(result.stdout), json.loads((REPO / 'tests/fixtures/payloads/t3-crew-fire.json').read_text()))

    def test_launch_does_not_hold_lock_and_reserves_capacity(self):
        import threading
        from types import SimpleNamespace
        import sstack_config as config
        state = crew.state_dir(self.root)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        with crew.locked(state):
            crew.write_roster(state, {'members': {'captain': {'id':'c', 'status':'live', 'depth':0}}})
        adapter = {'name':'t3', 'toml':{}, 'crew':{'kind':'cli', 'hire':{'cmd':['fake']}}}
        args = SimpleNamespace(name='eng', file=None, to='home', task=None, caller='captain')
        entered, release = threading.Event(), threading.Event()
        def launch(*args, **kwargs):
            entered.set()
            release.wait(5)
            return SimpleNamespace(stdout='{"id":"x"}', stderr='', returncode=0)
        result = []
        def hire():
            with contextlib.redirect_stdout(io.StringIO()):
                result.append(crew._hire(self.root, state, {'harness':{'codex':{}}}, config.crew({}, {}), adapter, args))
        with mock.patch.object(crew, 'repo_key', return_value='repo'), mock.patch.object(crew.subprocess, 'run', side_effect=launch), mock.patch.object(ade, 'resolve', side_effect=lambda x:x):
            thread = threading.Thread(target=hire)
            thread.start()
            self.assertTrue(entered.wait(3))
            acquired, observed = threading.Event(), []
            def inspect():
                with crew.locked(state):
                    observed.append(crew.read_roster(state)['members']['eng']['status'])
                    acquired.set()
            reader = threading.Thread(target=inspect)
            reader.start()
            available = acquired.wait(2)
            release.set()
            thread.join(5)
            reader.join(5)
        self.assertTrue(available, 'launch held the crew lock')
        self.assertEqual(observed, ['hiring'])
        self.assertEqual(result, [0])
        self.assertEqual(crew.read_roster(state)['members']['eng']['status'], 'live')

    def test_non_object_launch_result_returns_error_and_cleans_reservation(self):
        from types import SimpleNamespace
        import sstack_config as config
        state = crew.state_dir(self.root)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        with crew.locked(state):
            crew.write_roster(state, {'members': {'captain': {'id':'c', 'status':'live', 'depth':0}}})
        adapter = {'name':'t3', 'toml':{}, 'crew':{'kind':'cli', 'hire':{'cmd':['fake']}}}
        args = SimpleNamespace(name='eng', file=None, to='home', task=None, caller='captain')
        response = SimpleNamespace(stdout='[]', stderr='', returncode=0)
        with mock.patch.object(crew, 'repo_key', return_value='repo'), mock.patch.object(crew.subprocess, 'run', return_value=response), mock.patch.object(ade, 'resolve', side_effect=lambda x:x), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(crew._hire(self.root, state, {'harness':{'codex':{}}}, config.crew({}, {}), adapter, args), 2)
        self.assertIn('non-object JSON', err.getvalue())
        self.assertNotIn('eng', crew.read_roster(state)['members'])

    def test_stale_reservation_can_be_rehired(self):
        e = self.env()
        self.run_crew('captain', **e)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state)
            roster['members']['eng'] = {'status':'hiring', 'hired':time.time()-91, 'parent':'captain'}
            crew.write_roster(state, roster)
        self.assertEqual(json.loads(self.run_crew('roster', '--json', **e).stdout)['members']['eng']['status'], 'lost')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        self.assertEqual(crew.read_roster(state)['members']['eng']['status'], 'live')

    def test_fake_calls_stay_outside_repository(self):
        self.assertEqual(self.run_crew('captain', **self.env()).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        self.assertEqual(self.run_crew('hire', 'eng', SSTACK_CREW='1', T3CODE_THREAD_ID='captain-id', T3CODE_CLI_PATH=__import__('test_dispatch').T3_CLI).returncode, 0)
        self.assertEqual(list((REPO / 'tests/fakes').glob('calls.log*')), [])

    @unittest.skipIf(os.environ.get('CREW_NESTED_SUITE') == '1', 'suite cleanliness checked by outer run')
    def test_crew_suite_leaves_repo_clean_and_stdout_empty(self):
        import subprocess
        import sys
        def snapshot():
            result = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=all'], cwd=REPO, capture_output=True, text=True, check=True)
            return result.stdout, sorted(p.name for p in (REPO / 'tests/fakes').glob('calls.log*'))
        before = snapshot()
        result = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-p', 'test_crew_*.py'],
                                cwd=REPO, env={**os.environ, 'CREW_NESTED_SUITE':'1'}, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertEqual(snapshot(), before)
