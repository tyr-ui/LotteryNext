"""Read-only audit of consecutive-number patterns in lottery draws and frozen picks.

This intentionally does not affect generate(), select_model(), evaluation scores,
settlement, notifications or purchased tickets. Counts consider MAIN numbers only.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import tempfile
from pathlib import Path

from .games import GAMES, Game


RUN_LENGTHS = (2, 3, 4)


def longest_run(numbers: list[int]) -> int:
    if not numbers:
        return 0
    values = sorted(numbers)
    longest = current = 1
    for before, after in zip(values, values[1:]):
        if after == before + 1:
            current += 1
            longest = max(longest, current)
        else:
            current = 1
    return longest


def exact_probability(maximum: int, width: int, length: int) -> float:
    """Exact probability of >= length consecutive numbers in a fair k-of-n draw.

    Dynamic programming counts subsets with no run of the forbidden length.
    This has no Monte Carlo sampling error.
    """
    if not (1 <= width <= maximum and length >= 2):
        raise ValueError("Invalid k-of-n parameters")
    counts = {(0, 0): 1}  # (chosen, current run) -> number of subsets
    for _ in range(maximum):
        next_counts = {}
        for (chosen, run), amount in counts.items():
            without = (chosen, 0)
            next_counts[without] = next_counts.get(without, 0) + amount
            if chosen < width and run + 1 < length:
                with_number = (chosen + 1, run + 1)
                next_counts[with_number] = next_counts.get(with_number, 0) + amount
        counts = next_counts
    no_forbidden_run = sum(amount for (chosen, _), amount in counts.items() if chosen == width)
    total = math.comb(maximum, width)
    return (total - no_forbidden_run) / total


def validate_ticket(game: Game, numbers: list[int]) -> None:
    if (
        not isinstance(numbers, list)
        or len(numbers) != game.width
        or any(type(n) is not int or n < 1 or n > game.maximum for n in numbers)
        or len(set(numbers)) != game.width
    ):
        raise ValueError(f"{game.key}: invalid recorded main-number combination")


def describe(runs: list[int]) -> dict:
    count = len(runs)
    return {
        "sample_count": count,
        "run_at_least": {
            str(length): {
                "count": sum(run >= length for run in runs),
                "percentage": (
                    round(100 * sum(run >= length for run in runs) / count, 2) if count else None
                ),
            }
            for length in RUN_LENGTHS
        },
    }


def audit_game(connection: sqlite3.Connection, game: Game) -> dict:
    recorded = []
    draw_issues = []
    for issue, numbers in connection.execute(
        "SELECT issue,numbers FROM draws WHERE game=? ORDER BY issue", (game.key,)
    ):
        values = json.loads(numbers)
        validate_ticket(game, values)
        recorded.append(longest_run(values))
        draw_issues.append(issue)

    ticket_runs = []
    portfolio_runs = []
    latest = None
    for issue, serialized in connection.execute(
        "SELECT issue,picks FROM predictions WHERE game=? ORDER BY issue", (game.key,)
    ):
        picks = json.loads(serialized)
        if not isinstance(picks, list) or len(picks) != 5:
            raise ValueError(f"{game.key} #{issue}: expected five locked predictions")
        runs = []
        for pick in picks:
            validate_ticket(game, pick)
            runs.append(longest_run(pick))
        ticket_runs.extend(runs)
        portfolio_runs.append(max(runs))
        latest = {"issue": issue, "run_lengths": runs,
                  "tickets_with_two_or_more_consecutive": sum(v >= 2 for v in runs)}

    return {
        "history": {**describe(recorded), "latest_draw_issue": draw_issues[-1] if draw_issues else None},
        "frozen_predictions": {
            **describe(ticket_runs),
            "five_ticket_groups": len(portfolio_runs),
            "groups_with_at_least_one_consecutive": sum(r >= 2 for r in portfolio_runs),
            "latest_saved_five_tickets": latest,
        },
        "fair_random_reference": {
            str(length): {
                "ticket_probability_percentage": round(
                    exact_probability(game.maximum, game.width, length) * 100, 2
                ),
                "expected_tickets_per_five": round(
                    5 * exact_probability(game.maximum, game.width, length), 3
                ),
            }
            for length in RUN_LENGTHS
        },
    }


def audit_database(db_path: Path) -> dict:
    path = db_path.resolve()
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as connection:
        return {
            "schema_version": 1,
            "scope": "MAIN NUMBERS ONLY; independent descriptive statistics; NOT a prediction improvement",
            "games": {
                game.key: audit_game(connection, game)
                for game in GAMES.values() if game.maximum is not None
            },
        }


def save_if_changed(path: Path, report: dict) -> bool:
    payload = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if path.exists() and path.read_text(encoding="utf-8") == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".pattern-audit-",
            delete=False,
        ) as file:
            tmp = Path(file.name)
            file.write(payload)
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only lottery number pattern audit")
    parser.add_argument("--db", type=Path, default=Path("data/lottery.sqlite3"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    report = audit_database(args.db)
    for key, details in report["games"].items():
        history = details["history"]["run_at_least"]["2"]
        predictions = details["frozen_predictions"]["run_at_least"]["2"]
        baseline = details["fair_random_reference"]["2"]["ticket_probability_percentage"]
        latest = details["frozen_predictions"]["latest_saved_five_tickets"]
        print(
            f"{key}: observed={history['count']}/{details['history']['sample_count']} "
            f"({history['percentage']}%), frozen_tickets="
            f"{predictions['count']}/{details['frozen_predictions']['sample_count']} "
            f"({predictions['percentage']}%), fair={baseline}%, "
            f"latest_saved={latest}"
        )
    if args.output:
        changed = save_if_changed(args.output, report)
        print(f"Pattern audit: {'updated' if changed else 'unchanged'}")
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
