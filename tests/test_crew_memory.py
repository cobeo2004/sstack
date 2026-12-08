"""Crew and memory (R20-R22): `sstack-crew note`, memory in briefs, automatic events, `adopt`."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from helpers import REPO, FAKES, TempEnv
import test_crew_cli
from test_dispatch import T3_CLI
import sstack_crew as crew
import sstack_memory as M

MEMBER = '---\nharness: codex\n---\nBuild.\n'


class CrewMemoryEnv(TempEnv):
    run_crew = test_crew_cli.CrewCLITests.run_crew
    memory = True

    def setUp(self):
        super().setUp()
        self.e = {'SSTACK_CREW': '1', 'T3CODE_THREAD_ID': 'captain-id', 'T3CODE_CLI_PATH': T3_CLI}
        if self.memory:
            self.e['SSTACK_MEMORY'] = '1'
        r = self.run_crew('captain', **self.e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write(self.home / '.sstack', 'crew/members/eng.md', MEMBER)

    def mem(self, name):
        return M.paths(self.root)['repo'] / name

    def brief(self, name='eng'):
        return (crew.state_dir(self.root) / 'briefs' / (name + '.md')).read_text(encoding='utf-8')

    def hire(self, name='eng', **extra):
        r = self.run_crew('hire', name, **self.e, **extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r


class CrewMemory(CrewMemoryEnv):
    def test_repo_key_is_crews(self):
        self.assertEqual(M.paths(self.root)['repo'].name, crew.repo_key(self.root))  # A2

    def test_crew_note_member_scope(self):
        self.hire()
        r = self.run_crew('note', 'eng decided: use sqlite', '--as', 'eng', **self.e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout.strip(), r'^n-[0-9a-f]{8}$')
        text = self.mem('member-eng.md').read_text(encoding='utf-8')
        self.assertRegex(text, r'^### \S+ \| eng \| n-[0-9a-f]{8}\neng decided: use sqlite\n')
        r = self.run_crew('note', 'captain: ship on friday', **self.e)  # the Captain, by thread id
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_crew('note', 'shared handoff', '--crew', '--as', 'eng', **self.e)
        self.assertEqual(r.returncode, 0, r.stderr)
        shared = self.mem('crew.md').read_text(encoding='utf-8')
        self.assertIn('| captain | ', shared)
        self.assertIn('captain: ship on friday\n', shared)
        self.assertIn('shared handoff\n', shared)
        self.assertNotIn('shared handoff', self.mem('member-eng.md').read_text(encoding='utf-8'))
        r = self.run_crew('note', 'who', '--as', 'nobody', **self.e)
        self.assertEqual(r.returncode, 1)

    def test_hire_brief_has_scopes(self):
        M.note(self.root, 'crew-wide fact', 'crew', author='captain', max_kb=64)
        M.note(self.root, 'eng private fact', 'member:eng', author='eng', max_kb=64)
        M.note(self.root, 'other member fact', 'member:ops', author='ops', max_kb=64)
        self.hire()
        brief = self.brief()
        self.assertIn('## sstack memory', brief)
        self.assertIn('crew-wide fact', brief)
        self.assertIn('eng private fact', brief)
        self.assertNotIn('other member fact', brief)
        self.assertIn('sstack-crew note "…" --as eng', brief)

    def test_rehire_brief(self):
        self.hire()
        state = crew.state_dir(self.root)
        with crew.locked(state):
            roster = crew.read_roster(state)
            roster['members']['eng']['status'] = 'lost'
            crew.write_roster(state, roster)
        M.note(self.root, 'eng was halfway through the migration', 'member:eng', author='eng', max_kb=64)
        self.hire()
        self.assertIn('eng was halfway through the migration', self.brief())

    def test_captain_takeover_prints_scopes(self):
        M.note(self.root, 'crew plan: three phases', 'crew', author='captain', max_kb=64)
        M.note(self.root, 'captain todo: review eng', 'member:captain', author='captain', max_kb=64)
        r = self.run_crew('captain', '--takeover', **{**self.e, 'T3CODE_THREAD_ID': 'second'})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('## sstack memory', r.stdout)
        self.assertIn('crew plan: three phases', r.stdout)
        self.assertIn('captain todo: review eng', r.stdout)

    def test_events_hire_lost_fire_disband(self):
        self.hire()
        self.assertEqual(self.run_crew('roster', **self.e, FAKE_T3_GONE='thr-1').returncode, 0)
        self.write(self.home / '.sstack', 'crew/members/ops.md', MEMBER)
        self.hire('ops')
        r = self.run_crew('fire', 'ops', **self.e)
        self.assertIn(r.returncode, (0, 4), r.stderr)
        r = self.run_crew('disband', **self.e)
        self.assertIn(r.returncode, (0, 4), r.stderr)
        text = self.mem('crew.md').read_text(encoding='utf-8')
        bodies = [e.split('\n', 1)[1].strip() for e in M._entries(text)]
        self.assertEqual(bodies, ['hired eng (parent captain)', 'lost eng', 'hired ops (parent captain)',
                                  'fired ops', 'disbanded'])
        self.assertEqual({M.ENTRY.match(e).group(2) for e in M._entries(text)}, {'crew'})

    def test_memory_failure_never_fails_crew(self):
        self.local_cfg('[memory]\nmemory_max_kb = 0\n')  # a bad [memory] value
        r = self.run_crew('hire', 'eng', **self.e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('sstack-crew: memory:', r.stderr)


class CrewMemoryOff(CrewMemoryEnv):
    memory = False

    def test_memory_off_crew_unaffected(self):
        self.hire()
        brief = self.brief()
        self.assertNotIn('sstack memory', brief)
        self.assertNotIn('sstack-crew note "…" --as eng', brief)
        self.assertIn('Nothing polls.\n\n', brief)
        r = self.run_crew('note', 'x', '--as', 'eng', **self.e)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stdout.strip(), M.OFF)
        r = self.run_crew('fire', 'eng', **self.e)
        self.assertIn(r.returncode, (0, 4), r.stderr)
        self.assertFalse((self.home / '.sstack' / 'memory').exists())


class Adopt(CrewMemoryEnv):
    def adopt(self, name='eng', thread='thr-x', *extra, **env):
        return self.run_crew('adopt', name, '--thread', thread, '--harness', 'codex', *extra, **{**self.e, **env})

    def t3_thread(self, thread='thr-x'):
        d = self.home / 't3-fixture'
        d.mkdir(exist_ok=True)
        day = (datetime.now(timezone.utc) - timedelta(days=2)).strftime('%Y-%m-%dT12:00:00.000Z')
        (d / f'show-{thread}.json').write_text(json.dumps({
            'thread': {'threadId': thread, 'worktreePath': str(self.root), 'updatedAt': day},
            'messages': [{'role': 'user', 'text': 'adopt-user-marker'},
                         {'role': 'assistant', 'text': 'adopt-assistant-marker'}]}), encoding='utf-8')
        return {'FAKE_T3_DIR': str(d)}

    def test_registers_live_member(self):
        r = self.adopt(**self.t3_thread())
        self.assertEqual(r.returncode, 0, r.stderr)
        member = crew.read_roster(crew.state_dir(self.root))['members']['eng']
        self.assertEqual((member['id'], member['address'], member['status']), ('thr-x', 'thr-x', 'live'))
        self.assertEqual((member['parent'], member['depth'], member['ade']), ('captain', 1, 't3'))
        self.assertIn('adopted eng: thr-x', r.stdout)

    def test_stub_created(self):
        r = self.adopt('ops', **self.t3_thread())
        self.assertEqual(r.returncode, 0, r.stderr)
        stub = self.home / '.sstack/crew/members/ops.md'
        self.assertEqual(stub.read_text(encoding='utf-8'), '---\nharness: codex\n---\n')
        before = (self.home / '.sstack/crew/members/eng.md').read_bytes()
        self.assertEqual(self.adopt('eng', 'thr-y').returncode, 0)
        self.assertEqual((self.home / '.sstack/crew/members/eng.md').read_bytes(), before)

    def test_identity_message_sent(self):
        r = self.adopt(**self.t3_thread())
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = (self.home / 'calls').read_text(encoding='utf-8')
        self.assertIn('thread send thr-x', calls)
        message = next(m for m in crew.fold(crew.state_dir(self.root)).values() if m['to'] == 'eng')
        self.assertEqual((message['from'], message['status']), ('captain', 'delivered'))
        self.assertIn('joined the project crew as eng', message['text'])
        self.assertIn('sstack-crew send captain', message['text'])
        self.assertIn('sstack-crew note', message['text'])

    def test_backfill_line_member_scope(self):
        r = self.adopt(**self.t3_thread())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('sstack-dispatch scout', r.stdout)
        self.assertIn('sstack-memory backfill --ingest', r.stdout)
        run = M.latest_run(self.root)
        manifest = json.loads((run / 'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['scope'], 'member:eng')
        extract = next(run.glob('day-*/extract.md')).read_text(encoding='utf-8')
        self.assertIn('adopt-user-marker', extract)
        self.assertIn('t3 thread show thr-x', (self.home / 'calls').read_text(encoding='utf-8'))

    def test_memory_off_skips_backfill(self):
        env = {k: v for k, v in self.e.items() if k != 'SSTACK_MEMORY'}
        r = self.run_crew('adopt', 'eng', '--thread', 'thr-x', '--harness', 'codex', **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('thread not backfilled', r.stdout)
        self.assertFalse((self.root / '.sstack' / 'runs').exists())

    def test_caps_and_clash_refused(self):
        env = self.t3_thread()
        self.assertEqual(self.adopt(**env).returncode, 0)
        r = self.adopt(**env)
        self.assertEqual(r.returncode, 1)
        self.assertIn('already live', r.stderr)
        r = self.adopt('ops', 'thr-x', **env)
        self.assertEqual(r.returncode, 1)
        self.assertIn('already crew member eng', r.stderr)
        r = self.adopt('captain', 'thr-z', **env)
        self.assertEqual(r.returncode, 1)
        r = self.run_crew('adopt', 'ops', '--thread', 'thr-z', '--harness', 'nope', **self.e)
        self.assertEqual(r.returncode, 1)
        self.local_cfg('[crew]\nmax_live = 1\n')
        r = self.adopt('ops', 'thr-z', **env)
        self.assertEqual(r.returncode, 6, r.stderr)
        self.assertNotIn('ops', crew.read_roster(crew.state_dir(self.root))['members'])

    def test_non_t3_exit_5(self):
        env = {'SSTACK_CREW': '1', 'SSTACK_MEMORY': '1', 'ORCA_AGENT_SESSION_ID': 'captain-id',
               'FAKE_ORCA_IDS': '1', 'PATH': str(FAKES) + os.pathsep + os.environ['PATH']}
        r = self.run_crew('adopt', 'eng', '--thread', 'x', '--harness', 'codex', **env)
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn('adopt supports T3 only', r.stdout)


class AdoptReview1(Adopt):
    """review-1 I10 (malformed T3 metadata, memory errors) and I12 (a thread touched today)."""

    def test_live_thread_backfilled_today(self):  # I12: adopt sends a message first, so updatedAt is now
        env = self.t3_thread()
        show = Path(env['FAKE_T3_DIR']) / 'show-thr-x.json'
        data = json.loads(show.read_text(encoding='utf-8'))
        data['thread']['updatedAt'] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')
        show.write_text(json.dumps(data), encoding='utf-8')
        r = self.adopt(**env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('nothing new to import', r.stdout)
        extract = next(M.latest_run(self.root).glob('day-*/extract.md')).read_text(encoding='utf-8')
        self.assertIn('adopt-user-marker', extract)

    def test_malformed_thread_metadata_adopts(self):  # I10 (Sol's repro)
        env = self.t3_thread()
        show = Path(env['FAKE_T3_DIR']) / 'show-thr-x.json'
        show.write_text(json.dumps({'thread': ['malformed'], 'messages': []}), encoding='utf-8')
        r = self.adopt(**env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertIn('skipped: t3 thread thr-x: unknown format', r.stdout)
        self.assertEqual(crew.read_roster(crew.state_dir(self.root))['members']['eng']['status'], 'live')

    def test_memory_crash_never_changes_exit(self):  # I10: any memory error is a warning
        shim = self.home / 'shim'
        shim.mkdir()
        (shim / 'sitecustomize.py').write_text(
            f'import sys\nsys.path.insert(0, {str(REPO / "lib")!r})\nimport sstack_memory\n'
            'def boom(argv=None):\n    raise AttributeError("memory exploded")\n'
            'sstack_memory.main = boom\n', encoding='utf-8')
        r = self.adopt(**self.t3_thread(), PYTHONPATH=str(shim))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('sstack-crew: memory: backfill failed (AttributeError: memory exploded)', r.stderr)
        self.assertNotIn('Traceback', r.stderr)


class BriefText(CrewMemoryEnv):
    def test_note_before_turn_end(self):
        self.hire()
        self.assertIn('before ending a turn', self.brief())
        for path in (REPO / 'defaults/ades/crew/t3.md', REPO / 'defaults/ades/crew/orca.md',
                     REPO / 'skills/crew/SKILL.md'):
            text = path.read_text(encoding='utf-8')
            self.assertIn('sstack-crew note', text, path)
            self.assertIn('before ending a turn', text, path)
