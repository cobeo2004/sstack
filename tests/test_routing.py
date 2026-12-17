"""Offline routing ratchet (decisions R15, R16): each skill's description is ranked against a corpus
of trigger and near-miss queries. A miss may be listed in routing/known-misses.json; the list may
not grow. These are lexical regression proxies, not a model of any harness."""
import json, unittest
from pathlib import Path

import routing_rank as R
import test_skills
from helpers import REPO

ROUTING = REPO / "tests" / "routing"
KNOWN_MAX = 1


def descriptions():
    out = {}
    for path in sorted((REPO / "skills").glob("*/SKILL.md")):
        fm = test_skills.frontmatter(path.read_text(encoding="utf-8"))
        out[path.parent.name] = fm["description"]
    return out


def corpus():
    return json.loads((ROUTING / "queries.json").read_text(encoding="utf-8"))


def known():
    return json.loads((ROUTING / "known-misses.json").read_text(encoding="utf-8"))


class RoutingRatchet(unittest.TestCase):
    def test_corpus_shape(self):
        self.assertEqual(set(descriptions()), test_skills.SKILLS_SET)
        rows = corpus()
        self.assertEqual({row["skill"] for row in rows}, test_skills.SKILLS_SET)
        self.assertEqual(len(rows), len(test_skills.SKILLS_SET))
        for row in rows:
            skill = row["skill"]
            positive = row["should_trigger"]
            near = row["should_not_trigger"]
            self.assertGreaterEqual(len(positive), 4, skill)
            self.assertGreaterEqual(len(near), 1, skill)
            for item in near:
                self.assertIn(item["owner"], test_skills.SKILLS_SET, skill)
                self.assertNotEqual(item["owner"], skill, skill)
            queries = list(positive) + [item["query"] for item in near]
            self.assertEqual(len(queries), len(set(queries)), f"{skill}: duplicate query")

    def test_no_new_miss(self):
        bad, _ = R.misses(corpus(), descriptions())
        new = sorted(set(bad) - set(known()))
        lines = [f"{cid}: {bad[cid]}; edit the description; don't add to the list" for cid in new]
        self.assertEqual(lines, [], "\n".join(lines))

    def test_strict_ratchet(self):
        bad, _ = R.misses(corpus(), descriptions())
        stale = sorted(set(known()) - set(bad))
        self.assertEqual(stale, [], f"{stale}: now passes: delete it from known-misses.json")
        self.assertLessEqual(len(known()), KNOWN_MAX, "known-misses.json may not grow")

    def test_disambiguation(self):
        _, pairs = R.misses(corpus(), descriptions())
        self.assertEqual(pairs, [], f"name each skill in the other's description: {pairs}")


TOY = {
    "alpha": "Does alpha work.",
    "beta": "Does beta work.",
    "gamma": "Does gamma work.",
    "delta": "Does delta work.",
}


class RoutingSelfTests(unittest.TestCase):
    """The ratchet must catch each failure it reports on a toy skill set."""

    def test_positive_outside_top_3_reported(self):
        bad, _ = R.misses(
            [{"skill": "gamma", "should_trigger": ["alpha beta gamma delta"],
              "should_not_trigger": []}], TOY)
        cid = R.case_id("gamma", "pos", "alpha beta gamma delta")
        self.assertIn(cid, bad)
        self.assertIn("not in top 3", bad[cid])

    def test_near_miss_at_number_one_reported(self):
        bad, _ = R.misses(
            [{"skill": "alpha", "should_trigger": [],
              "should_not_trigger": [{"query": "alpha work", "owner": "beta"}]}], TOY)
        cid = R.case_id("alpha", "neg", "alpha work")
        self.assertIn(cid, bad)
        self.assertIn("ranks #1", bad[cid])

    def test_unnamed_pair_reported(self):
        _, pairs = R.misses(
            [{"skill": "alpha", "should_trigger": [],
              "should_not_trigger": [{"query": "beta", "owner": "beta"}]}], TOY)
        self.assertEqual(pairs, [("alpha", "beta")])

    def test_score_zero_never_counts_as_top_3(self):
        self.assertEqual(R.rank("zzz", TOY)[0], (0, "alpha"))
        bad, _ = R.misses(
            [{"skill": "alpha", "should_trigger": ["zzz"], "should_not_trigger": []}], TOY)
        self.assertIn(R.case_id("alpha", "pos", "zzz"), bad)

    def test_rank_is_deterministic(self):
        first = R.rank("alpha beta gamma delta", TOY)
        self.assertEqual([name for _, name in first], ["alpha", "beta", "delta", "gamma"])
        for _ in range(3):
            self.assertEqual(R.rank("alpha beta gamma delta", TOY), first)


if __name__ == "__main__":
    unittest.main()
