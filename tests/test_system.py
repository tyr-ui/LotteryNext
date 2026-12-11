import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from lottery.app import deliver, prepare
from lottery.engine import generate, assess, backtest, random_baseline, select_model, score_picks
from lottery.games import GAMES
from lottery.notifier import post_discord, render, yen
from lottery.official import fetch, index_entries, parse_draw, parse_japanese_date, OfficialDataError
from lottery.store import Store, StoredDataConflict

class OfficialTests(unittest.TestCase):
    def test_fetch_reports_and_does_not_retry_forbidden_response(self):
        url = "https://example.invalid/result.csv"
        error = HTTPError(url, 403, "Forbidden", None, None)
        with patch("lottery.official.urlopen", side_effect=error) as request:
            with self.assertRaisesRegex(OfficialDataError, "HTTP 403"):
                fetch(url)
        request.assert_called_once()

    def test_parse_index_rows_and_reiwa_date(self):
        raw=("A52\r\n第2153回ロト６,数字選択式全国自治宝くじ,令和8年11月9日,会場\r\n"
             "A52\r\n第2152回ロト６,数字選択式全国自治宝くじ,令和8年11月5日,会場\r\n").encode("shift_jis")
        self.assertEqual(index_entries(raw,GAMES["loto6"]),[(2153,date(2026,11,9)),(2152,date(2026,11,5))])
        self.assertEqual(parse_japanese_date("令和元年5月1日"),date(2019,5,1))

    def test_loto_bonus_carryover_parsed_and_missing_fails_closed(self):
        raw=("A53\n第0702回ロト７,宝くじ,令和8年11月6日,会場\n本数字,01,05,11,14,16,30,36,ボーナス数字,10,28\n"
             "キャリーオーバー,684155655円\n").encode("shift_jis")
        got=parse_draw(raw,GAMES['loto7'],702,date(2026,11,6))
        self.assertEqual(got['numbers'],[1,5,11,14,16,30,36]);self.assertEqual(got['bonus'],[10,28]);self.assertEqual(got['carryover'],684155655)
        no_carry=("A52\n第2153回ロト６,宝くじ,令和8年11月9日,会場\n本数字,1,2,3,4,5,6,ボーナス数字,7\n").encode('shift_jis')
        with self.assertRaises(OfficialDataError):parse_draw(no_carry,GAMES['loto6'],2153,date(2026,11,9))

    def test_numbers_keep_zero_padding(self):
        raw=("A50\n第7110回ナンバーズ,宝くじ,令和8年11月9日,会場\nナンバーズ３抽せん数字,005\nナンバーズ４抽せん数字,0042\n").encode('shift_jis')
        self.assertEqual(parse_draw(raw,GAMES['numbers3'],7110,date(2026,11,9))['numbers'],'005')
        self.assertEqual(parse_draw(raw,GAMES['numbers4'],7110,date(2026,11,9))['numbers'],'0042')
        raw=("A50\n第7110回ナンバーズ,宝くじ,令和8年11月9日,会場\n"
             "ナンバーズ３抽せん数字,112\nストレート,112,1口,57800円\nボックス,3口,9600円\nミニ,3口,8200円\n販売実績額,1円\n"
             "ナンバーズ４抽せん数字,1234\nストレート,1234,1口,1000000円\nボックス,3口,40000円\n販売実績額,2円\n").encode('shift_jis')
        self.assertEqual(parse_draw(raw,GAMES['numbers3'],7110,date(2026,11,9))['payouts'],{'straight':57800,'box':9600,'mini':8200})
        self.assertEqual(parse_draw(raw,GAMES['numbers4'],7110,date(2026,11,9))['payouts'],{'straight':1000000,'box':40000})

    def test_loto_payout_conditions_do_not_overwrite_prize(self):
        raw=("A52\n第2153回ロト６,宝くじ,令和8年11月9日,会場\n"
             "本数字,1,2,3,4,5,6,ボーナス数字,7\n"
             "１等,1口,185678800円\nキャリーオーバー,0円\n"
             "１等,申込数字が本数字６個と全て一致\n").encode('shift_jis')
        got = parse_draw(raw,GAMES['loto6'],2153,date(2026,11,9))
        self.assertEqual(got['payouts']['rank1'],185678800)

