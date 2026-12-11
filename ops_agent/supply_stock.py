"""Read-only JACK SUPPLY stock groups. Never modify iiko or authorize orders."""
from decimal import Decimal
from datetime import datetime, timedelta
from .iiko_discrepancies import _products, _quantity, audit_discrepancies, candidate_pairs
from .stock_policy import catalog_config, controlled, norm

def stock_snapshot_fresh(stock_at,now):
    if not stock_at or not now:
        return False
    try:
        age=now-datetime.fromisoformat(stock_at)
        return timedelta(0)<=age<=timedelta(hours=14)
    except (ValueError,TypeError):
        return False


def consolidated_stock(catalog,stock,org,config=None,*,stock_at=None,now=None):
    """Signed sum by approved physical product, store and unit.
    Missing source rows are unknown except explicitly verified zero-omission
    aliases on a fresh validated snapshot. Unapproved links never merge.
    """
    raw_products=catalog.get("products",[])
    config=catalog_config(raw_products,config)
    products=_products(raw_products)
    stores={s["id"]:s.get("name") or s["id"] for s in catalog.get("stores",[]) if s.get("id") and not s.get("deleted")}
    pairs=config.get("approved_pairs",{})
    standalone=config.get("standalone_ids",[])
    audit_discrepancies(raw_products,catalog.get("stores",[]),stock.get("stock",[]),pairs,org,standalone_ids=standalone)
    b={(r["storeId"],r["productId"]):_quantity(r["quantity"]) for r in stock.get("stock",[]) if r.get("storeId") in stores}
    groups={}
    for alias,main in pairs.items():
        groups.setdefault(main,[]).append(alias)
    pending={}
    for c in candidate_pairs(raw_products,standalone_ids=standalone):
        alias=c["parallel_id"]
        if alias in pairs or alias in standalone or not controlled(products.get(alias),config):continue
        for main in c["candidate_ids"]:
            if controlled(products.get(main),config):pending.setdefault(main,[]).append(alias)
        pending.setdefault(alias,[]).extend(c["candidate_ids"] or [alias])
    observations={(r["store_id"],r["product_id"]):r for r in config.get("physical_counts",[])}
    fresh=stock_snapshot_fresh(stock_at,now)
    # Owner verified that the API omits zero balances for specific aliases.
    # Scope the exception to the confirmed SKU, main SKU and store. An explicit
    # positive/negative balance always wins; no cross-store or stale inference.
    zero_policy=config.get("zero_omitted_aliases",{})
    if not isinstance(zero_policy,dict):
        raise ValueError("Invalid zero-omission policy")
    present_ids={pid for sid,pid in b}
    keys={(sid,pairs.get(pid,pid)) for sid,pid in b if controlled(products.get(pid),config)}
    result=[]
    for sid,main in sorted(keys):
        p=products.get(main)
        ids=[main,*sorted(groups.get(main,[]))]
        unit=p.get("amountUnitId")
        members=[]
        for pid in ids:
            qty=b.get((sid,pid))
            inferred=False
            if (qty is None and pid!=main and fresh and (sid,main) in b
                    and pid not in present_ids and zero_policy.get(pid)=={"main_id":main,"store_id":sid}
                    and products[pid].get("amountUnitId")==unit):
                qty=Decimal(0)
                inferred=True
            member={"product_id":pid,"name":products[pid].get("name",pid),"quantity":qty}
            if inferred:member["quantity_source"]="confirmed_zero_omission"
            members.append(member)
        valid=bool(unit) and all(controlled(products.get(pid),config) and products[pid].get("amountUnitId")==unit for pid in ids)
        complete=valid and all(x["quantity"] is not None for x in members)
        total=sum((x["quantity"] for x in members),Decimal(0)) if complete else None
        unresolved=sorted({alias for pid in ids for alias in pending.get(pid,[])})
        # A physical observation is an anchor, never an assertion of today's count.
        observed=observations.get((sid,main))
        projected=None
        if observed and complete and not unresolved and fresh:
            from .inventory_ledger import project
            projected,_=project(observed,catalog,stock,org,config,stock_at)
        reasons=[]
        if not complete:reasons.append("неполный или несопоставимый снимок")
        if unresolved:reasons.append("неподтверждённая связь SKU")
        if total is not None and total<0:reasons.append("отрицательный суммарный остаток")
        if not fresh:reasons.append("свежесть снимка не подтверждена")
        if projected is not None and total!=projected:reasons.append("расхождение с пересчётом")
        if observed and projected is None:reasons.append("последний пересчёт не сопоставлен со снимком")
        selected=projected if projected is not None else total
        result.append({"store_id":sid,"store_name":stores[sid],"product_id":main,
            "name":p.get("name",main),"unit_id":unit,"members":members,
            "accounting_total":total,"physical_projection":projected,
            "estimated_quantity":selected,"source":"physical_projection" if projected is not None else "signed_iiko_sum",
            "pending_alias_ids":unresolved,"reasons":reasons,"ready_for_planning":not reasons,
            "purchase_authorized":False})
    return result

