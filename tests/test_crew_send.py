"""Messages persist delivery outcomes and can be retried."""
import json
from test_crew_cli import CrewCLITests
from test_dispatch import T3_CLI
import sstack_crew as crew


class CrewSendTests(CrewCLITests):
    def test_r8_r24_failed_message_can_be_resent(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\nBuild.\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        failed = self.run_crew('send', 'eng', 'hello', FAKE_T3_SEND_EXIT='1', **e)
        self.assertEqual(failed.returncode, 2, failed.stderr)
        messages = crew.fold(crew.state_dir(self.root))
        message = next(iter(messages.values()))
        self.assertEqual(message['status'], 'failed')
        self.assertEqual(self.run_crew('resend', message['id'], **e).returncode, 0)
        self.assertEqual(crew.find_message(crew.state_dir(self.root), message['id'])['status'], 'delivered')
        self.assertEqual(self.run_crew('resend', message['id'], **e).returncode, 1)

    def test_r25_pair_cap_escalates_and_refuses_delivery(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id',
             'T3CODE_CLI_PATH': T3_CLI, 'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.local_cfg('[crew]\nmax_pair_messages = 1\n')
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\nBuild.\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        self.assertEqual(self.run_crew('send', 'eng', 'one', **e).returncode, 0)
        r = self.run_crew('send', 'eng', 'two', **e)
        self.assertEqual(r.returncode, 6, r.stderr)
        events = crew.fold(crew.state_dir(self.root))
        escalation = next(m for m in events.values() if m['kind'] == 'escalation')
        self.assertEqual(escalation['status'], 'delivered')

    def test_r24_hook_timeout_records_failed(self):
        from unittest import mock
        import tempfile
        from pathlib import Path
        import sstack_ade as ade
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            message = {'id': 'm-timeout', 'text': 'hello'}
            with mock.patch.object(ade, 'crew_hook', side_effect=ade.HookTimeout):
                result = crew._deliver(state, {'log_max_mb': 1}, {'crew': {'kind': 'hook'}}, message,
                                       {'id': 'x', 'address': 'dispatch:x'})
            self.assertEqual(result, 2)
            import json
            events = [json.loads(line) for line in (state / 'log.jsonl').read_text().splitlines()]
            self.assertEqual(events[-1]['status'], 'failed')

    def test_r8_broadcast_has_shared_group_and_excludes_sender(self):
        e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id', 'T3CODE_CLI_PATH': T3_CLI,
             'FAKE_CALLS_LOG': str(self.home / 'calls')}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        for name in ('one', 'two'):
            self.write(self.home / '.sstack', f'crew/members/{name}.md', '---\nharness: codex\n---\n')
            self.assertEqual(self.run_crew('hire', name, **e).returncode, 0)
        self.assertEqual(self.run_crew('send', '@all', 'hello', **e).returncode, 0)
        messages = list(crew.fold(crew.state_dir(self.root)).values())
        self.assertEqual({m['to'] for m in messages}, {'one', 'two'})
        self.assertEqual(len({m['group'] for m in messages}), 1)
        self.assertTrue(messages[0]['group'])

    def test_r8_orca_member_can_message_captain(self):
        import os
        from helpers import FAKES
        e = {'SSTACK_CREW': '1', 'ORCA_AGENT_SESSION_ID': 'captain-id', 'FAKE_ORCA_IDS': '1',
             'FAKE_CALLS_LOG': str(self.home / 'calls'), 'PATH': str(FAKES) + os.pathsep + os.environ['PATH']}
        self.assertEqual(self.run_crew('captain', **e).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        self.assertEqual(self.run_crew('send', 'captain', 'hello', '--as', 'eng', **e).returncode, 0)
        self.assertIn('orca_session_id:captain-id', (self.home / 'calls').read_text())

    def test_r24_cli_timeout_records_failed(self):
        from unittest import mock
        import subprocess, tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            a = {'name': 't3', 'toml': {}, 'crew': {'kind': 'cli', 'send': {'cmd': ['fake', '{id}']}}}
            with mock.patch.object(crew.subprocess, 'run', side_effect=subprocess.TimeoutExpired('fake', 30)):
                result = crew._deliver(state, {'log_max_mb': 1}, a, {'id': 'm-x', 'text': 'hello'}, {'id': 'x'})
            self.assertEqual(result, 2)
            self.assertIn('failed', (state / 'log.jsonl').read_text())
