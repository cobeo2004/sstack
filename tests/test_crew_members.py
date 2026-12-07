"""Member files are layered and validated before hire."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
import sstack_config as config
import sstack_crew as crew


class MemberTests(unittest.TestCase):
    def test_r4_r30_member_validation_and_unknown_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'eng.md'
            path.write_text('---\nharness: codex\nmodel: future\ncan_hire: true\n---\nBuild things.\n')
            member = crew.parse_member(path)
            warnings = crew.validate({'harness': {'codex': {}}}, {}, member)
            self.assertIn('model', warnings[0])
            self.assertEqual(member['body'].strip(), 'Build things.')
            for text, field in [('body', 'frontmatter'), ('---\nharness: codex\nextra: x\n---', 'extra'),
                                ('---\nharness: codex\ncan_hire: maybe\n---', 'can_hire'),
                                ('---\nharness: unknown\n---', 'harness'),
                                ('---\nharness: codex\nskill: missing\n---', 'skill')]:
                path.write_text(text)
                with self.subTest(field=field), self.assertRaisesRegex(config.ConfigError, field):
                    crew.validate({'harness': {'codex': {}}}, {}, crew.parse_member(path))
            for name in ('all', 'idle', 'Bad'):
                path = Path(tmp) / (name + '.md')
                path.write_text('---\nharness: codex\n---\n')
                with self.subTest(name=name), self.assertRaisesRegex(config.ConfigError, 'name'):
                    crew.parse_member(path)

    def test_r4_repo_overrides_home_and_samples_are_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'repo'; root.mkdir()
            home = Path(tmp) / 'home'; home.mkdir()
            h = home / 'crew' / 'members'; h.mkdir(parents=True)
            r = root / '.sstack' / 'crew' / 'members'; r.mkdir(parents=True)
            (h / 'eng.md').write_text('home')
            (r / 'eng.md').write_text('repo')
            (r / 'sample.md.sample').write_text('sample')
            with mock.patch.object(config, 'home_dir', return_value=home), mock.patch.object(config, 'trusted', return_value=True):
                self.assertEqual(crew.resolve_member(root, 'eng'), r / 'eng.md')
                with self.assertRaises(config.ConfigError):
                    crew.resolve_member(root, 'sample')

    def test_r4_worktree_uses_primary_member_directory(self):
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            primary = Path(tmp) / 'primary'; primary.mkdir()
            subprocess.run(['git', 'init', '-q', str(primary)], check=True)
            subprocess.run(['git', '-C', str(primary), '-c', 'user.name=t', '-c', 'user.email=t@t',
                            'commit', '--allow-empty', '-qm', 'initial'], check=True)
            linked = Path(tmp) / 'linked'
            subprocess.run(['git', '-C', str(primary), 'worktree', 'add', '-q', '--detach', str(linked)], check=True)
            members = primary / '.sstack/crew/members'; members.mkdir(parents=True)
            (members / 'eng.md').write_text('---\nharness: codex\n---\n', encoding='utf-8')
            with mock.patch.object(config, 'home_dir', return_value=Path(tmp) / 'home'), mock.patch.object(config, 'trusted', return_value=True):
                self.assertEqual(crew.resolve_member(linked, 'eng').resolve(), (members / 'eng.md').resolve())

    def test_r30_frontmatter_errors_name_file_and_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'eng.md'
            for contents, field in [('', 'frontmatter'), ('---\nharness: codex', 'frontmatter'),
                                    ('---\nmodel: x\n---', 'harness'), ('---\nharness: \n---', 'harness'),
                                    ('---\nharness: codex\nharness: codex\n---', 'harness'),
                                    ('---\nharness: codex\nmodel:\n---', 'model')]:
                path.write_text(contents, encoding='utf-8')
                with self.subTest(field=field), self.assertRaises(config.ConfigError) as cm:
                    crew.parse_member(path)
                self.assertIn(str(path), str(cm.exception))
                self.assertIn(field, str(cm.exception))
