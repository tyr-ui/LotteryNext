import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from lottery.engine import generate
from lottery.games import GAMES
from lottery.morning import format_recap, run
from lottery.store import Store

JST = ZoneInfo("Asia/Tokyo")


class MorningRecapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "db.sqlite3")
        self.store = Store(self.path)
        self.morning = datetime(2026, 12, 3, 8, 40, tzinfo=JST)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_recap_includes_all_five_games_from_saved_forecasts(self):
        for game in GAMES.values():
            draw = {
                "issue": 100,
                "date": "2026-12-02",
                "numbers": list(range(1, game.width + 1)) if game.maximum else "001" if game.width == 3 else "0001",
                "bonus": list(range(game.width + 1, game.width + game.bonus_count + 1)),
                "carryover": 684000000 if game.key in ("loto6", "loto7") else None,
                "payouts": {},
                "source": "test published data",
            }
            self.store.add_draw(game, draw)
            self.store.save_prediction(
                game, 101, "2026-12-02T12:30:00+00:00", 100, "uniform-v1",
                generate(game, 101, 100), {},
            )
        payload = format_recap(self.store, self.morning)
        card = payload["embeds"][0]
        self.assertEqual(len(card["fields"]), 5)
        self.assertIn("朝の予想確認 2026/12/03", card["title"])
        for game, field in zip(GAMES.values(), card["fields"]):
            self.assertEqual(field["name"], game.label)
            self.assertIn("第101回", field["value"])
            self.assertEqual(len([line for line in field["value"].splitlines() if line.startswith(tuple(f"{i}. " for i in range(1, 6)))]), 5)
        self.assertIn("6億8400万円", card["fields"][0]["value"])
        self.assertIn("生成：12/02 21:30", card["fields"][0]["value"])

    def test_morning_retries_do_not_duplicate(self):
        self.store.close()
        with patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "mock-webhook"}, clear=True), \
             patch("lottery.morning.post_discord", return_value="123456") as sender:
            sent = run(self.path, when=self.morning)
            again = run(self.path, when=self.morning.replace(hour=9))
        self.store = Store(self.path)
        self.assertEqual(sent["morning_sent"], 1)
        self.assertEqual(again["morning_sent"], 0)
        self.assertEqual(again["reason"], "already sent")
        self.assertTrue(self.store.morning_sent("2026-12-03"))
        sender.assert_called_once()

    def test_outside_morning_window_does_not_send(self):
        with patch("lottery.morning.post_discord") as sender:
            for when in (
                datetime(2026, 12, 3, 6, 59, tzinfo=JST),
                datetime(2026, 12, 3, 12, 0, tzinfo=JST),
                datetime(2026, 12, 6, 8, 30, tzinfo=JST),
            ):
                result = run(self.path, when=when)
                self.assertEqual(result["reason"], "outside morning window")
        sender.assert_not_called()

    def test_preview_does_not_consume_daily_send(self):
        self.store.close()
        with patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "mock-webhook"}, clear=True), \
             patch("lottery.morning.post_discord", return_value="123456") as sender:
            response = run(self.path, when=self.morning, preview=True)
        self.store = Store(self.path)
        self.assertEqual(response["morning_sent"], 1)
        self.assertFalse(self.store.morning_sent("2026-12-03"))
        payload = sender.call_args.args[1]
        self.assertIn("表示テスト", payload["embeds"][0]["title"])

    def test_no_secret_fails_without_marking_as_sent(self):
        self.store.close()
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "webhook"):
                run(self.path, when=self.morning)
        self.store = Store(self.path)
        self.assertFalse(self.store.morning_sent("2026-12-03"))


if __name__ == "__main__":
    unittest.main()
