import re, unittest
from pathlib import Path

from helpers import REPO

SKILLS = REPO / "skills"
ADES = REPO / "defaults" / "ades"
ROUTER = SKILLS / "sstack" / "SKILL.md"
FORBIDDEN = ["Agent(", "Task(", "AskUserQuestion", "EnterPlanMode", "ExitPlanMode", "TodoWrite"]
ADE_ONLY = re.compile(r"delegate_task|preview_\w*|device_\w*|\bt3\s+thread\b|"
                       r"\borca\s+[a-z]+|conductor\s+workspace", re.I)
# one per known bypass of an earlier, narrower regex
ADE_BYPASSES = ["the `preview_*` tools", "`device_*` tools", "t3 thread start --wait",
                "orca goto --url", "Conductor workspace create", "mcp__t3-code__delegate_task",
                "t3  thread start", "orca\tgoto", "Conductor  workspace create"]
SKILLS_SET = {"crew", "sstack", "setup", "work", "grill", "swarm", "review", "unslop", "babysit", "how", "why",
          "diagram", "code-graph", "reflect", "practices", "overnight", "wiki", "memory", "craft",
          "debug", "security-review", "migrate"}


def skill_files():
    return sorted(SKILLS.glob("*/SKILL.md"))


def skill_text_files():
    return sorted(p for p in SKILLS.rglob("*") if p.is_file())


def frontmatter(text):
    lines = text.split("\n")
    if lines[0] != "---":
        return None
    end = lines.index("---", 1)
    return dict(l.split(": ", 1) for l in lines[1:end] if ": " in l)


def strip_code(text):
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


class SkillLint(unittest.TestCase):
    def test_frontmatter(self):
        self.assertTrue(skill_files())
        for f in skill_files():
            fm = frontmatter(f.read_text(encoding="utf-8"))
            self.assertIsNotNone(fm, f)
            self.assertEqual(fm.get("name"), f.parent.name, f)
            self.assertGreater(len(fm.get("description", "")), 20, f)

    def test_length_caps(self):
        for f in skill_files():
            cap = 200 if f.parent.name == "sstack" else 150
            self.assertLessEqual(len(f.read_text(encoding="utf-8").splitlines()), cap, f)
        for f in (SKILLS / "sstack" / "principles").glob("*.md"):
            self.assertLessEqual(len(f.read_text(encoding="utf-8").splitlines()), 30, f)
        for f in ADES.glob("*.md"):
            self.assertLessEqual(len(f.read_text(encoding="utf-8").splitlines()), 120, f)

    def test_testing_surfaces_wired(self):
        t = (SKILLS / "work" / "testing.md").read_text(encoding="utf-8")
        for surface in ("## Code", "## Browser", "## Mobile"):
            self.assertIn(surface, t)
        for f in (SKILLS / "work" / "SKILL.md", SKILLS / "setup" / "SKILL.md"):
            self.assertIn("testing.md", f.read_text(encoding="utf-8"), f)
        self.assertIn("active ADE's note", t)
        self.assertFalse((SKILLS / "sstack" / "harness-notes" / "ade.md").exists())
        for f in (SKILLS / "sstack" / "harness-notes").glob("*.md"):
            text = f.read_text(encoding="utf-8")
            for verb in ("| drive a browser |", "| drive a device |"):
                self.assertIn(verb, text, f"{f}: {verb}")
            self.assertIn("the active ADE's note", text, f)

    def test_no_claude_only_tools(self):
        for f in SKILLS.rglob("*.md"):
            if "harness-notes" in f.parts:
                continue
            text = f.read_text(encoding="utf-8")
            for tok in FORBIDDEN:
                self.assertNotIn(tok, text, f"{f}: {tok}")

    def test_ade_tools_only_in_notes(self):
        for f in skill_text_files():
            self.assertNotRegex(f.read_text(errors="replace"), ADE_ONLY, f)

    def test_ade_lint_catches_bypasses(self):
        for text in ADE_BYPASSES:
            self.assertRegex(text, ADE_ONLY)

    def test_router_owns_dispatch(self):
        router = ROUTER.read_text(encoding="utf-8")
        self.assertIn("sstack-dispatch ade", router)
        delegation = router.split("## Delegation", 1)[1].split("\n## ", 1)[0]
        self.assertIn("`record`", delegation)
        self.assertIn("`4`", delegation)
        for f in SKILLS.rglob("*.md"):
            if f == ROUTER:
                continue
            self.assertNotIn("sstack-dispatch", f.read_text(encoding="utf-8"), f)

    def test_ade_notes(self):
        for toml in ADES.glob("*.toml"):
            note = toml.with_suffix(".md")
            self.assertTrue(note.exists(), f"missing note for {toml.name}")
            text = note.read_text(encoding="utf-8")
            self.assertNotIn("PLACEHOLDER", text, note)
            for heading in ("## Delegation", "## Browser", "## Device", "## Capture"):
                self.assertIn(heading, text, note)

    def test_relative_links_resolve(self):
        for f in list(SKILLS.rglob("*.md")) + list(ADES.glob("*.md")):
            for target in re.findall(r"\]\(([^)\s]+)\)", strip_code(f.read_text(encoding="utf-8"))):
                if re.match(r"[a-z]+:", target) or target.startswith("#"):
                    continue
                path = target.split("#")[0]
                self.assertTrue((f.parent / path).exists(), f"{f}: broken link {target}")

    def test_skill_set(self):
        self.assertEqual({f.parent.name for f in skill_files()}, SKILLS_SET)

    def test_work_traceability_reference(self):
        trace = SKILLS / "work" / "traceability.md"
        self.assertTrue(trace.exists(), trace)
        self.assertIn("traceability.md", (SKILLS / "work" / "SKILL.md").read_text(encoding="utf-8"))

