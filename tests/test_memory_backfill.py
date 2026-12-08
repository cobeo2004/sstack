"""Backfill: the per-source transcript adapters and the backfill command (docs/spec/memory.md)."""
import contextlib
import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import helpers
import sstack_memory as M
from test_memory_remember import RememberEnv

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


# ---- the backfill command: dry run, --yes, --via headless, --ingest (S15, S16) ----------------------

TODAY = '2026-12-05'
AKIA = 'AKIA' + 'ABCDEFGHIJKLMNOP'  # synthetic, built here so no key-shaped literal sits in the repo


def ago(days):
    return (date.fromisoformat(TODAY) - timedelta(days=days)).isoformat()


class RunEnv(BackfillEnv):
    """A backfill run with today pinned to TODAY; the remember helpers come from test_memory_remember."""
    install, make_store, bridged = RememberEnv.install, RememberEnv.make_store, RememberEnv.bridged

    def setUp(self):
        super().setUp()
        today = mock.patch.object(M, 'remember_today', return_value=TODAY)
        today.start()
        self.addCleanup(today.stop)

    def claude(self, ident, day, texts, append=False):
        """A claude transcript for this repo: alternating user/assistant `texts`, all at noon local on `day`."""
        stamp = datetime.fromisoformat(f'{day}T12:00:00').astimezone().isoformat()
        rows = [json.dumps({'type': role, 'sessionId': ident, 'cwd': str(self.root), 'timestamp': stamp,
                            'message': {'role': role, 'content': text}})
                for role, text in zip(('user', 'assistant') * len(texts), texts)]
        path = self.home / '.claude' / 'projects' / '-repo' / f'{ident}.jsonl'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a' if append else 'w', encoding='utf-8', newline='') as f:
            f.write('\n'.join(rows) + '\n')
        return path

    def cli(self, *args):
        out, err, cwd = io.StringIO(), io.StringIO(), os.getcwd()
        os.chdir(self.root)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = M.main(['backfill', *args])
        finally:
            os.chdir(cwd)
        return code, out.getvalue(), err.getvalue()

    def run_dir(self):
        runs = sorted((self.root / '.sstack' / 'runs').glob('memory-backfill-*'))
        return runs[-1]

    def write_run(self, *args):
        code, out, err = self.cli('--yes', '--source', 'claude', *args)
        self.assertEqual((code, err), (0, ''))
        return self.run_dir(), out

    def report(self, run, day, summary):
        (run / f'day-{day}' / 'report.md').write_text(f'# report\n\nSUMMARY: {summary}\n', encoding='utf-8')

    def ingest(self, run=None):
        code, out, err = self.cli('--ingest', *([run.name] if run else []))
        self.assertEqual(err, '')
        return code, out

    def ledger_rows(self):
        return M.ledger(self.root)

    def rid(self, run):
        """The manifest's run id, the first part of every import key the run writes."""
        return json.loads((run / 'manifest.json').read_text(encoding='utf-8'))['run_id']

    def history(self, day):
        path = M.paths(self.root)['repo'] / 'history' / f'{day}.md'
        return path.read_text(encoding='utf-8') if path.exists() else None


