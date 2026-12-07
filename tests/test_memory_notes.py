import contextlib
import io
import os
import unittest
from unittest import mock
import helpers
import sstack_memory as M


class Status(helpers.TempEnv):
    def test_off_and_enabled_status(self):
        with mock.patch.dict(os.environ, {'SSTACK_MEMORY': '0'}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(M.main(['status']), 3)
        self.assertIn('[memory] enabled', out.getvalue())
        with mock.patch.dict(os.environ, {'SSTACK_MEMORY': '1'}), mock.patch.object(M.config, 'git_root', return_value=self.root), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(M.main(['status', '--json']), 0)
        self.assertIn('"enabled": true', out.getvalue())


class Notes(helpers.TempEnv):
    def test_verbatim_replace_and_invalid_scope(self):
        M.note(self.root, 'hello\nworld', author='test')
        path = M.scope_path(self.root, 'project')
        self.assertIn('hello\nworld', path.read_text())
        M.note(self.root, 'replacement', replace=True, author='test')
        self.assertNotIn('hello', path.read_text())
        self.assertTrue(list(path.with_suffix('.archive').glob('replaced-*.md')))
        with self.assertRaises(M.config.ConfigError): M.note(self.root, 'x', scope='member:../bad')
        with self.assertRaises(M.config.ConfigError): M.note(self.root, '## 09:05 | branch')


class Archive(helpers.TempEnv):
    def test_oldest_archived(self):
        M.note(self.root, 'a' * 600, max_kb=1)
        M.note(self.root, 'b' * 600, max_kb=1)
        path = M.scope_path(self.root, 'project')
        self.assertIn('b' * 600, path.read_text())
        self.assertIn('a' * 600, next(path.with_suffix('.archive').glob('*.md')).read_text())


class AtomicWrite(helpers.TempEnv):
    def test_failure_preserves_target(self):
        path = self.root / 'target'; path.write_text('old')
        with mock.patch('os.replace', side_effect=OSError('failure')):
            with self.assertRaises(OSError): M._atomic_write(path, 'new')
        self.assertEqual(path.read_text(), 'old')
        self.assertFalse(list(self.root.glob('*.tmp')))
