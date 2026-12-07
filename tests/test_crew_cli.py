"""Command gates and captain registration."""
import json
import os
import subprocess
import sys
from pathlib import Path
from helpers import TempEnv, REPO, FAKES
from test_dispatch import NO_T3
import sstack_crew as crew


class CrewCLITests(TempEnv):
    def run_crew(self, *args, **env):
        e = {**NO_T3, 'HOME': str(self.home), 'USERPROFILE': str(self.home), 'PATH': os.environ['PATH'], 'FAKE_CALLS_LOG': str(self.home / 'calls'), **env}
        return subprocess.run([sys.executable, str(REPO / 'bin/sstack-crew'), *args], cwd=self.root,
                              env=e, capture_output=True, text=True)

    def test_r2_r3_off_and_missing_ade(self):
        r = self.run_crew('status')
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(len(r.stdout.splitlines()), 1)
        self.assertIn('crew is off', r.stdout)
        r = self.run_crew('status', SSTACK_CREW='1', SSTACK_ADE='none')
        self.assertEqual(r.returncode, 5, r.stderr)

    def test_r18_init_is_idempotent(self):
        first = self.run_crew('init', '--home')
        self.assertEqual(first.returncode, 0, first.stderr)
        p = self.home / '.sstack/config.toml'
        content = p.read_bytes()
        second = self.run_crew('init', '--home')
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(p.read_bytes(), content)
        self.assertIn('keep', second.stdout)

    def test_r9_r16_captain_takeover_and_auto(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'first'}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.assertEqual(self.run_crew('captain', SSTACK_CREW='1', T3CODE_THREAD_ID='second').returncode, 1)
        self.assertEqual(self.run_crew('captain', '--takeover', SSTACK_CREW='1', T3CODE_THREAD_ID='second').returncode, 0)
        status = self.run_crew('status', '--json', SSTACK_CREW='1', T3CODE_THREAD_ID='second')
        self.assertEqual(json.loads(status.stdout)['you'], 'captain')

    def test_r29_off_allows_roster(self):
        r = self.run_crew('roster')
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_r16_auto_claims_only_without_live_captain(self):
        self.local_cfg('[crew]\nstart = "auto"\n')
        env = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'one'}
        self.assertEqual(json.loads(self.run_crew('status', '--json', **env).stdout)['you'], 'captain')
        self.assertEqual(self.run_crew('captain', **env).returncode, 0)
        other = self.run_crew('status', '--json', SSTACK_CREW='1', T3CODE_THREAD_ID='two')
        self.assertEqual(json.loads(other.stdout)['you'], 'none')

    def test_r29_off_with_live_member_prints_cleanup_note(self):
        state = crew.state_dir(self.root)
        with crew.locked(state):
            crew.write_roster(state, {'version': 1, 'members': {'eng': {'id': 'x', 'status': 'live'}}})
        result = self.run_crew('status')
        self.assertEqual(result.returncode, 3)
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn('1 live members: roster, fire and disband still work', result.stdout)

    def test_r3_roster_available_with_unsupported_ade(self):
        r = self.run_crew('roster', SSTACK_CREW='1', SSTACK_ADE='none')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('not checked', r.stdout)
