"""Offline CLI. Does not publish or create tournaments."""
import argparse,json
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from collections import Counter
from .engine import Rules,calculate
from .excel import load_events,export_review

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source');p.add_argument('output');p.add_argument('--rules',required=True);p.add_argument('--start',required=True);p.add_argument('--end',required=True);p.add_argument('--roster');p.add_argument('--flat',action='store_true');a=p.parse_args()
    r=json.loads(Path(a.rules).read_text());r['rating_multiplier']=D(str(r.get('rating_multiplier',1)));rules=Rules(**r)
    roster=json.loads(Path(a.roster).read_text()) if a.roster else None
    if roster is not None and (not isinstance(roster,list) or any(not isinstance(x,str) for x in roster)):p.error('roster must be an array of strings')
    result=calculate(load_events(a.source,a.flat),rules,datetime.fromisoformat(a.start),datetime.fromisoformat(a.end),roster)
    path=Path(a.output)
    if path.suffix.lower()!='.xlsx' or path.exists(): p.error('new .xlsx output path required')
    export_review(result,path)
    print(json.dumps({'players':len(result.players),'bank':result.bank,'ready_for_review':result.ready,'issues':dict(Counter(i.code for i in result.issues)),'hash':result.fingerprint()},ensure_ascii=False))
    return 0 if result.ready else 2
if __name__=='__main__': raise SystemExit(main())
