"""sstack-hook session-start: the memory injection per harness (docs/spec/hooks.md, docs/spec/memory.md)."""
import json
import os
import subprocess
import sys
import unittest

import helpers
import sstack_memory as M
from test_memory_remember import RememberEnv

HOOK = helpers.REPO / 'bin' / 'sstack-hook'
PAYLOADS = helpers.FIXTURES / 'payloads'
HARNESSES = ('claude', 'codex', 'cursor', 'pi')
REMEMBER_ORDER = ('identity-marker', 'core-marker', 'today-marker', 'now-marker', 'recent-marker', 'archive-marker')


class HookEnv(RememberEnv):
    def start(self, harness, memory='1', stdin=None, extra_env=None, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(('T3CODE', 'SSTACK_', 'ORCA_', 'REMEMBER_'))}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), PYTHONDONTWRITEBYTECODE='1')
        if memory is not None: env['SSTACK_MEMORY'] = memory
        env.update(extra_env or {})
        if stdin is None:
            stdin = (PAYLOADS / f'hook-{harness}-session-start.json').read_text(encoding='utf-8')
            stdin = stdin.replace('/repo', json.dumps(str(self.root))[1:-1])
        return subprocess.run([sys.executable, str(HOOK), 'session-start', '--harness', harness], input=stdin,
                              capture_output=True, text=True, encoding='utf-8', env=env, cwd=cwd or self.root, timeout=60)

    def context(self, harness, **kw):
        r = self.start(harness, **kw)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        if harness == 'cursor' and r.stdout:
            return json.loads(r.stdout)['additional_context']
        return r.stdout

    def bridged_with_today(self):
        store = self.bridged()
        (store / f'today-{M.remember_today()}.md').write_text('## 08:00 | main\ntoday-marker\n', encoding='utf-8')
        return store


class SessionStart(HookEnv):
    def test_claude_codex_notes_only(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        M.note(self.root, 'global-note-marker', scope='global', author='t')
        for harness in ('claude', 'codex'):
            with self.subTest(harness):
                out = self.context(harness)
                self.assertTrue(out.startswith('## sstack memory\n'))
                self.assertIn('project-note-marker', out)
                self.assertIn('global-note-marker', out)
                for marker in REMEMBER_ORDER:
                    self.assertNotIn(marker, out)  # remember loads itself on Claude/Codex

    def test_pi_includes_remember_files_in_order(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        out = self.context('pi')
        positions = [out.index(m) for m in ('project-note-marker',) + REMEMBER_ORDER]
        self.assertEqual(positions, sorted(positions))
        self.assertNotIn('done-marker', out)  # a .done.md day is never loaded

    def test_cursor_json_additional_context(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        r = self.start('cursor')
        data = json.loads(r.stdout)
        self.assertEqual(set(data), {'additional_context'})
        self.assertIn('project-note-marker', data['additional_context'])
        self.assertIn('identity-marker', data['additional_context'])

    def test_remember_files_need_the_bridge(self):
        self.make_store()  # no remember install: bridge off
        M.note(self.root, 'project-note-marker', author='t')
        out = self.context('pi')
        self.assertIn('project-note-marker', out)
        self.assertNotIn('identity-marker', out)

    @unittest.skipUnless(helpers.can_symlink(), helpers.NO_SYMLINK)
    def test_refuses_symlinked_and_tracked(self):
        store = self.bridged_with_today()
        (store / 'now.md').unlink()
        (self.root / 'elsewhere.md').write_text('now-marker via symlink\n', encoding='utf-8')
        (store / 'now.md').symlink_to(self.root / 'elsewhere.md')
        subprocess.run(['git', '-C', str(self.root), 'add', '-f', '.remember/identity.md'], check=True)
        out = self.context('pi')
        self.assertNotIn('now-marker', out)
        self.assertNotIn('identity-marker', out)
        self.assertIn('core-marker', out)

    def test_within_budget(self):
        self.bridged_with_today()
        self.write(self.home, '.sstack/config.toml',
                   (self.home / '.sstack/config.toml').read_text(encoding='utf-8') + '\n[memory]\ninject_max_kb = 1\n')
        for i in range(30):
            M.note(self.root, f'note {i} ' + 'x' * 100, author='t')
        for harness in HARNESSES:
            with self.subTest(harness):
                out = self.context(harness)
                self.assertLessEqual(len(out.encode('utf-8')), 1024)
                self.assertIn('more entries: sstack-memory recall', out)
                self.assertIn('note 29 ', out)  # newest first

    def test_never_nonzero(self):
        M.note(self.root, 'project-note-marker', author='t')
        for name, env, stdin in (('bad env', {'SSTACK_MEMORY': 'maybe'}, None), ('not json', {}, 'not json'),
                                 ('a list', {}, '[]')):
            for harness in HARNESSES:
                with self.subTest(name, harness=harness):
                    r = self.start(harness, stdin=stdin, extra_env=env)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        for harness in HARNESSES:  # an empty payload falls back to the hook's cwd
            with self.subTest('empty', harness=harness):
                self.assertEqual(self.start(harness, stdin='').returncode, 0)

    def test_bad_config_prints_nothing(self):
        M.note(self.root, 'project-note-marker', author='t')
        self.write(self.root, '.sstack/config.toml', '[memory]\ninject_max_kb = "x"\n')
        self.write(self.home, '.sstack/repos.txt', f'{self.root}\n')
        for harness in HARNESSES:
            r = self.start(harness)
            self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))

    def test_bridge_child_prints_nothing(self):
        M.note(self.root, 'project-note-marker', author='t')
        r = self.start('pi', extra_env={'SSTACK_MEMORY_BRIDGE': '1'})
        self.assertEqual((r.returncode, r.stdout), (0, ''))

    def test_no_notes_prints_nothing(self):
        for harness in HARNESSES:
            self.assertEqual(self.context(harness), '')

    def test_no_wiki_in_injection(self):
        M.note(self.root, 'project-note-marker', author='t')
        self.write(self.root, '.sstack/wiki/topic.md', '---\nsummary: s\npaths: \nupdated: \n---\n\n# topic\n\nwiki-marker\n')
        self.write(self.root, '.sstack/wiki/lessons.md', '# Lessons\n\n- L1 [accepted] lesson-marker\n')
        out = self.context('pi')
        self.assertIn('project-note-marker', out)
        self.assertNotIn('wiki-marker', out)
        self.assertNotIn('lesson-marker', out)

    def test_outside_a_repo_shows_global(self):
        M.note(None, 'global-note-marker', scope='global', author='t')
        M.note(self.root, 'project-note-marker', author='t')
        for harness in HARNESSES:
            with self.subTest(harness):
                out = self.context(harness, stdin='{}', cwd=self.home)
                self.assertIn('global-note-marker', out)
                self.assertNotIn('project-note-marker', out)


class MemoryOff(HookEnv):
    def test_every_harness_silent_when_off(self):
        self.bridged_with_today()
        M.note(self.root, 'project-note-marker', author='t')
        for memory in ('0', None):  # SSTACK_MEMORY=0, and the default config
            for harness in HARNESSES:
                with self.subTest(memory=memory, harness=harness):
                    r = self.start(harness, memory=memory)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, '', ''))
        self.assertEqual(sorted(p.name for p in (self.root / '.remember').iterdir()),
                         sorted(p.name for p in (helpers.FIXTURES / 'memory/store/.remember').iterdir())
                         + [f'today-{M.remember_today()}.md'])


if __name__ == '__main__':
    unittest.main()
