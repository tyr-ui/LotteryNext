import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from lottery.backtest import digest, evaluate, load_cache, save_cache
from lottery.games import GAMES


class FixtureStore:
    def __init__(self):
        self.history = {key: [{"issue": 1, "numbers": "[]", "bonus": "[]", "date": "2026-01-01"}] for key in GAMES}

    def draws(self, key):
        return self.history[key]


class BacktestCacheTests(unittest.TestCase):
    def setUp(self):
        self.store = FixtureStore()
        self.evaluate_game = Mock(side_effect=lambda game, history: {"game": game.key, "test_rounds": len(history)})
        self.entries, hits = evaluate(self.store, {}, "code-v1", self.evaluate_game)
        self.assertEqual(hits, [])
        self.assertEqual(self.evaluate_game.call_count, 5)
        self.evaluate_game.reset_mock()

    def test_same_inputs_reuse_all_reports_and_unrelated_metadata_is_ignored(self):
        self.store.history["loto6"][0]["date"] = "2026-01-02"
        result, hits = evaluate(self.store, self.entries, "code-v1", self.evaluate_game)
        self.assertEqual(result, self.entries)
        self.assertEqual(set(hits), set(GAMES))
        self.evaluate_game.assert_not_called()

    def test_changed_draw_or_bonus_recomputes_only_affected_game(self):
        self.store.history["loto6"].append({"issue": 2, "numbers": "[1]", "bonus": "[2]"})
        self.store.history["loto7"][0]["bonus"] = "[3]"
        result, hits = evaluate(self.store, self.entries, "code-v1", self.evaluate_game)
        self.assertEqual(set(hits), set(GAMES) - {"loto6", "loto7"})
        self.assertEqual(self.evaluate_game.call_count, 2)
        self.assertEqual(result["loto6"]["report"]["test_rounds"], 2)

    def test_new_evaluation_version_or_corrupted_entry_recomputes(self):
        _, hits = evaluate(self.store, self.entries, "code-v2", self.evaluate_game)
        self.assertEqual(hits, [])
        self.assertEqual(self.evaluate_game.call_count, 5)
        self.evaluate_game.reset_mock()
        self.entries["numbers3"]["report"]["test_rounds"] = 99
        result, hits = evaluate(self.store, self.entries, "code-v1", self.evaluate_game)
        self.assertEqual(set(hits), set(GAMES) - {"numbers3"})
        self.assertEqual(result["numbers3"]["report"]["test_rounds"], 1)
        self.evaluate_game.assert_called_once()

    def test_cache_is_disposable_and_unchanged_payload_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "backtest-report.json"
            self.assertEqual(load_cache(path), {})
            path.write_text("not-json")
            self.assertEqual(load_cache(path), {})
            save_cache(path, self.entries)
            self.assertEqual(load_cache(path), self.entries)
            with patch("lottery.backtest.os.replace") as replace:
                save_cache(path, self.entries)
                replace.assert_not_called()
            self.assertEqual(json.loads(path.read_text())["schema"], 1)
            self.assertEqual(self.entries["loto6"]["checksum"], digest(self.entries["loto6"]["report"]))
