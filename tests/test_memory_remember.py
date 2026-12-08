"""remember interop: install detection, version and entry-header guard, store resolution, and the
staging.lock contract (docs/spec/memory.md)."""
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import helpers
import sstack_memory as M

MEM = helpers.FIXTURES / 'memory'


class RememberEnv(helpers.TempEnv):
    """Temp HOME with a fake remember install and a project store for the temp repo."""

    def setUp(self):
        super().setUp()
        self._env = mock.patch.dict(os.environ, {'SSTACK_MEMORY': '1'})
        self._env.start()
        self.addCleanup(self._env.stop)

    def install(self, fixture='remember-0.43', entries=None):
        dest = self.home / '.claude' / 'plugins' / 'cache' / fixture
        shutil.copytree(MEM / fixture, dest)
        entries = entries or [{'scope': 'user', 'installPath': str(dest), 'version': 'ignored'}]
        self.write(self.home, '.claude/plugins/installed_plugins.json',
                   json.dumps({'version': 2, 'plugins': {M.REMEMBER_PLUGIN: entries}}))
        return dest

    def make_store(self, project_dir=None, status='ok', fmt='1'):
        store = self.root / '.remember'
        shutil.copytree(MEM / 'store' / '.remember', store)
        slug = store / 'tmp' / 'session-slug'
        text = slug.read_text(encoding='utf-8').replace('/repo', str(project_dir or self.root))
        text = text.replace('status=ok', 'status=' + status).replace('format=1', 'format=' + fmt)
        slug.write_text(text, encoding='utf-8')
        return store

    def bridged(self):
        self.install()
        return self.make_store()


class Detect(RememberEnv):
    def test_installed_version_and_path(self):
        dest = self.install()
        self.assertEqual(M.remember_install(), {'path': dest, 'version': '0.43.1'})

    def test_not_installed_notes_and_history_only(self):
        self.assertIsNone(M.remember_install())
        state = M.bridge_state(self.root)
        self.assertEqual((state['on'], state['reason']), (False, 'remember not installed'))
        M.note(self.root, 'still works', author='t')
        self.assertIn('still works', M.show(self.root, harness='pi'))
        self.assertEqual(M.recall(self.root, ['works'], ['remember']), [])

    def test_unreadable_install_record_is_absent(self):
        self.write(self.home, '.claude/plugins/installed_plugins.json', 'not json')
        self.assertIsNone(M.remember_install())


class Guard(RememberEnv):
    def test_043_on(self):
        store = self.bridged()
        state = M.bridge_state(self.root)
        self.assertEqual((state['on'], state['store'], state['version']), (True, store, '0.43.1'))

    def test_044_off(self):
        self.install('remember-0.44'); self.make_store()
        state = M.bridge_state(self.root)
        self.assertFalse(state['on'])
        self.assertIn('0.44.0 is not 0.43.x', state['reason'])
        M.note(self.root, 'notes unaffected', author='t')
        self.assertIn('notes unaffected', M.show(self.root))

    def test_header_mismatch_off(self):
        self.install('remember-badheader'); self.make_store()
        self.assertEqual(M.bridge_state(self.root)['reason'], 'remember entry header does not match')
        M.note(self.root, 'notes unaffected', author='t')

    def test_entry_header_timeout_off(self):
        dest = self.install(); self.make_store()
        with mock.patch.object(M.subprocess, 'run', side_effect=subprocess.TimeoutExpired('python3', 5)) as run:
            self.assertEqual(M.bridge_state(self.root)['reason'], 'remember entry_header check failed')
        args, kwargs = run.call_args
        self.assertEqual(args[0][1:], ['-B', '-m', 'pipeline.entry_header', '--ere', 'entry'])
        self.assertEqual((kwargs['cwd'], kwargs['timeout']), (dest, 5))

    def test_entry_header_leaves_no_bytecode(self):
        dest = self.install()
        self.assertTrue(M.entry_header_ere(dest))
        self.assertFalse(list(dest.rglob('__pycache__')))

    def test_user_scope_entry_preferred(self):
        old = self.install('remember-0.44')
        self.install('remember-0.43', entries=[
            {'scope': 'project', 'installPath': str(old), 'projectPath': str(self.root)},
            {'scope': 'user', 'installPath': str(self.home / '.claude/plugins/cache/remember-0.43')}])
        self.assertEqual(M.remember_install()['version'], '0.43.1')
        self.write(self.home, '.claude/plugins/installed_plugins.json', json.dumps(
            {'plugins': {M.REMEMBER_PLUGIN: [{'scope': 'project', 'installPath': str(old)}]}}))
        self.assertEqual(M.remember_install()['version'], '0.44.0')  # no user entry: the first one

    def test_memory_off_is_off(self):
        self.bridged()
        with mock.patch.dict(os.environ, {'SSTACK_MEMORY': '0'}):
            self.assertEqual(M.bridge_state(self.root)['reason'], 'memory off')


