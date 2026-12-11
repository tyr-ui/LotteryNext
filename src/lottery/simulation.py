"""Hypothetical lottery ticket returns using only frozen, settled forecasts.

READ-ONLY: never records purchases and never assumes users actually bought tickets.
Each eligible Numbers ticket is 200 JPY (Loto7 is 300 JPY). Straight and BOX are distinct tickets;
a straight+BOX scenario buys both at 200 JPY each, NOT a 200-JPY SET ticket.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .games import GAMES, Game
from .store import Store

PRICE_PER_TICKET = {key: (300 if key == 'loto7' else 200) for key in GAMES}


def _blank() -> dict:
    return {"tickets": 0, "spent": 0, "prize": 0, "hits": 0, "missing_payouts": []}


def _buy(bucket: dict, *, matched: bool, payout: int | None, game: str, issue: int, kind: str) -> None:
    bucket["tickets"] += 1
    bucket["spent"] += PRICE_PER_TICKET[game]
    if not matched:
        return
    bucket["hits"] += 1
    if payout is None:
        bucket["missing_payouts"].append(f"{game} #{issue} {kind}")
    else:
        bucket["prize"] += payout


def _finish(bucket: dict) -> dict:
    return {
        **bucket,
        "net": bucket["prize"] - bucket["spent"] if not bucket["missing_payouts"] else None,
        "complete": not bucket["missing_payouts"],
    }


def _evaluate_round(game: Game, issue: int, details: list[dict], payouts: dict,
                    picks: list | None = None, actual: str | None = None) -> dict:
    if len(details) != 5:
        raise ValueError(f"{game.key} #{issue}: expected five settled forecasts")
    scenarios = ({"five": _blank()} if game.maximum
                 else {"straight": _blank(), "box": _blank(), "both": _blank(),
                       **({"mini": _blank()} if game.key == "numbers3" else {})})
    if game.key == "numbers3" and (
        picks is None or len(picks) != 5 or not isinstance(actual, str)
        or len(actual) != 3
    ):
        raise ValueError("numbers3: saved picks and draw are needed for MINI validation")

    for idx, detail in enumerate(details):
        if game.maximum:
            rank = detail["rank"]
            matched = rank is not None
            prize = payouts.get(f"rank{rank}") if matched else None
            _buy(scenarios["five"], matched=matched, payout=prize,
                 game=game.key, issue=issue, kind="loto")
            continue

        # All identical digits cannot be bought as BOX; these are not generated
        # by LotteryNext but still guard historical fixtures or corrupt records.
        is_straight = bool(detail["straight"])
        is_box = detail["box"] is True
        box_eligible = not detail["box_unavailable"]
        straight_payout = payouts.get("straight") if is_straight else None
        box_payout = payouts.get("box") if is_box else None
        for key in ("straight", "both"):
            _buy(scenarios[key], matched=is_straight, payout=straight_payout,
                 game=game.key, issue=issue, kind="straight")
        if box_eligible:
            for key in ("box", "both"):
                _buy(scenarios[key], matched=is_box, payout=box_payout,
                     game=game.key, issue=issue, kind="box")
        if game.key == "numbers3":
            pick = picks[idx]
            if not isinstance(pick, str) or len(pick) != 3 or not pick.isascii() or not pick.isdigit():
                raise ValueError(f"numbers3 #{issue}: invalid saved MINI candidate")
            matched = pick[-2:] == actual[-2:]
            _buy(scenarios["mini"], matched=matched,
                 payout=payouts.get("mini") if matched else None,
                 game=game.key, issue=issue, kind="mini")
    return {k: _finish(v) for k, v in scenarios.items()}


def simulate(store: Store, game: Game, *, through_issue: int | None = None) -> dict:
    rows = store.result_history(game.key)
    total = {"five": _blank()} if game.maximum else {
        "straight": _blank(), "box": _blank(), "both": _blank(),
        **({"mini": _blank()} if game.key == "numbers3" else {}),
    }
    latest = None
    completed = 0
    first_issue = None
    for row in rows:
        issue = row["issue"]
        if through_issue is not None and issue > through_issue:
            break
        parsed = json.loads(row["results"])
        details = parsed["picks"]
        draw = store.db.execute(
            "SELECT payouts FROM draws WHERE game=? AND issue=?",
            (game.key, issue),
        ).fetchone()
        if draw is None:
            raise ValueError(f"{game.key} #{issue}: settlement has no published draw")
        payouts = json.loads(draw["payouts"])
        if game.key == "numbers3" and "mini" not in payouts:
            published = store.db.execute(
                "SELECT amount FROM numbers3_mini_payouts WHERE issue=?", (issue,),
            ).fetchone()
            if published is not None:
                payouts["mini"] = published["amount"]
        values = _evaluate_round(
            game, issue, details, payouts, json.loads(row["picks"]),
            json.loads(row["numbers"]) if not game.maximum else None,
        )
        for key in total:
            for stat in ("tickets", "spent", "prize", "hits"):
                total[key][stat] += values[key][stat]
            total[key]["missing_payouts"].extend(values[key]["missing_payouts"])
        latest = {"issue": issue, "date": row["date"], "scenarios": values}
        completed += 1
        if first_issue is None:
            first_issue = issue
    return {
        "game": game.key,
        "settled_forecast_rounds": completed,
        "first_issue": first_issue,
        "latest": latest,
        "total": {k: _finish(v) for k, v in total.items()},
        "unit_price_yen": PRICE_PER_TICKET[game.key],
        "actual_purchases_included": False,
        "assumption": (
            "Each pre-generated frozen pick was bought separately as STRAIGHT/BOX/MINI where available"
            if not game.maximum
            else f"Five pre-generated frozen picks were bought at {PRICE_PER_TICKET[game.key]} yen each"
        ),
    }


def all_games(store: Store) -> dict:
    return {"games": {g.key: simulate(store, g) for g in GAMES.values()
                       if g.key not in ("loto6", "loto7")},
            "note": "HYPOTHETICAL ONLY. This is NOT money actually spent or won."}


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only hypothetical lottery returns")
    parser.add_argument("--db", type=Path, default=Path("data/lottery.sqlite3"))
    args = parser.parse_args()
    db = args.db.resolve()
    # SQLite read-only connection by default is enforced for CLI auditing.
    import sqlite3
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        class ReadOnlyStore:
            def __init__(self, db):
                self.db = db
            def result_history(self, key):
                return self.db.execute(
                    "SELECT p.*,d.date,d.numbers,d.bonus,d.carryover "
                    "FROM predictions p JOIN draws d ON d.game=p.game AND d.issue=p.issue "
                    "WHERE p.game=? AND p.results IS NOT NULL ORDER BY p.issue",
                    (key,),
                ).fetchall()
        report = all_games(ReadOnlyStore(connection))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
