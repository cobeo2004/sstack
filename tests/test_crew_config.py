"""Crew configuration, precedence and repository trust."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # adds lib to sys.path
import sstack_config as C


class CrewConfigTests(unittest.TestCase):
    def test_r1_defaults_and_environment(self):
        self.assertEqual(C.crew({}, {}), dict(enabled=False, start='manual', max_depth=3,
                                             max_live=8, max_pair_messages=30, log_max_mb=10))
        self.assertTrue(C.crew({'crew': {'enabled': False}}, {'SSTACK_CREW': '1'})['enabled'])
        self.assertFalse(C.crew({'crew': {'enabled': True}}, {'SSTACK_CREW': '0'})['enabled'])

    def test_r1_invalid_values(self):
        for value in ({'enabled': 'yes'}, {'start': 'bad'}, {'max_depth': 0},
                      {'max_live': True}, {'max_pair_messages': -1}, {'log_max_mb': 0}):
            with self.subTest(value=value), self.assertRaises(C.ConfigError):
                C.crew({'crew': value}, {})
        with self.assertRaisesRegex(C.ConfigError, 'SSTACK_CREW'):
            C.crew({}, {'SSTACK_CREW': 'yes'})

    def test_r31_trust_and_layer_precedence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'repo'
            home, repo, local = (Path(tmp) / x for x in ('home', 'repo-config', 'local'))
            for d in (root, home, repo, local):
                d.mkdir()
            (home / 'config.toml').write_text('[crew]\nenabled = false\n', encoding='utf-8')
            (repo / 'config.toml').write_text('[crew]\nenabled = true\n', encoding='utf-8')
            layers = [('home', home), ('repo', repo), ('local', local)]
            with mock.patch.object(C, 'trusted', return_value=False):
                self.assertFalse(C.crew(C.load(root, layers), {})['enabled'])
                (local / 'config.toml').write_text('[crew]\nenabled = true\n', encoding='utf-8')
                self.assertTrue(C.crew(C.load(root, layers), {})['enabled'])
            (local / 'config.toml').unlink()
            with mock.patch.object(C, 'trusted', return_value=True):
                self.assertTrue(C.crew(C.load(root, layers), {})['enabled'])
                (local / 'config.toml').write_text('[crew]\nenabled = false\n', encoding='utf-8')
                self.assertFalse(C.crew(C.load(root, layers), {})['enabled'])

    def test_r1_r31_home_repo_local_and_independent_repos(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home, a, b = (base / name for name in ('home', 'a', 'b'))
            for path in (home, a, b):
                path.mkdir()
            (home / 'config.toml').write_text('[crew]\nenabled = true\n', encoding='utf-8')
            (a / 'config.toml').write_text('[crew]\nenabled = false\n', encoding='utf-8')
            with mock.patch.object(C, 'trusted', return_value=True):
                ca = C.load(a, [('home', home), ('repo', a)])
                cb = C.load(b, [('home', home), ('repo', b)])
            self.assertFalse(C.crew(ca, {})['enabled'])
            self.assertTrue(C.crew(cb, {})['enabled'])
            self.assertTrue(C.crew(ca, {'SSTACK_CREW': '1'})['enabled'])
            self.assertFalse(C.crew(cb, {'SSTACK_CREW': '0'})['enabled'])
            with mock.patch.object(C, 'trusted', return_value=False):
                self.assertTrue(C.crew(C.load(a, [('home', home), ('repo', a)]), {})['enabled'])
