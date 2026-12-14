from __future__ import annotations
import hashlib
import json
import random
from collections import Counter
from statistics import NormalDist

from .games import Game, GAMES

UNIFORM = "uniform-v1"
FREQUENCY = "frequency-v1"

# Fixed in advance for future evaluations. No tuning on the holdout.
SELECTION_TRAIN_DRAWS = 30
SELECTION_TEST_DRAWS = 100
SELECTION_WINDOW = SELECTION_TRAIN_DRAWS + SELECTION_TEST_DRAWS
FAMILYWISE_ALPHA = 0.05
# One-sided Bonferroni allocation across all five games, for ONE fixed look.
# This normal approximation is NOT a sequential-testing guarantee.
SELECTION_Z = NormalDist().inv_cdf(1 - FAMILYWISE_ALPHA / len(GAMES))
MAIN_NUMBER_RANKS = {
    "loto6": {6: 1, 5: 3, 4: 4, 3: 5},
    "loto7": {7: 1, 6: 3, 5: 4, 4: 5},
    "miniloto": {5: 1, 4: 3, 3: 4},
}

def _rng(key: str, issue: int, last_issue: int, model: str) -> random.Random:
    seed = int.from_bytes(hashlib.sha256(f"{key}:{issue}:{last_issue}:{model}".encode()).digest()[:8], "big")
    return random.Random(seed)

def _number_counts(game):
    return Counter() if game.maximum else [Counter() for _ in range(game.width)]

def _add_numbers(game, counts, numbers):
    if game.maximum:
        counts.update(numbers)
    else:
        for i in range(game.width):
            counts[i][numbers[i]] += 1

def _weights(game, counts):
    if game.maximum:
        return [1 + counts[n] for n in range(1, game.maximum + 1)]
    return [[1 + counts[i][str(n)] for n in range(10)] for i in range(game.width)]

def _decode(value):
    return json.loads(value) if isinstance(value, str) else value

def generate(game: Game, target_issue: int, last_issue: int, history=(), model=UNIFORM) -> list:
    """Generate five distinct, reproducible picks. Frequencies are an experimental candidate only."""
    weights = None
    if model == FREQUENCY and history:
        counts = _number_counts(game)
        for draw in history:
            _add_numbers(game, counts, _decode(draw["numbers"]))
        weights = _weights(game, counts)
    return _generate_weighted(game, target_issue, last_issue, model, weights)

def _generate_weighted(game, target_issue, last_issue, model, weights):
    r = _rng(game.key, target_issue, last_issue, model)
    if game.maximum:
        choices = set()
        while len(choices) < 5:
            if weights:
                pick = tuple(sorted(r.choices(range(1, game.maximum + 1), weights=weights, k=game.width)))
                if len(set(pick)) < game.width: continue
            else: pick = tuple(sorted(r.sample(range(1, game.maximum + 1), game.width)))
            choices.add(pick)
        return sorted(choices)
    out, box_keys = [], set()
    while len(out) < 5:
        s = ''.join(str(r.choices(range(10), weights=weights[i], k=1)[0] if weights else r.randrange(10)) for i in range(game.width))
        box_key = tuple(sorted(s))
        if len(set(s)) == 1 or box_key in box_keys: continue
        out.append(s); box_keys.add(box_key)
    return out

def assess(game: Game, pick, result: dict) -> dict:
    if game.maximum:
        matches = len(set(pick) & set(result["numbers"]))
        bonus_matches = len(set(pick) & set(result["bonus"]))
        rank = MAIN_NUMBER_RANKS[game.key].get(matches)
        if matches == game.width - 1 and bonus_matches:
            rank = 2
        elif game.key == "loto7" and matches == 3 and bonus_matches:
            rank = 6
        return {"matches":matches,"bonus_matches":bonus_matches,"rank":rank,"straight":None,"box":None,"box_unavailable":False}
    number = result["numbers"]
    position_matches = sum(left == right for left, right in zip(pick, number))
    unavailable = len(set(pick)) == 1
    box_matches = None if unavailable else sum((Counter(pick) & Counter(number)).values())
    return {
        "matches": position_matches,
        "bonus_matches": 0,
        "rank": None,
        "straight": pick == number,
        "box": None if unavailable else box_matches == game.width,
        "box_unavailable": unavailable,
        "box_matches": box_matches,
    }

