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
