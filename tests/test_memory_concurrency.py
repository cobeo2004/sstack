import os
import subprocess
import sys
import unittest
from pathlib import Path
import helpers


class Concurrency(helpers.TempEnv):
    def test_parallel_notes_all_kept(self):
        script = "import sys; sys.path.insert(0, sys.argv[1]); import sstack_memory as m; from pathlib import Path; [m.note(Path(sys.argv[2]), 'note-%s-%s' % (sys.argv[3], i), max_kb=1024) for i in range(20)]"
        cmd = [sys.executable, '-c', script, str(helpers.REPO / 'lib'), str(self.root)]
        env = dict(os.environ, SSTACK_MEMORY='1', PYTHONDONTWRITEBYTECODE='1')
        procs = [subprocess.Popen(cmd + [str(i)], cwd=self.root, env=env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for i in range(8)]
        for p in procs:
            _, err = p.communicate()
            self.assertEqual(p.returncode, 0, err)
        import sstack_memory as M
        text = M.scope_path(self.root, 'project').read_text()
        for i in range(8):
            for j in range(20): self.assertIn(f'note-{i}-{j}\n', text)

    def test_parallel_staging_appends_well_formed(self):
        import re
        store = self.root / '.remember'
        (store / 'tmp').mkdir(parents=True)
        script = ("import sys; sys.path.insert(0, sys.argv[1]); import sstack_memory as m; "
                  "[m.staging_append(sys.argv[2], '2026-12-01', '## 09:%02d | p%s\\nsummary %s-%s\\nline two' "
                  "% (i, sys.argv[3], sys.argv[3], i), timeout=30) for i in range(10)]")
        cmd = [sys.executable, '-c', script, str(helpers.REPO / 'lib'), str(store)]
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1')
        procs = [subprocess.Popen(cmd + [str(i)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                 for i in range(6)]
        for p in procs:
            _, err = p.communicate()
            self.assertEqual(p.returncode, 0, err)
        text = (store / 'today-2026-12-01.md').read_text(encoding='utf-8')
        self.assertTrue(text.endswith('line two\n') and not text.startswith('\n'))
        entries = text[:-1].split('\n\n')
        self.assertEqual(len(entries), 60)
        for entry in entries:
            self.assertRegex(entry, r'^## 09:\d\d \| p\d\nsummary \d-\d\nline two$')
        self.assertEqual({e.split('\n')[1] for e in entries}, {f'summary {i}-{j}' for i in range(6) for j in range(10)})
        self.assertFalse((store / 'tmp' / 'staging.lock').exists())
