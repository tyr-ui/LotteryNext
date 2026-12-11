import hashlib
import itertools
import tempfile
import unittest
from pathlib import Path

from lottery.games import GAMES
from lottery.pattern_audit import (
    audit_database, describe, exact_probability, longest_run, save_if_changed,
)
from lottery.store import Store


class PatternAuditTests(unittest.TestCase):
    def test_exact_uniform_probabilities_agree_with_brute_force(self):
        for n, k in ((5, 2), (5, 3), (8, 4)):
            combos = list(itertools.combinations(range(1, n + 1), k))
            for threshold in (2, 3, 4):
                expected = sum(longest_run(c) >= threshold for c in combos) / len(combos)
                self.assertAlmostEqual(exact_probability(n, k, threshold), expected, places=12)
        self.assertAlmostEqual(exact_probability(43, 6, 2), 0.5472, delta=0.0001)
        self.assertAlmostEqual(exact_probability(37, 7, 2), 0.7446, delta=0.0001)
        self.assertAlmostEqual(exact_probability(31, 5, 2), 0.5249, delta=0.0001)

    def test_longest_run_uses_main_number_adjacency_only(self):
        self.assertEqual(longest_run([30, 3, 2, 1, 19, 38]), 3)
        self.assertEqual(longest_run([1, 4, 6, 8, 10, 12]), 1)
        self.assertEqual(longest_run([1, 2, 3, 4, 5, 6]), 6)
        self.assertEqual(describe([])["run_at_least"]["4"]["percentage"], None)

    def test_audit_only_reads_saved_predictions_and_draws(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "lottery.sqlite3"
            s = Store(db)
            g = GAMES["loto6"]
            s.add_draw(g, {
                "issue": 101, "date": "2026-01-01",
                "numbers": [1, 4, 9, 15, 24, 38], "bonus": [16],
                "carryover": 0, "payouts": {"rank1": 1_000_000},
                "source": "fixture",
            })
            picks = [
                [1, 2, 3, 4, 5, 6],
                [1, 4, 9, 15, 24, 38],
                [3, 4, 9, 14, 28, 30],
                [1, 5, 10, 20, 30, 43],
                [8, 15, 23, 31, 41, 42],
            ]
            s.save_prediction(g, 102, "2026-01-01T12:00:00+00:00", 101, "uniform-v1", picks, {})
            s.close()

            before = hashlib.sha256(db.read_bytes()).digest()
            report = audit_database(db)
            after = hashlib.sha256(db.read_bytes()).digest()
            self.assertEqual(before, after)
            self.assertEqual(set(report["games"]), {"loto6", "loto7", "miniloto"})
            got = report["games"]["loto6"]
            self.assertEqual(got["history"]["sample_count"], 1)
            self.assertEqual(got["history"]["run_at_least"]["2"]["count"], 0)
            self.assertEqual(got["frozen_predictions"]["sample_count"], 5)
            self.assertEqual(got["frozen_predictions"]["run_at_least"]["2"]["count"], 3)
            self.assertEqual(got["frozen_predictions"]["run_at_least"]["4"]["count"], 1)
            self.assertEqual(got["frozen_predictions"]["latest_saved_five_tickets"]["issue"], 102)
            self.assertEqual(got["frozen_predictions"]["latest_saved_five_tickets"]["run_lengths"], [6, 1, 2, 1, 2])

            output = Path(d) / "report.json"
            self.assertTrue(save_if_changed(output, report))
            original = output.read_bytes()
            self.assertFalse(save_if_changed(output, report))
            self.assertEqual(output.read_bytes(), original)

    def test_invalid_recorded_picks_fail_without_modifying_database(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "bad.sqlite3"
            s = Store(db)
            g = GAMES["loto6"]
            s.save_prediction(
                g, 103, "2026-01-01T12:00:00+00:00", 102, "uniform-v1",
                [[1, 1, 3, 4, 5, 6]] * 5, {},
            )
            s.close()
            with self.assertRaisesRegex(ValueError, "invalid recorded"):
                audit_database(db)


if __name__ == "__main__":
    unittest.main()
