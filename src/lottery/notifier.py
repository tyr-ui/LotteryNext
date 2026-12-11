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
EMBED_LIMIT = 6_000
GAME_COLORS = {
    "loto6": 0x3B82F6,
    "loto7": 0x8B5CF6,
    "miniloto": 0x22C55E,
    "numbers3": 0xF59E0B,
    "numbers4": 0x06B6D4,
}


def discord_payload(message: str | dict) -> dict:
    """Validate before sending or queuing; never truncate forecasts or records."""
    payload = {"content": message} if isinstance(message, str) else dict(message)
    if len(payload.get("content", "")) > DISCORD_LIMIT:
        raise ValueError(f"Discord message exceeds {DISCORD_LIMIT} characters")
    embeds = payload.get("embeds", [])
    if not payload.get("content") and not embeds:
        raise ValueError("Discord message is empty")
    if len(embeds) > 10:
        raise ValueError("Discord message exceeds 10 embeds")
    total = 0
    for embed in embeds:
        fields = embed.get("fields", [])
        if len(fields) > 25:
            raise ValueError("Discord embed exceeds 25 fields")
        values = [
            (embed.get("title", ""), 256),
            (embed.get("description", ""), 4096),
            (embed.get("footer", {}).get("text", ""), 2048),
            (embed.get("author", {}).get("name", ""), 256),
        ]
        for field in fields:
            if not field.get("name") or not field.get("value"):
                raise ValueError("Discord embed field is empty")
            values.extend(((field["name"], 256), (field["value"], 1024)))
        for value, limit in values:
            if len(value) > limit:
                raise ValueError(f"Discord embed text exceeds {limit} characters")
            total += len(value)
    if total > EMBED_LIMIT:
        raise ValueError(f"Discord embeds exceed {EMBED_LIMIT} characters")
    payload["allowed_mentions"] = {"parse": []}
    return payload


def post_discord(webhook: str, content: str | dict) -> str:
    message = discord_payload(content)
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
    payload = json.dumps(message, ensure_ascii=False).encode()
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


def code_block(lines) -> str:
    return "```\n" + "\n".join(lines) + "\n```"


def best_record(record, field: str, label: str, unit: str) -> str:
    count = record.get(field)
    if count is None or count < 0:
        return f"{label}：記録なし"
    return (
        f"{label}：**{count}{unit}**\n"
        f"第{record[field + '_issue']}回（{record[field + '_date']}）"
    )


