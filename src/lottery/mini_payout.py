"""Reconcile Numbers3 MINI prizes from a publicly published result archive.

Existing draw records (including original issuing-bank values) remain immutable.
This optional step supplements only missing Numbers3 MINI payouts for settled,
previously frozen predictions. It never generates tickets, purchases or alerts.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date

from .games import GAMES
from .rakuten_source import SecondarySourceError, fetch_month
from .store import Store


def sync(store: Store) -> dict:
    missing = defaultdict(dict)
    rows = store.db.execute(
        "SELECT d.issue,d.date,d.numbers,d.payouts FROM draws d "
        "JOIN predictions p ON p.game=d.game AND p.issue=d.issue "
        "WHERE d.game='numbers3' AND p.results IS NOT NULL ORDER BY d.issue"
    ).fetchall()
    for row in rows:
        if "mini" in json.loads(row["payouts"]):
            continue
        existing = store.db.execute(
            "SELECT amount FROM numbers3_mini_payouts WHERE issue=?", (row["issue"],),
        ).fetchone()
        if existing is not None:
            continue
        when = date.fromisoformat(row["date"])
        missing[(when.year, when.month)][row["issue"]] = (
            row["date"], json.loads(row["numbers"])
        )

    added = 0
    for (year, month), by_issue in sorted(missing.items()):
        published = {
            draw["issue"]: draw for draw in fetch_month(GAMES["numbers3"], year, month)
        }
        for issue, (day, drawn) in by_issue.items():
            result = published.get(issue)
            if result is None:
                raise SecondarySourceError(
                    f"numbers3 #{issue}: published result not found for MINI"
                )
            if result["date"] != day or result["numbers"] != drawn:
                raise SecondarySourceError(
                    f"numbers3 #{issue}: public result does not match saved draw"
                )
            if "mini" not in result.get("payouts", {}):
                raise SecondarySourceError(
                    f"numbers3 #{issue}: published MINI payout is unavailable"
                )
            added += int(store.save_numbers3_mini_payout(result))
    return {"mini_payouts_recorded": added, "previously_missing": sum(map(len, missing.values()))}


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Add-only verification of historical MINI payouts")
    parser.add_argument("--db", default="data/lottery.sqlite3")
    args = parser.parse_args()
    store = Store(args.db)
    try:
        print(json.dumps(sync(store), ensure_ascii=False), flush=True)
    finally:
        store.close()


if __name__ == "__main__":
    main()
