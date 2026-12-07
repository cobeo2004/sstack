"""Crew adapter capability is declared by data, not by adapter name."""
import os
import unittest
import helpers
import sstack_ade as ade


class CrewAdeTests(unittest.TestCase):
    def test_r3_capability_is_data_driven(self):
        import tempfile
        from pathlib import Path
        import sstack_config as C
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / 'home'; home.mkdir()
            (home / 'ades/crew').mkdir(parents=True)
            (home / 'ades/foo.toml').write_text('[detect]\nenv = ["FOO"]\n')
            adapter = C.ades(None, [('home', home)])[0]
            self.assertEqual(ade.crew_kind(adapter), 'none')
            (home / 'ades/crew/foo.toml').write_text('kind = "cli"\n')
            adapter = C.ades(None, [('home', home)])[0]
            self.assertEqual(ade.crew_kind(adapter), 'cli')

    def test_r5_crew_cli_uses_adapter_model_and_path(self):
        a = {'name': 'foo', 'toml': {'cli': {'path': '$FAKE_CLI'}, 'providers': {'codex': 'cx'},
             'models': {'codex': {'alias': 'actual'}}}, 'crew': {'kind': 'cli',
             'hire': {'cmd': ['{cli}', '--provider', '{provider}', '--model', '{model}', '{title}']}}}
        args = ade.crew_argv(a, 'hire', {'harness': 'codex', 'model': 'alias', 'title': 'Work'},
                             {'FAKE_CLI': '/tmp/agent'})
        self.assertEqual(args, ['/tmp/agent', '--provider', 'cx', '--model', 'actual', 'Work'])

    def test_r8_r19_r23_r28_orca_hooks(self):
        import json, tempfile
        from pathlib import Path
        from helpers import FAKES, REPO
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, PATH=str(FAKES) + os.pathsep + os.environ.get('PATH', ''),
                       FAKE_CALLS_LOG=str(Path(td) / 'calls'), FAKE_ORCA_IDS='1')
            a = {'hook_path': REPO / 'defaults/ades/orca.hook'}
            def call(cap, data):
                return ade.crew_hook(a, 'crew-' + cap, data, Path(td), env, 10)
            r = call('hire', {'name': 'eng', 'member': {'harness': 'codex', 'model': 'x'},
                              'brief': 'do work', 'title': 'work'})
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)['id'], 'ctx-1')
            self.assertEqual(call('send', {'address': 'dispatch:ctx-1', 'text': 'hello'}).returncode, 0)
            self.assertEqual(call('show', {'id': 'ctx-1'}).returncode, 0)
            self.assertEqual(call('stop', {'id': 'ctx-1'}).returncode, 0)
            self.assertEqual(call('probe', {}).returncode, 0)
            env['FAKE_ORCA_ORCH_OFF'] = '1'
            self.assertEqual(call('probe', {}).returncode, 1)
            self.assertIn('Experimental', call('probe', {}).stderr)

    def test_r21_sync_copies_and_preserves_crew_files(self):
        import contextlib, io, subprocess, tempfile
        from pathlib import Path
        import sstack_configcli as cli
        from helpers import REPO
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            old = home / 'ades' / 't3.toml'
            old.parent.mkdir()
            old.write_bytes(subprocess.check_output(['git', '-C', str(REPO), 'show', '59efb91:defaults/ades/t3.toml']))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(cli.sync(home), 0)
            self.assertNotIn('replace ades/t3.toml', out.getvalue())
            self.assertEqual(old.read_bytes(), subprocess.check_output(['git', '-C', str(REPO), 'show', '59efb91:defaults/ades/t3.toml']))
            capability = home / 'ades/crew/t3.toml'
            self.assertTrue(capability.is_file())
            capability.write_text('kind = "none"\n', encoding='utf-8')
            captain = home / 'crew/members/captain.md'
            self.assertTrue(captain.is_file())
            self.assertFalse((home / 'crew/members/example.md.sample').exists())
            captain.write_text('custom', encoding='utf-8')
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.sync(home), 0)
            self.assertEqual(captain.read_text(encoding='utf-8'), 'custom')
            self.assertEqual(capability.read_text(encoding='utf-8'), 'kind = "none"\n')

    def test_r5_send_show_and_stop_payload(self):
        from helpers import REPO
        import tomllib
        a = {'name': 't3', 'toml': tomllib.loads((REPO / 'defaults/ades/t3.toml').read_text()),
             'crew': tomllib.loads((REPO / 'defaults/ades/crew/t3.toml').read_text())}
        self.assertEqual(ade.crew_argv(a, 'send', {'id': 'thr-1'}, {'T3CODE_CLI_PATH': '/bin/t3'}),
                         ['/bin/t3', 'thread', 'send', 'thr-1', '-'])
        self.assertEqual(ade.crew_argv(a, 'show', {'id': 'thr-1'}, {'T3CODE_CLI_PATH': '/bin/t3'}),
                         ['/bin/t3', 'thread', 'show', 'thr-1', '--json'])
        self.assertEqual(ade.crew_stop_call(a, 'eng', 'thr-1')['args'], {'threadId': 'thr-1'})

    def test_r3_capability_file_obeys_layer_precedence(self):
        import tempfile
        from pathlib import Path
        import sstack_config as C
        with tempfile.TemporaryDirectory() as td:
            home, repo, local = (Path(td) / x for x in ('home', 'repo', 'local'))
            for d in (home, repo, local):
                (d / 'ades/crew').mkdir(parents=True)
            (home / 'ades/foo.toml').write_text('auto = false\n')
            for d, kind in ((home, 'hook'), (repo, 'cli'), (local, 'none')):
                (d / 'ades/crew/foo.toml').write_text(f'kind = "{kind}"\n')
            layers = [('home', home), ('repo', repo), ('local', local)]
            self.assertEqual(ade.crew_kind(C.ades(None, layers)[0]), 'none')
            (local / 'ades/crew/foo.toml').unlink()
            self.assertEqual(ade.crew_kind(C.ades(None, layers)[0]), 'cli')

    def test_r3_unknown_capability_is_not_supported(self):
        self.assertEqual(ade.crew_kind({'crew': {'kind': 'unsupported'}}), 'none')

    def test_r2_bad_crew_file_does_not_break_adapter_discovery(self):
        import tempfile
        from pathlib import Path
        import sstack_config as C
        with tempfile.TemporaryDirectory() as td:
            home = Path(td); (home / 'ades/crew').mkdir(parents=True)
            (home / 'ades/foo.toml').write_text('auto = false\n')
            (home / 'ades/crew/foo.toml').write_text('bad = [\n')
            adapters = C.ades(None, [('home', home)])
            self.assertEqual(adapters[0]['name'], 'foo')

    def test_r19_probe_explains_disabled_orchestration(self):
        import tempfile
        from pathlib import Path
        from helpers import FAKES, REPO
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, PATH=str(FAKES) + os.pathsep + os.environ.get('PATH', ''),
                       FAKE_CALLS_LOG=str(Path(td) / 'calls'), FAKE_ORCA_ORCH_OFF='1')
            result = ade.crew_hook({'hook_path': REPO / 'defaults/ades/orca.hook'}, 'crew-probe', {}, Path(td), env, 10)
            self.assertEqual(result.returncode, 1)
            self.assertIn('Settings', result.stderr)
            self.assertIn('https://orca.dev/docs/cli/orchestration', result.stderr)

    def test_r19_failed_send_explains_orchestration_setup(self):
        import tempfile
        from pathlib import Path
        from helpers import FAKES, REPO
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, PATH=str(FAKES) + os.pathsep + os.environ.get('PATH', ''),
                       FAKE_CALLS_LOG=str(Path(td) / 'calls'), FAKE_ORCA_ORCH_OFF='1')
            result = ade.crew_hook({'hook_path': REPO / 'defaults/ades/orca.hook'}, 'crew-send',
                                   {'address': 'dispatch:x', 'text': 'hello'}, Path(td), env, 10)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Settings', result.stderr)
