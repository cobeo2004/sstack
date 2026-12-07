"""Crew state persistence contracts."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers
import sstack_crew as crew


class CrewCoreTests(unittest.TestCase):
    def test_r27_distinct_paths_and_linked_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            a, b = base / 'a' / 'repo', base / 'b' / 'repo'
            for p in (a, b):
                p.mkdir(parents=True)
                subprocess.run(['git', 'init', '-q', str(p)], check=True)
            self.assertNotEqual(crew.repo_key(a), crew.repo_key(b))
            with self.assertRaises(Exception):
                crew.repo_key(base)
            subprocess.run(['git', '-C', str(a), '-c', 'user.name=test', '-c', 'user.email=test@example.com',
                            'commit', '--allow-empty', '-qm', 'initial'], check=True)
            linked = base / 'linked'
            subprocess.run(['git', '-C', str(a), 'worktree', 'add', '-q', '--detach', str(linked)], check=True)
            self.assertEqual(crew.repo_key(a), crew.repo_key(linked))

    def test_r22_atomic_write_preserves_old_roster_on_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with crew.locked(state):
                crew.write_roster(state, {'members': {'old': {}}})
                with mock.patch.object(crew.os, 'replace', side_effect=OSError('crash')):
                    with self.assertRaises(OSError):
                        crew.write_roster(state, {'members': {'new': {}}})
            self.assertEqual(crew.read_roster(state)['members'], {'old': {}})

    def test_r24_r25_r26_log_folds_counts_and_rotates(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with crew.locked(state):
                crew.append(state, {'event': 'message', 'id': 'm-1', 'from': 'a', 'to': 'b', 'ts': 100, 'kind': 'msg'}, 1)
                crew.append(state, {'event': 'status', 'id': 'm-1', 'status': 'pending'}, 1)
                crew.append(state, {'event': 'status', 'id': 'm-1', 'status': 'delivered'}, 1)
                self.assertEqual(crew.find_message(state, 'm-1')['status'], 'delivered')
                self.assertEqual(crew.pair_count(state, 'b', 'a', now=200), 1)
                self.assertEqual(crew.pair_count(state, 'b', 'a', now=701), 0)
                for n in range(6):
                    crew.append(state, {'event': 'message', 'id': str(n), 'text': 'x' * 100}, .000001)
            self.assertEqual(sorted(p.name for p in state.glob('log.jsonl*')), ['log.jsonl', 'log.jsonl.1', 'log.jsonl.2'])
            for path in state.glob('log.jsonl*'):
                for line in path.read_text().splitlines():
                    json.loads(line)

    def test_r25_pair_count_honors_timestamp_offsets(self):
        from datetime import datetime, timezone
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with crew.locked(state):
                crew.append(state, {'event': 'message', 'id': 'm-1', 'from': 'a', 'to': 'b',
                                    'ts': '2026-01-01T11:00:00+11:00', 'kind': 'msg'}, 1)
                now = datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc).timestamp()
                self.assertEqual(crew.pair_count(state, 'a', 'b', now=now), 1)

    def test_r26_rotation_discards_oldest_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with crew.locked(state):
                for n in range(4):
                    crew.append(state, {'event': 'message', 'id': str(n), 'padding': 'x' * 100}, .000001)
            files = sorted(p.name for p in state.glob('log.jsonl*'))
            self.assertEqual(files, ['log.jsonl', 'log.jsonl.1', 'log.jsonl.2'])
            self.assertEqual(set(crew.fold(state)), {'1', '2', '3'})
