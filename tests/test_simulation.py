"""Regression tests for purchase-simulation accounting.

No actual purchase rows may be created by this module or by notifications.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path

from lottery.engine import assess
from lottery.games import GAMES
from lottery.simulation import simulate, all_games
from lottery.store import Store


class HypotheticalReturnsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "forecast.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def put(self, key, issue, numbers, picks, payouts):
        game = GAMES[key]
        self.store.save_prediction(
            game, issue, "2026-11-01T03:00:00+00:00", issue-1,
            "uniform-v1", picks, {},
        )
        self.store.add_draw(game, {
            "issue": issue, "date": "2026-11-02",
            "numbers": numbers, "bonus": [],
            "carryover": None, "payouts": payouts,
            "source": "test",
        })
        self.store.settle_available(game)

    def test_numbers_straight_box_and_both_have_distinct_cost(self):
        self.put("numbers3", 10, "012", ["012", "123", "105", "909", "245"],
                 {"straight": 79_000, "box": 14_000})
        self.put("numbers3", 11, "999", ["012", "123", "105", "909", "245"],
                 {"straight": 110_000, "box": 18_000})
        before = list(self.store.db.iterdump())
        output = simulate(self.store, GAMES["numbers3"])
        after = list(self.store.db.iterdump())
        self.assertEqual(before, after)
        self.assertEqual(output["settled_forecast_rounds"], 2)
        self.assertEqual(output["first_issue"], 10)
        self.assertEqual(output["latest"]["issue"], 11)
        self.assertEqual(output["latest"]["scenarios"]["both"]["net"], -2_000)
        self.assertEqual(output["total"]["straight"]["tickets"], 10)
        self.assertEqual(output["total"]["straight"]["spent"], 2_000)
        self.assertEqual(output["total"]["straight"]["prize"], 79_000)
        self.assertEqual(output["total"]["straight"]["net"], 77_000)
        self.assertEqual(output["total"]["box"]["spent"], 2_000)
        self.assertEqual(output["total"]["box"]["prize"], 14_000)
        self.assertEqual(output["total"]["box"]["net"], 12_000)
        self.assertEqual(output["total"]["both"]["spent"], 4_000)
        self.assertEqual(output["total"]["both"]["prize"], 93_000)
        self.assertEqual(output["total"]["both"]["net"], 89_000)
        self.assertEqual(list(self.store.db.execute("SELECT * FROM purchases")), [])

    def test_mini_pays_for_matching_last_two_digits_only(self):
        self.put(
            "numbers3", 10, "012",
            ["512", "123", "405", "909", "245"],
            {"straight": 79000, "box": 14000, "mini": 8200},
        )
        out = simulate(self.store, GAMES["numbers3"])
        self.assertEqual(out["total"]["straight"]["hits"], 0)
        self.assertEqual(out["total"]["box"]["hits"], 0)
        self.assertEqual(out["total"]["mini"]["hits"], 1)
        self.assertEqual(out["total"]["mini"]["tickets"], 5)
        self.assertEqual(out["total"]["mini"]["spent"], 1000)
        self.assertEqual(out["total"]["mini"]["prize"], 8200)
        self.assertEqual(out["total"]["mini"]["net"], 7200)
        self.assertEqual(out["total"]["both"]["net"], -2000)

    def test_mini_missing_payout_fails_closed_when_last_two_match(self):
        self.put(
            "numbers3", 10, "012",
            ["512", "123", "405", "909", "245"],
            {"straight": 79000, "box": 14000},
        )
        out = simulate(self.store, GAMES["numbers3"])
        self.assertIsNone(out["total"]["mini"]["net"])
        self.assertFalse(out["total"]["mini"]["complete"])
        self.assertEqual(out["total"]["mini"]["missing_payouts"],
                         ["numbers3 #10 mini"])

    def test_supplemental_mini_payout_is_used_without_rewriting_original_draw(self):
        self.put(
            "numbers3", 10, "012",
            ["512", "123", "405", "909", "245"],
            {"straight": 79000, "box": 14000},
        )
        draw_before = self.store.db.execute(
            "SELECT * FROM draws WHERE game='numbers3' AND issue=10"
        ).fetchone()
        self.assertTrue(self.store.save_numbers3_mini_payout({
            "issue": 10, "date": "2026-11-02", "numbers": "012",
            "payouts": {"mini": 8200}, "source": "https://takarakuji.rakuten.co.jp/backnumber/numbers3/202611/",
        }))
        self.assertEqual(dict(draw_before), dict(self.store.db.execute(
            "SELECT * FROM draws WHERE game='numbers3' AND issue=10"
        ).fetchone()))
        self.assertEqual(simulate(self.store, GAMES["numbers3"])["total"]["mini"]["net"], 7200)
        self.assertFalse(self.store.save_numbers3_mini_payout({
            "issue": 10, "date": "2026-11-02", "numbers": "012",
            "payouts": {"mini": 8200}, "source": "https://takarakuji.rakuten.co.jp/backnumber/numbers3/202611/",
        }))

    def test_loto6_and_loto7_returns_are_excluded_from_cli_report(self):
        games = all_games(self.store)["games"]
        self.assertEqual(set(games), {"miniloto", "numbers3", "numbers4"})
        self.assertNotIn("mini", games["numbers4"]["total"])
        self.assertIn("mini", games["numbers3"]["total"])

    def test_numbers4_box_win_without_straight_win(self):
        self.put("numbers4", 21, "1234", ["1243", "9901", "7741", "4445", "9381"],
                 {"straight": 999_000, "box": 33_000})
        result = simulate(self.store, GAMES["numbers4"])
        self.assertEqual(result["total"]["straight"]["net"], -1000)
        self.assertEqual(result["total"]["box"]["prize"], 33000)
        self.assertEqual(result["total"]["box"]["net"], 32000)
        self.assertEqual(result["total"]["both"]["net"], 31000)

    def test_loto7_uses_300_yen(self):
        game = GAMES["loto7"]
        picks = [
            [1,2,3,4,5,6,7],
            [8,9,10,11,12,13,14],
            [15,16,17,18,19,20,21],
            [22,23,24,25,26,27,28],
            [29,30,31,32,33,34,35],
        ]
        self.store.save_prediction(game, 100, "2026-11-01T03:00:00+00:00",
                                   99, "uniform-v1", picks, {})
        self.store.add_draw(game, {
            "issue":100, "date":"2026-11-02",
            "numbers":[1,2,3,4,5,6,7], "bonus":[36,37],
            "carryover":0, "payouts":{"rank1":700_000_000}, "source":"test",
        })
        self.store.settle_available(game)
        result = simulate(self.store, game)
        self.assertEqual(result["unit_price_yen"], 300)
        self.assertEqual(result["total"]["five"]["spent"], 1500)
        self.assertEqual(result["total"]["five"]["prize"], 700_000_000)

    def test_box_unavailable_not_counted_as_purchase(self):
        self.put("numbers3", 31, "111", ["111", "112", "123", "456", "789"],
                 {"straight": 90_000, "box": 10_000})
        result = simulate(self.store, GAMES["numbers3"])
        self.assertEqual(result["total"]["straight"]["tickets"], 5)
        self.assertEqual(result["total"]["box"]["tickets"], 4)
        self.assertEqual(result["total"]["both"]["tickets"], 9)
        self.assertEqual(result["total"]["both"]["spent"], 1800)
        self.assertEqual(result["total"]["both"]["prize"], 90000)

    def test_missing_winning_payout_never_becomes_false_zero(self):
        self.put("numbers3", 11, "012", ["012", "123", "105", "909", "245"], {})
        result = simulate(self.store, GAMES["numbers3"])
        self.assertFalse(result["total"]["straight"]["complete"])
        self.assertIsNone(result["total"]["straight"]["net"])
        self.assertFalse(result["total"]["box"]["complete"])
        self.assertIsNone(result["total"]["both"]["net"])

    def test_through_issue_guards_old_queued_notification_against_future_draws(self):
        self.put("numbers4", 21, "1234", ["1243", "9901", "7741", "4445", "9381"],
                 {"straight": 999_000, "box": 33_000})
        self.put("numbers4", 22, "0001", ["0001", "9901", "7741", "4445", "9381"],
                 {"straight": 999_000, "box": 33_000})
        old = simulate(self.store, GAMES["numbers4"], through_issue=21)
        now = simulate(self.store, GAMES["numbers4"])
        self.assertEqual(old["settled_forecast_rounds"], 1)
        self.assertEqual(old["latest"]["issue"], 21)
        self.assertEqual(now["settled_forecast_rounds"], 2)


if __name__ == "__main__":
    unittest.main()
