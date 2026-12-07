"""Liveness and crew removal."""
import json
from test_crew_cli import CrewCLITests
from test_dispatch import T3_CLI


class CrewRosterTests(CrewCLITests):
    def test_r23_r28_r29_lost_and_fire_payload(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\nBuild.\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        r = self.run_crew('roster', '--json', FAKE_T3_GONE='thr-1', **e)
        self.assertEqual(json.loads(r.stdout)['members']['eng']['status'], 'lost')
        self.assertEqual(self.run_crew('send', 'eng', 'hi', **e).returncode, 7)
        r = self.run_crew('fire', 'eng', **e)
        self.assertEqual(r.returncode, 4, r.stderr)
        self.assertEqual(json.loads(r.stdout)['calls'][0]['args'], {'threadId': 'thr-1'})

    def test_r28_fire_subtree_is_children_first(self):
        import sstack_crew as crew
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id', 'T3CODE_CLI_PATH': T3_CLI,
             'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state)
            roster['members']['lead'] = {'id': 'thr-1', 'status': 'live', 'parent': 'captain'}
            roster['members']['eng'] = {'id': 'thr-2', 'status': 'live', 'parent': 'lead'}
            crew.write_roster(state, roster)
        result = self.run_crew('fire', 'lead', **e)
        self.assertEqual(result.returncode, 4, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([c['member'] for c in payload['calls']], ['eng', 'lead'])
        self.assertEqual(set(crew.read_roster(state)['members']), {'captain'})

    def test_r29_disband_works_when_disabled(self):
        import sstack_crew as crew
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id', 'T3CODE_CLI_PATH': T3_CLI,
             'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        e['SSTACK_CREW'] = '0'
        result = self.run_crew('disband', **e)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((crew.state_dir(self.root) / 'roster.json').exists())

    def test_r23_rehire_recovers_last_messages_for_member(self):
        import sstack_crew as crew
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id', 'T3CODE_CLI_PATH': T3_CLI,
             'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state); roster['members']['eng']['status'] = 'lost'
            crew.write_roster(state, roster)
            crew.append(state, {'event': 'message', 'id': 'old', 'from': 'eng', 'to': 'captain',
                                'text': 'recover this'}, 1)
            for n in range(25):
                crew.append(state, {'event': 'message', 'id': f'other-{n}', 'from': 'other',
                                    'to': 'captain', 'text': 'unrelated'}, 1)
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        self.assertIn('recover this', (state / 'briefs/eng.md').read_text())
