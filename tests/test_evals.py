"""The eval gate has to notice when matching gets worse. These tests break the matching rules on purpose."""
import csv
import unittest
from pathlib import Path
from unittest import mock

import cv
import names
from evals import compare as cmp
from evals import score as ev

EVALS = Path(ev.__file__).parent


class SetFileTests(unittest.TestCase):
    def test_sets_are_well_formed_and_have_no_duplicates(self):
        for fname, key_cols, truth in (("names.csv", ("kind", "a", "b"), "same"), ("cv_match.csv", ("cv_line", "requirement"), "shows_it")):
            with self.subTest(file=fname):
                rows = list(csv.DictReader(open(EVALS / fname, encoding="utf-8", newline="")))
                self.assertGreaterEqual(len(rows), 20)
                self.assertEqual({r[truth] for r in rows}, {"0", "1"}, "both answers must be present")
                keys = [tuple(r[c] for c in key_cols) for r in rows]
                self.assertEqual(len(keys), len(set(keys)), "duplicate case")
                self.assertTrue(all(all(r.values()) for r in rows), "empty cell")

    def test_the_code_scores_well_on_its_own_sets(self):
        for name, r in ev.score().items():
            with self.subTest(set=name):
                self.assertNotIn("error", r)
                self.assertGreater(r["correct"] / r["total"], 0.8)  # a collapse, not a ranking: the gate compares with main


class GateNoticesBrokenMatching(unittest.TestCase):
    def test_a_broken_company_matcher_is_caught(self):
        good = ev.score()
        with mock.patch.object(names, "skeleton_key", lambda s: s.lower()):  # no cross-language matching at all
            broken = ev.score()
        self.assertLess(broken["names"]["correct"], good["names"]["correct"])
        ok, lines = cmp.compare(broken, good)
        self.assertFalse(ok)
        self.assertTrue(any(line.startswith("FAIL  names") for line in lines))

    def test_a_matcher_that_matches_everything_is_caught(self):
        good = ev.score()
        with mock.patch.object(names, "street_skeleton", lambda s: "x"):
            broken = ev.score()
        self.assertFalse(cmp.compare(broken, good)[0])

    def test_a_requirement_matcher_that_says_yes_to_everything_or_nothing_is_caught(self):
        good = ev.score()
        for label, fake in (("always", lambda term, literal=False: mock.Mock(search=lambda text: True)),
                            ("never", lambda term, literal=False: mock.Mock(search=lambda text: None))):
            with self.subTest(matcher=label), mock.patch.object(cv, "term_regex", fake):
                broken = ev.score()
            ok, lines = cmp.compare(broken, good)
            self.assertFalse(ok)
            self.assertTrue(any(line.startswith("FAIL  cv_match") for line in lines))

    def test_losing_the_synonym_table_is_caught(self):
        good = ev.score()
        with mock.patch.dict(cv.SYNONYMS_BY_TERM, clear=True):
            broken = ev.score()
        self.assertFalse(cmp.compare(broken, good)[0])


class GateRules(unittest.TestCase):
    def test_equal_or_better_passes_and_worse_fails(self):
        base = {"s": {"correct": 10, "total": 12, "wrong": []}}
        self.assertTrue(cmp.compare({"s": {"correct": 10, "total": 12, "wrong": []}}, base)[0])
        self.assertTrue(cmp.compare({"s": {"correct": 11, "total": 12, "wrong": []}}, base)[0])
        self.assertFalse(cmp.compare({"s": {"correct": 9, "total": 12, "wrong": []}}, base)[0])

    def test_a_swap_is_blocked_even_when_the_total_is_the_same_or_higher(self):
        base = {"s": {"correct": 10, "total": 12, "wrong": ["'a' vs 'b' -> said same, truth different", "'c' vs 'd' -> said same, truth different"]}}
        swap = {"s": {"correct": 10, "total": 12, "wrong": ["'a' vs 'b' -> said same, truth different", "'e' vs 'f' -> said different, truth same"]}}
        more = {"s": {"correct": 11, "total": 12, "wrong": ["'a' vs 'b' -> said same, truth different", "'g' vs 'h' -> said same, truth different"]}}
        ok, lines = cmp.compare(swap, base)
        self.assertFalse(ok)
        self.assertIn("'e' vs 'f'", "\n".join(lines))
        self.assertFalse(cmp.compare(more, base)[0])  # 11 > 10, but 'g' vs 'h' was right on main and is now wrong
        self.assertTrue(cmp.compare(more, base, allow_swaps=True)[0])  # the owner accepted it (label): the total went up
        self.assertFalse(cmp.compare({"s": {"correct": 9, "total": 12, "wrong": []}}, base, allow_swaps=True)[0])  # the total can never go down
        self.assertTrue(cmp.compare({"s": {"correct": 11, "total": 12, "wrong": ["'a' vs 'b' -> said same, truth different"]}}, base)[0])

    def test_no_baseline_passes_but_unscorable_new_code_fails(self):
        head = {"s": {"correct": 5, "total": 6, "wrong": []}}
        self.assertTrue(cmp.compare(head, {})[0])
        self.assertTrue(cmp.compare(head, {"s": {"error": "ModuleNotFoundError: cv"}})[0])
        self.assertFalse(cmp.compare({"s": {"error": "SyntaxError"}}, {"s": {"correct": 1, "total": 1, "wrong": []}})[0])

    def _run_score(self, code_dir):
        import json
        import subprocess
        import sys
        out = subprocess.run([sys.executable, str(EVALS / "score.py"), "--code", str(code_dir), "--json"], capture_output=True, text=True,
                             encoding="utf-8", cwd=str(code_dir), check=True).stdout
        return json.loads(out)

    def test_another_checkout_is_scored_with_its_own_code_on_these_answers(self):
        import shutil
        import tempfile
        root = Path(ev.__file__).parent.parent
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for f in ("names.py", "cv.py", "claude_cli.py"):
                shutil.copy(root / f, base / f)
            same = self._run_score(base)
            self.assertEqual({k: v["correct"] for k, v in same.items()}, {k: v["correct"] for k, v in ev.score().items()})
            # "main" with a company matcher that no longer works across languages: the PR (this code) must pass, main's regression must not
            (base / "names.py").write_text((base / "names.py").read_text(encoding="utf-8") + "\n\ndef skeleton_key(name):\n    return name.lower()\n", encoding="utf-8")
            worse = self._run_score(base)
            self.assertLess(worse["names"]["correct"], same["names"]["correct"])
            self.assertFalse(cmp.compare(worse, same)[0])                  # a regression against main is blocked
            self.assertTrue(cmp.compare(same, worse, allow_swaps=True)[0])  # a big improvement passes once the owner accepts the one case it broke
            ok, lines = cmp.compare(same, worse)                           # ... and without that it is named, not silently blocked
            self.assertFalse(ok)
            self.assertIn("Gett", "\n".join(lines))

    def test_a_checkout_without_the_code_has_no_baseline_instead_of_crashing(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            res = self._run_score(Path(tmp))
        self.assertTrue(all("error" in r for r in res.values()), res)
        self.assertTrue(cmp.compare(ev.score(), res)[0])


if __name__ == "__main__":
    unittest.main()
