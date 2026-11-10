"""Run a separate chronological holdout report against a theoretical random baseline."""
import json
from .games import GAMES
from .store import Store
from .engine import backtest

def main():
    s=Store('data/lottery.sqlite3')
    try:
        for key,g in GAMES.items():
            history=s.draws(key)
            report=backtest(g,history)
            print(f"{g.label}: "+json.dumps(report,ensure_ascii=False))
    finally:s.close()

if __name__=='__main__':main()
