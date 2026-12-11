from datetime import datetime,timedelta,timezone
from decimal import Decimal
import pytest
from ops_agent.supply_stock import consolidated_stock,operational_issues,render_stock

NOW=datetime(2026,12,8,10,tzinfo=timezone.utc)
def inputs(quantities=(48,-17,-6),pairs=None):
    products=[{"productId":pid,"name":name,"type":"GOODS","amountUnitId":"piece","defaultMinimumStoreBalanceLevel":12}
              for pid,name in [("main","Cola"),("a","Cola БШ"),("b","Cola old")]]
    catalog={"products":products,"stores":[{"id":"bar","name":"Бар"},{"id":"store","name":"Склад"}]}
    stock={"stock":[{"organizationId":"org","storeId":"bar","productId":pid,"quantity":q} for pid,q in zip(("main","a","b"),quantities)]}
    return catalog,stock,{"approved_pairs":pairs if pairs is not None else {"a":"main","b":"main"}}
def calc(c,s,cfg,now=NOW):
    return consolidated_stock(c,s,"org",cfg,stock_at=NOW.isoformat(),now=now)
def test_signed_sum_and_no_false_shortage():
    c,s,cfg=inputs()
    rows=calc(c,s,cfg)
    assert len(rows)==1 and rows[0]["accounting_total"]==25
    assert rows[0]["ready_for_planning"] and not rows[0]["purchase_authorized"]
    assert not operational_issues(c,s,"org",cfg,stock_at=NOW.isoformat(),now=NOW)
    assert "25" in render_stock(rows,"БШ")
def test_positive_alias_and_negative_main():
    c,s,cfg=inputs((-10,30,4))
    assert calc(c,s,cfg)[0]["accounting_total"]==24
def test_true_shortage_and_negative_net():
    c,s,cfg=inputs((5,-17,1))
    row=calc(c,s,cfg)[0]
    assert row["accounting_total"]==-11 and not row["ready_for_planning"]
    assert len(operational_issues(c,s,"org",cfg,stock_at=NOW.isoformat(),now=NOW))==1
def test_missing_member_not_zero_or_cross_store():
    c,s,cfg=inputs()
    s["stock"][1]["storeId"]="store"
    rows=calc(c,s,cfg)
    assert len(rows)==2 and all(r["accounting_total"] is None for r in rows)
def test_unapproved_pair_stays_separate():
    c,s,cfg=inputs(pairs={"b":"main"})
    rows=calc(c,s,cfg)
    assert len(rows)==2 and all(not r["ready_for_planning"] for r in rows)
    assert next(r for r in rows if r["product_id"]=="main")["accounting_total"]==42
@pytest.mark.parametrize("problem",["units","duplicate","organization","chain"])
def test_invalid_input_rejected(problem):
    c,s,cfg=inputs()
    if problem=="units":
        c["products"][1]["amountUnitId"]="litre"
    if problem=="duplicate":
        s["stock"].append(dict(s["stock"][0]))
    if problem=="organization":
        s["stock"][0]["organizationId"]="other"
    if problem=="chain":
        cfg["approved_pairs"]["b"]="a"
    with pytest.raises(ValueError):
        calc(c,s,cfg)
def test_stale_snapshot_is_not_ready():
    c,s,cfg=inputs()
    row=calc(c,s,cfg,NOW+timedelta(hours=15))[0]
    assert row["accounting_total"]==25 and not row["ready_for_planning"]
def test_physical_anchor_preferred_but_difference_requires_review():
    import json
    c,s,cfg=inputs()
    cfg["physical_counts"]=[{"store_id":"bar","product_id":"main","actual":"30","unit_id":"piece",
       "alias_ids":json.dumps(["a","b"]),"anchor_json":json.dumps({"stock_at":NOW.isoformat(),"quantities":{"main":"48","a":"-17","b":"-6"}})}]
    row=calc(c,s,cfg)[0]
    assert row["estimated_quantity"]==Decimal(30) and row["accounting_total"]==25
    assert row["source"]=="physical_projection" and not row["ready_for_planning"]