def render_stock(rows,query=""):
    selected=[r for r in rows if not query or any(norm(query) in norm(x["name"]) or query==x["product_id"] for x in r["members"])]
    lines=[]
    for r in selected[:30]:
        qty=r["estimated_quantity"]
        text=f"{r['store_name']}: {r['name']} — {qty if qty is not None else 'н/д'}"
        if len(r["members"])>1:
            text+=" ("+" + ".join(str(x["quantity"]) if x["quantity"] is not None else "н/д" for x in r["members"])+")"
        if r["physical_projection"] is not None:
            text+=f"; по пересчёту, учётная сумма {r['accounting_total']}"
        if r["reasons"]:text+="; сверить: "+", ".join(r["reasons"])
        lines.append(text)
    if len(selected)>30:lines.append("Список сокращён; уточни название.")
    return "\n".join(lines) or "Нет совпадений; отсутствие строки не означает нулевой остаток."

def operational_issues(catalog,stock,org,config,*,stock_at,now):
    """Only consolidated quantities drive operational alerts.
    Raw accounting negatives remain available in the separate accounting audit.
    """
    from .iiko_analytics import minimum_for_store
    rows=consolidated_stock(catalog,stock,org,config,stock_at=stock_at,now=now)
    products=_products(catalog.get("products",[]))
    issues=[]
    for r in rows:
        qty=r["estimated_quantity"]
        p=products[r["product_id"]]
        minimum=minimum_for_store(p,r["store_id"]) if p.get("type")=="GOODS" else None
        if r["reasons"] or (qty is not None and minimum is not None and minimum>0 and qty<minimum):
            text=render_stock([r])
            if qty is not None and minimum is not None and minimum>0 and qty<minimum:
                text+=f"; минимум основной позиции {minimum}"
            issues.append((r["store_id"],r["product_id"],text))
    return issues


def negative_control(catalog,stock,org,config,*,stock_at,now):
    """Owner stock report: negative net accounting sums, not individual aliases.

    A partial or unconfirmed group is reported separately for reconciliation,
    never treated as zero or as a confirmed physical shortage. Physical
    projections remain evidence for operational tasks, not accounting balances.
    """
    rows=consolidated_stock(catalog,stock,org,config,stock_at=stock_at,now=now)
    negatives=[]
    uncertain=[]
    for r in rows:
        total=r["accounting_total"]
        negative_member=any(m["quantity"] is not None and m["quantity"]<0 for m in r["members"])
        if (total is None or r["pending_alias_ids"] or "свежесть снимка не подтверждена" in r["reasons"]):
            if negative_member:
                uncertain.append((r["store_id"],r["product_id"],render_stock([r])))
            continue
        if total<0:
            detail=f"{r['store_name']}: {r['name']} — {total}"
            if len(r["members"])>1:
                detail+=" ("+" + ".join(str(m["quantity"]) for m in r["members"])+")"
            negatives.append((r["store_id"],r["product_id"],detail))
    return negatives,uncertain


def negative_control_summary(catalog,stock,org,config,*,stock_at,now):
    negatives,uncertain=negative_control(catalog,stock,org,config,stock_at=stock_at,now=now)
    count=str(len(negatives)) if stock_snapshot_fresh(stock_at,now) else "н/д (снимок не подтверждён)"
    text=f"Отрицательные суммарные остатки: {count}"
    if uncertain:
        text+=f"; требуют отдельной сверки: {len(uncertain)}"
    return text


def negative_control_messages(catalog,stock,org,config,*,stock_at,now):
    from .iiko import MSK
    negatives,uncertain=negative_control(catalog,stock,org,config,stock_at=stock_at,now=now)
    local=now.astimezone(MSK)
    count=str(len(negatives)) if stock_snapshot_fresh(stock_at,now) else "н/д (снимок не подтверждён)"
    header=(f"JACK • склад • {local:%d.%m.%Y}\n"
            f"Отрицательные суммарные остатки: {count}\n"
            f"Снимок: {datetime.fromisoformat(stock_at).astimezone(MSK):%d.%m %H:%M} МСК")
    chunks=[header]
    def append(line):
        if len(chunks[-1])+len(line)>3400:
            chunks.append("Продолжение списка:")
        chunks[-1]+="\n"+line
    for _,_,detail in sorted(negatives,key=lambda x:x[2]):
        append(detail)
    if uncertain:
        append(f"\nТребуют отдельной сверки (не подтверждённый отрицательный итог): {len(uncertain)}")
        for _,_,detail in sorted(uncertain,key=lambda x:x[2]):
            append(detail)
    return chunks
