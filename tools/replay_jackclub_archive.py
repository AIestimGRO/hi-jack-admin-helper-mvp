"""Offline archival comparison. Never prints phone numbers or names."""
import sys
from pathlib import Path
from datetime import datetime,timedelta
from decimal import Decimal as D
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from ops_agent.jackclub.engine import Rules,calculate,card,MSK
from ops_agent.jackclub.excel import read_sheet,load_events
for day,tables,path in [(26,3,sys.argv[1]),(28,2,sys.argv[2])]:
    start=datetime(2026,11,day,16,tzinfo=MSK);end=start+timedelta(hours=12)
    rules=Rules(str(day),'Classic','Archive replay only','v1','archive replay',tables,1,'bounty')
    expected={card(d['R']):(D(d['P']),D(d['Q'])) for i,d in read_sheet(path,'Рейтинг расчет') if i>=3 and d.get('R')}
    for flat in (True,False):
        result=calculate(load_events(path,flat),rules,start,end,expected)
        print(day,'flat' if flat else 'raw','players',len(result.players),'bank',result.bank,'rating',sum(p.rating for p in result.players),'kills',sum(p.kills for p in result.players),'historic_matches_rating',sum(expected.get(p.card,(None,None))[0]==p.rating for p in result.players),'historic_matches_kills',sum(expected.get(p.card,(None,None))[1]==p.kills for p in result.players),'issues',dict(Counter(i.code for i in result.issues)))
