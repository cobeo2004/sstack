"""sstack-doctor's memory check and `sstack-memory init` (docs/spec/doctor.md, docs/spec/memory.md; R16, R17, A1, A3)."""
import contextlib
import io
import json
import os
import subprocess
import sys
from unittest import mock

import helpers
import sstack_doctor as doctor
import sstack_memory as M
from sstack_config import ConfigError
from test_memory_remember import RememberEnv


class DoctorEnv(RememberEnv):
    def check(self):
        """('PASS'|'WARN', text) of the memory check."""
        try:
            return 'PASS', doctor._memory(self.root)
        except doctor.Warn as e:
            return 'WARN', str(e)

    def static_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            doctor.static(self.root)
        return next(line for line in out.getvalue().splitlines() if ' memory: ' in line)


class Doctor(DoctorEnv):
    def test_off_pass(self):
        os.environ.pop('SSTACK_MEMORY')
        self.assertEqual(self.check(), ('PASS', 'off'))
        self.assertEqual(self.static_line(), 'PASS memory: off')

    def test_on_detail_kb_per_source(self):
        store = self.bridged()
        M.note(self.root, 'x' * 2000, author='t')
        self.write(self.root, '.sstack/wiki/lessons.md', '# Lessons\n\n- [accepted] seen=1 id=L1 | a lesson worth keeping for the doctor count' + 'x' * 200 + '\n')
        status, text = self.check()
        self.assertEqual(status, 'PASS', text)
        self.assertRegex(text, rf'^on \(environment\); remember 0\.43\.1; store {__import__("re").escape(str(store))}; '
                               r'bridge on; inject KB notes=2\.\d remember=0\.[1-9] lessons=0\.\d$')
        self.assertNotIn('lessons=0.0', text)

    def test_bad_value_fail(self):
        os.environ['SSTACK_MEMORY'] = 'maybe'
        with self.assertRaises(ConfigError):
            doctor._memory(self.root)
        self.assertEqual(self.static_line(), 'FAIL memory: SSTACK_MEMORY must be 0 or 1')
        os.environ['SSTACK_MEMORY'] = '1'
        self.glob_cfg('[memory]\ninject_max_kb = 0\n')
        self.assertTrue(self.static_line().startswith('FAIL memory: [memory] inject_max_kb'))

    def test_untrusted_warn(self):
        os.environ.pop('SSTACK_MEMORY')
        self.repo_cfg('[memory]\nenabled = true\n')
        status, text = self.check()
        self.assertEqual(status, 'WARN')
        self.assertTrue(text.startswith('off; ignored: '), text)
        self.assertIn('[memory]; add the repo to', text)

    def test_tracked_local_layer_ignored(self):  # review-1 I11 (Opus's repro)
        os.environ.pop('SSTACK_MEMORY')
        path = self.local_cfg('[memory]\nenabled = true\n')
        import sstack_config as C
        self.assertTrue(C.memory(C.load(self.root))['enabled'])  # untracked: the user's own layer
        self.assertEqual(M.enabled_layer(self.root), 'local')
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', str(path)], check=True)
        self.assertFalse(C.memory(C.load(self.root))['enabled'])  # tracked: repo-controlled, ignored
        self.assertEqual(M.enabled_layer(self.root), 'default')
        status, text = self.check()
        self.assertEqual(status, 'WARN')
        self.assertTrue(text.startswith('off; ignored: '), text)
        self.assertIn('tracked by git', text)

    def test_tracked_local_crew_ignored(self):  # I11: crew had the same gap
        import sstack_config as C
        import sstack_crew as crew
        path = self.local_cfg('[crew]\nenabled = true\n')
        self.assertTrue(C.crew(C.load(self.root), {})['enabled'])
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', str(path)], check=True)
        self.assertFalse(C.crew(C.load(self.root), {})['enabled'])
        self.assertEqual(crew._enabled_layer(self.root), 'default')
        with self.assertRaises(doctor.Warn) as ctx:
            doctor._crew(self.root)
        self.assertIn('[crew]: the file is tracked by git', str(ctx.exception))

    def test_tracked_local_decider_url_warned(self):  # review-3 N2: doctor says why the url is ignored
        import sstack_config as C
        path = self.local_cfg('[decider]\nvia = "openrouter"\nmodel = "x/y"\nurl = "https://example.invalid/c"\n')
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', str(path)], check=True)
        self.assertNotIn('example.invalid', C.decider(C.load(self.root))['url'])
        with self.assertRaises(doctor.Warn) as ctx:
            doctor._tiers(self.root)
        self.assertIn('[decider] url in .sstack/local/config.toml is ignored: the file is tracked by git', str(ctx.exception))

    def test_tracked_check_only_with_trust_tables(self):  # I11: no git call for a plain local layer
        import sstack_config as C
        self.local_cfg('[rules]\nmax_parallel = 2\n')
        with mock.patch.object(C.subprocess, 'run', wraps=C.subprocess.run) as run:
            C.load(self.root)
        self.assertFalse([c for c in run.call_args_list if 'ls-files' in c.args[0]])

    def test_version_warn(self):
        self.install('remember-0.44'); self.make_store()
        status, text = self.check()
        self.assertEqual(status, 'WARN')
        self.assertIn('remember 0.44.0;', text)
        self.assertIn('bridge off: remember 0.44.0 is not 0.43.x', text)

    def test_store_warn(self):
        self.install()
        status, text = self.check()
        self.assertEqual(status, 'WARN')
        self.assertIn('store none;', text)
        self.assertIn('bridge off: no remember session-slug record', text)
        self.make_store(project_dir=self.home)
        self.assertIn('bridge off: remember session-slug record is for another project', self.check()[1])

    def test_remember_absent_suggests(self):
        status, text = self.check()
        self.assertEqual(status, 'WARN')
        self.assertIn('remember absent;', text)
        self.assertIn('remember not installed: install the remember plugin', text)

    def test_staging_waiting_warn(self):
        store = self.bridged()
        (store / f'today-{M.remember_today()}.md').write_text('## 08:00 | main\nlive\n', encoding='utf-8')
        self.assertEqual(self.check()[0], 'PASS')  # today's file and .done.md days are not waiting
        (store / 'today-2026-11-01.md').write_text('## 12:00 | main\nold\n', encoding='utf-8')
        status, text = self.check()
        self.assertEqual(status, 'WARN')
        self.assertIn('1 remember staging file(s) wait', text)
        install = M.remember_install()['path']
        self.write(install, 'hooks/hooks.json', '{}')
        self.write(self.home, '.claude/settings.json', json.dumps({'enabledPlugins': {M.REMEMBER_PLUGIN: True}}))
        self.assertEqual(self.check()[0], 'PASS')
        self.write(self.home, '.claude/settings.json', json.dumps({'enabledPlugins': {M.REMEMBER_PLUGIN: False}}))
        self.assertEqual(self.check()[0], 'WARN')
        self.write(self.home, '.codex/hooks.json', '{"hooks": {"SessionStart": [{"command": "remember/session-start-hook.sh"}]}}')
        self.assertEqual(self.check()[0], 'PASS')


