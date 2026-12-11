from __future__ import annotations

import argparse
import json
import os
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError
from zoneinfo import ZoneInfo

from .engine import generate, select_model
from .games import GAMES, Game
from .notifier import format_pick, post_discord, render
from .official import OfficialDataError, draw_url, fetch, get_index, parse_draw
from .rakuten_source import SecondarySourceError, fetch_month
from .simulation import simulate
from .store import Store

DEFAULT_DB = "data/lottery.sqlite3"
JST = ZoneInfo("Asia/Tokyo")


def utcnow():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def forecast_deadline(game: Game, last_date: str) -> datetime:
    """Use the earliest normal draw day, so a delay cannot create a late forecast."""
    next_date = date.fromisoformat(last_date) + timedelta(days=1)
    while next_date.weekday() not in game.draw_weekdays:
        next_date += timedelta(days=1)
    return datetime.combine(next_date, time(18, 30), JST)


def load_results(store: Store, backfill_limit: int):
    errors = []
    indexes = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {}
        for game in GAMES.values():
            if game.csv_path not in futures:
                futures[game.csv_path] = pool.submit(get_index, game)
        for game in GAMES.values():
            try:
                indexes[game.key] = sorted(futures[game.csv_path].result(), reverse=True)
            except Exception as error:
                detail = str(error) if isinstance(error, OfficialDataError) else type(error).__name__
                errors.append(f"{game.label}: 公式一覧取得失敗 ({detail})")

    if (len(indexes) == 0 and len(errors) == len(GAMES)
            and all("HTTP 403" in error for error in errors)):
        print("みずほ銀行の直接取得がHTTP 403のため、楽天銀行の公表結果で照合します。", flush=True)
        return load_secondary_results(store, backfill_limit)

    previous = {key: store.max_issue(key) for key in GAMES}
    requests = {}
    latest_official = {}
    for key, index in indexes.items():
        game = GAMES[key]
        known = store.known_issues(key)
        newest = index[0][0]
        latest_official[key] = newest
        if newest < previous[key]:
            errors.append(f"{game.label}: 公式一覧の最新回が保存済みの回号より古い")
            continue
        for issue, draw_date in index[:backfill_limit]:
            # Recheck the newest published result for corrections or a format change.
            if issue == newest or issue not in known:
                requests.setdefault(draw_url(game, issue), []).append((game, issue, draw_date))

    added = 0
    fetched = 0
    verified = set()
    new_draws = {key: [] for key in GAMES}
    with ThreadPoolExecutor(max_workers=12) as pool:
        futures = {url: pool.submit(fetch, url) for url in requests}
        for url, items in requests.items():
            try:
                raw = futures[url].result()
                fetched += 1
            except Exception as error:
                for game, issue, _ in items:
                    detail = str(error) if isinstance(error, OfficialDataError) else type(error).__name__
                    errors.append(f"{game.label} 第{issue}回: 公式結果取得失敗 ({detail})")
                continue
            for game, issue, draw_date in items:
                try:
                    draw = parse_draw(raw, game, issue, draw_date)
                    inserted = store.add_draw(game, draw)
                    added += int(inserted)
                    if inserted and previous[game.key] and issue > previous[game.key]:
                        new_draws[game.key].append(draw)
                    if issue == latest_official[game.key]:
                        verified.add(game.key)
                except Exception as error:
                    errors.append(f"{game.label} 第{issue}回: 公式結果検証失敗 ({type(error).__name__})")
    return added, fetched, verified, new_draws, errors