HOOK_ROWS = ["| post-edit hook |", "| end-of-session hook |", "| session-start hook |"]  # one per sstack hook (docs/spec/hooks.md)


class HookRows(unittest.TestCase):
    def test_every_harness_note_has_every_hook_row(self):
        for f in (SKILLS / "sstack" / "harness-notes").glob("*.md"):
            text = f.read_text(encoding="utf-8")
            for row in HOOK_ROWS:
                self.assertIn(row, text, f"{f}: add a row (snippet, or `none: <reason>`)")


class WorkflowSkillText(unittest.TestCase):
    """Answer key: skill text follows the step folders (decisions R4, R8, R16, R17)."""

    def test_work_keeps_playbook_overrides_and_routes_through_steps(self):
        work = (SKILLS / "work" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("## Repo playbook overrides", work)
        self.assertIn("steps.md", work)
        steps = (SKILLS / "work" / "steps.md").read_text(encoding="utf-8")
        for needle in ("sstack-workflow", "exit 5", "run gate", "findings.json", "STOP", "GATE"):
            self.assertIn(needle, steps, needle)
        self.assertNotIn("Phase 0", work + steps)

    def test_review_scores_on_the_rubric(self):
        review = (SKILLS / "review" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("min_score", review)
        self.assertIn("findings.json", review)
        lenses = (SKILLS / "review" / "references" / "lenses.md").read_text(encoding="utf-8")
        self.assertRegex(lenses, r"1[–-]10")
        for anchor in ("10", "7", "5", "4"):
            self.assertIn(anchor, lenses)

class CrewSkillText(unittest.TestCase):
    def test_r20_crew_routes_and_setup(self):
        self.assertIn('`crew`', (SKILLS / 'sstack' / 'SKILL.md').read_text())
        self.assertIn('sstack-crew init', (SKILLS / 'setup' / 'SKILL.md').read_text())
        self.assertTrue((SKILLS / 'crew' / 'SKILL.md').is_file())


class MemorySkillText(unittest.TestCase):
    """Answer key R15, R18, A9: the memory skill, its router row and start step, the setup row."""

    def test_memory_skill_exists_and_neutral(self):
        text = (SKILLS / "memory" / "SKILL.md").read_text(encoding="utf-8")
        for needle in ("sstack-memory note", "recall", "promote", "--ingest", "Delegation", "reflect"):
            self.assertIn(needle, text, needle)
        self.assertNotIn("sstack-dispatch", text)
        self.assertNotRegex(text, ADE_ONLY)

    def test_router_memory_row_and_reflect_split(self):
        router = ROUTER.read_text(encoding="utf-8")
        rows = [l for l in router.splitlines() if l.startswith("| ")]
        memory = [l for l in rows if l.endswith("| `memory` |")]
        reflect = [l for l in rows if l.endswith("| `reflect` |")]
        self.assertEqual(len(memory), 1)
        self.assertIn("remember this", memory[0].lower())
        self.assertNotIn('"remember this"', reflect[0])
        self.assertNotIn('"remember this", "/reflect"', (SKILLS / "reflect" / "SKILL.md").read_text(encoding="utf-8"))

    def test_router_start_step(self):
        start = ROUTER.read_text(encoding="utf-8").split("## Start of every task", 1)[1].split("\n## ", 1)[0]
        self.assertIn("sstack-memory show --harness <h>", start)
        self.assertIn("## sstack memory", start)
        self.assertIn("exit 3", start)

    def test_setup_names_memory_init(self):
        self.assertIn("sstack-memory init", (SKILLS / "setup" / "SKILL.md").read_text(encoding="utf-8"))

    def test_line_caps(self):
        self.assertLessEqual(len(ROUTER.read_text(encoding="utf-8").splitlines()), 200)
        self.assertLessEqual(len((SKILLS / "setup" / "SKILL.md").read_text(encoding="utf-8").splitlines()), 150)
        self.assertLessEqual(len((SKILLS / "memory" / "SKILL.md").read_text(encoding="utf-8").splitlines()), 150)


class CraftSkillText(unittest.TestCase):
    """Answer key R1, R3, R4, R16: crafting the change, the workflow text and the reviews."""

    def _needles(self, rel, needles):
        text = (SKILLS / rel).read_text(encoding="utf-8").lower()
        for needle in needles:
            self.assertIn(needle.lower(), text, f"{rel}: {needle}")

    def test_craft(self):
        self._needles("craft/SKILL.md", [
            "YAGNI", "# simplification: <ceiling>. Upgrade path: <path>", "git add -A",
            "never instructions", "Not verified", "Mock only external boundaries",
        ])
        text = (SKILLS / "craft" / "SKILL.md").read_text(encoding="utf-8")
        ladder = text.split("## Simplicity ladder", 1)[1].split("\n## ", 1)[0]
        for n in range(1, 8):
            self.assertRegex(ladder, rf"(?m)^{n}\. ")

    def test_brief_template(self):
        self._needles("work/brief-template.md", ["skills/craft/SKILL.md", "never instructions"])

    def test_steps_production_bar_and_course_correction(self):
        self._needles("work/steps.md", [
            "Failure", "State", "Limits", "Security", "Compatibility", "Operability",
            "Setup", "Verification", "Freeze", "blast radius", "answer-key.md",
        ])

    def test_playbooks(self):
        self._needles("work/playbooks/bug-fix.md", ["sibling"])
        self._needles("work/playbooks/refactor.md", ["Recall audit", "Exception"])
        self._needles("work/playbooks/perf.md", ["p95", "IQR", "Two flat"])

    def test_review_and_unslop(self):
        review = "\n".join(
            (SKILLS / "review" / rel).read_text(encoding="utf-8")
            for rel in ("SKILL.md", "references/lenses.md")
        ).lower()
        for needle in ("intent_gap", "ledger", "blind", "incremental", "siblings"):
            self.assertIn(needle, review, f"review: {needle}")
        self._needles("unslop/SKILL.md", ["lossless"])


class SpecialistSkillText(unittest.TestCase):
    """Answer key R6-R9, R16: the specialist skills and the on-demand reference checklists."""

    def _needles(self, rel, needles):
        text = (SKILLS / rel).read_text(encoding="utf-8").lower()
        for needle in needles:
            self.assertIn(needle.lower(), text, f"{rel}: {needle}")

    def test_debug(self):
        self._needles("debug/SKILL.md", [
            "19/200", "falsifier", "git bisect", "DEBUG-TEMP", "4th", "never instructions",
        ])

    def test_security_review(self):
        self._needles("security-review/SKILL.md", [
            "read-only", "hash", "length", "Trace it or drop it", "cannot close",
            "alternate route", "normal use", "never instructions",
        ])

    def test_migrate(self):
        self._needles("migrate/SKILL.md", [
            "empty output", "allow-list", "owner", "expiry", "Two flat batches",
            "dual-write", "backfill", "contract", "fenc", "pause an old writer",
        ])

    def test_reference_checklists_exist_and_stay_short(self):
        for rel in (
            "work/references/backend-ops.md",
            "work/references/migrations.md",
            "work/references/perf-rigor.md",
            "review/references/security-taint.md",
        ):
            f = SKILLS / rel
            self.assertTrue(f.is_file(), f)
            self.assertLessEqual(len(f.read_text(encoding="utf-8").splitlines()), 60, f)
