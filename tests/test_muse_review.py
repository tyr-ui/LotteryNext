"""Muse review safeguards: scoring transparency and conservative model promotion."""
import json
import random
import unittest
from unittest.mock import patch

from lottery.engine import (
    FREQUENCY, UNIFORM,
    FAMILYWISE_ALPHA, SELECTION_TEST_DRAWS, SELECTION_TRAIN_DRAWS,
    SELECTION_WINDOW, SELECTION_Z,
    _empty_outcomes, _record_outcomes, backtest, generate, score_picks,
    select_model,
)
from lottery.games import GAMES


class MuseReviewTests(unittest.TestCase):
    def test_outcome_counts_loto_grade_and_n3_distinct_purchase_types(self):
        g6 = GAMES["loto6"]
        lotto = _empty_outcomes(g6)
        _record_outcomes(g6, [
            [1, 2, 3, 4, 5, 7],  # rank 2 (5 mains plus bonus)
            [1, 2, 3, 10, 11, 12],  # rank 5 (3 mains)
            [10, 11, 12, 13, 14, 15],
        ], {"numbers": [1, 2, 3, 4, 5, 6], "bonus": [7]}, lotto)
        self.assertEqual(lotto["evaluated_tickets"], 3)
        self.assertEqual(lotto["rank_hits"]["2"], 1)
        self.assertEqual(lotto["rank_hits"]["5"], 1)
        self.assertEqual(lotto["draws_with_prize"], 1)

        g3 = GAMES["numbers3"]
        numbers = _empty_outcomes(g3)
        _record_outcomes(g3, ["012", "102", "345", "678", "789"],
                         {"numbers": "012", "bonus": []}, numbers)
        self.assertEqual(numbers["evaluated_tickets"], 5)
        self.assertEqual(numbers["straight_hits"], 1)
        self.assertEqual(numbers["box_hits"], 2)
        self.assertEqual(numbers["mini_hits"], 1)
        self.assertEqual(numbers["draws_with_straight_or_box"], 1)
        self.assertEqual(score_picks(g3, ["012"], {"numbers": "012", "bonus": []}), 2)
        self.assertEqual(score_picks(g3, ["102"], {"numbers": "012", "bonus": []}), 1)
        self.assertNotIn("mini_hits", _empty_outcomes(GAMES["numbers4"]))

    def test_backtest_additional_metrics_do_not_replace_original_scores(self):
        rng = random.Random(713)
        for game in GAMES.values():
            history = []
            for issue in range(1, 37):
                if game.maximum:
                    picks = rng.sample(
                        range(1, game.maximum + 1),
                        game.width + game.bonus_count,
                    )
                    numbers, bonus = picks[:game.width], picks[game.width:]
                else:
                    numbers = "".join(str(rng.randrange(10)) for _ in range(game.width))
                    bonus = []
                history.append({
                    "issue": issue, "numbers": json.dumps(numbers),
                    "bonus": json.dumps(bonus),
                })
            report = backtest(game, history)
            self.assertEqual(report["test_rounds"], 6)
            for model in (UNIFORM, FREQUENCY):
                metrics = report["models"][model]["outcome_counts"]
                self.assertEqual(metrics["evaluated_tickets"], 30)
                self.assertEqual(
                    report["models"][model]["total_score"],
                    round(report["models"][model]["mean_score_per_draw"] * 6, 3),
                )
            picks = generate(game, 37, 36, history, UNIFORM)
            self.assertEqual(picks, generate(game, 37, 36, history, UNIFORM))

    def test_fixed_130_draw_gate_and_one_sided_five_game_adjustment(self):
        self.assertEqual(SELECTION_TRAIN_DRAWS, 30)
        self.assertEqual(SELECTION_TEST_DRAWS, 100)
        self.assertEqual(SELECTION_WINDOW, 130)
        self.assertEqual(FAMILYWISE_ALPHA, 0.05)
        self.assertGreater(SELECTION_Z, 2.32)
        self.assertLess(SELECTION_Z, 2.34)
        dummy = [{"issue": i} for i in range(1, SELECTION_WINDOW + 1)]
        with patch("lottery.engine.backtest") as tested:
            for i in (0, 30, 80, 129):
                model, info = select_model(GAMES["loto6"], dummy[:i])
                self.assertEqual(model, UNIFORM)
                self.assertEqual(info["validation_rounds"], 0)
            tested.assert_not_called()

            tested.return_value = {
                "test_rounds": 100, "baseline_score_per_draw": 10.0,
                "models": {FREQUENCY: {
                    "mean_score_per_draw": 12.2, "standard_error": 1.0
                }},
                "frequency_minus_uniform": {
                    "mean_score_per_draw": 2.2, "standard_error": 1.0
                },
            }
            model, info = select_model(GAMES["loto6"], dummy)
            self.assertEqual(model, UNIFORM)
            self.assertFalse(info["beats_random"])
            self.assertFalse(info["beats_control"])
            self.assertEqual(info["games_in_comparison"], 5)
            self.assertAlmostEqual(info["one_sided_per_game_alpha"], 0.01)
            tested.assert_called_once_with(
                GAMES["loto6"], dummy, min_train=30
            )

            tested.return_value["models"][FREQUENCY]["mean_score_per_draw"] = 12.5
            tested.return_value["frequency_minus_uniform"]["mean_score_per_draw"] = 2.5
            model, info = select_model(GAMES["loto6"], dummy)
            self.assertEqual(model, FREQUENCY)
            self.assertTrue(info["beats_random"])
            self.assertTrue(info["beats_control"])
            self.assertIn("毎回の再評価", info["statistical_limit"])

            tested.return_value["test_rounds"] = 99
            self.assertEqual(select_model(GAMES["loto6"], dummy)[0], UNIFORM)


if __name__ == "__main__":
    unittest.main()
