from dataclasses import replace
from decimal import Decimal as D
import pytest
from ops_agent.jackclub.corrections import propose_resumed_session,apply_corrections
from ops_agent.jackclub.engine import Rules,calculate
from test_jack7_session_resolution import sample,CARD,START,END

def test_confirmed_repeat_entry_preserved_as_reentry():
    rows=sample()
    rows[4]=replace(rows[4],quantity=D(1))
    original=list(rows)
    patch=propose_resumed_session(rows,CARD,START,END,456,"Owner confirmed real repeat entry",reentry_ids=["e2"])
    corrected,issues=apply_corrections(rows,[patch],START,END)
    result=calculate(corrected,Rules("1","Synthetic","Synthetic","v3","test",2,456,"bounty"),START,END,[CARD],source_issues=issues)
    assert rows==original
    assert result.players[0].quantities[:4]==(D(1),D(0),D(4),D(0))
    assert result.players[0].finish==rows[5].time
    assert {i.code for i in result.issues if i.blocking}=={"missing_card"}
    assert next(e for e in corrected if e.source_id=="e2").dish=="РеЭнтри"

@pytest.mark.parametrize("ids",[["e1"],["unknown"],["f1"],["e2","e2"]])
def test_invalid_reentry_classification_rejected(ids):
    with pytest.raises(ValueError):
        propose_resumed_session(sample(),CARD,START,END,456,"Owner confirmed",reentry_ids=ids)

def test_legacy_overlay_remains_unchanged():
    rows=sample()
    patch=propose_resumed_session(rows,CARD,START,END,456,"Legacy overlay")
    corrected,_=apply_corrections(rows,[patch],START,END)
    assert "e2" not in {e.source_id for e in corrected}