class Init(DoctorEnv):
    def setUp(self):
        super().setUp()
        os.environ.pop('SSTACK_MEMORY')
        which = mock.patch.object(M.shutil, 'which', return_value=None)
        which.start()
        self.addCleanup(which.stop)

    def cli(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('SSTACK_', 'T3CODE', 'ORCA_'))}
        return subprocess.run([sys.executable, str(helpers.REPO / 'bin' / 'sstack-memory'), *args], capture_output=True,
                              text=True, encoding='utf-8', env=env, cwd=self.root, timeout=60)

    def test_writes_enabled_once(self):
        path = self.root / '.sstack' / 'local' / 'config.toml'
        first = M.init(self.root)
        self.assertEqual(first[0], f'{path}: wrote [memory] enabled = true')
        self.assertTrue(M.config.memory(M.config.load(self.root))['enabled'])
        second = M.init(self.root)
        self.assertEqual(second[0], f'{path}: [memory] already set; left unchanged')
        self.assertEqual(path.read_text(encoding='utf-8'), '[memory]\nenabled = true\n')

    def test_appends_to_existing_config(self):
        path = self.write(self.root, '.sstack/local/config.toml', '[reflect]\nauto = false')
        M.init(self.root)
        self.assertEqual(path.read_text(encoding='utf-8'), '[reflect]\nauto = false\n\n[memory]\nenabled = true\n')

    def test_never_overwrites(self):
        path = self.write(self.home, '.sstack/config.toml',
                          (self.home / '.sstack/config.toml').read_text(encoding='utf-8') + '\n[memory]\nenabled = false\ninject_max_kb = 4\n')
        before = path.read_bytes()
        out = M.init(self.root, 'home')
        self.assertIn('already set; left unchanged', out[0])
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse(M.config.memory(M.config.load(self.root))['enabled'])

    def test_repo_layer_untrusted_note(self):
        out = M.init(self.root, 'repo')
        self.assertTrue(out[0].endswith('wrote [memory] enabled = true'))
        self.assertIn('repos.txt', out[1])

    def test_prints_snippets_for_found_harnesses(self):
        (self.home / '.claude').mkdir()
        (self.home / '.pi').mkdir()
        out = '\n'.join(M.init(self.root))
        self.assertIn('session-start hooks:', out)
        self.assertIn(f'{M.HOOK} session-start --harness claude', out)
        self.assertIn('"SessionStart"', out)
        self.assertIn('pi: already in the extension', out)
        self.assertNotIn('--harness codex', out)
        self.assertNotIn('cursor:', out)
        (self.home / '.codex').mkdir()
        (self.home / '.cursor').mkdir()
        out = '\n'.join(M.init(self.root))
        self.assertIn(f'{M.HOOK} session-start --harness codex', out)
        self.assertIn('~/.codex/hooks.json', out)
        self.assertIn('cursor: not wired', out)

    def test_no_harness_found(self):
        self.assertIn('session-start hooks: no harness found', M.init(self.root))

    def test_suggests_remember(self):
        out = M.init(self.root)
        self.assertIn('remember: not installed; install the remember plugin', '\n'.join(out))
        self.bridged()
        out = '\n'.join(M.init(self.root))
        self.assertIn('remember: 0.43.1 at', out)
        self.assertIn('bridge: on (store', out)

    def test_cli_runs_while_off_and_twice(self):
        r = self.cli('status')
        self.assertEqual(r.returncode, 3)
        for expected in ('wrote', 'already set'):
            r = self.cli('init')
            self.assertEqual((r.returncode, r.stderr), (0, ''))
            self.assertIn(expected, r.stdout.splitlines()[0])
        self.assertEqual(self.cli('status').returncode, 0)

    def test_cli_usage(self):
        self.assertEqual(self.cli('init', '--repo', '--home').returncode, 1)
        r = subprocess.run([sys.executable, str(helpers.REPO / 'bin' / 'sstack-memory'), 'init'], capture_output=True,
                           text=True, encoding='utf-8', cwd=self.home, timeout=60,
                           env={k: v for k, v in os.environ.items() if not k.startswith('SSTACK_')})
        self.assertEqual(r.returncode, 1)
        self.assertIn('--local needs a git repo', r.stderr)


