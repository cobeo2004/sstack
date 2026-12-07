import io
import json
import os
import runpy
import sys
import time
from unittest import mock
from pathlib import Path

from helpers import TempEnv, REPO, FAKES
import test_crew_cli
import test_crew_captain_fixes
import sstack_crew as crew
import sstack_doctor as doctor
import sstack_config as config


class FixRoundTwo(TempEnv):
    run_crew = test_crew_cli.CrewCLITests.run_crew
    env = test_crew_captain_fixes.CaptainFixes.env

    def member(self, name):
        return self.write(self.home / '.sstack', f'crew/members/{name}.md', '---\nharness: codex\ncan_hire: true\n---\nbody\n')

    def test_torn_utf8_send_and_doctor(self):
        e = self.env()
        self.run_crew('captain', **e)
        self.member('eng')
        self.run_crew('hire', 'eng', **e)
        state = crew.state_dir(self.root)
        (state / 'log.jsonl').write_bytes(b'{"event":"message","text":"\xf0\x9f')
        result = self.run_crew('send', 'eng', 'hello', **e)
        self.assertEqual(result.returncode, 0, result.stderr)
        with mock.patch.dict(os.environ, e):
            with self.assertRaises(doctor.Warn) as cm:
                doctor._crew(self.root)
        self.assertIn('1 invalid log line', str(cm.exception))

    def test_reparent_depth_cap_and_lost_hint(self):
        e = self.env()
        self.run_crew('captain', **e)
        for n in ('lead', 'dev', 'peer', 'extra'):
            self.member(n)
        self.assertEqual(self.run_crew('hire', 'lead', **e).returncode, 0)
        self.assertEqual(self.run_crew('hire', 'dev', '--as', 'lead', **e).returncode, 0)
        self.assertEqual(self.run_crew('hire', 'peer', **e).returncode, 0)
        self.run_crew('roster', FAKE_T3_GONE='thr-1', **e)
        lost = self.run_crew('send', 'lead', 'hi', **e)
        self.assertIn('sstack-crew hire lead', lost.stderr)
        self.assertEqual(self.run_crew('hire', 'lead', '--as', 'peer', **e).returncode, 0)
        roster = crew.read_roster(crew.state_dir(self.root))
        self.assertEqual(roster['members']['dev']['depth'], 3)
        result = self.run_crew('hire', 'extra', '--as', 'dev', **e)
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)

    def test_reparent_refuses_subtree_over_cap(self):
        e = self.env()
        self.run_crew('captain', **e)
        for n in ('lead', 'dev', 'deep', 'peer'):
            self.member(n)
        for args in [('lead',), ('dev', '--as', 'lead'), ('deep', '--as', 'dev'), ('peer',)]:
            self.assertEqual(self.run_crew('hire', *args, **e).returncode, 0)
        self.run_crew('roster', FAKE_T3_GONE='thr-1', **e)
        result = self.run_crew('hire', 'lead', '--as', 'peer', **e)
        self.assertEqual(result.returncode, 6, result.stdout + result.stderr)
        self.assertEqual(crew.read_roster(crew.state_dir(self.root))['members']['lead']['parent'], 'captain')

    def test_orca_captain_inbox_and_liveness(self):
        e = {'SSTACK_CREW': '1', 'ORCA_AGENT_SESSION_ID': 'sess-cap', 'FAKE_ORCA_IDS': '1', 'FAKE_CALLS_LOG': str(self.home / 'calls'), 'PATH': str(FAKES) + os.pathsep + os.environ['PATH']}
        result = self.run_crew('captain', **e)
        self.assertIn('check --wait', result.stdout)
        self.member('eng')
        self.assertEqual(self.run_crew('hire', 'eng', **e).returncode, 0)
        e.update(ORCA_AGENT_SESSION_ID='sess-eng', FAKE_ORCA_GONE='sess-cap')
        result = self.run_crew('roster', '--json', **e)
        self.assertEqual(json.loads(result.stdout)['members']['captain']['status'], 'live')
        self.assertEqual(self.run_crew('send', 'captain', 'done', '--as', 'eng', **e).returncode, 0)
        self.assertIn('Crew note:', self.run_crew('captain', '--takeover', **self.env()).stdout)

    def test_reservation_has_margin(self):
        roster = {'members': {'eng': {'status': 'hiring', 'hired': time.time() - 70}}}
        self.assertFalse(crew.expire_hires(roster))
        roster['members']['eng']['hired'] -= 21
        self.assertTrue(crew.expire_hires(roster))

    def test_file_not_copied_on_identity_or_cap_refusal(self):
        e = self.env()
        self.run_crew('captain', **e)
        source = self.write(self.root, 'candidate.md', '---\nharness: codex\n---\nbody')
        dest = self.home / '.sstack/crew/members/eng.md'
        r = self.run_crew('hire', 'eng', '--file', str(source), '--as', 'nobody', **e)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(dest.exists())
        self.member('other')
        self.assertEqual(self.run_crew('hire', 'other', **e).returncode, 0)
        self.local_cfg('[crew]\nmax_live = 1\n')
        r = self.run_crew('hire', 'eng', '--file', str(source), **e)
        self.assertEqual(r.returncode, 6, r.stderr)
        self.assertFalse(dest.exists())

    def test_corrupt_roster_is_named_and_doctor_fails(self):
        state = crew.state_dir(self.root)
        state.mkdir(parents=True)
        (state / 'roster.json').write_text('{bad')
        r = self.run_crew('status', **self.env())
        self.assertEqual(r.returncode, 1)
        self.assertIn('roster.json', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        with mock.patch.dict(os.environ, self.env()):
            with self.assertRaises(config.ConfigError) as cm:
                doctor._crew(self.root)
        self.assertIn('roster.json', str(cm.exception))

    def run_hook_as_windows(self, cap, payload, stdout=''):
        hook = str(REPO / 'defaults/ades/orca.hook')
        done = mock.Mock(returncode=0, stdout=stdout, stderr='')
        with mock.patch.object(sys, 'argv', [hook, cap]), \
             mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(payload))), \
             mock.patch.dict(os.environ, {'SSTACK_HOOK_STATE': str(self.root)}), \
             mock.patch.object(sys, 'platform', 'win32'), \
             mock.patch('shutil.which', return_value='C:/bin/orca.cmd'), \
             mock.patch('subprocess.run', return_value=done) as run, \
             mock.patch('sys.stderr', new_callable=io.StringIO) as err, \
             mock.patch('sys.stdout', new_callable=io.StringIO):
            try:
                runpy.run_path(hook, run_name='__main__')
                code = 0
            except SystemExit as exc:
                code = exc.code
        return code, run, err.getvalue()

    def test_windows_cmd_send_uses_message_file(self):
        for text in ('x" & calc', 'coverage at 95%', 'Fixed it!', 'Done: tests pass.\nNext: docs', 'a|b<c>d^e'):
            with self.subTest(text=text):
                code, run, _ = self.run_hook_as_windows('crew-send', {'address': 'dispatch:x', 'text': text})
                self.assertEqual(code, 0)
                argv = run.call_args.args[0]
                body = next(a for a in argv if a.startswith('--body='))[len('--body='):]
                self.assertFalse(any(c in body for c in '"&|<>^%!\r\n'), body)
                path = Path(body.split('read ', 1)[1])
                self.assertEqual(path.read_text(encoding='utf-8'), text)
        code, run, _ = self.run_hook_as_windows('crew-send', {'address': 'dispatch:x', 'text': 'plain status ok'})
        self.assertIn('--body=plain status ok', run.call_args.args[0])

    def test_windows_cmd_delegate_title_sanitized_and_guard_backstop(self):
        ok = json.dumps({'ok': True, 'result': {'dispatchId': 'd1'}})
        payload = {'member': 'codex/default', 'brief': str(self.root / 'b.md'), 'report': str(self.root / 'r.md'),
                   'title': 'fix login & logout 100%!'}
        code, run, _ = self.run_hook_as_windows('delegate', payload, stdout=ok)
        self.assertEqual(code, 0)
        self.assertIn('--task-title=fix login   logout 100  ', run.call_args.args[0])
        code, run, err = self.run_hook_as_windows('delegate', {**payload, 'brief': str(self.root / 'a&b.md')}, stdout=ok)
        self.assertEqual(code, 2)
        self.assertIn('Unsafe text', err)
        run.assert_not_called()

    def test_crew_batch_command_rejects_shell_metacharacters(self):
        import sstack_ade as ade
        with mock.patch.object(ade, 'resolve', side_effect=lambda argv: argv), mock.patch.object(os, 'name', 'nt'):
            self.assertEqual(crew._crew_command(['agent.cmd', 'safe-id']), ['agent.cmd', 'safe-id'])
            with self.assertRaisesRegex(OSError, 'Unsafe argument'):
                crew._crew_command(['agent.cmd', 'id & calc'])
            self.assertEqual(crew._crew_command(['agent.exe', 'id & calc']), ['agent.exe', 'id & calc'])

    def test_resend_ignores_log_line_without_id_and_hire_shows_cli_stderr(self):
        e = self.env()
        self.run_crew('captain', **e)
        state = crew.state_dir(self.root)
        with open(state / 'log.jsonl', 'a', encoding='utf-8') as f:
            f.write('{"event":"message"}\n')
        r = self.run_crew('resend', 'm-x', '--as', 'captain', **e)
        self.assertNotIn('Traceback', r.stderr)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn('unknown', r.stderr)
        cli = self.write(self.root, 'boom-t3', '#!/usr/bin/env python3\nimport sys\nprint("boom", file=sys.stderr)\nsys.exit(1)\n')
        cli.chmod(0o755)
        if os.name == 'nt':
            cli = self.write(self.root, 'boom-t3.cmd', f'@"{sys.executable}" "%~dp0boom-t3" %*\r\n')
        self.member('lead')
        r = self.run_crew('hire', 'lead', **{**e, 'T3CODE_CLI_PATH': str(cli)})
        self.assertEqual(r.returncode, 2)
        self.assertIn('boom', r.stderr)

    def test_failed_reparent_rollback_keeps_depth_cap(self):
        # A hire under a member whose ancestor is mid re-parent must wait: otherwise a failed
        # launch rolls the ancestor back and leaves the new member past max_depth.
        from types import SimpleNamespace as N
        import sstack_ade as ade
        state = self.root / 'state'; file = self.root / 'member.md'
        file.write_text('---\nharness: codex\ncan_hire: true\n---\n', encoding='utf-8')
        members = {n: dict(id=n, parent=p, depth=d, status=s, file=str(file)) for n, p, d, s in [
            ('captain', None, 0, 'live'), ('peer', 'captain', 1, 'live'),
            ('lead', 'peer', 2, 'lost'), ('dev', 'lead', 3, 'live')]}
        with crew.locked(state):
            crew.write_roster(state, {'members': members})
        adapter = {'name': 't3', 'toml': {}, 'crew': {'kind': 'cli', 'hire': {'cmd': ['fake', '{title}']}}}
        options = dict(max_depth=3, max_live=8, log_max_mb=10)
        inner = {}

        def hire(name, parent):
            return crew._hire(self.root, state, {'harness': {'codex': {}}}, options, adapter,
                              N(name=name, caller=parent, file=None, to='home', task=None))

        def launch(argv, **kw):
            if argv[-1] == 'lead':
                with self.assertRaises(config.ConfigError) as cm:
                    hire('extra', 'dev')
                inner['error'] = str(cm.exception)
                return N(stdout='{}', stderr='launch failed', returncode=1)
            return N(stdout='{"id":"extra-id"}', stderr='', returncode=0)

        with mock.patch.object(crew, 'repo_key', return_value='repo'), \
             mock.patch.object(crew, 'resolve_member', return_value=file), \
             mock.patch.object(crew.subprocess, 'run', side_effect=launch), \
             mock.patch.object(ade, 'resolve', side_effect=lambda argv: argv), \
             mock.patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(hire('lead', 'captain'), 2)
        self.assertIn('ancestor is being hired', inner['error'])
        roster = crew.read_roster(state)['members']
        self.assertNotIn('extra', roster)
        self.assertEqual(roster['lead']['parent'], 'peer')
        self.assertEqual(roster['dev']['depth'], 3)
