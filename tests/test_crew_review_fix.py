"""Regression checks for crew review findings."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path

import helpers

import sstack_ade as ade
import sstack_crew as crew


class ReviewFixTests(unittest.TestCase):
    def test_model_less_hire_omits_provider(self):
        adapter = {'name': 't3', 'toml': {}, 'crew': {'hire': {'cmd': ['t3', '--provider', '{provider}', '--model', '{model}']}}}
        self.assertEqual(ade.crew_argv(adapter, 'hire', {'harness': 'codex'}, {}), ['t3'])

    def test_fake_t3_rejects_unpaired_provider(self):
        import subprocess
        from test_dispatch import T3_CLI
        import os
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run([T3_CLI, 'thread', 'start', '--json', '--provider', 'codex', '.', '-'], input='', text=True, capture_output=True, env={**os.environ, 'FAKE_CALLS_LOG': str(Path(tmp) / 'calls')})
        self.assertEqual(result.returncode, 1)
        self.assertIn('--provider and --model go together', result.stderr)

    def test_captain_needs_no_harness(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'captain.md'
            path.write_text('---\ncan_hire: true\n---\nPersona\n')
            self.assertEqual(crew.validate({'harness': {}}, {}, crew.parse_member(path)), [])

    def test_torn_log_line_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'log.jsonl'
            path.write_text('{"event":"message","id":"m"}\n{"event":')
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.assertIn('m', crew.fold(tmp))
            self.assertIn('1', err.getvalue())

    def test_contributing_heading_is_not_corrupt(self):
        content = (Path(__file__).resolve().parent.parent / 'docs/guide/contributing.md').read_text()
        self.assertEqual(content.count('\n## How to change this\n'), 1)
        self.assertNotIn('\n## How to change this`;', content)