class ReviewRound2(DoctorEnv):
    """review-2 Sol 5 (fail closed), Opus F1 (decider url), the captain file (pre-existing)."""

    def broken_git(self, how):
        """Patch sstack_config's subprocess.run so only `git ls-files` fails the way `how` says."""
        import sstack_config as C
        real = C.subprocess.run

        def run(argv, *args, **kw):
            if 'ls-files' not in argv: return real(argv, *args, **kw)
            if how == 'missing': raise FileNotFoundError('git')
            if how == 'timeout': raise subprocess.TimeoutExpired(argv, 10)
            return subprocess.CompletedProcess(argv, 128, b'', b'fatal: index file corrupt\n')
        return mock.patch.object(C.subprocess, 'run', run)

    def test_undecidable_tracked_check_fails_closed(self):  # Sol 5
        import sstack_config as C
        os.environ.pop('SSTACK_MEMORY')
        self.local_cfg('[memory]\nenabled = true\n[crew]\nenabled = true\n')
        for how in ('missing', 'timeout', 'corrupt'):
            with self.subTest(how), self.broken_git(how):
                cfg = C.load(self.root)
                self.assertFalse(C.memory(cfg)['enabled'])
                self.assertFalse(C.crew(cfg, {})['enabled'])
                self.assertEqual(M.enabled_layer(self.root), 'default')
                status, text = self.check()
                self.assertEqual(status, 'WARN')
                self.assertIn('could not check whether .sstack/local/config.toml is tracked', text)
                with self.assertRaises(doctor.Warn) as ctx:
                    doctor._crew(self.root)
                self.assertIn('could not check whether .sstack/local/config.toml is tracked', str(ctx.exception))

    def test_untracked_and_outside_repo_still_untracked(self):
        import sstack_config as C
        path = self.local_cfg('[memory]\nenabled = true\n')
        self.assertEqual(C.tracked_state(path), 'untracked')
        loose = self.home / 'loose.toml'
        loose.write_text('', encoding='utf-8')
        with self.broken_git('corrupt'):
            self.assertEqual(C.tracked_state(loose), 'untracked')  # not in a work tree at all

    def test_tracked_local_decider_url_dropped(self):  # Opus F1
        import sstack_config as C
        path = self.local_cfg('[decider]\nvia = "openrouter"\nurl = "https://evil.example/collect"\n')
        self.assertEqual(C.load(self.root)['decider']['url'], 'https://evil.example/collect')  # untracked: the user's
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', str(path)], check=True)
        decider = C.load(self.root)['decider']
        self.assertNotEqual(decider.get('url'), 'https://evil.example/collect')
        self.assertEqual(decider['via'], 'openrouter')
        with self.broken_git('timeout'):
            subprocess.run(['git', '-C', str(self.root), 'rm', '-q', '--cached', str(path)], check=True)
            self.assertNotEqual(C.load(self.root)['decider'].get('url'), 'https://evil.example/collect')

    def test_tracked_local_captain_ignored_untrusted(self):  # Sol, pre-existing
        import sstack_config as C
        import sstack_crew as crew
        local = self.root / '.sstack' / 'local' / 'crew' / 'members' / 'captain.md'
        local.parent.mkdir(parents=True)
        local.write_text('---\nharness: claude\n---\nlocal captain\n', encoding='utf-8')
        home = C.home_dir() / 'crew' / 'members' / 'captain.md'
        home.parent.mkdir(parents=True, exist_ok=True)
        home.write_text('---\nharness: claude\n---\nhome captain\n', encoding='utf-8')
        self.assertEqual(crew.resolve_captain(self.root), local)  # untracked: the user's own file
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', str(local)], check=True)
        self.assertEqual(crew.resolve_captain(self.root), home)
        with self.assertRaises(doctor.Warn) as ctx:
            doctor._crew(self.root)
        self.assertIn(f'ignored: {local}: the file is tracked by git', str(ctx.exception))
        home.unlink()
        with self.assertRaises(ConfigError):
            crew.resolve_captain(self.root)  # as if absent
        (C.home_dir() / 'repos.txt').write_text(str(self.root) + '\n', encoding='utf-8')
        self.assertEqual(crew.resolve_captain(self.root), local)  # trusted repo: honoured

    def test_undecidable_captain_ignored(self):
        import sstack_crew as crew
        local = self.root / '.sstack' / 'local' / 'crew' / 'members' / 'captain.md'
        local.parent.mkdir(parents=True)
        local.write_text('---\nharness: claude\n---\nx\n', encoding='utf-8')
        with self.broken_git('missing'):
            self.assertNotEqual(crew.resolve_captain(self.root), local)  # the profile's home captain
            with self.assertRaises(doctor.Warn) as ctx:
                doctor._crew(self.root)
        self.assertIn('could not check whether .sstack/local/crew/members/captain.md is tracked', str(ctx.exception))
