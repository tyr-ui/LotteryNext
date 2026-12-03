"""Send a once-per-day morning recap of *already frozen* forecasts.

No fetching, prediction generation, result settlement or purchase mutation occurs
here. Scheduled invocations outside 07:00-11:59 JST intentionally do nothing.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from .app import DEFAULT_DB, backup, forecast_deadline
from .games import GAMES
from .notifier import discord_payload, format_pick, post_discord, yen
from .store import Store

JST = ZoneInfo("Asia/Tokyo")


def format_recap(store: Store, when: datetime) -> dict:
    fields = []
    for game in GAMES.values():
        latest = store.latest_draw(game.key)
        if latest is None:
            value = "保存済み結果なし。予想は生成しません。"
        else:
            lines = [f"最終結果：第{latest['issue']}回（{latest['date']}）"]
            if game.key in ("loto6", "loto7"):
                carry = latest["carryover"]
                lines.append(f"次回繰越：{yen(carry)}" if carry is not None else "次回繰越：未取得")
            target = latest["issue"] + 1
            prediction = store.prediction(game.key, target)
            if prediction is None:
                lines.append(f"第{target}回：事前に確定した予想なし")
            else:
                lines.append(f"第{target}回の確定済み5パターン：")
                picks = json.loads(prediction["picks"])
                lines.extend(f"{i}. {format_pick(game, pick)}" for i, pick in enumerate(picks, 1))
                generated = datetime.fromisoformat(prediction["generated_at"]).astimezone(JST)
                lines.append(f"生成：{generated:%m/%d %H:%M}")
                if when >= forecast_deadline(game, latest["date"]):
                    lines.append("※抽せん予定時刻を経過。結果確認待ちの可能性があります")
            value = "\n".join(lines)
        fields.append({"name": game.label, "value": value, "inline": False})

    return discord_payload({"embeds": [{
        "title": f"LotteryNext｜朝の予想確認 {when:%Y/%m/%d}",
        "description": (
            "保存済みの結果・確定済み予想を再掲します。"
            "新しい予想の生成・過去予想の上書きは行っていません。"
            "詳細な当せん照合は通常の通知を確認してください。"
        ),
        "color": 0x64748B,
        "fields": fields,
        "footer": {"text": "日本時間の火～土曜の朝に1日1回。未購入の予想は実収支に計上しません。"},
    }]})


def run(db_path: str = DEFAULT_DB, *, when: datetime | None = None, preview: bool = False) -> dict:
    if when is None:
        when = datetime.now(JST)
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("when must include a timezone")
    when = when.astimezone(JST)
    # Tuesday-Saturday are the mornings after regular draw days.
    if not preview and (when.weekday() not in (1, 2, 3, 4, 5) or not (7 <= when.hour < 12)):
        return {"morning_sent": 0, "reason": "outside morning window"}
    day = when.date().isoformat()
    store = Store(db_path)
    try:
        if not preview and store.morning_sent(day):
            return {"morning_sent": 0, "reason": "already sent", "day": day}
        webhook = (os.environ.get("DISCORD_WEBHOOK_URL")
                   or os.environ.get("LOTTERY_DISCORD_WEBHOOK") or "").strip()
        if not webhook:
            raise RuntimeError("morning digest: Discord webhook secret is missing")
        payload = format_recap(store, when)
        if preview:
            payload["embeds"][0]["title"] = "表示テスト｜" + payload["embeds"][0]["title"]
            payload["embeds"][0]["description"] = "表示テストです。日次送信記録を変更しません。\n" + payload["embeds"][0]["description"]
        message_id = post_discord(webhook, payload)
        if not preview:
            store.mark_morning_sent(day, when.isoformat(), message_id)
        return {"morning_sent": 1, "day": day, "preview": preview}
    finally:
        store.close()
        if not preview:
            backup(db_path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="LotteryNext morning forecast recap")
    parser.add_argument("--preview", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(preview=args.preview), ensure_ascii=False))
