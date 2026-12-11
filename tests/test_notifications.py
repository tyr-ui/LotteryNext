import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lottery.app import deliver, prepare, preview, render_notification
from lottery.engine import generate
from lottery.games import GAMES
from lottery.notifier import discord_payload, post_discord
from lottery.store import Store


class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.directory.name) / "lottery.sqlite3")

    def tearDown(self):
        self.store.close()
        self.directory.cleanup()

    def saved_game(self, key, picks=None, carryover=684000000):
        game = GAMES[key]
        draw = {
            "issue": 10, "date": "2026-11-06", "source": "https://www.mizuhobank.co.jp/result.csv",
            "numbers": list(range(1, game.width + 1)) if game.maximum else "0" * (game.width - 1) + "1",
            "bonus": list(range(game.width + 1, game.width + 1 + game.bonus_count)),
            "carryover": carryover if key in ("loto6", "loto7") else None,
        }
        if picks is None:
            picks = generate(game, 10, 9)
        self.store.save_prediction(game, 10, "2026-11-05T00:00:00+00:00", 9, "uniform-v1", picks, {})
        self.store.add_draw(game, draw)
        self.store.settle_available(game)
        self.store.save_prediction(
            game, 11, "2026-11-06T12:30:00+00:00", 10, "uniform-v1", generate(game, 11, 10),
            {"decision": "一様モデルを維持", "validation_rounds": 50},
        )
        return game, draw

    def test_all_five_games_keep_short_numeric_rows_and_required_sections(self):
        for key in GAMES:
            with self.subTest(game=key):
                game, draw = self.saved_game(key)
                prediction = self.store.prediction(key, 11)
                payload = render_notification(self.store, game, draw, prediction)
                card = payload["embeds"][0]
                fields = card["fields"]
                self.assertIn(game.label, card["title"])
                self.assertIn("第11回", card["title"])
                self.assertTrue(all(field["inline"] is False for field in fields))
                self.assertIn("次回予想", fields[0]["name"])
                rows = fields[0]["value"].splitlines()[1:-1]
                self.assertEqual(len(rows), 5)
                for index, row in enumerate(rows, 1):
                    self.assertTrue(row.startswith(f"{index}. "))
                    self.assertTrue(row.isascii())
                    self.assertLessEqual(len(row), 23)
                text = json.dumps(payload, ensure_ascii=False)
                for required in ("当せん結果", "前回予想の照合", "過去最高記録", "通算成績",
                                 "2026-11-06 21:30 JST", "学習最終：第10回", draw["source"]):
                    self.assertIn(required, text)
                if key in ("loto6", "loto7"):
                    self.assertNotIn("仮想収支", text)
                    self.assertNotIn("購入額", text)
                else:
                    self.assertIn("仮想収支｜予想どおり購入した場合", text)
                if key == "numbers3":
                    self.assertIn("ミニ **", text)
                    self.assertIn("ミニ的中 **", text)
                if key == "numbers4":
                    self.assertNotIn("ミニ **", text)
                    self.assertNotIn("ミニ的中 **", text)
                self.assertNotIn("バックテスト", text)

    def test_lotto_settlement_keeps_numbers_bonus_grade_and_dated_records(self):
        game, draw = self.saved_game("loto6", picks=[[1, 2, 3, 4, 5, 7]] * 5)
        forecast = dict(self.store.prediction("loto6", 11))
        forecast["model_report"] = json.dumps({"decision": "insufficient history; retain uniform baseline"})
        card = render_notification(self.store, game, draw, forecast)["embeds"][0]
        actual = card["fields"][1]["value"]
        self.assertIn("01 02 03 04 05 06", actual)
        self.assertIn("ボーナス：`07`", actual)
        self.assertIn("6億8400万円", actual)
        settlement = card["fields"][2]["value"]
        self.assertEqual(settlement.count("｜2等"), 5)
        self.assertIn("`01 02 03 04 05 07`\n本数字 **5個** ／ ボーナス **1個**", settlement)
        records = card["fields"][3]["value"]
        self.assertIn("最高等級：**2等**", records)
        self.assertEqual(records.count("第10回（2026-11-06）"), 3)
        self.assertIn("履歴不足のため一様モデルを維持", card["fields"][5]["value"])

    def test_numbers_keep_leading_zero_and_separate_straight_box_and_unavailable(self):
        game, draw = self.saved_game("numbers3", picks=["001", "010", "111", "002", "321"])
        self.store.record_purchase("numbers3", 10, "002", "straight", 200)
        card = render_notification(self.store, game, draw, self.store.prediction("numbers3", 11))["embeds"][0]
        self.assertIn("\n001\n", card["fields"][1]["value"])
        settlement = card["fields"][2]["value"]
        self.assertIn("**1番** `001`\nストレート **的中**\nBOX **的中**", settlement)
        self.assertIn("**2番** `010`\nストレート **1桁一致**\nBOX **的中**", settlement)
        self.assertIn("**3番** `111`\nストレート **1桁一致**\nBOX **購入不可**", settlement)
        self.assertIn("ミニ **的中（下2桁）**", settlement)
        self.assertIn("ミニ **不一致**", settlement)
        self.assertIn("仮想収支｜予想どおり購入した場合", card["fields"][5]["name"])
        self.assertIn("当せん金データ不足により未確定", card["fields"][5]["value"])
        self.assertNotIn("実際の購入・収支", json.dumps(card, ensure_ascii=False))
        # Recording a real purchase must not alter hypothetical return scenarios.
        hypothetical = card["fields"][5]["value"]
        self.store.record_purchase("numbers3", 10, "321", "straight", 200)
        card_after = render_notification(
            self.store, game, draw, self.store.prediction("numbers3", 11)
        )["embeds"][0]
        self.assertEqual(hypothetical, card_after["fields"][5]["value"])

    def test_missing_carryover_is_not_reported_as_zero_or_none(self):
        game, draw = self.saved_game("loto7", carryover=None)
        card = render_notification(self.store, game, draw)["embeds"][0]
        self.assertIn("キャリーオーバー：未取得", card["fields"][1]["value"])
        self.assertNotIn("なし", card["fields"][1]["value"])
        self.assertNotIn("0円", card["fields"][1]["value"])

    def test_prepare_stores_embed_and_delivery_preserves_it(self):
        self.saved_game("loto7")
        predictions = list(self.store.db.execute("SELECT * FROM predictions"))
        with patch("lottery.app.load_results", return_value=(0, 1, {"loto7"}, {"loto7": []}, [])), \
             patch("lottery.app.utcnow", return_value="2026-11-12T00:00:00+00:00"):
            self.assertEqual(prepare(self.store.path)["notifications_queued"], 1)
        queued = self.store.queued_notifications()[0]
        payload = json.loads(queued["message"])
        self.assertIn("第11回", payload["embeds"][0]["title"])
        with patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "test"}, clear=True), \
             patch("lottery.app.post_discord", return_value="1234567890") as post:
            self.assertEqual(deliver(self.store.path)["discord_sent"], 1)
            self.assertEqual(post.call_args.args[1], payload)
            self.assertEqual(deliver(self.store.path)["discord_sent"], 0)
        self.assertEqual(list(self.store.db.execute("SELECT * FROM predictions")), predictions)
        self.assertEqual(self.store.queued_notifications(), [])
        self.assertEqual(self.store.db.execute("SELECT message_id FROM notifications").fetchone()[0], "1234567890")

    def test_preview_is_labelled_and_does_not_change_live_data_or_fetch_or_predict(self):
        self.saved_game("loto7")
        self.store.queue_notification("loto7", 10, "existing pending message", "now")
        before = list(self.store.db.iterdump())
        with patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "test"}, clear=True), \
             patch("lottery.app.utcnow", return_value="2026-11-12T00:00:00+00:00"), \
             patch("lottery.app.post_discord", return_value="1234567890") as post, \
             patch("lottery.app.load_results") as fetch, patch("lottery.app.generate") as generate_picks:
            result = preview(self.store.path, "loto7")
        self.assertEqual(result["discord_preview_sent"], 1)
        post.assert_called_once()
        self.assertTrue(post.call_args.args[1]["embeds"][0]["title"].startswith("表示テスト｜"))
        self.assertEqual(list(self.store.db.iterdump()), before)
        fetch.assert_not_called()
        generate_picks.assert_not_called()

    def test_embed_limits_fail_before_network_instead_of_truncating(self):
        invalid = [
            "x" * 2001,
            {"embeds": [{"title": "x" * 257}]},
            {"embeds": [{"fields": [{"name": "test", "value": "x" * 1025}]}]},
            {"embeds": [{"description": "x" * 4000, "footer": {"text": "y" * 2000}, "title": "z"}]},
            {"embeds": [{"title": "test"}] * 11},
        ]
        with patch("lottery.notifier.urllib.request.urlopen") as network:
            for payload in invalid:
                with self.subTest(payload_type=type(payload).__name__), self.assertRaises(ValueError):
                    post_discord("https://discord.com/api/webhooks/123/test-token", payload)
        network.assert_not_called()
        at_limit = {"embeds": [{"description": "x" * 4000, "footer": {"text": "y" * 2000}}]}
        self.assertEqual(discord_payload(at_limit)["embeds"], at_limit["embeds"])

    def test_embed_is_sent_as_json_with_mentions_disabled(self):
        game, draw = self.saved_game("numbers4")
        payload = render_notification(self.store, game, draw, self.store.prediction("numbers4", 11))
        with patch("lottery.notifier.urllib.request.urlopen") as post:
            response = post.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"id":"1234567890"}'
            post_discord("https://discord.com/api/webhooks/123/test-token?thread_id=42", payload)
        sent = json.loads(post.call_args.args[0].data)
        self.assertEqual(sent["embeds"], payload["embeds"])
        self.assertEqual(sent["allowed_mentions"], {"parse": []})
        self.assertIn("wait=true", post.call_args.args[0].full_url)


if __name__ == "__main__":
    unittest.main()
