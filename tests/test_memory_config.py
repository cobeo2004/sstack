import tempfile
import unittest
from pathlib import Path
from unittest import mock
import helpers
import sstack_config as C


class MemoryConfig(unittest.TestCase):
    def test_defaults_and_override(self):
        self.assertEqual(C.memory({}, {}), dict(enabled=False, inject_max_kb=8, memory_max_kb=64,
                                               backfill_since='30d', backfill_remember_days=7))
        self.assertTrue(C.memory({}, {'SSTACK_MEMORY': '1'})['enabled'])
        self.assertFalse(C.memory({'memory': {'enabled': True}}, {'SSTACK_MEMORY': '0'})['enabled'])

    def test_invalid(self):
        for value in ({'enabled': 1}, {'inject_max_kb': True}, {'memory_max_kb': 0},
                      {'backfill_since': '30days'}, {'backfill_remember_days': -1}):
            with self.subTest(value=value), self.assertRaises(C.ConfigError):
                C.memory({'memory': value}, {})
        with self.assertRaises(C.ConfigError):
            C.memory({}, {'SSTACK_MEMORY': 'yes'})

    def test_repo_trust_and_local(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home, repo, local = (base / n for n in ('home', 'repo', 'local'))
            for d in (home, repo, local): d.mkdir()
            (home / 'config.toml').write_text('[memory]\nenabled = false\n')
            (repo / 'config.toml').write_text('[memory]\nenabled = true\n')
            layers = [('home', home), ('repo', repo), ('local', local)]
            with mock.patch.object(C, 'trusted', return_value=False):
                self.assertFalse(C.memory(C.load(repo, layers), {})['enabled'])
                (local / 'config.toml').write_text('[memory]\nenabled = true\n')
                self.assertTrue(C.memory(C.load(repo, layers), {})['enabled'])
            (local / 'config.toml').unlink()
            with mock.patch.object(C, 'trusted', return_value=True):
                self.assertTrue(C.memory(C.load(repo, layers), {})['enabled'])