class Store(RememberEnv):
    def test_project_record_ok(self):
        store = self.make_store()
        self.assertEqual(M.store(self.root), (store, None))

    def test_worktree_project_dir_matches(self):
        subprocess.run(['git', '-C', str(self.root), 'commit', '-q', '--allow-empty', '-m', 'x'], check=True)
        tree = self.root.parent / 'tree'
        subprocess.run(['git', '-C', str(self.root), 'worktree', 'add', '-q', str(tree)], check=True)
        store = self.make_store(project_dir=tree)
        self.assertEqual(M.store(tree), (store, None))

    def test_external_mode_scan(self):
        shutil.copytree(MEM / 'store-external' / '.remember', self.home / '.remember')
        other = self.home / '.remember' / '-other' / 'tmp'
        other.mkdir(parents=True)
        (other / 'session-slug').write_text('format=1\nstatus=ok\nproject_dir=/elsewhere\n', encoding='utf-8')
        slug = self.home / '.remember' / '-repo' / 'tmp' / 'session-slug'
        slug.write_text(slug.read_text(encoding='utf-8').replace('/repo', str(self.root)), encoding='utf-8')
        self.make_store(project_dir='/not-used')  # a project store is ignored in external mode
        self.assertEqual(M.store(self.root), (self.home / '.remember' / '-repo', None))

    def test_missing_record_off(self):
        self.install()
        self.assertEqual(M.store(self.root), (None, 'no remember session-slug record'))
        self.assertEqual(M.bridge_state(self.root)['reason'], 'no remember session-slug record')

    def test_project_dir_mismatch_off(self):
        self.install(); self.make_store(project_dir='/elsewhere')
        state = M.bridge_state(self.root)
        self.assertEqual((state['on'], state['reason']), (False, 'remember session-slug record is for another project'))

    def test_status_not_ok_off(self):
        self.make_store(status='pending')
        self.assertIsNone(M.store(self.root)[0])
        self.assertIn('status=pending', M.store(self.root)[1])

    def test_status_reports_bridge(self):
        import contextlib, io
        self.bridged()
        with mock.patch.object(M.config, 'git_root', return_value=self.root), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(M.main(['status', '--json']), 0)
        data = json.loads(out.getvalue())
        self.assertEqual((data['bridge']['on'], data['bridge']['version']), (True, '0.43.1'))
        self.assertEqual(data['store'], str(self.root / '.remember'))

    def test_recall_reads_remember_only_when_bridged(self):
        self.make_store()
        self.assertEqual(M.recall(self.root, ['identity-marker'], ['remember']), [])
        self.install()
        hits = M.recall(self.root, ['identity-marker'], ['remember'])
        self.assertEqual([h['source'] for h in hits], ['remember:identity.md'])