def score_picks(game: Game, picks: list, actual: dict) -> float:
    score=0.0
    for pick in picks:
        a=assess(game,pick,actual)
        score += (a['matches'] + a['bonus_matches']*.15) if game.maximum else (int(a['straight']) + int(a['box'] is True))
    return score

def random_baseline(game: Game) -> float:
    if game.maximum:
        one=game.width*game.width/game.maximum + game.width*game.bonus_count/game.maximum*.15
    else:
        total=10**game.width
        valid=total-10  # BOX cannot be purchased for all-identical digits.
        from collections import Counter
        signatures=Counter(tuple(sorted(f"{n:0{game.width}d}")) for n in range(total) if len(set(f"{n:0{game.width}d}"))>1)
        box=sum(count*count for count in signatures.values())/(total*valid)
        one=1/total + box
    return 5*one

def _empty_outcomes(game: Game) -> dict:
    """Human-readable secondary metrics. They never influence model selection."""
    if game.maximum:
        final_rank = {"loto6": 5, "loto7": 6, "miniloto": 4}[game.key]
        return {
            "evaluated_tickets": 0,
            "draws_with_prize": 0,
            "rank_hits": {str(rank): 0 for rank in range(1, final_rank + 1)},
        }
    result = {
        "evaluated_tickets": 0, "straight_hits": 0, "box_hits": 0,
        "draws_with_straight_or_box": 0,
    }
    if game.key == "numbers3":
        result["mini_hits"] = 0
    return result


def _record_outcomes(game: Game, picks: list, actual: dict, outcome: dict) -> None:
    """Describe settled-style hits using ONLY this evaluation draw.

    A Numbers straight hit also counts as a BOX hit because these are separate
    ticket types; it is NOT two purchases or two actual payouts.
    """
    outcome["evaluated_tickets"] += len(picks)
    found = False
    for pick in picks:
        match = assess(game, pick, actual)
        if game.maximum:
            rank = match["rank"]
            if rank is not None:
                outcome["rank_hits"][str(rank)] += 1
                found = True
        else:
            outcome["straight_hits"] += int(match["straight"])
            outcome["box_hits"] += int(match["box"] is True)
            if match["straight"] or match["box"] is True:
                found = True
            if game.key == "numbers3":
                outcome["mini_hits"] += int(pick[-2:] == actual["numbers"][-2:])
    if found:
        outcome["draws_with_prize" if game.maximum
                else "draws_with_straight_or_box"] += 1


