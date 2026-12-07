"""Backfill: the per-source transcript adapters (docs/spec/memory.md, R11, A11)."""
import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import helpers
import sstack_memory as M

TRANSCRIPTS = helpers.FIXTURES / 'memory' / 'transcripts'


class BackfillEnv(helpers.TempEnv):
    def setUp(self):
        super().setUp()
        env = {k: v for k, v in os.environ.items() if not k.startswith(('T3CODE', 'FAKE_'))}
        env.update(SSTACK_MEMORY='1', FAKE_CALLS_LOG=str(self.home / 'calls.log'),
                   PATH=str(helpers.FAKES) + os.pathsep + os.environ['PATH'])
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        subprocess.run(['git', '-C', str(self.root), 'commit', '-q', '--allow-empty', '-m', 'init'], check=True)

    def place(self, source, dest, cwd=None):
        """Copy one source's fixture tree to `dest` under HOME, with /repo → the temp repo (or `cwd`)."""
        target = self.home / dest
        shutil.copytree(TRANSCRIPTS / source, target, dirs_exist_ok=True)
        for path in target.rglob('*.json*'):
            text = path.read_text(encoding='utf-8').replace('"/repo"', json.dumps(str(cwd or self.root)))
            path.write_text(text, encoding='utf-8', newline='')
        return target

    def place_all(self):
        self.place('claude', '.claude/projects')
        self.place('codex', '.codex/sessions')
        self.place('pi', '.pi/agent/sessions')
        self.place('cursor', f'.cursor/projects/{M.cursor_slug(self.root)}')
        os.environ['FAKE_T3_DIR'] = str(self.place('t3', 't3-fixture'))

    def texts(self, session):
        return [text for _, text in session.messages]