def load_secondary_results(store: Store, backfill_limit: int):
    """Use Rakuten Bank's published draw tables when Mizuho blocks all requests.

    The source URL is retained and displayed. Never claim these to be direct
    issuing-bank responses. Past frozen predictions are never recreated.
    """
    today = datetime.now(JST).date()
    month_now = today.year * 12 + today.month - 1
    added = fetched = 0
    verified = set()
    new_draws = {key: [] for key in GAMES}
    errors = []
    for key, game in GAMES.items():
        previous = store.max_issue(key)
        latest_known = store.latest_draw(key)
        earliest = (date.fromisoformat(latest_known["date"])
                    if latest_known else today - timedelta(days=65))
        first_month = earliest.year * 12 + earliest.month - 1
        if month_now - first_month > 11:
            errors.append(f"{game.label}: 12か月以上のデータ欠損のため、手動確認が必要です")
            continue
        collected = {}
        game_failed = False
        for value in range(first_month, month_now + 1):
            year, m0 = divmod(value, 12)
            month = m0 + 1
            try:
                draws = fetch_month(game, year, month)
                fetched += 1
                for draw in draws:
                    old = collected.get(draw["issue"])
                    if old is not None and old != draw:
                        raise SecondarySourceError(f"{game.label}: conflicting draw #{draw['issue']}")
                    collected[draw["issue"]] = draw
            except SecondarySourceError as error:
                errors.append(f"{game.label} {year}-{month:02d}: 二次情報源の取得失敗 ({error})")
                game_failed = True
        if game_failed or not collected:
            if not game_failed:
                errors.append(f"{game.label}: 二次情報源に結果がありません")
            continue
        latest = max(collected)
        if latest < previous:
            errors.append(f"{game.label}: 二次情報源の回号が保存済みより古い")
            continue
        missing = set(range(previous + 1, latest + 1)) - set(collected) if previous else set()
        if missing:
            errors.append(f"{game.label}: 未取得回が存在します ({min(missing)}～{max(missing)}回)")
            continue
        try:
            for issue in sorted(collected):
                if issue <= previous:
                    continue
                if previous == 0 and issue < sorted(collected)[-backfill_limit]:
                    continue
                draw = collected[issue]
                inserted = store.add_draw(game, draw)
                added += int(inserted)
                if inserted and previous:
                    new_draws[key].append(draw)
            verified.add(key)
        except Exception as error:
            errors.append(f"{game.label}: 保存・検証失敗 ({type(error).__name__}: {error})")
    return added, fetched, verified, new_draws, errors


def settlement_lines(store: Store, game: Game, issue: int):
    prediction = store.prediction(game.key, issue)
    if not prediction or not prediction["results"]:
        return []
    settled = json.loads(prediction["results"])
    results = settled["picks"]
    actual_number = settled["draw"]["numbers"] if game.key == "numbers3" else None
    picks = json.loads(prediction["picks"])
    lines = []
    for number, (pick, result) in enumerate(zip(picks, results), start=1):
        if game.maximum:
            rank = f"{result['rank']}等" if result["rank"] else "等級外"
            lines.append(
                f"**{number}番｜{rank}**\n`{format_pick(game, pick)}`\n"
                f"本数字 **{result['matches']}個** ／ ボーナス **{result['bonus_matches']}個**"
            )
        else:
            straight = "的中" if result["straight"] else f"{result['matches']}桁一致"
            if result["box_unavailable"]:
                box = "購入不可"
            else:
                box = "的中" if result["box"] else f"{result.get('box_matches', 0)}桁一致"
            lines.append(
                f"**{number}番** `{format_pick(game, pick)}`\n"
                f"ストレート **{straight}**\\nBOX **{box}**"
                + (f"\\nミニ **{'的中（下2桁）' if pick[-2:] == actual_number[-2:] else '不一致'}**"
                   if game.key == "numbers3" else "")
            )
    return lines


def render_notification(store: Store, game: Game, draw: dict, forecast=None):
    picks = None
    report = {}
    if forecast:
        picks = {
            "issue": forecast["issue"],
            "generated_at": forecast["generated_at"],
            "model": forecast["model"],
            "trained": forecast["trained_through"],
            "numbers": json.loads(forecast["picks"]),
        }
        report = json.loads(forecast["model_report"])
    return render(
        game, draw, settlement_lines(store, game, draw["issue"]), store.record(game.key),
        picks, report, store.performance(game.key), store.real_financials(game.key),
        (simulate(store, game, through_issue=draw["issue"])
         if game.key not in ("loto6", "loto7") else None),
    )


def prepare(db_path=DEFAULT_DB, backfill_limit=90):
    if backfill_limit < 1:
        raise ValueError("BACKFILL_LIMIT must be at least 1")
    store = Store(db_path)
    try:
        added, fetched, verified, new_draws, errors = load_results(store, backfill_limit)
        queued = 0
        for key, game in GAMES.items():
            if key not in verified:
                continue
            store.settle_available(game)
            latest = store.latest_draw(key)
            target = latest["issue"] + 1
            deadline = forecast_deadline(game, latest["date"])
            forecast = store.prediction(key, target)
            if not forecast and datetime.fromisoformat(utcnow()) < deadline:
                history = store.draws(key)
                model, report = select_model(game, history)
                picks = generate(game, target, latest["issue"], history, model)
                generated_at = utcnow()
                if datetime.fromisoformat(generated_at) < deadline:
                    store.save_prediction(game, target, generated_at, latest["issue"], model, picks, report)
                    forecast = store.prediction(key, target)

            active_forecast = forecast if datetime.fromisoformat(utcnow()) < deadline else None

            draws = {draw["issue"]: draw for draw in new_draws[key]}
            draws[latest["issue"]] = latest
            for issue, draw in sorted(draws.items()):
                if store.notified(key, issue):
                    continue
                is_latest = issue == latest["issue"]
                message = render_notification(
                    store, game, draw, active_forecast if is_latest else None,
                )
                queued += int(store.queue_notification(
                    key, issue, json.dumps(message, ensure_ascii=False), utcnow(),
                ))
        if added or queued or errors:
            store.log(
                utcnow(), "error" if errors else "ok",
                "; ".join(errors) if errors else f"結果追加={added} / 通知準備={queued}",
            )
        if errors:
            raise RuntimeError("\n".join(errors))
        return {"results_added": added, "notifications_queued": queued, "official_csvs_fetched": fetched}
    finally:
        store.close()
        backup(db_path)


