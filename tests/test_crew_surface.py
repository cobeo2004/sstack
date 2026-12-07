"""Crew docs and skill surface (R15, R20)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class CrewSurface(unittest.TestCase):
    def test_r15_guide_and_spec_exist_and_are_linked(self):
        guide = (ROOT / "docs/guide/crew.md").read_text(encoding="utf-8")
        self.assertIn("## What this is", guide)
        self.assertIn("stored verbatim", guide)
        self.assertTrue((ROOT / "docs/spec/crew.md").is_file())
        self.assertIn("docs/guide/crew.md", (ROOT / "README.md").read_text(encoding="utf-8"))

    def test_r20_setup_offers_crew_row(self):
        setup = (ROOT / "skills/setup/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("sstack-crew init", setup)

    def test_router_crew_row_is_inside_the_table(self):
        lines = (ROOT / "skills/sstack/SKILL.md").read_text(encoding="utf-8").splitlines()
        head = lines.index("| Request | Go to |")
        self.assertEqual(lines[head + 1], "|---|---|")
        self.assertTrue(any(re.search(r"\| `crew` \|$", l) for l in lines[head + 2:head + 40]))


if __name__ == "__main__":
    unittest.main()