class EngineTests(unittest.TestCase):
    def test_five_unique_loto_picks_are_repeatable(self):
        a=generate(GAMES['loto6'],100,99)
        self.assertEqual(a,generate(GAMES['loto6'],100,99));self.assertEqual(len(set(a)),5)
        self.assertTrue(all(len(x)==6 and len(set(x))==6 and min(x)>=1 and max(x)<=43 for x in a))

    def test_numbers_picks_have_distinct_box_equivalence(self):
        picks=generate(GAMES['numbers3'],100,99)
        self.assertEqual(len(picks),5);self.assertEqual(len({''.join(sorted(x)) for x in picks}),5)
        self.assertTrue(all(len(set(x))>1 for x in picks))

    def test_walk_forward_backtest_uses_holdout_and_reports_random_baseline(self):
        history=[]
        for i in range(1,36):
            history.append({'issue':i,'numbers':json.dumps([1,2,3,4,5,6]),'bonus':json.dumps([7])})
        result=backtest(GAMES['loto6'],history,min_train=30)
        self.assertEqual(result['test_rounds'],5)
        self.assertIn('uniform-v1',result['models']);self.assertIn('frequency-v1',result['models'])
        self.assertIn('frequency_minus_uniform',result)
        self.assertGreater(random_baseline(GAMES['loto6']),0)

    def test_incremental_backtest_matches_prefix_recomputation_for_all_games(self):
        import random
        rng = random.Random(417)
        for game in GAMES.values():
            with self.subTest(game=game.key):
                history = []
                for issue in range(1, 71):
                    if game.maximum:
                        draw = rng.sample(range(1, game.maximum + 1), game.width + game.bonus_count)
                        numbers, bonus = draw[:game.width], draw[game.width:]
                    else:
                        numbers, bonus = ''.join(str(rng.randrange(10)) for _ in range(game.width)), []
                    history.append(dict(issue=issue, numbers=json.dumps(numbers), bonus=json.dumps(bonus)))
                expected = []
                for i in range(30, len(history)):
                    target = history[i]
                    actual = {key: json.loads(target[key]) for key in ("numbers", "bonus")}
                    for model in ("uniform-v1", "frequency-v1"):
                        picks = generate(game, target["issue"], history[i-1]["issue"], history[:i], model)
                        expected.append((game, picks, actual))
                with patch("lottery.engine.score_picks", wraps=score_picks) as scored:
                    with patch("lottery.engine.json.loads", wraps=json.loads) as decoded:
                        report = backtest(game, history)
                    self.assertEqual([c.args for c in scored.call_args_list], expected)
                    self.assertEqual(decoded.call_count, len(history) + report["test_rounds"])
                self.assertEqual(report["test_rounds"], 40)
                self.assertEqual(backtest(game, history[:29])["test_rounds"], 0)
                for invalid in (0, -1):
                    with self.assertRaises(ValueError):
                        backtest(game, history, min_train=invalid)

    def test_model_selection_requires_enough_unseen_rounds(self):
        history=[]
        for i in range(1,80):
            history.append({'issue':i,'numbers':json.dumps([1,2,3,4,5,6]),'bonus':json.dumps([7])})
        model, report = select_model(GAMES['loto6'], history)
        self.assertEqual(model, 'uniform-v1')
        self.assertEqual(report['validation_rounds'], 0)

    def test_loto6_bonus_tier_and_loto7_lower_tier(self):
        g=GAMES['loto6']; result={'numbers':[1,2,3,4,5,6],'bonus':[7]}
        self.assertEqual(assess(g,[1,2,3,4,5,7],result)['rank'],2)
        self.assertEqual(assess(g,[1,2,3,4,5,8],result)['rank'],3)
        result7={'numbers':[1,2,3,4,5,6,7],'bonus':[8,9]}
        self.assertEqual(assess(GAMES['loto7'],[1,2,3,8,10,11,12],result7)['rank'],6)

    def test_bonus_does_not_remove_loto_prize_for_main_matches(self):
        cases = [
            ("loto6", [1,2,3,4,5,6], [7], [1,2,3,4,7,9], 4),
            ("loto6", [1,2,3,4,5,6], [7], [1,2,3,7,8,9], 5),
            ("loto7", [1,2,3,4,5,6,7], [8,9], [1,2,3,4,5,8,9], 4),
            ("loto7", [1,2,3,4,5,6,7], [8,9], [1,2,3,4,8,9,10], 5),
            ("miniloto", [1,2,3,4,5], [6], [1,2,3,6,7], 4),
        ]
        for game, main, bonus, pick, rank in cases:
            with self.subTest(game=game, pick=pick):
                result = assess(GAMES[game], pick, {"numbers": main, "bonus": bonus})
                self.assertEqual(result["rank"], rank)

    def test_numbers_straight_box_and_unpurchasable_triple(self):
        g=GAMES['numbers3'];r={'numbers':'112'}
        self.assertTrue(assess(g,'112',r)['straight']);self.assertTrue(assess(g,'121',r)['box'])
        self.assertTrue(assess(g,'111',r)['box_unavailable']);self.assertIsNone(assess(g,'111',r)['box'])
        self.assertEqual(assess(g, "121", r)["matches"], 1)
        self.assertEqual(assess(g, "121", r)["box_matches"], 3)
        self.assertEqual(assess(g, "101", r)["box_matches"], 2)