class Adapters(BackfillEnv):
    def by_source(self, **kw):
        found, skipped = M.sessions(self.root, **kw)
        return {s.source: s for s in found}, skipped

    def test_claude_cwd_and_worktree(self):
        self.place('claude', '.claude/projects')
        tree = self.root.parent / 'wt'
        subprocess.run(['git', '-C', str(self.root), 'worktree', 'add', '-q', str(tree)], check=True)
        self.place('claude/-repo', '.claude/projects/-wt', cwd=tree)
        other = self.root.parent / 'other'
        subprocess.run(['git', 'init', '-q', str(other)], check=True)
        self.place('claude/-repo', '.claude/projects/-other', cwd=other)
        found, skipped = M.sessions(self.root, sources=['claude'])
        self.assertEqual(skipped, [])
        self.assertEqual(sorted(s.cwd for s in found), sorted([str(self.root), str(tree)]))
        session = found[0]
        self.assertEqual((session.id, session.source), ('cl-1', 'claude'))
        self.assertEqual(self.texts(session), ['claude-user-marker', 'claude-assistant-marker'])
        self.assertEqual(session.day, M._day('2026-11-30T03:01:00Z', None))
        self.assertEqual(session.marker, M.message_marker(session.messages))

    def test_codex_session_meta(self):
        self.place('codex', '.codex/sessions')
        found, _ = self.by_source(sources=['codex'])
        session = found['codex']
        self.assertEqual((session.id, session.cwd), ('cx-1', str(self.root)))
        self.assertEqual(self.texts(session), ['codex-user-marker', 'codex-assistant-marker'])  # developer, env, events out

    def test_t3_fake_cli(self):
        os.environ['FAKE_T3_DIR'] = str(self.place('t3', 't3-fixture'))
        found, skipped = M.sessions(self.root, sources=['t3'])
        self.assertEqual(skipped, [])
        ids = {s.id: s for s in found}
        self.assertEqual(sorted(ids), ['thr-a', 'thr-old'])
        self.assertEqual(self.texts(ids['thr-a']), ['t3-user-marker', 't3-assistant-marker'])
        self.assertEqual(ids['thr-a'].day, M._day('2026-11-30T03:00:00.000Z', None))
        recent, _ = M.sessions(self.root, sources=['t3'], since='2026-01-01')
        self.assertEqual([s.id for s in recent], ['thr-a'])  # dated by updatedAt
        one, _ = M.sessions(self.root, sources=['t3'], thread='thr-old')
        self.assertEqual([s.id for s in one], ['thr-old'])  # --thread skips the list
        calls = (self.home / 'calls.log').read_text(encoding='utf-8')
        self.assertIn(f't3 thread list --project {self.root} --json', calls.replace("'", ''))

    def test_t3_missing_cli_reported(self):
        with mock.patch.object(M.shutil, 'which', return_value=None):
            found, skipped = M.sessions(self.root, sources=['t3'])
        self.assertEqual((found, skipped), ([], [('t3', 't3 CLI not found')]))

    def test_cursor_mtime_slug(self):
        folder = self.place('cursor', f'.cursor/projects/{M.cursor_slug(self.root)}')
        self.place('cursor', '.cursor/projects/Users-someone-else')
        path = folder / 'agent-transcripts' / 'cu-1' / 'cu-1.jsonl'
        stamp = 1796007600  # 2026-11-30 (UTC)
        os.utime(path, (stamp, stamp))
        found, skipped = M.sessions(self.root, sources=['cursor'])
        self.assertEqual(skipped, [])
        self.assertEqual(len(found), 1)
        self.assertEqual(self.texts(found[0]), ['cursor-user-marker', 'cursor-assistant-marker'])
        self.assertEqual(found[0].day, M._day(stamp * 1000, None))
        self.assertEqual(M.cursor_slug('/Users/a.b/.t3/x'), 'Users-a-b-t3-x')

    def test_pi_active_branch(self):
        self.place('pi', '.pi/agent/sessions')
        found, _ = self.by_source(sources=['pi'])
        session = found['pi']
        self.assertEqual((session.id, session.cwd), ('pi-1', str(self.root)))
        self.assertEqual(self.texts(session), ['pi-user-marker', 'pi-assistant-marker'])  # no system, fork, tool result

    def test_all_sources_together(self):
        self.place_all()
        found, skipped = self.by_source()
        self.assertEqual(skipped, [])
        self.assertEqual(sorted(found), ['claude', 'codex', 'cursor', 'pi', 't3'])

    def test_since_drops_old_days(self):
        self.place_all()
        found, _ = M.sessions(self.root, since='2099-01-01')
        self.assertEqual(found, [])

    def test_unreadable_reported_skipped(self):
        self.place('codex', '.codex/sessions')
        bad = self.write(self.home, '.claude/projects/-repo/bad.jsonl', '')
        bad.write_bytes(b'{"cwd": "\xff\xfe"}\n')
        found, skipped = M.sessions(self.root, sources=['claude', 'codex'])
        self.assertEqual([s.source for s in found], ['codex'])
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0][0], str(bad))
        self.assertTrue(skipped[0][1].startswith('unreadable'))

    def test_unknown_format_skipped(self):
        self.place('pi', '.pi/agent/sessions')
        folder = self.home / '.cursor' / 'projects' / M.cursor_slug(self.root) / 'agent-transcripts'
        txt = self.write(folder, 'old.txt', 'user: hello\n')
        garbage = self.write(self.home, '.claude/projects/-repo/garbage.jsonl', 'not json\nstill not\n')
        nohead = self.write(self.home, '.pi/agent/sessions/x/nohead.jsonl', '{"type":"message","id":"a"}\n')
        found, skipped = M.sessions(self.root)
        self.assertEqual([s.source for s in found], ['pi'])
        self.assertIn((str(txt), 'unknown format'), skipped)
        self.assertIn((str(garbage), 'unknown format'), skipped)
        self.assertIn((str(nohead), 'unknown format'), skipped)

    def test_transcript_messages_line_numbers(self):
        folder = self.place('pi', '.pi/agent/sessions')
        path = next(folder.rglob('*.jsonl'))
        rows = M.transcript_messages('pi', path)
        self.assertEqual([(n, role) for n, role, _, _ in rows], [(3, 'user'), (5, 'assistant')])
