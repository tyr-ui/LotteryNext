from __future__ import annotations
import json
import re
import time
import urllib.request
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo


DISCORD_LIMIT = 2_000


def post_discord(webhook: str, content: str) -> str:
    if len(content) > DISCORD_LIMIT:
        raise ValueError(f"Discord message exceeds {DISCORD_LIMIT} characters")
    parts = urlsplit(webhook)
    if (
        parts.scheme != "https"
        or parts.hostname not in {"discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"}
        or parts.username or parts.password
        or not re.fullmatch(r"/api/(?:v[0-9]+/)?webhooks/[0-9]+/[A-Za-z0-9._-]+/?", parts.path)
    ):
        raise ValueError("Discord Webhook URLの形式を確認してください")
    params = dict(parse_qsl(parts.query))
    params["wait"] = "true"
    endpoint = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), ""))
    payload = json.dumps({"content": content, "allowed_mentions": {"parse": []}}, ensure_ascii=False).encode()
    request = urllib.request.Request(
        endpoint, data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "LotteryNext/1.0"},
        method="POST",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                message = json.load(response)
                message_id = str(message.get("id", ""))
                if response.status != 200 or not message_id.isascii() or not message_id.isdecimal():
                    raise RuntimeError("Discordのメッセージ作成を確認できませんでした")
                return message_id
        except HTTPError as error:
            if error.code != 429 or attempt == 2:
                raise
            delay = float(error.headers.get("Retry-After", "2"))
            if not 0 <= delay <= 10:
                raise
            time.sleep(delay)

def yen(n):
    n=int(n or 0)
    if not n:return "0円"
    e=n//100_000_000; n%=100_000_000
    m=n//10_000; n%=10_000
    parts=[]
    if e:parts.append(f"{e}億")
    if m:parts.append(f"{m}万")
    if n:parts.append(str(n))
    return "".join(parts)+"円"


def format_pick(game, pick) -> str:
    if game.maximum:
        return " ".join(f"{number:02d}" for number in pick)
    return pick


def format_generated_at(value: str) -> str:
    generated = datetime.fromisoformat(value)
    return generated.astimezone(ZoneInfo("Asia/Tokyo")).strftime("%Y-%m-%d %H:%M JST")


def render(game,draw,settled,record,picks,model_report,performance,financials):
    lines=[f"**{game.label} 第{draw['issue']}回 結果**（{draw['date']}）", f"公式出典: {draw['source']}"]
    if game.maximum:
        lines.append(f"本数字: {' '.join(map(str,draw['numbers']))} / ボーナス: {' '.join(map(str,draw['bonus']))}")
        if game.key in ('loto6','loto7'): lines.append(f"キャリーオーバー: {'あり' if draw['carryover'] else 'なし'} / 次回繰越: {yen(draw['carryover'])}")
    else: lines.append(f"当せん数字: {draw['numbers']}")
    if settled:
        lines.append("確定済み予想との照合:")
        lines.extend(settled)
    else:
        lines.append("確定済み予想との照合: 該当回の事前予想なし")
    if performance["rounds"] == 0:
        lines.append("実運用成績・最高記録: まだ照合済み予想なし")
    elif game.maximum:
        lines.append(f"過去予想通算: {performance['rounds']}回・本数字平均{performance['avg_main_matches'] if performance['avg_main_matches'] is not None else '—'}個/口・ボーナス一致{performance['bonus_matches']}回・当せん発生{performance['hit_rounds']}回")
        rank = (
            f"{record['max_rank']}等（第{record['max_rank_issue']}回 {record['max_rank_date']}）"
            if record["max_rank"] is not None
            else "未当せん"
        )
        lines.append(f"過去最高: 本数字{record['max_matches']}個（第{record['max_matches_issue']}回 {record['max_matches_date']}）/ ボーナス{record['max_bonus']}個（第{record['max_bonus_issue']}回 {record['max_bonus_date']}）/ 最高等級 {rank}")
    else:
        lines.append(f"過去予想通算: {performance['rounds']}回・ストレート{performance['straight_hits']}件・BOX{performance['box_hits']}件")
        for label, field in (("ストレート", "max_matches"), ("BOX", "max_box_matches")):
            count = record.get(field, -1)
            best = (
                f"{count}桁一致（第{record[field + '_issue']}回 {record[field + '_date']}）"
                if count >= 0 else "記録なし"
            )
            lines.append(f"過去最高 {label}: {best}")
    if picks is None:
        lines.append("この結果に続く予想: 受付締切後、または次の公式結果を待機中")
    else:
        model_label = {"uniform-v1": "一様モデル", "frequency-v1": "頻度モデル"}.get(
            picks["model"], picks["model"]
        )
        lines.append(
            f"**第{picks['issue']}回 次回予想**（{model_label} / 生成 {format_generated_at(picks['generated_at'])} / 学習最終 第{picks['trained']}回）:"
        )
        for i,p in enumerate(picks['numbers'],1):
            lines.append(f"{i}. {format_pick(game, p)}")
        lines.append(f"モデル評価: {model_report.get('decision','—')}（検証{model_report.get('validation_rounds',0)}回）")
    net=financials["net"];net_text=("-"+yen(abs(net))) if net<0 else yen(net)
    lines.append(f"実購入通算: {financials['tickets']}口 / 費用{yen(financials['cost'])} / 当せん金{yen(financials['prize'])} / 収支{net_text}（予想のみの分は含まず）")
    message = "\n".join(lines)
    if len(message) > DISCORD_LIMIT:
        raise ValueError(f"rendered Discord message is too long: {len(message)} characters")
    return message