class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.s=Store(Path(self.tmp.name)/'db.sqlite3')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_immutable_prediction_idempotent_settlement_and_records(self):
        g=GAMES['loto6'];draw={'issue':1,'date':'2026-01-01','numbers':[1,2,3,4,5,6],'bonus':[7],'carryover':0,'source':'official'}
        picks=[[1,2,3,4,5,6] for _ in range(5)]
        self.s.add_draw(g,draw);self.s.save_prediction(g,2,'first',1,'uniform-v1',picks,{'decision':'test'})
        self.s.save_prediction(g,2,'later',1,'frequency-v1',[[1]*6]*5,{'decision':'changed'})
        self.assertEqual(self.s.prediction('loto6',2)['model'],'uniform-v1')
        d=dict(draw,issue=2,payouts={'rank1':100000});self.s.add_draw(g,d);self.s.settle(g,d);self.s.settle(g,d)
        self.assertEqual(len(self.s.result_history('loto6')),1);self.assertEqual(self.s.record('loto6')['max_rank'],1)
        self.assertEqual(self.s.performance('loto6')['avg_main_matches'],6)
        self.s.record_purchase('loto6',2,[1,2,3,4,5,6],'lotto',200)
        self.assertEqual(self.s.real_financials('loto6'),{'tickets':1,'cost':200,'prize':100000,'net':99800})
    def test_unbought_forecasts_never_count_as_real_profit(self):
        self.s.add_draw(GAMES['numbers3'],{'issue':7,'date':'2026-01-07','numbers':'112','bonus':[],'carryover':None,'payouts':{'straight':57800,'box':9600},'source':'official'})
        self.s.record_purchase('numbers3',7,'121','box',400,2)
        self.assertEqual(self.s.real_financials('numbers3'),{'tickets':2,'cost':400,'prize':19200,'net':18800})
    def test_notification_deduplication(self):
        self.assertFalse(self.s.notified('loto7',9));self.assertTrue(self.s.mark_notified('loto7',9,'now'))
        self.assertFalse(self.s.mark_notified('loto7',9,'later'));self.assertTrue(self.s.notified('loto7',9))

    def test_settlement_only_uses_matching_issue(self):
        game = GAMES['loto6']
        self.s.save_prediction(game,2,'first',1,'uniform-v1',[[1,2,3,4,5,6]]*5,{})
        self.s.save_prediction(game,3,'first',1,'uniform-v1',[[8,9,10,11,12,13]]*5,{})
        draw2={'issue':2,'date':'2026-01-02','numbers':[1,2,3,4,5,6],'bonus':[7],'carryover':0,'payouts':{},'source':'official2'}
        draw3={'issue':3,'date':'2026-01-03','numbers':[8,9,10,11,12,13],'bonus':[14],'carryover':0,'payouts':{},'source':'official3'}
        self.s.add_draw(game,draw2);self.s.add_draw(game,draw3)
        self.s.settle(game,draw2)
        self.assertIsNotNone(self.s.prediction('loto6',2)['results'])
        self.assertIsNone(self.s.prediction('loto6',3)['results'])

    def test_stored_official_result_cannot_change_silently(self):
        game = GAMES['loto6']
        draw={'issue':2,'date':'2026-01-02','numbers':[1,2,3,4,5,6],'bonus':[7],'carryover':0,'payouts':{},'source':'official'}
        self.s.add_draw(game,draw)
        with self.assertRaises(StoredDataConflict):
            self.s.add_draw(game,dict(draw,numbers=[1,2,3,4,5,8]))

    def test_future_purchase_cost_is_counted_before_result(self):
        self.s.record_purchase('numbers3',99,'123','straight',200,1)
        self.assertEqual(self.s.real_financials('numbers3')['cost'],200)

    def test_numbers_records_store_each_match_type_and_draw(self):
        game = GAMES["numbers3"]
        draw = {"issue": 10, "date": "2026-11-09", "numbers": "112",
                "bonus": [], "carryover": None, "source": "official"}
        self.s.save_prediction(game, 10, "2026-11-08T00:00:00+00:00", 9,
                               "uniform-v1", ["121", "119", "654", "987", "542"], {})
        self.s.add_draw(game, draw)
        self.s.settle_available(game)
        record = self.s.record("numbers3")
        self.assertEqual((record["max_matches"], record["max_matches_issue"]), (2, 10))
        self.assertEqual((record["max_box_matches"], record["max_box_matches_date"]), (3, "2026-11-09"))
        self.assertEqual(self.s.performance("numbers3")["box_hits"], 1)

    def test_late_prepare_does_not_fabricate_forecast(self):
        self.s.add_draw(GAMES["numbers3"], {"issue": 10, "date": "2026-11-09", "numbers": "112",
                                          "bonus": [], "carryover": None, "source": "official"})
        with patch("lottery.app.load_results", return_value=(0, 1, {"numbers3"}, {"numbers3": []}, [])), \
             patch("lottery.app.utcnow", return_value="2026-11-10T09:30:00+00:00"):
            self.assertEqual(prepare(self.s.path)["notifications_queued"], 1)
        self.assertIsNone(self.s.prediction("numbers3", 11))
        self.assertIn("受付締切後", self.s.queued_notifications()[0]["message"])

    def test_delivery_retries_pending_and_keeps_success_idempotent(self):
        self.s.queue_notification("loto6", 10, "first message", "2026-11-09")
        self.s.queue_notification("loto7", 10, "second message", "2026-11-09")
        with patch.dict("os.environ", {"DISCORD_WEBHOOK_URL": "https://example.invalid"}, clear=True), \
             patch("lottery.app.post_discord", side_effect=(None, TimeoutError(), None)) as post:
            with self.assertRaisesRegex(RuntimeError, "Discord通知失敗"):
                deliver(self.s.path)
            self.assertTrue(self.s.notified("loto6", 10))
            self.assertEqual(deliver(self.s.path)["discord_sent"], 1)
            self.assertEqual(deliver(self.s.path)["discord_sent"], 0)
            self.assertEqual(post.call_count, 3)