def backtest(game: Game, history: list[dict], min_train: int=30) -> dict:
    """Chronological walk-forward test; every draw is scored using earlier draws only."""
    if min_train < 1:
        raise ValueError("min_train must be positive")
    observations={UNIFORM:[],FREQUENCY:[]}
    outcomes = {UNIFORM: _empty_outcomes(game), FREQUENCY: _empty_outcomes(game)}
    counts = _number_counts(game)
    if min_train < len(history):
        for draw in history[:min_train]:
            _add_numbers(game, counts, _decode(draw["numbers"]))
    for i in range(min_train,len(history)):
        target=history[i]
        numbers = _decode(target["numbers"])
        bonus = _decode(target["bonus"])
        actual={"numbers":numbers,"bonus":bonus}
        for model in observations:
            weights = _weights(game, counts) if model == FREQUENCY else None
            picks=_generate_weighted(game,target['issue'],history[i-1]['issue'],model,weights)
            observations[model].append(score_picks(game,picks,actual))
            _record_outcomes(game, picks, actual, outcomes[model])
        # The target becomes training data only after both predictions are scored.
        _add_numbers(game, counts, numbers)
    baseline=random_baseline(game)
    out={"baseline_score_per_draw":round(baseline,5),"test_rounds":len(observations[UNIFORM]),"models":{}}
    for model,scores in observations.items():
        mean=sum(scores)/len(scores) if scores else 0.0
        variance=sum((x-mean)**2 for x in scores)/(len(scores)-1) if len(scores)>1 else 0.0
        out['models'][model]={"mean_score_per_draw":round(mean,5),"standard_error":round((variance/len(scores))**.5,5) if scores else 0.0,"total_score":round(sum(scores),5),"outcome_counts":outcomes[model]}
    paired = [candidate - control for control, candidate in zip(observations[UNIFORM], observations[FREQUENCY])]
    paired_mean = sum(paired) / len(paired) if paired else 0.0
    paired_variance = (
        sum((value - paired_mean) ** 2 for value in paired) / (len(paired) - 1)
        if len(paired) > 1
        else 0.0
    )
    out["frequency_minus_uniform"] = {
        "mean_score_per_draw": round(paired_mean, 5),
        "standard_error": round((paired_variance / len(paired)) ** 0.5, 5) if paired else 0.0,
    }
    return out

def select_model(game: Game, history: list[dict]) -> tuple[str, dict]:
    """Only promote a candidate after a fixed, larger chronological holdout.

    The heuristic 2.33 SE threshold adjusts for one simultaneous five-game
    comparison under a normal approximation. Rolling daily re-evaluations are
    repeated looks, so this must NOT be reported as guaranteed FWER control or
    proof of improved real-world winning probability.
    """
    if len(history) < SELECTION_WINDOW:
        return UNIFORM, {
            "validation_rounds": 0,
            "minimum_training_draws": SELECTION_TRAIN_DRAWS,
            "minimum_validation_draws": SELECTION_TEST_DRAWS,
            "decision": "検証用の履歴が不足するため一様モデルを維持",
        }

    test = backtest(game, history[-SELECTION_WINDOW:],
                    min_train=SELECTION_TRAIN_DRAWS)
    frequency = test["models"][FREQUENCY]
    difference = test["frequency_minus_uniform"]
    baseline = test["baseline_score_per_draw"]
    rounds = test["test_rounds"]

    beats_random = frequency["mean_score_per_draw"] > (
        baseline + SELECTION_Z * frequency["standard_error"]
    )
    beats_control = difference["mean_score_per_draw"] > (
        SELECTION_Z * difference["standard_error"]
    )
    qualifies = rounds >= SELECTION_TEST_DRAWS and beats_random and beats_control

    report = {
        "validation_rounds": rounds,
        "minimum_training_draws": SELECTION_TRAIN_DRAWS,
        "minimum_validation_draws": SELECTION_TEST_DRAWS,
        "games_in_comparison": len(GAMES),
        "one_sided_per_game_alpha": FAMILYWISE_ALPHA / len(GAMES),
        "normal_approx_z": round(SELECTION_Z, 5),
        "frequency_mean_score": frequency["mean_score_per_draw"],
        "random_baseline_score": baseline,
        "frequency_standard_error": frequency["standard_error"],
        "frequency_minus_uniform": difference["mean_score_per_draw"],
        "difference_standard_error": difference["standard_error"],
        "beats_random": beats_random,
        "beats_control": beats_control,
        "statistical_limit": (
            "単一時点の正規近似。毎回の再評価や指標選択を含めた"
            "誤採用確率は保証できず、当せん確率改善の証明ではありません。"
        ),
        "decision": (
            "事前定義した検証条件を満たしたため頻度モデルを採用（予測力は保証されません）"
            if qualifies
            else "検証済みの優位性が確認できないため一様モデルを維持"
        ),
    }
    return (FREQUENCY if qualifies else UNIFORM), report
