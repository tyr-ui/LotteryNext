import tempfile
import unittest
from pathlib import Path

from lottery.games import GAMES
from lottery.rakuten_source import SecondarySourceError, parse_month, month_url
from lottery.store import Store


class PublishedResultsTests(unittest.TestCase):
    def test_loto6_carryover_bonus_and_payouts(self):
        html = """
        <table><tr><th>回号</th><th>第2159回</th></tr>
        <tr><th>抽せん日</th><td>2026/11/30</td></tr>
        <tr><th>本数字</th><td>24</td><td>32</td><td>33</td><td>34</td><td>36</td><td>40</td></tr>
        <tr><th>ボーナス数字</th><td>(43)</td></tr>
        <tr><th>1等</th><td>1口</td><td>200,000,000円</td></tr>
        <tr><th>キャリーオーバー</th><td>38,160,052円</td></tr></table>
        """
        draws = parse_month(html, GAMES["loto6"], 2026, 11)
        self.assertEqual(len(draws), 1)
        self.assertEqual(draws[0]["numbers"], [24,32,33,34,36,40])
        self.assertEqual(draws[0]["bonus"], [43])
        self.assertEqual(draws[0]["payouts"]["rank1"], 200000000)
        self.assertEqual(draws[0]["carryover"], 38160052)
        self.assertEqual(draws[0]["source"], month_url(GAMES["loto6"], 2026, 11))

    def test_numbers3_mini_payout_from_retailer_table(self):
        html = """
        <table><tr><th>回号</th><th>第7112回</th></tr>
        <tr><th>抽せん日</th><td>2026/11/11</td></tr>
        <tr><th>当せん番号</th><td>012</td></tr>
        <tr><th>ストレート</th><td>100口</td><td>68,300円</td></tr>
        <tr><th>ボックス</th><td>300口</td><td>18,000円</td></tr>
        <tr><th>ミニ</th><td>500口</td><td>8,200円</td></tr></table>
        """
        draw = parse_month(html, GAMES["numbers3"], 2026, 11)[0]
        self.assertEqual(draw["numbers"], "012")
        self.assertEqual(
            draw["payouts"], {"straight": 68300, "box": 18000, "mini": 8200}
        )

    def test_numbers4_preserves_leading_zero(self):
        html = """
        <table><tr><th>回号</th><th>第7105回</th></tr>
        <tr><th>抽せん日</th><td>2026/11/02</td></tr>
        <tr><th>当せん番号</th><td>0149</td></tr>
        <tr><th>ストレート</th><td>21口</td><td>985,300円</td></tr>
        <tr><th>ボックス</th><td>466口</td><td>41,000円</td></tr></table>
        """
        draw = parse_month(html, GAMES["numbers4"], 2026, 11)[0]
        self.assertEqual(draw["numbers"], "0149")
        self.assertEqual(draw["payouts"], {"straight": 985300, "box": 41000})

    def test_missing_carryover_is_rejected(self):
        html = """
        <table><tr><th>回号</th><th>第2159回</th></tr>
        <tr><th>抽せん日</th><td>2026/11/30</td></tr>
        <tr><th>本数字</th><td>24</td><td>32</td><td>33</td><td>34</td><td>36</td><td>40</td></tr>
        <tr><th>ボーナス数字</th><td>(43)</td></tr>
        <tr><th>1等</th><td>1口</td><td>200,000,000円</td></tr></table>
        """
        with self.assertRaisesRegex(SecondarySourceError, "missing carryover"):
            parse_month(html, GAMES["loto6"], 2026, 11)

    def test_matching_draw_with_new_provenance_does_not_conflict(self):
        g = GAMES["loto6"]
        draw = {"issue": 100, "date": "2026-11-30",
                "numbers": [1,2,3,4,5,6], "bonus": [7],
                "carryover": 0, "payouts": {"rank1": 100000},
                "source": "https://www.mizuhobank.co.jp/official.csv"}
        with tempfile.TemporaryDirectory() as t:
            store = Store(Path(t) / "test.sqlite3")
            try:
                self.assertTrue(store.add_draw(g, draw))
                self.assertFalse(store.add_draw(g, {**draw, "source": month_url(g, 2026, 11)}))
                self.assertEqual(store.latest_draw(g.key)["source"], draw["source"])
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
