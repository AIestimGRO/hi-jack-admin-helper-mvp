from dataclasses import asdict,replace
from decimal import Decimal as D
from ops_agent.jackclub.engine import Rules,calculate
from ops_agent.owner_report_context import player_evidence
from test_jack7_session_resolution import sample,CARD,START,END

def test_full_player_evidence_is_not_issue_only():
    rows=sample()
    rows[4]=replace(rows[4],quantity=D(1))
    rows.append(replace(rows[1],dish="Баунти грин 1",quantity=D(3),source_id="bounty"))
    # Unidentified separate order must not affect the player's counts.
    rows.append(replace(rows[-1],order="c",card="",dish="РеЭнтри",source_id="unknown-r",quantity=D(9)))
    result=calculate(rows,Rules("1","Synthetic","Synthetic","v3","test",2,456,"bounty"),START,END,[CARD])
    evidence=player_evidence(result,{"events":[asdict(e) for e in rows]})
    assert len(evidence)==1
    p=evidence[0]
    assert p["entry"]=="2" and p["reentry"]=="3"
    assert p["bounty"]["грин"]=="3"
    assert p["finish_count"]=="2"
    assert p["conditional_reentry"]["if_later_entry_is_technical_duplicate"]=="3"
    assert p["conditional_reentry"]["if_later_entry_is_confirmed_paid_reentry"]=="4"
    assert CARD not in str(evidence) and "unknown-r" not in str(evidence)
