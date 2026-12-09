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
    def test_unrelated_lint_error_does_not_block(self):
        import subprocess
        subprocess.run(['git', '-C', str(self.root), 'commit', '--allow-empty', '-qm', 'init'], check=True)
        self.write(self.root, '.sstack/wiki/other.md', '---\nsummary: Other\n---\n\nOther\n')
        entry = M.note(self.root, 'A decision', author='a')
        M.promote(self.root, entry, 'decision', create=True, summary='Decision', yes=True)
        self.assertTrue((self.root / '.sstack/wiki/decision.md').exists())

    def test_promote_existing_page_without_frontmatter(self):
        import subprocess
        subprocess.run(['git', '-C', str(self.root), 'commit', '--allow-empty', '-qm', 'init'], check=True)
        self.write(self.root, '.sstack/wiki/plain.md', '# Plain\n\nBody\n')
        entry = M.note(self.root, 'A decision', author='a')
        M.promote(self.root, entry, 'plain', yes=True)
        self.assertTrue(M.wiki.parse_page(self.root / '.sstack/wiki/plain.md').updated)

    def test_promote_global_commits_without_updated(self):
        import subprocess
        entry = M.note(self.root, 'A decision', author='a')
        M.promote(self.root, entry, 'decision', scope='global', create=True, summary='Decision', yes=True)
        d = self.home / '.sstack/wiki'
        self.assertNotIn('updated:', (d / 'decision.md').read_text(encoding='utf-8'))
        r = subprocess.run(['git', '-C', str(d), 'log', '-1', '--format=%s'], capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(r.stdout.strip(), f'sstack: promote {entry} to decision.md')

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
        with mock.patch.object(M.wiki, 'lint', return_value=(['decision.md: bad link'], [])):
            with self.assertRaises(M.config.ConfigError):
                M.promote(self.root, entry, 'decision', create=True, summary='A decision', yes=True)
        self.assertFalse((self.root / '.sstack/wiki/decision.md').exists())
        self.assertIn('keep me', M.scope_path(self.root, 'project').read_text())

    def test_promote_archived_note(self):
        entry = M.note(self.root, 'archived decision', max_kb=1)
        M.note(self.root, 'x' * 1200, max_kb=1)
        M.promote(self.root, entry, 'decision', create=True, summary='Decision', yes=True)
        archive = next(M.scope_path(self.root, 'project').with_suffix('.archive').glob('*.md'))
        self.assertIn('promoted to repo wiki page decision', archive.read_text())


class History(helpers.TempEnv):
    def test_last_three_calendar_days(self):
        from datetime import datetime, timedelta
        history = M.paths(self.root)['repo'] / 'history'
        history.mkdir(parents=True)
        today = datetime.now().astimezone().date()
        for age in (0, 2, 4):
            (history / f'{today - timedelta(days=age)}.md').write_text(f'age {age}\n')
        result = M.show(self.root)
        self.assertIn('age 0', result)
        self.assertIn('age 2', result)
        self.assertNotIn('age 4', result)


class AdditionalRecall(helpers.TempEnv):
    def test_archives_and_ledger(self):
        M.note(self.root, 'archived needle', max_kb=1)
        M.note(self.root, 'x' * 1200, max_kb=1)
        (M.paths(self.root)['repo'] / 'imported.jsonl').write_text('{"needle": true}\n')
        hits = M.recall(self.root, ['needle'])
        self.assertEqual({hit['source'] for hit in hits}, {'memory:project', 'ledger'})

    def test_promote_existing_page(self):
        first = M.note(self.root, 'first')
        M.promote(self.root, first, 'decision', create=True, summary='Decision', yes=True)
        second = M.note(self.root, 'second')
        M.promote(self.root, second, 'decision', yes=True)
        page = (self.root / '.sstack/wiki/decision.md').read_text()
        self.assertIn('## From memory', page)
        self.assertIn('second', page)
        self.assertRegex(page, r'(?m)^updated:')
