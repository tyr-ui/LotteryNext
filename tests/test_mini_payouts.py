"""Add-only historical MINI prize reconciliation must not alter original results."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lottery.games import GAMES
from lottery.mini_payout import sync
from lottery.rakuten_source import SecondarySourceError
from lottery.store import Store, StoredDataConflict


class MiniPayoutReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "db.sqlite3")
        game = GAMES["numbers3"]
        self.store.save_prediction(
            game, 7112, "2026-11-10T08:00:00+00:00", 7111,
            "uniform-v1", ["512", "123", "405", "909", "245"], {},
        )
        self.store.add_draw(game, {
            "issue": 7112, "date": "2026-11-11", "numbers": "012",
            "bonus": [], "carryover": None,
            "payouts": {"straight": 79000, "box": 14000},
            "source": "https://www.mizuhobank.co.jp/original",
        })
        self.store.settle_available(game)
        self.source = {
            "issue": 7112, "date": "2026-11-11", "numbers": "012",
            "bonus": [], "carryover": None,
            "payouts": {"straight": 79000, "box": 14000, "mini": 8200},
            "source": "https://takarakuji.rakuten.co.jp/backnumber/numbers3/202611/",
        }

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_reconcile_backfills_without_changing_stored_draw(self):
        first = dict(self.store.db.execute("SELECT * FROM draws WHERE game='numbers3'").fetchone())
        with patch("lottery.mini_payout.fetch_month", return_value=[self.source]) as fetch:
            result = sync(self.store)
            self.assertEqual(result, {"mini_payouts_recorded": 1, "previously_missing": 1})
            fetch.assert_called_once_with(GAMES["numbers3"], 2026, 11)
            second = sync(self.store)
        self.assertEqual(second, {"mini_payouts_recorded": 0, "previously_missing": 0})
        self.assertEqual(dict(self.store.db.execute("SELECT * FROM draws WHERE game='numbers3'").fetchone()), first)
        supplemental = self.store.db.execute(
            "SELECT amount,source FROM numbers3_mini_payouts WHERE issue=7112"
        ).fetchone()
        self.assertEqual(supplemental["amount"], 8200)
        self.assertTrue(supplemental["source"].startswith("https://takarakuji.rakuten.co.jp/"))

    def test_rejects_publication_with_different_actual_number(self):
        incompatible = {**self.source, "numbers": "013"}
        with patch("lottery.mini_payout.fetch_month", return_value=[incompatible]):
            with self.assertRaisesRegex(SecondarySourceError, "does not match"):
                sync(self.store)
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM numbers3_mini_payouts").fetchone()[0], 0
        )

    def test_live_recheck_adds_only_new_mini_field_and_keeps_draw_immutable(self):
        before = dict(self.store.db.execute(
            "SELECT * FROM draws WHERE game='numbers3' AND issue=7112"
        ).fetchone())
        game = GAMES["numbers3"]
        self.assertFalse(self.store.add_draw(game, self.source))
        self.assertFalse(self.store.add_draw(game, self.source))
        after = dict(self.store.db.execute(
            "SELECT * FROM draws WHERE game='numbers3' AND issue=7112"
        ).fetchone())
        self.assertEqual(before, after)
        self.assertEqual(
            self.store.db.execute(
                "SELECT amount FROM numbers3_mini_payouts WHERE issue=7112"
            ).fetchone()["amount"], 8200,
        )
        self.assertEqual(
            self.store.db.execute(
                "SELECT COUNT(*) FROM predictions WHERE game='numbers3'"
            ).fetchone()[0], 1,
        )

    def test_live_recheck_compares_all_original_prizes_and_draw_numbers(self):
        game = GAMES["numbers3"]
        for change in (
            {"numbers": "013"},
            {"payouts": {"straight": 80000, "box": 14000, "mini": 8200}},
            {"payouts": {"straight": 79000, "box": 14001, "mini": 8200}},
        ):
            with self.subTest(change=change):
                with self.assertRaises(StoredDataConflict):
                    self.store.add_draw(game, {**self.source, **change})
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM numbers3_mini_payouts").fetchone()[0], 0
        )

    def test_live_recheck_mini_conflict_never_overwrites_verified_payout(self):
        game = GAMES["numbers3"]
        self.store.save_numbers3_mini_payout(self.source)
        self.assertFalse(self.store.add_draw(game, self.source))
        tampered = {
            **self.source,
            "payouts": {**self.source["payouts"], "mini": 9000},
        }
        with self.assertRaises(StoredDataConflict):
            self.store.add_draw(game, tampered)
        self.assertEqual(self.store.db.execute(
            "SELECT amount FROM numbers3_mini_payouts WHERE issue=7112"
        ).fetchone()["amount"], 8200)

    def test_recheck_existing_mini_without_value_is_compatible(self):
        game = GAMES["numbers3"]
        with tempfile.TemporaryDirectory() as other_dir:
            second = Store(Path(other_dir) / "second.sqlite3")
            try:
                second.add_draw(game, self.source)
                missing_optional = {
                    **self.source,
                    "payouts": {"straight": 79000, "box": 14000},
                }
                self.assertFalse(second.add_draw(game, missing_optional))
                self.assertEqual(
                    json.loads(second.latest_draw("numbers3")["payouts"])["mini"], 8200
                )
            finally:
                second.close()

    def test_refuses_to_replace_a_previously_verified_prize(self):
        self.assertTrue(self.store.save_numbers3_mini_payout(self.source))
        tampered = {**self.source, "payouts": {**self.source["payouts"], "mini": 9000}}
        with self.assertRaisesRegex(StoredDataConflict, "conflict"):
            self.store.save_numbers3_mini_payout(tampered)
        self.assertEqual(self.store.db.execute(
            "SELECT amount FROM numbers3_mini_payouts WHERE issue=7112"
        ).fetchone()[0], 8200)


if __name__ == "__main__":
    unittest.main()