class PresentationTests(unittest.TestCase):
    def test_discord_send_waits_for_created_message(self):
        with patch("lottery.notifier.urllib.request.urlopen") as post:
            response = post.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"id":"1234567890"}'
            self.assertEqual(
                post_discord("https://discord.com/api/webhooks/123/test-token?thread_id=42", "test"),
                "1234567890",
            )
            request = post.call_args.args[0]
            self.assertIn("wait=true", request.full_url)
            self.assertIn("thread_id=42", request.full_url)
            self.assertEqual(json.loads(request.data)["allowed_mentions"], {"parse": []})

    def test_yen_japanese_units(self):
        self.assertEqual(yen(684000000),'6億8400万円');self.assertEqual(yen(185678800),'1億8567万8800円');self.assertEqual(yen(0),'0円')

    def test_notification_has_target_issue_generation_time_and_five_picks(self):
        game=GAMES['numbers3']
        message=render(
            game,
            {'issue':10,'date':'2026-01-01','numbers':'123','bonus':[],'carryover':None,'source':'official'},
            [f'{i}. 123 → ストレート× / BOX ×' for i in range(1,6)],
            {'max_straight':0,'max_straight_issue':None,'max_straight_date':None,'max_box':0,'max_box_issue':None,'max_box_date':None},
            {'issue':11,'generated_at':'2026-01-01T00:00:00+00:00','model':'uniform-v1','trained':10,'numbers':['123','234','345','456','567']},
            {'decision':'一様モデルを維持','validation_rounds':30},
            {'rounds':1,'straight_hits':0,'box_hits':0},
            {'tickets':0,'cost':0,'prize':0,'net':0},
        )
        card = message['embeds'][0]
        self.assertIn('第11回', card['title'])
        self.assertIn('次回予想', card['fields'][0]['name'])
        text = '\n'.join(field['value'] for field in card['fields'])
        self.assertIn('2026-01-01 09:00 JST', text)
        self.assertIn('5. 567', text)

if __name__=='__main__':unittest.main()