def test_confirmed_omitted_zero_is_scoped_and_explicit_balance_wins():
    c,s,cfg=inputs((19,0,-6))
    cfg["zero_omitted_aliases"]={"a":{"main_id":"main","store_id":"bar"}}
    s["stock"].pop(1)
    row=calc(c,s,cfg)[0]
    assert row["accounting_total"]==13 and row["ready_for_planning"]
    member=next(m for m in row["members"] if m["product_id"]=="a")
    assert member["quantity"]==0 and member["quantity_source"]=="confirmed_zero_omission"
    assert calc(c,s,cfg,NOW+timedelta(hours=15))[0]["accounting_total"] is None
    s["stock"].append({"organizationId":"org","storeId":"bar","productId":"a","quantity":-5})
    assert calc(c,s,cfg)[0]["accounting_total"]==8
    s["stock"][-1]["storeId"]="store"
    assert all(r["accounting_total"] is None for r in calc(c,s,cfg))
    s["stock"].pop()
    cfg["zero_omitted_aliases"]["a"]["store_id"]="store"
    assert calc(c,s,cfg)[0]["accounting_total"] is None


def test_daily_negative_report_consolidates_approved_aliases_and_excludes_water_typo():
    from ops_agent.supply_stock import negative_control_messages,negative_control
    products=[("beer","Жигули",36),("bsh","Жигули БШ",-24),("h","Хугарден",19),("hb","Хуг БШ",-12),
              ("c","Корона Экстра 0.335",66),("cb","корона бш",-11),("water","Вода фильтрованая",-0.12),
              ("coal","Уголь",-60),("tea","Горный чай",-0.145),("nuts","Сухари чеснок",-0.676),("tobacco","Табак сигара",-0.39)]
    cat={"products":[{"productId":pid,"name":name,"type":"GOODS","amountUnitId":"unit"} for pid,name,_ in products],
         "stores":[{"id":"bar","name":"Бар"}]}
    stock={"stock":[{"organizationId":"org","storeId":"bar","productId":pid,"quantity":q} for pid,_,q in products]}
    cfg={"approved_pairs":{"bsh":"beer","hb":"h","cb":"c"}}
    negatives,uncertain=negative_control(cat,stock,"org",cfg,stock_at=NOW.isoformat(),now=NOW)
    assert {x[1] for x in negatives}=={"coal","tea","nuts","tobacco"}
    assert not uncertain
    msg="\n".join(negative_control_messages(cat,stock,"org",cfg,stock_at=NOW.isoformat(),now=NOW))
    assert "Отрицательные суммарные остатки: 4" in msg
    assert "Уголь — -60" in msg and "Горный чай — -0.145" in msg
    assert all(x not in msg for x in ("Жигули","Хугарден","Корона","Вода"))


def test_daily_negative_report_keeps_negative_net_and_missing_evidence_separate():
    from ops_agent.supply_stock import negative_control
    c,s,cfg=inputs((5,-17,1))
    negatives,uncertain=negative_control(c,s,"org",cfg,stock_at=NOW.isoformat(),now=NOW)
    assert len(negatives)==1 and "-11" in negatives[0][2] and not uncertain
    s["stock"].pop(0)
    negatives,uncertain=negative_control(c,s,"org",cfg,stock_at=NOW.isoformat(),now=NOW)
    assert not negatives and len(uncertain)==1
    assert "н/д" in uncertain[0][2]
    c,s,cfg=inputs((5,-17,1))
    negatives,uncertain=negative_control(c,s,"org",cfg,stock_at=NOW.isoformat(),now=NOW+timedelta(hours=15))
    assert not negatives and len(uncertain)==1



def test_stale_positive_stock_does_not_claim_confirmed_zero_negatives():
    from ops_agent.supply_stock import negative_control_messages,negative_control_summary
    c,s,cfg=inputs((5,2,1))
    now=NOW+timedelta(hours=15)
    assert "Отрицательные суммарные остатки: н/д" in negative_control_summary(c,s,"org",cfg,stock_at=NOW.isoformat(),now=now)
    assert "Отрицательные суммарные остатки: н/д" in "\n".join(negative_control_messages(c,s,"org",cfg,stock_at=NOW.isoformat(),now=now))