def render(game, draw, settled, record, picks, model_report, performance, financials,
           simulated=None) -> dict:
    """One full-width card per game; numeric rows stay short for mobile clients."""
    fields = []

    def section(name, value):
        fields.append({"name": name, "value": value, "inline": False})

    if picks is None:
        title = f"{game.label}｜第{draw['issue']}回 結果"
        section("次回予想", "受付締切後、または次の公式結果を待機中です。")
    else:
        title = f"{game.label}｜第{picks['issue']}回 予想"
        section(
            f"次回予想｜第{picks['issue']}回・5パターン",
            code_block(f"{i}. {format_pick(game, pick)}" for i, pick in enumerate(picks["numbers"], 1)),
        )

    actual = [draw["date"]]
    if game.maximum:
        actual.extend(("本数字", code_block([format_pick(game, draw["numbers"])])))
        actual.append(f"ボーナス：`{format_pick(game, draw['bonus'])}`")
        if game.key in ("loto6", "loto7"):
            carry = draw["carryover"]
            if carry is None:
                actual.append("キャリーオーバー：未取得")
            elif carry:
                actual.append(f"キャリーオーバー **あり**\n次回繰越 **{yen(carry)}**")
            else:
                actual.append("キャリーオーバー **なし**（0円）")
    else:
        actual.append(code_block([format_pick(game, draw["numbers"])]))
    section(f"当せん結果｜第{draw['issue']}回", "\n".join(actual))
    section(
        f"前回予想の照合｜第{draw['issue']}回",
        "\n\n".join(settled) if settled else "該当回の事前予想がないため、照合対象はありません。",
    )

    if performance["rounds"] == 0:
        section("過去最高記録｜実運用", "まだ照合済みの予想はありません。")
        section("予想の通算成績｜実運用", "照合 0回")
    elif game.maximum:
        rank = "最高等級：未当せん"
        if record["max_rank"] is not None:
            rank = (
                f"最高等級：**{record['max_rank']}等**\n"
                f"第{record['max_rank_issue']}回（{record['max_rank_date']}）"
            )
        section(
            "過去最高記録｜実運用",
            "\n\n".join((
                best_record(record, "max_matches", "本数字", "個一致"),
                best_record(record, "max_bonus", "ボーナス", "個一致"),
                rank,
            )),
        )
        average = performance["avg_main_matches"]
        section(
            "予想の通算成績｜実運用",
            f"照合 **{performance['rounds']}回**\n"
            f"本数字の平均 **{average if average is not None else '—'}個／口**\n"
            f"ボーナス一致 延べ **{performance['bonus_matches']}個**\n"
            f"当せんのあった回 **{performance['hit_rounds']}回**",
        )
    else:
        section(
            "過去最高記録｜実運用",
            "\n\n".join((
                best_record(record, "max_matches", "ストレート", "桁一致"),
                best_record(record, "max_box_matches", "BOX", "桁一致"),
            )),
        )
        section(
            "予想の通算成績｜実運用",
            f"照合 **{performance['rounds']}回**\n"
            f"ストレート的中 **{performance['straight_hits']}件**\n"
            f"BOX的中 **{performance['box_hits']}件**"
            + (f"\nミニ的中 **{simulated['total']['mini']['hits']}件**"
               if game.key == "numbers3" and simulated is not None else ""),
        )

    if game.key not in ("loto6", "loto7"):
        # The bot does not know what the user purchased. Show scenario accounting
        # only for forecasts locked before their corresponding published draw.
        if simulated and simulated["settled_forecast_rounds"]:
            modes = (
                [("five", "5口")]
                if game.maximum
                else [("straight", "ストレート5口"), ("box", "BOX5口"),
                      *([("mini", "ミニ5口")] if game.key == "numbers3" else []),
                      ("both", "両方各5口")]
            )

            def line(label, entry):
                net = entry["net"]
                net_label = (
                    ("+" if net > 0 else "-" if net < 0 else "") + yen(abs(net))
                    if net is not None else "当せん金データ不足により未確定"
                )
                return (
                    f"{label}：{entry['tickets']}口／支出{yen(entry['spent'])}／"
                    f"当せん{yen(entry['prize'])}／差引 **{net_label}**"
                )

            latest = simulated["latest"]
            scenario_lines = [f"**今回・第{latest['issue']}回**"]
            scenario_lines.extend(line(label, latest["scenarios"][key]) for key, label in modes)
            scenario_lines.append(
                f"**通算・事前予想を照合できた{simulated['settled_forecast_rounds']}回**"
            )
            scenario_lines.extend(line(label, simulated["total"][key]) for key, label in modes)
            scenario_lines.append(
                "※予想どおり毎回購入したと仮定。実際の購入・入金ではありません。"
                + ("ストレートとBOXを両方買う場合は別々に1口200円です。"
                   if not game.maximum else "")
            )
            section("仮想収支｜予想どおり購入した場合", "\n".join(scenario_lines))
        else:
            section(
                "仮想収支｜予想どおり購入した場合",
                "抽せん前の確定予想と当せん結果が揃った回はありません。"
                "実際の購入・収支は記録していません。",
            )
    if picks is not None:
        model_label = {"uniform-v1": "一様モデル", "frequency-v1": "頻度モデル"}.get(
            picks["model"], picks["model"]
        )
        decision = model_report.get("decision", "判定記録なし")
        decision = {
            "insufficient history; retain uniform baseline": "履歴不足のため一様モデルを維持",
        }.get(decision, decision)
        section(
            "予想の確定情報",
            f"生成：{format_generated_at(picks['generated_at'])}\n"
            f"学習最終：第{picks['trained']}回\n"
            f"採用：{model_label}\n"
            f"モデル検証：{model_report.get('validation_rounds', 0)}回\n"
            f"{decision}",
        )
    if draw["source"].startswith("https://takarakuji.rakuten.co.jp/"):
        section(
            "結果データの出典",
            f"[楽天銀行『楽天×宝くじ』の公表結果]({draw['source']})\n"
            "みずほ銀行の直接取得が拒否されたため、販売事業者の公表情報を使用。"
        )
    else:
        section("公式データ", f"[みずほ銀行の当せん結果]({draw['source']})")
    return discord_payload({"embeds": [{
        "title": title,
        "color": GAME_COLORS[game.key],
        "fields": fields,
        "footer": {"text": "LotteryNext｜予想成績は購入の有無と別に集計"},
    }]})
