"""Crew hire starts members with their identity and enforces caps."""
import json
from helpers import REPO
from test_crew_cli import CrewCLITests
from test_dispatch import T3_CLI


class CrewHireTests(CrewCLITests):
    def test_r4_r6_r7_r17_hire_and_cap(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\nmodel: gpt-6.1-sol\n---\nBuild.\n')
        r = self.run_crew('hire', 'eng', '--task', 'Build it', **e)
        self.assertEqual(r.returncode, 0, r.stderr)
        roster = json.loads(self.run_crew('roster', '--json', **e).stdout)
        self.assertEqual(roster['members']['eng']['id'], 'thr-1')
        import sstack_crew as crew
        brief = (crew.state_dir(self.root) / 'briefs/eng.md').read_text()
        self.assertIn('report to captain', brief.lower())
        self.assertIn('Build it', brief)
        r = self.run_crew('hire', 'eng', **e)
        self.assertNotEqual(r.returncode, 0)

    def test_r7_depth_cap_escalates_to_captain(self):
        import sstack_crew as crew
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.local_cfg('[crew]\nmax_depth = 1\n')
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        for name in ('lead', 'eng'):
            self.write(self.home / '.sstack', f'crew/members/{name}.md', '---\nharness: codex\ncan_hire: true\n---\n')
        self.assertEqual(self.run_crew('hire', 'lead', **e).returncode, 0)
        result = self.run_crew('hire', 'eng', '--as', 'lead', **e)
        self.assertEqual(result.returncode, 6, result.stderr)
        escalation = next(m for m in crew.fold(crew.state_dir(self.root)).values() if m['kind'] == 'escalation')
        self.assertEqual(escalation['status'], 'delivered')

    def test_r6_orca_worker_hire(self):
        from helpers import FAKES
        e = {'SSTACK_CREW': '1', 'ORCA_AGENT_SESSION_ID': 'captain-id',
             'FAKE_ORCA_IDS': '1', 'FAKE_CALLS_LOG': str(self.home / 'calls'),
             'PATH': str(FAKES) + __import__('os').pathsep + __import__('os').environ['PATH']}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\nBuild.\n')
        r = self.run_crew('hire', 'eng', **e)
        self.assertEqual(r.returncode, 0, r.stderr)
        roster = json.loads(self.run_crew('roster', '--json', **e).stdout)
        self.assertEqual(roster['members']['eng']['id'], 'ctx-1')

    def test_r6_missing_executable_is_ade_failure(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': str(self.home / 'missing-t3')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        r = self.run_crew('hire', 'eng', **e)
        self.assertEqual(r.returncode, 2, r.stderr)

class CrewBriefTests(__import__("helpers").TempEnv):
    run_crew = CrewCLITests.run_crew
    def setUp(self):
        super().setUp()
        self.e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
                  'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **self.e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\nBuild.\n')
        self.assertEqual(self.run_crew('hire', 'eng', **self.e).returncode, 0)
        import sstack_crew as crew
        self.brief = (crew.state_dir(self.root) / 'briefs/eng.md').read_text(encoding='utf-8')

    def test_r10_member_reports_to_parent(self):
        self.assertIn('sstack-crew send captain', self.brief)

    def test_r11_direct_messages_are_logged_to_captain(self):
        self.assertIn('When the user writes directly, log it', self.brief)
        self.assertIn('--as eng', self.brief)

    def test_r12_dispatch_children_are_not_crew(self):
        self.assertIn('Dispatch your own children through sstack as usual', self.brief)

    def test_r17_member_knows_identity_and_depth(self):
        self.assertIn('Name: eng;', self.brief)
        self.assertIn('parent: captain; depth: 1', self.brief)

    def test_r14_hire_keeps_repo_clean(self):
        import subprocess
        subprocess.run(['git', '-C', str(self.root), 'commit', '--allow-empty', '-qm', 'initial'], check=True)
        self.assertEqual(subprocess.check_output(['git', '-C', str(self.root), 'status', '--porcelain'], text=True), '')


class CrewSkillHireTests(__import__("helpers").TempEnv):
    run_crew = CrewCLITests.run_crew

    def test_r4_member_skill_reaches_launch_brief(self):
        import sstack_crew as crew
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id', 'T3CODE_CLI_PATH': T3_CLI,
             'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\nskill: work\n---\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        brief = (crew.state_dir(self.root) / 'briefs/eng.md').read_text(encoding='utf-8')
        self.assertIn(str(REPO / 'skills' / 'work' / 'SKILL.md'), brief)