class DryRun(RunEnv):
    def test_counts_tokens_model(self):
        self.place_all()
        cursor = next((self.home / '.cursor').rglob('*.jsonl'))
        os.utime(cursor, (1796007600, 1796007600))  # 2026-11-30: cursor is dated by mtime
        before = sorted(p for p in self.root.rglob('*') if '.git' not in p.parts)
        code, out, err = self.cli()
        self.assertEqual((code, err), (0, ''))
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith(f'backfill dry run: {ago(30)} .. {ago(1)} (today excluded'))
        for source in M.SOURCES:
            self.assertIn(f'{source}: 1 sessions, 2 messages, 1 days', lines)
        self.assertIn('scout model: claude/haiku (role default)', lines)
        plan = M.backfill_plan(self.root)
        chars = len(M.extract_text(plan['days']['2026-11-30']['sessions']))
        self.assertIn(f'estimate: ~{chars // 4} input tokens, 1 scout calls (estimate)', lines)
        self.assertIn('2026-11-30: 5 sessions, 10 messages → history (bridge off: remember not installed)', lines)
        self.assertEqual(lines[-1], 'dry run: nothing written; add --yes to write the extracts and briefs')
        self.assertEqual(sorted(p for p in self.root.rglob('*') if '.git' not in p.parts), before)  # nothing written

    def test_consolidation_cli_line(self):
        self.claude('s1', ago(2), ['hello', 'hi'])
        found = lambda name: '/bin/claude' if name == 'claude' else None
        with mock.patch.object(M.shutil, 'which', side_effect=found):
            code, out, _ = self.cli('--source', 'claude')
        self.assertEqual(code, 0)
        self.assertIn('consolidation needs a Claude/Codex session start (claude CLI: found, codex CLI: missing)',
                      out.splitlines())

    def test_skipped_files_listed(self):
        bad = self.write(self.home, '.claude/projects/-repo/garbage.jsonl', 'not json\n')
        _, out, _ = self.cli('--source', 'claude')
        self.assertIn(f'skipped: {bad}: unknown format', out.splitlines())
        self.assertIn('nothing new to import', out.splitlines())

    def test_remember_split_in_dry_run(self):
        self.bridged()
        self.claude('s1', ago(1), ['recent'])
        self.claude('s2', ago(9), ['older'])
        _, out, _ = self.cli('--source', 'claude')
        self.assertIn(f'{ago(1)}: 1 sessions, 1 messages → remember', out.splitlines())
        self.assertIn(f'{ago(9)}: 1 sessions, 1 messages → history (older than 7 days)', out.splitlines())

    def test_usage_errors_exit_1(self):
        for args in (['--since', '3y'], ['--source', 'orca'], ['--scope', 'project'], ['--via', 'headless']):
            with self.subTest(args):
                code, out, err = self.cli(*args)
                self.assertEqual((code, out), (1, ''))
                self.assertTrue(err.startswith('sstack-memory: '))

    def test_off_exit_3(self):
        os.environ['SSTACK_MEMORY'] = '0'
        self.assertEqual(self.cli()[0], 3)


