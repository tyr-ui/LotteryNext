"""Manually log actual purchased entries separately from generated forecasts."""
import argparse
from .games import GAMES
from .store import Store

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('game',choices=GAMES)
    p.add_argument('issue',type=int)
    p.add_argument('pick',help='lotto numbers comma-separated; Numbers as digits, preserving leading zeroes')
    p.add_argument('cost',type=int,help='total yen paid for this entry/quantity')
    p.add_argument('--type',choices=('straight','box'),default='straight',help='Numbers entry type; ignored for Lotto')
    p.add_argument('--quantity',type=int,default=1)
    a=p.parse_args();g=GAMES[a.game]
    if a.issue<1 or a.cost<0 or a.quantity<1:p.error('回号、費用、購入数が不正です')
    if g.maximum:
        try:pick=[int(x) for x in a.pick.split(',')]
        except ValueError:p.error('ロトの数字はカンマ区切りで指定してください')
        if len(pick)!=g.width or len(set(pick))!=g.width or min(pick)<1 or max(pick)>g.maximum:p.error('ロトの数字がゲーム規則に合いません')
        bet_type='lotto'
    else:
        pick=a.pick
        if len(pick)!=g.width or not pick.isdigit():p.error(f'{g.width}桁の数字を指定してください（先頭0も保持）')
        if a.type=='box' and len(set(pick))==1:p.error('同じ数字が全桁並ぶ数字はBOXで購入できません')
        bet_type=a.type
    store=Store('data/lottery.sqlite3')
    try:
        store.record_purchase(a.game,a.issue,pick,bet_type,a.cost,a.quantity)
        print(f'{g.label} 第{a.issue}回の実購入を記録しました（{a.quantity}口、費用{a.cost}円）')
    finally:store.close()

if __name__=='__main__':main()
