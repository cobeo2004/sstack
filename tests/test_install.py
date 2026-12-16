import os, shutil, subprocess, sys, tomllib, unittest
from pathlib import Path

from helpers import TempEnv, REPO, can_symlink, link_or_copy, NO_SYMLINK
from test_skills import SKILLS_SET

MARK = "For engineering tasks, start with the sstack skill. <!-- sstack -->"


class InstallTests(TempEnv):
    def setUp(self):
        super().setUp()
        shutil.rmtree(self.home / ".sstack")  # a fresh machine: install creates the profile
        self.src = self.root / "sstack"
        (self.src / "bin").mkdir(parents=True)
        shutil.copy(REPO / "bin/sstack-install", self.src / "bin")
        for d in ("lib", "defaults"):
            link_or_copy(self.src / d, REPO / d)
        for s in ("sstack", "work"):
            (self.src / "skills" / s).mkdir(parents=True)
            (self.src / "skills" / s / "SKILL.md").write_text(f"---\nname: {s}\n---\n")
        h = self.home
        (h / ".claude/skills/work").mkdir(parents=True)
        (h / ".claude/skills/work/SKILL.md").write_text("old work")
        (h / ".claude/CLAUDE.md").write_text("# mine\n")
        (h / ".codex/skills").mkdir(parents=True)

    def install(self, *args):
        r = subprocess.run([sys.executable, str(self.src / "bin/sstack-install"), *args],
                           env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def install_without_symlink_privilege(self, *args, extra_prelude=""):
        prelude = """import os, runpy, sys
class NoPrivilege(OSError):
    winerror = 1314
def fail(*args, **kwargs):
    raise NoPrivilege('symlink privilege required')
os.symlink = fail
""" + extra_prelude + """
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        r = subprocess.run([sys.executable, "-c", prelude, str(self.src / "bin/sstack-install"), *args],
                           env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_install_without_symlink_privilege(self):
        self.install_without_symlink_privilege()
        skill = self.home / ".claude/skills/sstack"
        self.assertTrue(skill.is_dir())
        self.assertFalse(skill.is_symlink())
        self.assertEqual((skill / "SKILL.md").read_text(), (self.src / "skills/sstack/SKILL.md").read_text())
        self.assertEqual((self.home / ".claude/skills/work.bak/SKILL.md").read_text(), "old work")
        self.install_without_symlink_privilege()
        self.assertEqual(sorted(p.name for p in skill.parent.iterdir()), ["sstack", "work", "work.bak"])
        self.install_without_symlink_privilege("--uninstall")
        self.assertEqual(sorted(p.name for p in skill.parent.iterdir()), ["work.bak"])

    def test_failed_junction_with_directory_falls_back_to_copy(self):
        prelude = """import types
try:
    import _winapi  # Windows: patch the real module, subprocess needs the rest of it
except ImportError:
    _winapi = sys.modules['_winapi'] = types.ModuleType('_winapi')
def fail_junction(src, dst):
    os.mkdir(dst)
    raise OSError('junction failed')
_winapi.CreateJunction = fail_junction
"""
        self.install_without_symlink_privilege(extra_prelude=prelude)
        skill = self.home / ".claude/skills/sstack"
        self.assertTrue((skill / ".sstack-copy").is_file())
        self.assertEqual((skill / "SKILL.md").read_text(), (self.src / "skills/sstack/SKILL.md").read_text())
        self.install_without_symlink_privilege("--uninstall", extra_prelude=prelude)
        self.assertEqual(sorted(p.name for p in skill.parent.iterdir()), ["work.bak"])

    def snapshot(self):
        return sorted((str(p.relative_to(self.home)), p.is_symlink()) for p in self.home.rglob("*"))

    def test_links_created_in_existing_dirs_only(self):
        self.install()
        for d in (".claude/skills", ".codex/skills"):
            link = self.home / d / "sstack"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), (self.src / "skills/sstack").resolve())
        self.assertFalse((self.home / ".agents").exists())
        self.assertFalse((self.home / ".cursor").exists())
        self.assertTrue((self.home / ".sstack").is_dir())
        self.assertEqual((self.home / ".sstack/config.toml").read_text(), (REPO / "defaults/config.toml").read_text())
        self.assertTrue((self.home / ".sstack/roles/review.toml").is_file())
        self.assertFalse((self.home / ".sstack/steps/gate/run.sh").exists())  # code stays in the template

    def _install_real_skills(self):
        shutil.rmtree(self.src / "skills")
        shutil.copytree(REPO / "skills", self.src / "skills")
        shutil.rmtree(self.home / ".claude/skills/work")
        self.install()

    def test_installed_skill_names_equal_skill_set(self):
        self._install_real_skills()
        d = self.home / ".claude/skills"
        self.assertEqual({p.name for p in d.iterdir()}, SKILLS_SET)
        for name in sorted(SKILLS_SET):
            skill = d / name / "SKILL.md"
            self.assertTrue(skill.is_file(), skill)
            self.assertTrue(skill.read_text(encoding="utf-8").strip(), skill)

    def test_removed_skills_return_without_backups(self):
        self._install_real_skills()
        d = self.home / ".claude/skills"
        removed = ("craft", "debug", "security-review", "migrate")
        for name in removed:
            p = d / name
            if p.is_symlink():
                p.unlink()
            elif p.is_dir():
                try:
                    p.rmdir()
                except OSError:
                    shutil.rmtree(p)
            else:
                p.unlink()
        self.assertFalse(any((d / name).exists() for name in removed))
        self.install()
        self.assertEqual({p.name for p in d.iterdir()}, SKILLS_SET)
        for name in removed:
            self.assertTrue((d / name / "SKILL.md").is_file(), name)
        self.assertEqual([p.name for p in d.iterdir() if ".bak" in p.name], [])

    def test_profile_is_never_overwritten_and_dry_run_writes_nothing(self):
        out = self.install("--dry-run")
        self.assertIn("would copy config.toml", out)
        self.assertFalse((self.home / ".sstack").exists())
        self.install()
        pi = self.home / ".sstack/harnesses/pi.toml"
        pi.write_text(pi.read_text() + "# mine\n")
        before = pi.read_bytes()
        out = self.install()
        self.assertEqual(pi.read_bytes(), before)
        self.assertIn("is in sync with", out)

    def test_clash_backed_up(self):
        out = self.install()
        self.assertEqual((self.home / ".claude/skills/work.bak/SKILL.md").read_text(), "old work")
        self.assertTrue((self.home / ".claude/skills/work").is_symlink())
        self.assertIn("SessionEnd", out)

    def test_hook_snippets_for_detected_harnesses_only(self):
        settings = self.home / ".claude/settings.json"
        out = self.install()
        hook = str(self.src / "bin/sstack-hook")
        self.assertIn(f"{hook} post-edit --harness claude", out)
        self.assertIn(f"{hook} post-edit --harness codex", out)
        self.assertIn(f"{hook} session-end --harness codex", out)
        self.assertNotIn("--harness cursor", out)
        self.assertNotIn("pi-sstack.ts", out)
        self.assertFalse(settings.exists())
        self.assertFalse((self.home / ".codex/hooks.json").exists())

    def test_shared_agents_dir_gets_codex_snippet(self):
        shutil.rmtree(self.home / ".codex")
        (self.home / ".agents/skills").mkdir(parents=True)
        out = self.install()
        self.assertEqual(out.count("--harness codex"), 2)  # post-edit + session-end, printed once

    def test_pi_snippet_points_at_extension(self):
        (self.home / ".pi/agent/skills").mkdir(parents=True)
        self.assertIn(str(self.src / "defaults/hooks/pi-sstack.ts"), self.install())
        self.assertFalse((self.home / ".pi/agent/extensions").exists())

    def test_rerun_idempotent(self):
        self.install(); self.install()
        names = sorted(p.name for p in (self.home / ".claude/skills").iterdir())
        self.assertEqual(names, ["sstack", "work", "work.bak"])
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_text().count(MARK), 1)

    def test_marked_line_added_once(self):
        self.install()
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_text(), f"# mine\n\n{MARK}\n")
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())

    @unittest.skipUnless(can_symlink(), NO_SYMLINK)
    def test_uninstall_removes_only_ours(self):
        foreign = self.root / "foreign"; foreign.mkdir()
        (self.home / ".claude/skills/other").symlink_to(foreign)
        self.install()
        out = self.install("--uninstall")
        names = sorted(p.name for p in (self.home / ".claude/skills").iterdir())
        self.assertEqual(names, ["other", "work.bak"])
        self.assertEqual((self.home / ".claude/CLAUDE.md").read_text(), "# mine\n")
        self.assertIn("work.bak", out)

    def test_dry_run_changes_nothing(self):
        before = self.snapshot()
        out = self.install("--dry-run")
        self.assertEqual(self.snapshot(), before)
        self.assertIn("link", out)
        self.assertIn("work.bak", out)

    def test_setup_templates_are_split(self):
        templates = REPO / "skills/setup/templates"
        config = (templates / "config.toml").read_text()
        project = tomllib.loads((templates / "project.toml").read_text())
        self.assertNotIn("[project]", config)
        self.assertIn(".sstack/local/", config)
        self.assertIn("verify", project)
        self.assertIn("test", project)