class Extract(RunEnv):
    def test_yes_writes_extracts_briefs_manifest(self):
        self.claude('s1', ago(2), ['first-user', 'first-assistant'])
        self.claude('s2', ago(3), ['second-user'])
        run, _ = self.write_run()
        manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scope'], None)
        self.assertEqual(sorted(manifest['days']), [ago(3), ago(2)])
        day = manifest['days'][ago(2)]
        self.assertEqual((day['report'], day['dest']), (f'day-{ago(2)}/report.md', 'history'))
        session = M.sessions(self.root, ['claude'])[0]
        marker = next(s.marker for s in session if s.id == 's1')
        self.assertEqual(day['sources'], [{'source': 'claude', 'id': 's1', 'marker': marker, 'base': None}])
        extract = (run / f'day-{ago(2)}' / 'extract.md').read_text(encoding='utf-8')
        self.assertEqual(extract, '## claude s1\n\nuser: first-user\n\nassistant: first-assistant\n')
        brief = (run / f'day-{ago(2)}' / 'brief.md').read_text(encoding='utf-8')
        self.assertIn(str(run / f'day-{ago(2)}' / 'extract.md'), brief)
        self.assertIn('SUMMARY:', brief)
        self.assertEqual(self.ledger_rows(), [])  # --yes only prepares; the ledger moves on ingest

    def test_prints_one_dispatch_line_per_day(self):
        self.claude('s1', ago(2), ['a'])
        self.claude('s2', ago(3), ['b'])
        run, out = self.write_run()
        lines = [l for l in out.splitlines() if l.startswith('sstack-dispatch ')]
        self.assertEqual(len(lines), 2)
        folder = run / f'day-{ago(3)}'
        q = lambda path: shlex.quote(str(path))  # the command quotes paths; Windows backslash paths get quotes
        self.assertEqual(lines[0], f'sstack-dispatch scout --brief {q(folder / "brief.md")} --report {q(folder / "report.md")} '
                                   f'--title "sstack memory backfill {ago(3)}"')
        self.assertEqual(out.splitlines()[-1], f'then: sstack-memory backfill --ingest {run.name}')

    def test_extract_has_no_secret(self):
        self.claude('s1', ago(2), [f'export AWS_KEY={AKIA}', f'the id is {AKIA} ok'])
        run, _ = self.write_run()
        extract = (run / f'day-{ago(2)}' / 'extract.md').read_text(encoding='utf-8')
        self.assertNotIn(AKIA, extract)
        self.assertIn('[REDACTED:aws-access-token]', extract)

    def test_via_headless_refused_in_untrusted_repo(self):  # Codex security review
        self.claude('s1', ago(2), ['a'])
        code, out, err = self.cli('--yes', '--via', 'headless')
        self.assertEqual(code, 1)
        self.assertIn('--via headless refused: repo not in ~/.sstack/repos.txt', err)
        self.assertEqual(list((self.root / '.sstack' / 'runs').glob('memory-backfill-*')), [])

    def test_via_headless_runs_each_day(self):
        self.write(self.home, '.sstack/repos.txt', f'{self.root}\n')  # headless dispatch needs a trusted repo
        self.claude('s1', ago(2), ['a'])
        self.claude('s2', ago(3), ['b'])
        script = self.write(self.home, 'fake_dispatch.py', (  # logs its call; succeeds only for OK_DAY
            'import json, os, sys\n'
            'a = sys.argv[1:]\n'
            'print(json.dumps({"argv": a, "cwd": os.getcwd(), "env": {k: os.environ.get(k) for k in '
            '("SSTACK_MEMORY_BRIDGE", "SSTACK_REFLECT", "REMEMBER_NESTED_SUMMARIZER")}}))\n'
            'if a[a.index("--title") + 1].endswith(os.environ["OK_DAY"]):\n'
            '    open(a[a.index("--report") + 1], "w").write("SUMMARY: ok\\n")\n'
            '    sys.exit(0)\n'
            'sys.exit(4)\n'))
        os.environ['OK_DAY'] = ago(2)
        with mock.patch.object(M, 'DISPATCH', script):
            code, out, err = self.cli('--yes', '--source', 'claude', '--via', 'headless')
        self.assertEqual((code, err), (2, ''))  # one day's dispatch failed
        run = self.run_dir()
        self.assertIn(f'{ago(2)}: dispatch exit 0', out.splitlines())
        self.assertIn(f'{ago(3)}: dispatch exit 4 (see {run / f"day-{ago(3)}" / "dispatch.log"})', out.splitlines())
        call = json.loads((run / f'day-{ago(2)}' / 'dispatch.log').read_text(encoding='utf-8'))
        self.assertEqual(call['argv'][0], 'scout')
        self.assertEqual(call['argv'][-2:], ['--via', 'headless'])
        self.assertEqual(Path(call['cwd']).resolve(), self.root)
        self.assertEqual(call['env'], M.BRIDGE_GUARD)
        for k in M.BRIDGE_GUARD: self.assertNotIn(k, os.environ)
        self.assertTrue((run / f'day-{ago(2)}' / 'report.md').is_file())
        self.assertEqual(self.ingest(), (0, f'{ago(3)}: skipped (no report at {run / f"day-{ago(3)}" / "report.md"})\n'
                                            f'{ago(2)}: history\n'))


