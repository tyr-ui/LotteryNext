from __future__ import annotations
import json, sqlite3
from pathlib import Path
from .games import GAMES, Game
from .engine import assess


class StoredDataConflict(RuntimeError):
    """Raised when an official result changes after it was persisted."""


class Store:
    def __init__(self, path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS draws(game TEXT NOT NULL, issue INTEGER NOT NULL, date TEXT NOT NULL, numbers TEXT NOT NULL, bonus TEXT NOT NULL, carryover INTEGER, source TEXT NOT NULL, payouts TEXT NOT NULL, PRIMARY KEY(game,issue));
        CREATE TABLE IF NOT EXISTS predictions(game TEXT NOT NULL, issue INTEGER NOT NULL, generated_at TEXT NOT NULL, trained_through INTEGER NOT NULL, model TEXT NOT NULL, picks TEXT NOT NULL, results TEXT, model_report TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(game,issue));
        CREATE TABLE IF NOT EXISTS records(game TEXT PRIMARY KEY, max_matches INTEGER NOT NULL DEFAULT -1, max_bonus INTEGER NOT NULL DEFAULT -1, max_rank INTEGER, max_rank_issue INTEGER, max_rank_date TEXT, max_matches_issue INTEGER, max_matches_date TEXT, max_bonus_issue INTEGER, max_bonus_date TEXT, max_straight INTEGER NOT NULL DEFAULT 0, max_straight_issue INTEGER, max_straight_date TEXT, max_box INTEGER NOT NULL DEFAULT 0, max_box_issue INTEGER, max_box_date TEXT);
        CREATE TABLE IF NOT EXISTS purchases(game TEXT NOT NULL, issue INTEGER NOT NULL, pick TEXT NOT NULL, bet_type TEXT NOT NULL, cost INTEGER NOT NULL CHECK(cost>=0), quantity INTEGER NOT NULL CHECK(quantity>0), PRIMARY KEY(game,issue,pick,bet_type));
        CREATE TABLE IF NOT EXISTS notifications(game TEXT NOT NULL, issue INTEGER NOT NULL, sent_at TEXT NOT NULL, PRIMARY KEY(game,issue));
        CREATE TABLE IF NOT EXISTS notification_queue(game TEXT NOT NULL, issue INTEGER NOT NULL, message TEXT NOT NULL, queued_at TEXT NOT NULL, PRIMARY KEY(game,issue));
        CREATE TABLE IF NOT EXISTS run_log(id INTEGER PRIMARY KEY, at TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS morning_reports(day TEXT PRIMARY KEY, sent_at TEXT NOT NULL, message_id TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS numbers3_mini_payouts(
            issue INTEGER PRIMARY KEY, amount INTEGER NOT NULL CHECK(amount>=0),
            source TEXT NOT NULL
        );
        ''')
        columns = {row[1] for row in self.db.execute("PRAGMA table_info(records)")}
        for column, definition in (
            ("max_box_matches", "INTEGER NOT NULL DEFAULT -1"),
            ("max_box_matches_issue", "INTEGER"),
            ("max_box_matches_date", "TEXT"),
        ):
            if column not in columns:
                self.db.execute(f"ALTER TABLE records ADD COLUMN {column} {definition}")
        if "message_id" not in {row[1] for row in self.db.execute("PRAGMA table_info(notifications)")}:
            self.db.execute("ALTER TABLE notifications ADD COLUMN message_id TEXT")
        for game in GAMES: self.db.execute("INSERT OR IGNORE INTO records(game) VALUES(?)", (game,))
        self.db.commit()
    def add_draw(self, game: Game, draw: dict) -> bool:
        values = (
            game.key,
            draw["issue"],
            draw["date"],
            json.dumps(draw["numbers"]),
            json.dumps(draw["bonus"]),
            draw["carryover"],
            draw["source"],
            json.dumps(draw.get("payouts", {}), sort_keys=True),
        )
        existing = self.db.execute(
            "SELECT game,issue,date,numbers,bonus,carryover,source,payouts "
            "FROM draws WHERE game=? AND issue=?",
            (game.key, draw["issue"]),
        ).fetchone()
        if existing:
            stored_payouts = json.loads(existing["payouts"])
            incoming_payouts = draw.get("payouts", {})
            # An older Numbers3 result may not include the MINI prize because
            # it was not parsed before MINI support was added. Treat this one
            # additive field as a separately verified enrichment, not as a
            # change to an already settled draw or its purchase history.
            if game.key == "numbers3":
                core_stored = {k: v for k, v in stored_payouts.items() if k != "mini"}
                core_incoming = {k: v for k, v in incoming_payouts.items() if k != "mini"}
                payouts_same = core_stored == core_incoming
                if "mini" in stored_payouts and "mini" in incoming_payouts:
                    payouts_same = payouts_same and (
                        stored_payouts["mini"] == incoming_payouts["mini"]
                    )
            else:
                payouts_same = stored_payouts == incoming_payouts
            same = (
                existing["date"] == draw["date"]
                and json.loads(existing["numbers"]) == draw["numbers"]
                and json.loads(existing["bonus"]) == draw["bonus"]
                and existing["carryover"] == draw["carryover"]
                # Source publication may change without changing the actual draw.
                and payouts_same
            )
            if not same:
                raise StoredDataConflict(
                    f"stored official result differs for {game.key} #{draw['issue']}"
                )
            if game.key == "numbers3" and "mini" in incoming_payouts:
                # Preserve immutable historical draw rows; the supplementary
                # table also checks for a conflicting previously saved prize.
                self.save_numbers3_mini_payout(draw)
            return False
        self.db.execute("INSERT INTO draws VALUES(?,?,?,?,?,?,?,?)", values)
        self.db.commit()
        return True
    def save_numbers3_mini_payout(self, draw: dict) -> bool:
        """Record independently published historical MINI payout without changing any draw."""
        issue = draw["issue"]
        mini = draw.get("payouts", {}).get("mini")
        if not isinstance(mini, int) or mini < 0:
            raise ValueError("numbers3 MINI payout absent or invalid")
        old = self.db.execute(
            "SELECT date,numbers,payouts FROM draws WHERE game='numbers3' AND issue=?",
            (issue,),
        ).fetchone()
        if old is None:
            raise ValueError(f"numbers3 #{issue}: no stored draw to verify")
        if old["date"] != draw["date"] or json.loads(old["numbers"]) != draw["numbers"]:
            raise StoredDataConflict(f"numbers3 #{issue}: published MINI draw mismatch")
        original = json.loads(old["payouts"])
        if "mini" in original:
            if original["mini"] != mini:
                raise StoredDataConflict(f"numbers3 #{issue}: MINI payout mismatch")
            return False
        previous = self.db.execute(
            "SELECT amount FROM numbers3_mini_payouts WHERE issue=?", (issue,),
        ).fetchone()
        if previous is not None:
            if previous["amount"] != mini:
                raise StoredDataConflict(f"numbers3 #{issue}: historical MINI payout conflict")
            return False
        with self.db:
            self.db.execute(
                "INSERT INTO numbers3_mini_payouts(issue,amount,source) VALUES(?,?,?)",
                (issue, mini, draw["source"]),
            )
        return True

    def known_issues(self,key): return {r[0] for r in self.db.execute("SELECT issue FROM draws WHERE game=?",(key,))}
    def max_issue(self, key):
        row=self.db.execute("SELECT MAX(issue) AS n FROM draws WHERE game=?",(key,)).fetchone();return row['n'] or 0
    def latest_draw(self,key):
        row=self.db.execute("SELECT * FROM draws WHERE game=? ORDER BY issue DESC LIMIT 1",(key,)).fetchone()
        if not row:return None
        d=dict(row);d['numbers']=json.loads(d['numbers']);d['bonus']=json.loads(d['bonus']);return d
    def draws(self,key):
        return [dict(r) for r in self.db.execute("SELECT * FROM draws WHERE game=? ORDER BY issue",(key,))]
    def prediction(self,key,issue):
        return self.db.execute("SELECT * FROM predictions WHERE game=? AND issue=?",(key,issue)).fetchone()
    def save_prediction(self,game:Game,issue:int,at:str,trained:int,model:str,picks:list,report:dict):
        self.db.execute("INSERT OR IGNORE INTO predictions(game,issue,generated_at,trained_through,model,picks,results,model_report) VALUES(?,?,?,?,?,?,NULL,?)",(game.key,issue,at,trained,model,json.dumps(picks),json.dumps(report,ensure_ascii=False)));self.db.commit()
    def pending_predictions(self, key, issue):
        return self.db.execute(
            "SELECT p.* FROM predictions p "
            "JOIN draws d ON d.game=p.game AND d.issue=p.issue "
            "WHERE p.game=? AND p.issue=? AND p.results IS NULL",
            (key, issue),
        ).fetchall()
    def settle_available(self, game: Game):
        rows = self.db.execute(
            "SELECT d.* FROM draws d JOIN predictions p "
            "ON p.game=d.game AND p.issue=d.issue "
            "WHERE p.game=? AND p.results IS NULL ORDER BY p.issue",
            (game.key,),
        ).fetchall()
        for row in rows:
            draw = dict(row)
            for field in ("numbers", "bonus", "payouts"):
                draw[field] = json.loads(draw[field])
            self.settle(game, draw)
    def settle(self,game:Game,draw:dict):
        for p in self.pending_predictions(game.key, draw["issue"]):
            picks=json.loads(p['picks']); details=[assess(game,x,draw) for x in picks]
            result={"draw":draw,"picks":details}
            self.db.execute("UPDATE predictions SET results=? WHERE game=? AND issue=?",(json.dumps(result,ensure_ascii=False),game.key,draw['issue']))
            self._update_records(game,draw,details)
        self.db.commit()
    def _update_records(self,game,draw,details):
        matches=max(d['matches'] for d in details); bonus=max(d['bonus_matches'] for d in details)
        ranks=[d['rank'] for d in details if d.get('rank') is not None]; rank=min(ranks) if ranks else None
        row=self.db.execute("SELECT * FROM records WHERE game=?",(game.key,)).fetchone(); u={}
        if matches>row['max_matches']:u.update(max_matches=matches,max_matches_issue=draw['issue'],max_matches_date=draw['date'])
        if bonus>row['max_bonus']:u.update(max_bonus=bonus,max_bonus_issue=draw['issue'],max_bonus_date=draw['date'])
        if rank is not None and (row['max_rank'] is None or rank<row['max_rank']):u.update(max_rank=rank,max_rank_issue=draw['issue'],max_rank_date=draw['date'])
        if not game.maximum:
            straight=sum(bool(d.get('straight')) for d in details);box=sum(d.get('box') is True for d in details)
            box_matches = max((d["box_matches"] for d in details if d["box_matches"] is not None), default=-1)
            if box_matches > row["max_box_matches"]:
                u.update(max_box_matches=box_matches, max_box_matches_issue=draw["issue"], max_box_matches_date=draw["date"])
            if straight>row['max_straight']:u.update(max_straight=straight,max_straight_issue=draw['issue'],max_straight_date=draw['date'])
            if box>row['max_box']:u.update(max_box=box,max_box_issue=draw['issue'],max_box_date=draw['date'])
        if u:
            setters=", ".join(f"{k}=?" for k in u)
            self.db.execute(f"UPDATE records SET {setters} WHERE game=?",(*u.values(),game.key))
    def record(self,key): return dict(self.db.execute("SELECT * FROM records WHERE game=?",(key,)).fetchone())
    def result_history(self,key):
        return self.db.execute("SELECT p.*,d.date,d.numbers,d.bonus,d.carryover FROM predictions p JOIN draws d ON d.game=p.game AND d.issue=p.issue WHERE p.game=? AND p.results IS NOT NULL ORDER BY p.issue",(key,)).fetchall()
    def record_purchase(self,game,issue,pick,bet_type,cost,quantity=1):
        if GAMES[game].maximum:
            pick = sorted(pick)
        elif bet_type == "box":
            pick = "".join(sorted(pick))
        self.db.execute("INSERT OR REPLACE INTO purchases(game,issue,pick,bet_type,cost,quantity) VALUES(?,?,?,?,?,?)",(game,issue,json.dumps(pick),bet_type,int(cost),int(quantity)));self.db.commit()
    def purchases_for(self,key,issue):
        return self.db.execute("SELECT pick,bet_type,cost,quantity FROM purchases WHERE game=? AND issue=? ORDER BY pick",(key,issue)).fetchall()
    def real_financials(self,key):
        rows = self.db.execute(
            "SELECT * FROM purchases WHERE game=? ORDER BY issue",
            (key,),
        ).fetchall()
        spent=paid=0
        for row in rows:
            pick=json.loads(row['pick']); quantity=row['quantity'];spent+=row['cost']
            draw = self.db.execute(
                "SELECT numbers,bonus,payouts FROM draws WHERE game=? AND issue=?",
                (key, row["issue"]),
            ).fetchone()
            if draw is None:
                continue
            numbers=json.loads(draw['numbers']);bonus=json.loads(draw['bonus']);payouts=json.loads(draw['payouts'])
            game=GAMES[key]
            if game.maximum:
                result={'numbers':numbers,'bonus':bonus};rank=assess(game,pick,result)['rank']
                if rank:paid+=payouts.get(f"rank{rank}",0)*quantity
            elif row['bet_type']=='straight' and pick==numbers:paid+=payouts.get('straight',0)*quantity
            elif row['bet_type']=='box' and len(set(pick))>1 and sorted(pick)==sorted(numbers):paid+=payouts.get('box',0)*quantity
        return {"tickets":sum(r['quantity'] for r in rows),"cost":spent,"prize":paid,"net":paid-spent}
    def notified(self,key,issue): return self.db.execute("SELECT 1 FROM notifications WHERE game=? AND issue=?",(key,issue)).fetchone() is not None
    def queue_notification(self, key, issue, message, at):
        cur = self.db.execute(
            "INSERT OR IGNORE INTO notification_queue "
            "SELECT ?,?,?,? WHERE NOT EXISTS "
            "(SELECT 1 FROM notifications WHERE game=? AND issue=?)",
            (key, issue, message, at, key, issue),
        )
        self.db.commit()
        return cur.rowcount == 1

    def queued_notifications(self):
        return self.db.execute(
            "SELECT * FROM notification_queue ORDER BY queued_at,game,issue"
        ).fetchall()

    def mark_notified(self,key,issue,at,message_id=None):
        with self.db:
            cur = self.db.execute(
                "INSERT OR IGNORE INTO notifications(game,issue,sent_at,message_id) VALUES(?,?,?,?)",
                (key,issue,at,message_id),
            )
            self.db.execute("DELETE FROM notification_queue WHERE game=? AND issue=?", (key,issue))
        return cur.rowcount == 1
    def performance(self,key):
        rows=self.result_history(key); rounds=len(rows); total=hits=bonus=straight=box=0; won_rounds=0
        for row in rows:
            details=json.loads(row['results'])['picks'];total+=len(details)
            if key in ('loto6','loto7','miniloto'):
                hits+=sum(x['matches'] for x in details);bonus+=sum(x['bonus_matches'] for x in details)
                won_rounds+=any(x['rank'] is not None for x in details)
            else:
                straight+=sum(bool(x['straight']) for x in details);box+=sum(x['box'] is True for x in details)
                won_rounds+=any(x['straight'] or x['box'] for x in details)
        return {"rounds":rounds,"picks":total,"avg_main_matches":round(hits/total,4) if total else None,"bonus_matches":bonus,"straight_hits":straight,"box_hits":box,"hit_rounds":won_rounds}
    def morning_sent(self, day: str) -> bool:
        return self.db.execute("SELECT 1 FROM morning_reports WHERE day=?", (day,)).fetchone() is not None

    def mark_morning_sent(self, day: str, sent_at: str, message_id: str) -> None:
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO morning_reports(day,sent_at,message_id) VALUES(?,?,?)",
                (day, sent_at, message_id),
            )

    def log(self,at,status,detail):self.db.execute("INSERT INTO run_log(at,status,detail) VALUES(?,?,?)",(at,status,detail));self.db.commit()
    def close(self):self.db.close()
