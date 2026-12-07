"""Regressions in Captain registration and roster safety."""
import json
from helpers import TempEnv, REPO
import test_crew_cli
from test_dispatch import T3_CLI
import sstack_crew as crew


class CaptainFixes(TempEnv):
    run_crew = test_crew_cli.CrewCLITests.run_crew

    def env(self, identity='captain-id', **extra):
        return {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': identity,
                'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls'), **extra}

    def test_manual_skill_claims_vacancy_and_checks_roster(self):
        skill = (REPO / 'skills/crew/SKILL.md').read_text()
        self.assertIn('user invoked `/crew`', skill)
        self.assertIn('live Captain', skill)
        self.assertIn('sstack-crew roster', skill)
        self.assertIn('printed persona', skill)

    def test_rehire_ancestor_rejected_and_disband_handles_cycles(self):
        e = self.env()
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        for name in ('lead', 'dev'):
            self.write(self.home / '.sstack', f'crew/members/{name}.md', '---\nharness: codex\ncan_hire: true\n---\n')
        self.assertEqual(self.run_crew('hire', 'lead', **e).returncode, 0)
        self.assertEqual(self.run_crew('hire', 'dev', '--as', 'lead', **e).returncode, 0)
        self.run_crew('roster', FAKE_T3_GONE='thr-1', **e)
        result = self.run_crew('hire', 'lead', '--as', 'dev', **e)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn('cycle', result.stderr.lower())
        self.assertEqual(self.run_crew('hire', 'lead', '--as', 'lead', **e).returncode, 1)
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state)
            roster['members']['lead']['parent'] = 'dev'
            crew.write_roster(state, roster)
        result = self.run_crew('disband', **e)
        self.assertEqual(result.returncode, 4, result.stderr)
        self.assertEqual({c['member'] for c in json.loads(result.stdout)['calls']}, {'lead', 'dev'})
        self.assertFalse((state / 'roster.json').exists())

    def test_lost_captain_can_be_replaced_after_roster_refresh(self):
        self.local_cfg('[crew]\nstart = "auto"\n')
        self.assertEqual(self.run_crew('captain', **self.env()).returncode, 0)
        other = self.env('other', FAKE_T3_GONE='captain-id')
        self.assertEqual(json.loads(self.run_crew('roster', '--json', **other).stdout)['members']['captain']['status'], 'lost')
        self.assertEqual(json.loads(self.run_crew('status', '--json', **other).stdout)['you'], 'captain')
        self.assertEqual(self.run_crew('captain', **other).returncode, 0)

    def test_captain_self_is_not_checked(self):
        e = self.env(FAKE_T3_GONE='captain-id')
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.assertEqual(json.loads(self.run_crew('roster', '--json', **e).stdout)['members']['captain']['status'], 'live')

    def test_captain_prints_local_persona_and_records_path(self):
        self.write(self.root, '.sstack/local/crew/members/captain.md', '---\ncan_hire: true\n---\nLOCAL CAPTAIN PERSONA\n')
        result = self.run_crew('captain', **self.env())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('LOCAL CAPTAIN PERSONA', result.stdout)
        roster = crew.read_roster(crew.state_dir(self.root))
        self.assertEqual(roster['members']['captain']['file'], str(self.root / '.sstack/local/crew/members/captain.md'))

    def test_captain_repo_persona_requires_trust(self):
        self.write(self.home / '.sstack', 'crew/members/captain.md', '---\n---\nHOME PERSONA\n')
        self.write(self.root, '.sstack/crew/members/captain.md', '---\n---\nREPO PERSONA\n')
        result = self.run_crew('captain', **self.env())
        self.assertIn('HOME PERSONA', result.stdout)
        self.write(self.home / '.sstack', 'repos.txt', str(self.root.resolve()) + '\n')
        result = self.run_crew('captain', **self.env())
        self.assertIn('REPO PERSONA', result.stdout)