class Ingest(RunEnv):
    def test_remember_dest_past_days_appends(self):
        store = self.bridged()
        existing = store / f'today-{ago(2)}.md'
        existing.write_text('## 09:00 | main\nlive entry\n', encoding='utf-8')
        self.claude('s1', ago(2), ['a'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'backfilled-summary-marker')
        acquire = M.RememberLock.acquire
        with mock.patch.object(M.RememberLock, 'acquire', autospec=True, side_effect=acquire) as lock:
            code, out = self.ingest()
        self.assertEqual((code, out), (0, f'{ago(2)}: remember\n'))
        self.assertEqual(lock.call_count, 1)
        self.assertRegex(existing.read_text(encoding='utf-8'),
                         r'\A## 09:00 \| main\nlive entry\n\n## 12:00 \| (main|master)\n'
                         rf'backfilled-summary-marker\n→ source claude:s1 \(import {self.rid(run)}/{ago(2)}/project\)\n\Z')
        self.assertFalse((store / f'today-{TODAY}.md').exists())  # never today
        self.assertIsNone(self.history(ago(2)))

    def test_history_fallback_without_bridge(self):
        self.claude('s1', ago(2), ['a'])
        self.claude('s2', ago(2), ['b'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'history-summary-marker')
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: history\n'))
        self.assertEqual(self.history(ago(2)), f'history-summary-marker\n→ source claude:s1, claude:s2 '
                                               f'(import {self.rid(run)}/{ago(2)}/project)\n\n')
        hits = M.recall(self.root, ['history-summary-marker'], ['history'])
        self.assertEqual([h['source'] for h in hits], ['history'])

    def test_only_last_n_days_to_remember(self):
        store = self.bridged()
        self.claude('s1', ago(1), ['a'])
        self.claude('s2', ago(7), ['b'])
        self.claude('s3', ago(8), ['c'])
        run, _ = self.write_run()
        dest = {d: v['dest'] for d, v in json.loads((run / 'manifest.json').read_text(encoding='utf-8'))['days'].items()}
        self.assertEqual(dest, {ago(1): 'remember', ago(7): 'remember', ago(8): 'history'})
        for d in dest: self.report(run, d, f'summary-{d}')
        self.assertEqual(self.ingest()[0], 0)
        self.assertTrue((store / f'today-{ago(1)}.md').is_file())
        self.assertTrue((store / f'today-{ago(7)}.md').is_file())
        self.assertFalse((store / f'today-{ago(8)}.md').exists())
        self.assertIn(f'summary-{ago(8)}', self.history(ago(8)))

    def test_done_day_to_history(self):
        store = self.bridged()  # the fixture store has today-2026-11-30.done.md
        self.place('claude', '.claude/projects')
        self.claude('s1', ago(3), ['a'])
        run, _ = self.write_run()
        days = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))['days']
        self.assertEqual((days['2026-11-30']['dest'], days[ago(3)]['dest']), ('history', 'remember'))
        (store / f'today-{ago(3)}.done.md').write_text('consolidated since\n', encoding='utf-8')  # appears before ingest
        self.report(run, '2026-11-30', 'done-day'); self.report(run, ago(3), 'late-done')
        self.assertEqual(self.ingest(), (0, f'2026-11-30: history\n{ago(3)}: history\n'))
        self.assertFalse((store / 'today-2026-11-30.md').exists())
        self.assertFalse((store / f'today-{ago(3)}.md').exists())
        self.assertEqual({r['dest'] for r in self.ledger_rows()}, {'history'})

    def test_failed_day_not_ingested_rerun_retries(self):
        self.claude('s1', ago(2), ['a'])
        self.claude('s2', ago(3), ['b'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'good')
        (run / f'day-{ago(3)}' / 'report.md').write_text('# report\n\nno summary block\n', encoding='utf-8')
        code, out = self.ingest()
        self.assertEqual(code, 0)
        self.assertIn(f'{ago(3)}: skipped (no SUMMARY: block in', out)
        self.assertEqual([r['id'] for r in self.ledger_rows()], ['s1'])
        self.assertIsNone(self.history(ago(3)))
        self.report(run, ago(3), 'retried')
        self.assertEqual(self.ingest(run), (0, f'{ago(3)}: history\n{ago(2)}: already imported\n'))
        self.assertEqual([r['id'] for r in self.ledger_rows()], ['s1', 's2'])

    def test_missing_report_skipped(self):
        self.claude('s1', ago(2), ['a'])
        run, _ = self.write_run()
        code, out = self.ingest()
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith(f'{ago(2)}: skipped (no report at '))
        self.assertEqual(self.ledger_rows(), [])

    def test_member_scope_one_note_per_day(self):
        self.claude('s1', ago(2), ['a'])
        run, _ = self.write_run('--scope', 'member:alice')
        self.assertEqual(json.loads((run / 'manifest.json').read_text(encoding='utf-8'))['scope'], 'member:alice')
        self.report(run, ago(2), 'member-summary')
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: member:alice\n'))
        text = M.scope_path(self.root, 'member:alice').read_text(encoding='utf-8')
        self.assertRegex(text, r'\A### \S+ \| backfill \| n-[0-9a-f]{8}\nmember-summary\n→ source claude:s1 '
                               rf'\(import {self.rid(run)}/{ago(2)}/member:alice\)\n\n\Z')
        self.assertEqual(self.ledger_rows()[0]['dest'], 'member:alice')

    def test_write_failure_exit_2_not_in_ledger(self):
        self.claude('s1', ago(2), ['a'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'x')
        with mock.patch.object(M, '_write_history', side_effect=TimeoutError('memory lock timeout')):
            code, out = self.ingest()
        self.assertEqual(code, 2)
        self.assertIn('write failed', out)
        self.assertEqual(self.ledger_rows(), [])

    def test_no_run_exit_1(self):
        code, out, err = self.cli('--ingest')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('no backfill run', err)


class Ledger(RunEnv):
    def test_rows_schema(self):
        self.claude('s1', ago(2), ['a', 'b'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'schema-summary')
        self.ingest()
        rows = self.ledger_rows()
        self.assertEqual(len(rows), 1)
        marker = M.sessions(self.root, ['claude'])[0][0].marker
        self.assertEqual(rows[0], {'source': 'claude', 'id': 's1', 'marker': marker, 'day': ago(2), 'dest': 'history',
                                   'sha256': hashlib.sha256(b'schema-summary').hexdigest(), 'scope': 'project',
                                   'key': f'{self.rid(run)}/{ago(2)}/project'})
        status = json.loads(self.status_json())
        self.assertIsNotNone(status['last_backfill'])

    def status_json(self):
        out, cwd = io.StringIO(), os.getcwd()
        os.chdir(self.root)
        try:
            with contextlib.redirect_stdout(out): M.main(['status', '--json'])
        finally:
            os.chdir(cwd)
        return out.getvalue()

    def test_rerun_skips_imported_picks_new(self):
        self.claude('s1', ago(3), ['old-user', 'old-assistant'])
        run, _ = self.write_run()
        self.report(run, ago(3), 'first')
        self.ingest()
        _, out, _ = self.cli('--source', 'claude')
        self.assertIn('nothing new to import', out.splitlines())
        self.claude('s1', ago(2), ['new-user', 'new-assistant'], append=True)
        run2, _ = self.write_run()
        self.assertNotEqual(run2, run)
        days = json.loads((run2 / 'manifest.json').read_text(encoding='utf-8'))['days']
        self.assertEqual(list(days), [ago(2)])
        extract = (run2 / f'day-{ago(2)}' / 'extract.md').read_text(encoding='utf-8')
        self.assertIn('new-user', extract)
        self.assertNotIn('old-user', extract)

    def test_ingest_twice_writes_nothing(self):
        store = self.bridged()
        self.claude('s1', ago(2), ['a'])
        self.claude('s2', ago(9), ['b'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'r'); self.report(run, ago(9), 'h')
        self.assertEqual(self.ingest()[0], 0)
        snapshot = {p: p.read_bytes() for p in [store / f'today-{ago(2)}.md',
                                               M.paths(self.root)['repo'] / 'history' / f'{ago(9)}.md',
                                               M.paths(self.root)['repo'] / 'imported.jsonl']}
        self.assertEqual(self.ingest(run), (0, f'{ago(9)}: already imported\n{ago(2)}: already imported\n'))
        self.assertEqual({p: p.read_bytes() for p in snapshot}, snapshot)


class Today(RunEnv):
    def test_today_refused(self):
        self.claude('s1', TODAY, ['today-marker'])
        code, out, err = self.cli('--since', '0d')
        self.assertEqual((code, out), (1, ''))
        self.assertIn('today goes through the live bridge', err)
        self.claude('s2', ago(1), ['yesterday-marker'])
        run, out = self.write_run('--since', '1d')
        self.assertEqual(list(json.loads((run / 'manifest.json').read_text(encoding='utf-8'))['days']), [ago(1)])
        self.assertNotIn('today-marker', (run / f'day-{ago(1)}' / 'extract.md').read_text(encoding='utf-8'))
        self.assertFalse((run / f'day-{TODAY}').exists())


class ReviewRound1(RunEnv):
    """review-1 I5, I6, I7, I9, I10, I12."""

    def test_ledger_crash_retry_writes_once(self):  # I5 (Sol's repro)
        self.claude('s1', ago(2), ['hello'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'unique summary')
        with mock.patch.object(M, '_append_ledger', side_effect=OSError('disk full')):
            self.assertEqual(self.ingest()[0], 2)
        self.assertEqual(self.history(ago(2)).count('unique summary'), 1)
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: history (was written; ledger completed)\n'))
        self.assertEqual(self.history(ago(2)).count('unique summary'), 1)
        self.assertEqual([r['key'] for r in self.ledger_rows()], [f'{self.rid(run)}/{ago(2)}/project'])
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: already imported\n'))

    def test_parallel_ingests_append_once(self):  # I5: two ingests of one run serialize
        store = self.bridged()
        self.claude('s1', ago(2), ['a'])
        self.claude('s2', ago(9), ['b'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'remember-once'); self.report(run, ago(9), 'history-once')
        gate, results = threading.Barrier(2), []
        real = M._ingest

        def slow(*args):  # both threads are inside ingest() before either reads the ledger
            return real(*args)

        def worker():
            gate.wait()
            results.append(M.ingest(self.root, run)[1])
        with mock.patch.object(M, '_ingest', side_effect=slow):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for t in threads: t.start()
            for t in threads: t.join()
        self.assertEqual(results, [0, 0])
        self.assertEqual((store / f'today-{ago(2)}.md').read_text(encoding='utf-8').count('remember-once'), 1)
        self.assertEqual(self.history(ago(9)).count('history-once'), 1)
        self.assertEqual(len(self.ledger_rows()), 2)

    def test_ingest_lock_held_exit_2(self):  # I5: the lock covers the whole run
        self.claude('s1', ago(2), ['a'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'x')
        with M.ingest_lock(self.root), mock.patch.object(M, 'INGEST_WAIT', 0.2):
            code, out, err = self.cli('--ingest')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('still running', err)
        self.assertIsNone(self.history(ago(2)))

    def test_new_messages_uses_count(self):  # I6 (Sol's repro)
        messages = [('user', 'OK'), ('assistant', 'critical new decision'), ('user', 'OK')]
        self.assertEqual(M.new_messages(messages, M.message_marker([('user', 'OK')])), messages[1:])
        self.assertEqual(M.new_messages(messages, M.message_marker(messages)), [])
        self.assertEqual(M.new_messages(messages, M.message_marker([('user', 'changed')])), messages)  # rewritten
        self.assertEqual(M.new_messages(messages, None), messages)

    def test_rewritten_transcript_all_new_and_said(self):  # I6: the dry run says why
        self.claude('s1', ago(3), ['first', 'reply'])
        run, _ = self.write_run()
        self.report(run, ago(3), 'imported')
        self.ingest()
        self.claude('s1', ago(3), ['edited first', 'reply', 'more'])  # rewritten, not appended
        _, out, _ = self.cli('--source', 'claude')
        self.assertIn('claude s1: transcript changed since the last import; all its messages count as new', out.splitlines())
        self.assertTrue(any(l.startswith(f'{ago(3)}: 1 sessions, 3 messages → history') for l in out.splitlines()), out)

    def test_since_window_moves_marker_still_matches(self):  # I6: the marker covers the whole transcript
        self.claude('s1', ago(20), ['old'])
        self.claude('s1', ago(3), ['newer'], append=True)
        run, _ = self.write_run()
        self.report(run, ago(3), 'both')
        self.ingest()
        _, out, _ = self.cli('--source', 'claude', '--since', '5d')
        self.assertIn('nothing new to import', out.splitlines())
        self.assertNotIn('transcript changed', out)

    def test_ledger_keyed_by_scope(self):  # I7 (Sol's repro)
        self.claude('s1', ago(2), ['hello'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'project-summary')
        self.ingest()
        self.assertEqual(M.backfill_plan(self.root, ['claude'])['days'], {})
        member = M.backfill_plan(self.root, ['claude'], scope='member:eng')['days']
        self.assertEqual(list(member), [ago(2)])
        run2, _ = self.write_run('--scope', 'member:eng')
        self.report(run2, ago(2), 'member-summary')
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: member:eng\n'))
        self.assertEqual(M.backfill_plan(self.root, ['claude'], scope='member:eng')['days'], {})
        self.assertEqual(M.backfill_plan(self.root, ['claude'], scope='member:ops')['days'].keys(), {ago(2)})
        self.assertEqual(M.ledger_scope({'dest': 'member:x'}), 'member:x')  # rows from before the scope field
        self.assertEqual(M.ledger_scope({'dest': 'history'}), 'project')

    def test_done_appears_inside_lock_goes_to_history(self):  # I9 (Sol's repro)
        store = self.bridged()
        self.claude('s1', ago(3), ['a'])
        run, _ = self.write_run()
        self.report(run, ago(3), 'raced')
        acquire = M.RememberLock.acquire

        def consolidate_first(lock):
            (store / f'today-{ago(3)}.done.md').write_text('consolidated\n', encoding='utf-8')
            return acquire(lock)
        with mock.patch.object(M.RememberLock, 'acquire', autospec=True, side_effect=consolidate_first):
            self.assertEqual(self.ingest(), (0, f'{ago(3)}: history\n'))
        self.assertFalse((store / f'today-{ago(3)}.md').exists())
        self.assertIn('raced', self.history(ago(3)))
        self.assertEqual(self.ledger_rows()[0]['dest'], 'history')

    def test_malformed_t3_and_pi_skipped(self):  # I10 (Sol's repro)
        d = self.place('t3', 't3-fixture')
        os.environ['FAKE_T3_DIR'] = str(d)
        show = d / 'show-thr-a.json'
        show.write_text(json.dumps({'thread': ['malformed'], 'messages': []}), encoding='utf-8')
        (d / 'show-thr-old.json').write_text(json.dumps(['not', 'a', 'dict']), encoding='utf-8')
        found, skipped = M.sessions(self.root, sources=['t3'])
        self.assertEqual(found, [])
        self.assertEqual(sorted(p for p, _ in skipped), ['t3 thread thr-a', 't3 thread thr-old'])
        show.write_text(json.dumps({'thread': {'worktreePath': ['x'], 'updatedAt': {}},
                                    'messages': [{'role': 'user', 'text': 'kept'}, 'junk', {'role': [], 'text': 1}]}),
                        encoding='utf-8')
        found, _ = M.sessions(self.root, sources=['t3'], thread='thr-a')
        self.assertEqual([(s.cwd, s.messages) for s in found], [(None, [('user', 'kept')])])
        pi = self.write(self.home, '.pi/agent/sessions/x/bad.jsonl', '\n'.join(json.dumps(o) for o in (
            {'type': 'session', 'id': ['x'], 'cwd': str(self.root)},
            {'type': 'message', 'id': 'e1', 'parentId': [], 'message': {'role': 'user', 'content': 'pi-ok'}},
            {'type': 'message', 'id': 'e2', 'parentId': 'e1', 'message': {'role': 'user', 'content': {'bad': 1}}})) + '\n')
        found, skipped = M.sessions(self.root, sources=['pi'])
        self.assertEqual([(s.id, s.messages) for s in found], [('bad', [('user', 'pi-ok')])])
        self.assertEqual(skipped, [])

    def test_member_scope_includes_today(self):  # I12
        self.claude('s1', TODAY, ['today-marker'])
        self.assertEqual(M.backfill_plan(self.root, ['claude'])['days'], {})
        plan = M.backfill_plan(self.root, ['claude'], scope='member:eng')
        self.assertEqual(list(plan['days']), [TODAY])
        _, out, _ = self.cli('--source', 'claude', '--scope', 'member:eng')
        self.assertIn('(today included: member:eng never goes to remember)', out.splitlines()[0])
        self.assertIn(f'{TODAY}: 1 sessions, 1 messages → member:eng', out.splitlines())


class ReviewRound2(RunEnv):
    """review-2 Sol 2, Sol 3, Opus F3."""

    def test_import_key_uses_manifest_run_id(self):  # Sol 2: worktrees sharing the store, equal run names
        self.claude('s1', ago(2), ['first'])
        tree = self.root.parent / 'wt'
        subprocess.run(['git', '-C', str(self.root), 'worktree', 'add', '-q', str(tree)], check=True)
        with mock.patch.object(M.time, 'strftime', return_value='20261208-120000'):
            run1, _ = self.write_run()
            self.report(run1, ago(2), 'summary-one')
            self.assertEqual(self.ingest(), (0, f'{ago(2)}: history\n'))
            self.claude('s2', ago(2), ['second'])
            plan = M.backfill_plan(tree, ['claude'])
            run2, _ = M.backfill_write(plan, tree)
        self.assertEqual(run2.name, run1.name)
        self.assertRegex(self.rid(run1), r'\A[0-9a-f]{32}\Z')
        self.assertNotEqual(self.rid(run1), self.rid(run2))
        self.report(run2, ago(2), 'summary-two')
        self.assertEqual(M.ingest(tree, run2), ([f'{ago(2)}: history'], 0))
        self.assertIn('summary-two', self.history(ago(2)))
        self.assertEqual(self.ledger_rows()[-1]['key'], f'{self.rid(run2)}/{ago(2)}/project')

    def test_old_manifest_key_falls_back_to_repo_and_name(self):
        self.claude('s1', ago(2), ['a'])
        run, _ = self.write_run()
        manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
        del manifest['run_id']
        (run / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        self.report(run, ago(2), 'legacy')
        self.ingest()
        self.assertEqual(self.ledger_rows()[0]['key'], f'{M.crew.repo_key(self.root)}/{run.name}/{ago(2)}/project')

    def test_partial_ledger_retry_completes_missing_rows(self):  # Sol 3
        self.claude('s1', ago(2), ['one'])
        self.claude('s2', ago(2), ['two'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'two-sessions')
        real = M._append_ledger

        def first_row_then_crash(root, rows):
            real(root, rows[:1])
            raise OSError('disk full')
        with mock.patch.object(M, '_append_ledger', side_effect=first_row_then_crash):
            self.assertEqual(self.ingest()[0], 2)
        self.assertEqual([r['id'] for r in self.ledger_rows()], ['s1'])
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: history (was written; ledger completed)\n'))
        self.assertEqual(sorted(r['id'] for r in self.ledger_rows()), ['s1', 's2'])
        self.assertEqual(self.history(ago(2)).count('two-sessions'), 1)
        self.assertEqual(M.backfill_plan(self.root, ['claude'])['days'], {})
        self.assertEqual(self.ingest(), (0, f'{ago(2)}: already imported\n'))

    def test_second_run_over_same_sessions_skipped(self):  # Opus F3
        self.claude('s1', ago(3), ['a'])
        run1, _ = self.write_run()
        run2, _ = self.write_run()
        self.report(run1, ago(3), 'report A'); self.report(run2, ago(3), 'report B')
        self.assertEqual(self.ingest(run1), (0, f'{ago(3)}: history\n'))
        self.assertEqual(self.ingest(run2), (0, f'{ago(3)}: already imported (its sessions are in the ledger)\n'))
        self.assertNotIn('report B', self.history(ago(3)))
        self.assertEqual(len(self.ledger_rows()), 1)

    def test_older_run_never_regresses_marker(self):  # Opus F3: ingesting an older run after a newer one
        self.claude('s1', ago(3), ['a'])
        run1, _ = self.write_run()
        self.claude('s1', ago(3), ['b', 'c'], append=True)
        run2, _ = self.write_run()
        self.report(run1, ago(3), 'older'); self.report(run2, ago(3), 'newer')
        self.assertEqual(self.ingest(run2), (0, f'{ago(3)}: history\n'))
        self.assertEqual(self.ingest(run1)[1], f'{ago(3)}: already imported (its sessions are in the ledger)\n')
        self.assertEqual(M.backfill_plan(self.root, ['claude'])['days'], {})


class ReviewThree(RunEnv):
    """review-3 (Sol 4, 5): a rewritten transcript is imported again; a pre-run-id retry finds its entry."""

    def test_rewritten_transcript_summary_kept(self):
        self.claude('s1', ago(2), ['old-one', 'old-two', 'old-three'])
        first, _ = self.write_run()
        self.report(first, ago(2), 'old summary')
        self.ingest(first)
        self.claude('s1', ago(2), ['brand new content'])
        self.assertEqual(M.backfill_plan(self.root, ['claude'])['rewritten'], ['claude s1'])
        second, _ = self.write_run()
        self.report(second, ago(2), 'rewrite summary')
        self.ingest(second)
        self.assertIn('rewrite summary', self.history(ago(2)))
        self.assertEqual(M.backfill_plan(self.root, ['claude'])['days'], {})

    def test_duplicate_run_still_skipped(self):
        self.claude('s1', ago(2), ['same'])
        one, _ = self.write_run()
        two, _ = self.write_run()
        self.report(one, ago(2), 'first summary')
        self.report(two, ago(2), 'second summary')
        self.ingest(one)
        self.ingest(two)
        self.assertNotIn('second summary', self.history(ago(2)))

    def test_legacy_manifest_retry_completes_ledger(self):
        self.claude('s1', ago(2), ['legacy content'])
        run, _ = self.write_run()
        self.report(run, ago(2), 'legacy summary')
        path = run / 'manifest.json'
        manifest = json.loads(path.read_text(encoding='utf-8'))
        del manifest['run_id']
        path.write_text(json.dumps(manifest), encoding='utf-8')
        M._write_history(self.root, ago(2), f'legacy summary\n→ source claude:s1 (import {run.name}/{ago(2)}/project)')
        self.ingest(run)
        self.assertEqual(self.history(ago(2)).count('legacy summary'), 1)
        self.assertEqual([r.get('id') for r in M.ledger(self.root)], ['s1'])