def deliver(db_path=DEFAULT_DB):
    store = Store(db_path)
    try:
        pending = store.queued_notifications()
        if os.environ.get("DISCORD_DRY_RUN") == "1":
            return {"discord_sent": 0, "dry_run": True, "pending": len(pending)}
        webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        if pending and not webhook:
            raise RuntimeError("DISCORD_WEBHOOK_URL 未設定。通知を送信待ちのまま保存しました。")
        sent = 0
        errors = []
        for entry in pending:
            try:
                message = entry["message"]
                # Existing pending text notifications must still be deliverable.
                try:
                    parsed = json.loads(message)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, dict) and "embeds" in parsed:
                    message = parsed
                message_id = post_discord(webhook, message)
            except Exception as error:
                game = GAMES[entry["game"]]
                detail = f"HTTP {error.code}" if isinstance(error, HTTPError) else type(error).__name__
                errors.append(f"{game.label} 第{entry['issue']}回: Discord通知失敗 ({detail})")
                continue
            store.mark_notified(entry["game"], entry["issue"], utcnow(), message_id)
            sent += 1
        if errors:
            print(json.dumps({"discord_sent": sent, "pending": len(errors)}), flush=True)
            raise RuntimeError("\n".join(errors))
        return {"discord_sent": sent, "pending": 0}
    finally:
        store.close()
        backup(db_path)


def run(db_path=DEFAULT_DB, backfill_limit=90):
    return {**prepare(db_path, backfill_limit), **deliver(db_path)}


def preview(db_path=DEFAULT_DB, game_key="loto7"):
    """Send one labelled example from a snapshot, leaving live history untouched."""
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        raise RuntimeError("DISCORD_WEBHOOK_URL 未設定。表示テストは送信していません。")
    game = GAMES[game_key]
    source = Path(db_path).resolve()
    with tempfile.TemporaryDirectory(prefix="lottery-preview-") as directory:
        snapshot = Path(directory) / "snapshot.sqlite3"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(snapshot)) as copy:
                original.backup(copy)
        store = Store(snapshot)
        try:
            draw = store.latest_draw(game_key)
            if draw is None:
                raise RuntimeError(f"{game.label}の公式結果がまだ保存されていません。")
            forecast = store.prediction(game_key, draw["issue"] + 1)
            if datetime.fromisoformat(utcnow()) >= forecast_deadline(game, draw["date"]):
                forecast = None
            message = render_notification(store, game, draw, forecast)
            message["embeds"][0]["title"] = "表示テスト｜" + message["embeds"][0]["title"]
            message["embeds"][0]["description"] = "保存済みデータによる表示確認です。"
            message_id = post_discord(webhook, message)
            return {"discord_preview_sent": 1, "game": game_key, "message_id": message_id}
        finally:
            store.close()


def backup(db_path=DEFAULT_DB):
    source = Path(db_path).resolve()
    if not source.exists():
        return
    target = source.with_suffix(".backup.sqlite3")
    with tempfile.NamedTemporaryFile(dir=source.parent, prefix=".lottery-backup-", delete=False) as file:
        temporary = Path(file.name)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as original:
            with closing(sqlite3.connect(temporary)) as copy:
                original.backup(copy)
                if copy.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("SQLiteの整合性検査に失敗しました")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description="LotteryNext result and notification job")
    parser.add_argument("mode", choices=("run", "prepare", "deliver", "preview"), nargs="?", default="run")
    parser.add_argument("--game", choices=tuple(GAMES), default="loto7", help="表示テストの対象")
    args = parser.parse_args()
    try:
        if args.mode == "preview":
            result = preview(game_key=args.game)
        elif args.mode == "deliver":
            result = deliver()
        else:
            process = prepare if args.mode == "prepare" else run
            result = process(backfill_limit=int(os.environ.get("BACKFILL_LIMIT", "90")))
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        print(f"実行失敗: {error}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
