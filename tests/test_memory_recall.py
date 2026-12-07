import contextlib
import io
import unittest
import helpers
import sstack_memory as M


class Show(helpers.TempEnv):
    def test_newest_first_and_budget(self):
        M.note(self.root, 'first', author='a')
        M.note(self.root, 'second', author='a')
        result = M.show(self.root, max_kb=8)
        self.assertTrue(result.startswith('## sstack memory'))
        self.assertLess(result.index('second'), result.index('first'))
        M.note(self.root, 'x' * 2000)
        self.assertIn('more entries', M.show(self.root, max_kb=1))


class Recall(helpers.TempEnv):
    def test_search_and_source(self):
        M.note(self.root, 'Special phrase', author='a')
        hits = M.recall(self.root, ['SPECIAL', 'phrase'])
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0]['source'].startswith('memory:'))


class Promote(helpers.TempEnv):
    def test_preview_and_missing_note(self):
        entry = M.note(self.root, 'A decision', author='a')
        with contextlib.redirect_stdout(io.StringIO()):
            M.promote(self.root, entry, 'decision', create=True, summary='A decision', yes=False)
        self.assertFalse((self.root / '.sstack/wiki/decision.md').exists())
        with self.assertRaises(M.config.ConfigError): M.promote(self.root, 'n-00000000', 'decision')

    def test_promote_creates_page_and_stub(self):
        entry = M.note(self.root, 'A decision', author='a')
        M.promote(self.root, entry, 'decision', create=True, summary='A decision', yes=True)
        self.assertIn('A decision', (self.root / '.sstack/wiki/decision.md').read_text())
        self.assertIn('promoted to repo wiki page decision', M.scope_path(self.root, 'project').read_text())

    def test_lint_failure_restores_page_and_note(self):
        from unittest import mock
        entry = M.note(self.root, 'keep me', author='a')
        with mock.patch.object(M.wiki, 'lint', return_value=(['bad link'], [])):
            with self.assertRaises(M.config.ConfigError):
                M.promote(self.root, entry, 'decision', create=True, summary='A decision', yes=True)
        self.assertFalse((self.root / '.sstack/wiki/decision.md').exists())
        self.assertIn('keep me', M.scope_path(self.root, 'project').read_text())
