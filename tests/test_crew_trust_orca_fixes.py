import os
import shlex
import subprocess
from pathlib import Path
from unittest import mock

from helpers import TempEnv, FAKES
from test_crew_cli import CrewCLITests
import sstack_config as config
import sstack_crew as crew
import sstack_doctor as doctor


class CrewTrustOrcaFixes(TempEnv):
    run_crew = CrewCLITests.run_crew

    def test_doctor_and_init_do_not_consume_orca_mail(self):
        mailbox = self.home / 'mailbox'
        mailbox.write_text('important report')
        env = {'SSTACK_CREW': '1', 'ORCA_AGENT_SESSION_ID': 'captain',
               'FAKE_ORCA_MAILBOX': str(mailbox), 'FAKE_CALLS_LOG': str(self.home / 'calls'),
               'PATH': str(FAKES) + os.pathsep + os.environ['PATH']}
        with mock.patch.dict(os.environ, env):
            doctor._crew(self.root)
        self.assertEqual(mailbox.read_text(), 'important report')
        self.assertEqual(self.run_crew('init', '--home', **env).returncode, 0)
        self.assertEqual(mailbox.read_text(), 'important report')
        subprocess.run([str(FAKES / ('orca.cmd' if os.name == 'nt' else 'orca')), 'orchestration', 'check', '--json'],
                       env={**os.environ, **env}, check=True, capture_output=True)
        self.assertEqual(mailbox.read_text(), '')

    def test_untrusted_table_and_members_ignored_and_warned(self):
        self.repo_cfg('[crew]\nstart = "auto"\nmax_depth = 99\nmax_live = 99\nmax_pair_messages = 99\nlog_max_mb = 99\n')
        repo_file = self.write(self.root, '.sstack/crew/members/eng.md', 'bad')
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\nhome')
        self.write(self.root, '.sstack/crew/members/captain.md', '---\n---\nuntrusted captain')
        opts = config.crew(config.load(self.root), {})
        self.assertEqual((opts['start'], opts['max_depth'], opts['max_live'], opts['max_pair_messages'], opts['log_max_mb']), ('manual', 3, 8, 30, 10))
        self.assertIn(str(self.home), str(crew.resolve_member(self.root, 'eng')))
        self.assertIn(str(self.home), str(crew.resolve_captain(self.root)))
        with mock.patch.dict(os.environ, {'SSTACK_CREW': '0'}):
            with self.assertRaises(doctor.Warn) as cm:
                doctor._crew(self.root)
        self.assertIn(str(repo_file), str(cm.exception))
        self.assertIn('[crew]', str(cm.exception))

    def test_hire_file_refuses_trusted_repo_shadow(self):
        with mock.patch.object(config, 'trusted', return_value=True):
            self.write(self.root, '.sstack/crew/members/eng.md', '---\nharness: codex\n---\nrepo')
            source = self.write(self.root, 'mine.md', '---\nharness: codex\n---\nmine')
            from types import SimpleNamespace
            args = SimpleNamespace(name='eng', file=str(source), to='home')
            with self.assertRaises(config.ConfigError) as cm:
                crew._hire(self.root, self.root / 'state', {}, {}, {}, args)
            self.assertIn(str(self.root / '.sstack/crew/members/eng.md'), str(cm.exception))
            self.assertFalse((self.home / '.sstack/crew/members/eng.md').exists())

    def test_orca_hire_and_send_use_safe_argv_and_brief_path(self):
        calls = self.home / 'calls'
        env = {'SSTACK_CREW': '1', 'ORCA_AGENT_SESSION_ID': 'captain', 'FAKE_ORCA_IDS': '1',
               'FAKE_CALLS_LOG': str(calls), 'PATH': str(FAKES) + os.pathsep + os.environ['PATH']}
        self.assertEqual(self.run_crew('captain', **env).returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/eng.md', '---\nharness: codex\n---\n' + 'x' * 40000)
        hire = self.run_crew('hire', 'eng', **env)
        self.assertEqual(hire.returncode, 0, hire.stderr)
        send = self.run_crew('send', 'eng', '- done', **env)
        self.assertEqual(send.returncode, 0, send.stderr)
        lines = [shlex.split(line) for line in calls.read_text().splitlines()]
        start = next(line for line in lines if 'worker-start' in line)
        message = next(line for line in lines if 'send' in line)
        spec = next(arg for arg in start if arg.startswith('--spec='))
        self.assertIn(str(crew.state_dir(self.root) / 'briefs/eng.md'), spec)
        self.assertLess(len(spec), 1000)
        self.assertIn('--body=- done', message)