class Lock(RememberEnv):
    def setUp(self):
        super().setUp()
        self.store = self.make_store()
        self.lock = self.store / 'tmp' / 'staging.lock'

    def held(self, pid=None, age=0):
        self.lock.mkdir()
        if pid is not None: (self.lock / 'pid').write_text(str(pid), encoding='utf-8')
        if age:
            t = time.time() - age
            os.utime(self.lock, (t, t))

    def test_live_holder_exit_2_nothing_written(self):
        self.held(pid=os.getpid())
        started = time.monotonic()
        with self.assertRaises(TimeoutError) as ctx:
            M.staging_append(self.store, '2026-12-01', '## 09:05 | main\nx', timeout=0.3)
        self.assertIsInstance(ctx.exception, OSError)  # main() maps OSError to exit 2
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse((self.store / 'today-2026-12-01.md').exists())
        self.assertEqual((self.lock / 'pid').read_text(encoding='utf-8'), str(os.getpid()))

    @unittest.skipIf(os.name == 'nt', 'POSIX pid takeover')
    def test_dead_pid_stolen_in_place(self):
        dead = subprocess.Popen([sys.executable, '-c', 'pass']); dead.wait()
        self.held(pid=dead.pid)
        inode = self.lock.stat().st_ino
        lock = M.RememberLock(self.store, timeout=1).acquire()
        self.assertEqual(self.lock.stat().st_ino, inode)  # the directory is never removed
        self.assertEqual((self.lock / 'pid').read_text(encoding='utf-8'), str(os.getpid()))
        self.assertFalse(list(self.lock.glob('pid.stealing.*')))
        lock.release()
        self.assertFalse(self.lock.exists())

    def test_no_pid_aged_adopted(self):
        self.held(age=31)
        lock = M.RememberLock(self.store, timeout=1).acquire()
        self.assertTrue((self.lock / lock.marker).exists())
        self.assertFalse((self.lock / 'adopt').exists())
        lock.release()
        self.assertFalse(self.lock.exists())

    def test_no_pid_young_waits(self):
        self.held(age=5)
        with self.assertRaises(TimeoutError):
            M.RememberLock(self.store, timeout=0.2).acquire()

    def test_stealing_claim_blocks_adopt(self):
        self.held(age=31)
        (self.lock / 'pid.stealing.1').write_text('1', encoding='utf-8')
        t = time.time() - 31
        os.utime(self.lock, (t, t))
        with self.assertRaises(TimeoutError):
            M.RememberLock(self.store, timeout=0.2).acquire()

    @unittest.skipIf(os.name == 'nt', 'POSIX writes a pid file')
    def test_posix_writes_pid(self):
        with M.RememberLock(self.store) as lock:
            self.assertEqual((self.lock / 'pid').read_text(encoding='utf-8'), str(os.getpid()))
            self.assertTrue((self.lock / lock.marker).exists())
        self.assertFalse(self.lock.exists())

    def test_windows_never_pid_check(self):
        self.held(pid=999999, age=60)
        with mock.patch.object(M, '_is_windows', return_value=True), \
                mock.patch.object(M.os, 'kill', side_effect=AssertionError('os.kill on Windows')) as kill:
            with self.assertRaises(TimeoutError):
                M.RememberLock(self.store, timeout=0.2).acquire()
        kill.assert_not_called()

    def test_windows_writes_no_pid(self):
        with mock.patch.object(M, '_is_windows', return_value=True):
            with M.RememberLock(self.store) as lock:
                self.assertEqual([p.name for p in self.lock.iterdir()], [lock.marker])
        self.assertFalse(self.lock.exists())

    def test_windows_adopt_30s(self):
        self.held(age=31)
        with mock.patch.object(M, '_is_windows', return_value=True), mock.patch.object(M.os, 'kill') as kill:
            lock = M.RememberLock(self.store, timeout=1).acquire()
            self.assertEqual([p.name for p in self.lock.iterdir()], [lock.marker])
            lock.release()
        kill.assert_not_called()
        self.assertFalse(self.lock.exists())

    def test_windows_numeric_pid_10min(self):
        self.held(pid=os.getpid(), age=601)  # a live pid: Windows can't tell, so only age counts
        with mock.patch.object(M, '_is_windows', return_value=True), mock.patch.object(M.os, 'kill') as kill:
            lock = M.RememberLock(self.store, timeout=1).acquire()
            self.assertEqual(sorted(p.name for p in self.lock.iterdir()), [lock.marker])
            lock.release()
        kill.assert_not_called()

    def test_non_numeric_pid_never_taken(self):
        self.held(age=3600)
        (self.lock / 'pid').write_text('abc', encoding='utf-8')
        t = time.time() - 3600
        os.utime(self.lock, (t, t))
        with self.assertRaises(TimeoutError):
            M.RememberLock(self.store, timeout=0.2).acquire()

    def test_release_leaves_someone_elses_lock(self):
        lock = M.RememberLock(self.store)
        self.held(pid=os.getpid())
        lock.release()
        self.assertTrue(self.lock.exists())
        (self.lock / lock.marker).write_text('', encoding='utf-8')
        (self.lock / 'pid').write_text('1', encoding='utf-8')  # our marker beside another owner's pid file
        lock.release()
        self.assertTrue(self.lock.exists())  # rmdir fails while their pid file is inside, on every platform
        self.assertFalse((self.lock / lock.marker).exists())

    def test_windows_adopted_lock_survives_stale_release(self):  # review-1 I4 (Sol's repro)
        with mock.patch.object(M, '_is_windows', return_value=True), mock.patch.object(M.os, 'kill') as kill:
            a = M.RememberLock(self.store).acquire()
            t = time.time() - 31
            os.utime(self.lock, (t, t))
            b = M.RememberLock(self.store, timeout=1).acquire()
            self.assertFalse((b.dir / a.marker).exists())  # the stale owner's marker went with the old dir
            self.assertEqual([p.name for p in self.lock.iterdir()], [b.marker])
            a.release()  # the paused stale owner wakes up
            self.assertTrue((self.lock / b.marker).exists())
            b.release()
        kill.assert_not_called()
        self.assertFalse(self.lock.exists())
        self.assertEqual([p.name for p in self.lock.parent.iterdir() if '.stale.' in p.name], [])

    def test_windows_aged_pid_replaced_not_reused(self):  # I4: the 10-min steal also gets a fresh dir
        self.held(pid=4242, age=601)
        (self.lock / 'owner.sstack.old').write_text('', encoding='utf-8')
        t = time.time() - 601
        os.utime(self.lock, (t, t))
        with mock.patch.object(M, '_is_windows', return_value=True), mock.patch.object(M.os, 'kill') as kill:
            lock = M.RememberLock(self.store, timeout=1).acquire()
            self.assertEqual([p.name for p in self.lock.iterdir()], [lock.marker])
            lock.release()
        kill.assert_not_called()
        self.assertFalse(self.lock.exists())

    def test_windows_release_race_keeps_successor(self):  # review-2 Sol 4
        """The stale owner passes its marker check, pauses, a successor takes over; release must not
        delete the successor's fresh dir. Two pause points: before the marker unlink, before rmdir."""
        for point in ('unlink', 'rmdir'):
            with self.subTest(point), mock.patch.object(M, '_is_windows', return_value=True), \
                    mock.patch.object(M.os, 'kill'):
                a = M.RememberLock(self.store).acquire()
                t = time.time() - 31
                os.utime(self.lock, (t, t))
                successor = []

                def take_over():  # the dir looks stale again (a's unlink touched it) and b adopts it
                    if successor: return
                    os.utime(self.lock, (t, t))
                    successor.append(M.RememberLock(self.store, timeout=1).acquire())
                real_unlink, real_rmdir, real_rmtree = Path.unlink, M.os.rmdir, M.shutil.rmtree

                def unlink(path, *args, **kw):
                    if point == 'unlink' and path.name == a.marker: take_over()
                    return real_unlink(path, *args, **kw)

                def rmdir(path, *args, **kw):
                    if point == 'rmdir' and Path(path) == self.lock: take_over()
                    return real_rmdir(path, *args, **kw)

                def rmtree(path, *args, **kw):
                    if Path(path) == self.lock: take_over()
                    return real_rmtree(path, *args, **kw)
                with mock.patch.object(Path, 'unlink', unlink), mock.patch.object(M.os, 'rmdir', rmdir), \
                        mock.patch.object(M.shutil, 'rmtree', rmtree):
                    a.release()
                b = successor[0]
                self.assertTrue((self.lock / b.marker).exists(), point)
                b.release()
                self.assertFalse(self.lock.exists())
                self.assertEqual([p.name for p in self.lock.parent.iterdir() if '.stale.' in p.name], [])

    def test_remember_format_separator(self):
        path = M.staging_append(self.store, '2026-12-01', '## 09:05 | main\nfirst summary\n')
        M.staging_append(self.store, '2026-12-01', '## 10:10 | feat/x\nsecond summary')
        self.assertEqual(path.read_text(encoding='utf-8'),
                         '## 09:05 | main\nfirst summary\n\n## 10:10 | feat/x\nsecond summary\n')
        self.assertFalse(self.lock.exists())

    def test_append_to_existing_without_trailing_newline_ok(self):
        (self.store / 'today-2026-12-02.md').write_text('## 08:00 | main\nlive', encoding='utf-8')
        M.staging_append(self.store, '2026-12-02', '## 09:00 | main\nours')
        self.assertIn('live\n## 09:00 | main\nours\n', (self.store / 'today-2026-12-02.md').read_text(encoding='utf-8'))

    def test_bad_day_and_header_refused(self):
        for day, text in (('2026-12-01.done', '## 09:05 | b\nx'), ('2026-12-01', 'no header')):
            with self.assertRaises(ValueError):
                M.staging_append(self.store, day, text)
        self.assertFalse(list(self.store.glob('today-2026-12-01*.md')))

    def test_remember_today_uses_tz(self):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo('Pacific/Kiritimati'); ZoneInfo('Etc/GMT+12')
        except Exception:
            self.skipTest('no tz database on this host')
        with mock.patch.dict(os.environ, {'REMEMBER_TZ': 'Pacific/Kiritimati'}):
            kiritimati = M.remember_today()
        with mock.patch.dict(os.environ, {'REMEMBER_TZ': 'Etc/GMT+12'}):
            baker = M.remember_today()
        self.assertNotEqual(kiritimati, baker)  # 26 hours apart: never the same date


if __name__ == '__main__':
    unittest.main()


class StaleMarkers(unittest.TestCase):
    """review-3 (Sol 3): a POSIX takeover clears the dead owner's marker, so release removes the dir."""

    @unittest.skipIf(sys.platform == 'win32', 'POSIX pid steal')
    def test_steal_from_dead_pid_then_release_frees_lock(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            dead = subprocess.Popen([sys.executable, '-c', 'pass'])
            dead.wait()
            store = Path(tmp)
            d = store / 'tmp' / 'staging.lock'
            d.mkdir(parents=True)
            (d / 'pid').write_text(str(dead.pid))
            (d / 'owner.sstack.crashed').write_text('')
            M.RememberLock(store, timeout=.5).acquire().release()
            self.assertFalse(d.exists())
            M.RememberLock(store, timeout=.1).acquire().release()
