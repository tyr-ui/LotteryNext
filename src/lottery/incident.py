"""Alert operators when all available result sources fail."""
from __future__ import annotations

import os

from .notifier import post_discord


def main():
    webhook = (os.environ.get("DISCORD_WEBHOOK_URL")
               or os.environ.get("LOTTERY_DISCORD_WEBHOOK") or "").strip()
    if not webhook:
        raise RuntimeError("障害通知用のDiscord Webhook Secretが設定されていません")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    link = f"https://github.com/{repo}/actions/runs/{run_id}" if repo and run_id.isdecimal() else None
    message = {
        "embeds": [{
            "title": "LotteryNext｜抽せん結果の自動取得に失敗",
            "description": (
                "公式データまたは代替公表データの取得・検証に失敗しました。"
                "当せん番号を推測して補完していません。"
                "\n処理ログから原因を確認してください。"
            ),
            "color": 0xDC2626,
            "fields": ([{"name": "実行ログ", "value": f"[GitHub Actionsを確認]({link})",
                         "inline": False}] if link else []),
        }],
    }
    post_discord(webhook, message)
    print("Discord障害通知を送信しました")


if __name__ == "__main__":
    main()
