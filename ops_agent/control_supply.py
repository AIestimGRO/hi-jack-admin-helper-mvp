"""Read-only, deterministic replenishment estimates for JACK CONTROL.
Direct valid GOODS sales only; never infer recipe depletion or submit orders.
"""
from collections import defaultdict, Counter
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from .iiko_analytics import number, purchase_prices
from .stock_policy import norm
from .iiko_discrepancies import _products

PIECE_UNITS = {"шт", "шт.", "штука", "штуки", "порция", "порц", "порц."}
ZERO = Decimal(0)
def ceil_qty(n, multiple=1):
    return int((max(ZERO,n)/multiple).to_integral_value(rounding=ROUND_CEILING))*multiple

def plan_supply(stock, catalog, sales, invoices, policy, today, covered, tournament_days=None, upcoming_days=None):
    """Use only the last 30 complete days for the planning baseline.
    7/90-day counts are context. Calendar split is a scenario, not actual attendance.
    Unknown stock, routing, units and incomplete history prevent a draft line.
    """
    products=_products(catalog.get("products",[]))
    candidates=policy.get("routing_review",{}).get("named_candidates",{})
    routes=defaultdict(set)
    for supplier,names in candidates.items():
        for name in names: routes[norm(name)].add(supplier)
    confirmed=policy.get("routing_review",{}).get("owner_confirmed",{})
    confirmed_ids={v["id"]:v["supplier"] for v in confirmed.values() if isinstance(v,dict) and v.get("id") and v.get("supplier")}
    items=stock.get("items",[])
    # Aggregate club-wide only when every observed store row is valid.
    by_product=defaultdict(list)
    alias={}
    for row in items:
        by_product[row["product_id"]].append(row)
        for m in row["members"]:
            alias[m["product_id"]]=row["product_id"]
    quantities=defaultdict(lambda:defaultdict(lambda:ZERO))
    invalid=set()
    for row in sales:
        pid=row.get("DishId")
        if pid not in alias or str(row.get("Storned")).upper()!="FALSE" or row.get("OrderDeleted")!="NOT_DELETED" or row.get("DeletedWithWriteoff")!="NOT_DELETED":
            continue
        if products.get(pid,{}).get("type")!="GOODS":continue
        n=number(row.get("DishAmountInt"))
        try: d=date.fromisoformat(row["OpenDate.Typed"][:10])
        except (KeyError,ValueError,TypeError):continue
        if n is None or n<0:
            invalid.add(alias[pid]);continue
        if today-timedelta(days=90)<=d<today: quantities[alias[pid]][d]+=n
    prices=purchase_prices(invoices)
    suppliers=policy.get("suppliers",{})
    # The supplier catalog is a reviewed name-based routing candidate, not an
    # authorized supplier order. Price history must match unit and package.
    directory={x.get("id"):norm(x.get("name")) for x in catalog.get("suppliers",[])}
    supplier_names={"metro":("метро",),"aqualand":("акваленд",),"opttrade":("опттрейд",),"vodovoz":("vodovoz","водовоз"),"foodcity":("фуд сити",),"qumi":("qummy","qumi")}
    forecasts=[]; baskets={k:{"supplier":k,"name":v.get("name",k),"lines":[],"status":"draft_only","reasons":[]} for k,v in suppliers.items()}
    for pid,rows in by_product.items():
        p=products.get(pid,{})
        row=rows[0]; category=row.get("category")
        name=row["name"]
        history=quantities[pid]
        totals={n:sum((q for d,q in history.items() if d>=today-timedelta(days=n)),ZERO) for n in (7,30,90)}
        stock_values=[number(x.get("estimated_quantity")) for x in rows]
        balance=sum(stock_values,ZERO) if all(x is not None for x in stock_values) else None
        reasons=sorted({x for r in rows for x in r.get("reasons",[])})
        if any(not r.get("ready_for_planning") for r in rows) and not reasons: reasons.append("остаток требует сверки")
        if len({r.get("unit_id") for r in rows})!=1: reasons.append("разные единицы складов")
        unit=norm(row.get("unit"))
        if unit not in PIECE_UNITS: reasons.append("нештучная единица: расход по продажам не равен складскому расходу")
        if covered.get(30)!=30 or pid in invalid: reasons.append("неполная или некорректная история продаж")
        route=routes.get(norm(name),set())
        if pid in confirmed_ids:route={confirmed_ids[pid]}
        supplier=next(iter(route)) if len(route)==1 else None
        if supplier not in suppliers: supplier=None
        if not supplier: reasons.append("поставщик не подтвержден")
        rate=totals[30]/30 if covered.get(30)==30 and pid not in invalid else None
        if unit not in PIECE_UNITS:rate=None
        t_rate=o_rate=None
        if rate is not None and tournament_days is not None:
            dates=[today-timedelta(days=i) for i in range(1,31)]
            nt=sum(d in tournament_days for d in dates);no=30-nt
            if nt>=3 and no>=3:
                t_rate=sum((history.get(d,ZERO) for d in dates if d in tournament_days),ZERO)/nt
                o_rate=sum((history.get(d,ZERO) for d in dates if d not in tournament_days),ZERO)/no
        days_left=balance/rate if rate and balance is not None and balance>=0 and not any(r.get("reasons") for r in rows) else None
        horizon=7 # owner reviewable pilot target; not a hard stocking rule
        lead=1
        if supplier:
            lead=suppliers[supplier].get("expected_delivery_days") or 1
        target_days=horizon+lead
        expected=None
        if rate is not None:
            expected=rate*target_days
            if t_rate is not None and upcoming_days is not None:
                scheduled=sum(today+timedelta(days=i) in upcoming_days for i in range(target_days))
                expected=t_rate*scheduled+o_rate*(target_days-scheduled)
        minimum=None
        if len(rows)==1:
            from .iiko_analytics import minimum_for_store
            minimum=minimum_for_store(p,row["store_id"])
        target=max(expected,minimum or ZERO) if expected is not None else None
        need=ceil_qty(target-balance) if target is not None and balance is not None and not reasons else None
        # Do not recommend filling baskets with products with zero observed demand,
        # unless a genuine configured minimum requires stock.
        if need and supplier=="qumi":
            need=ceil_qty(Decimal(need),suppliers[supplier].get("line_multiple",10))
        price=None; price_date=None
        if supplier:
            for (product,unit_id,container,sid),records in prices.items():
                if alias.get(product)!=pid or unit_id!=row.get("unit_id") or container not in ("","00000000-0000-0000-0000-000000000000") or not any(x in directory.get(sid,"") for x in supplier_names.get(supplier,())):continue
                dt,v,_=records[-1]
                if price_date is None or dt>price_date:price,price_date=v,dt
        item={"product_id":pid,"name":name,"category":category,"unit":row.get("unit"),"balance":balance,
              "sales":{str(n):totals[n] if covered.get(n)==n else None for n in (7,30,90)},"daily_rate":rate,
              "tournament_rate":t_rate,"other_day_rate":o_rate,"days_left":days_left,"target":target,
              "target_days":target_days,"minimum":minimum,"suggested_qty":need,"supplier":supplier,
              "reasons":reasons,"historical_unit_price":price,"price_date":price_date}
        forecasts.append(item)
        if need and supplier:
            baskets[supplier]["lines"].append(item)
    # A missing snapshot row isn't zero. New/missing routed GOODS must be surfaced.
    for pid,p in products.items():
        if pid in alias or p.get("type")!="GOODS" or norm(p.get("name")) not in routes:continue
        forecasts.append({"product_id":pid,"name":p["name"],"balance":None,"sales":{},"suggested_qty":None,
                          "supplier":None,"reasons":["нет строки остатка: не считать нулем"]})
    for key,b in baskets.items():
        p=suppliers[key]; lines=b["lines"]
        b["units"]=sum(x["suggested_qty"] for x in lines)
        b["estimated_total"]=sum((x["historical_unit_price"]*x["suggested_qty"] for x in lines),ZERO) if lines and all(x["historical_unit_price"] is not None for x in lines) else None
        b["minimum_rub"]=p.get("minimum_rub")
        if not lines:b["status"]="no_calculated_need";continue
        if b["estimated_total"] is None:b["reasons"].append("нет сопоставимых цен всех позиций: проверить цену и упаковку")
        if p.get("minimum_rub") and b["estimated_total"] is not None and b["estimated_total"]<p["minimum_rub"]:b["reasons"].append("ниже минимальной суммы; не дополнять лишними товарами")
        if p.get("indicative_minimum_range_rub"):b["reasons"].append("минимум поставщика уточнить")
        if key=="qumi":
            frozen=[x for x in forecasts if x.get("supplier")=="qumi"]
            known=[x["balance"] for x in frozen if x.get("balance") is not None]
            b["known_frozen_units"]=sum(known,ZERO)
            b["approx_free_space"]=max(ZERO,Decimal(p.get("approximate_freezer_capacity_units",180))-b["known_frozen_units"])
            if b["units"]<p.get("minimum_total_units",80):b["reasons"].append("меньше 80 порций: не добирать без потребности")
            if b["units"]>b["approx_free_space"]:b["reasons"].append("расчетный объем превышает свободное место")
            b["reasons"].append("обязательна фактическая сверка морозилок и входящих поставок")
        b["reasons"].append("черновик: проверить фактическую цену, упаковку и доставку")
    forecasts.sort(key=lambda x:(x.get("suggested_qty") is None,not bool(x.get("suggested_qty")),x.get("days_left") is None,x.get("days_left") or ZERO,x["name"].casefold()))
    return {"forecast":forecasts,"baskets":list(baskets.values()),"coverage":{str(n):covered.get(n,0) for n in (7,30,90)},
            "horizon_days":7,"method":"Прямые продажи товаров за закрытые дни; прогноз на 7 дней после поставки. Календарь турниров — сценарий, не факт посещения.",
            "order_submission":False}


def read_stock_snapshot(d,now=None):
    """Read the same consolidated, owner-reviewed stock view used by JACK CONTROL."""
    from contextlib import closing
    from datetime import datetime,timezone
    from .iiko_analytics import open_readonly,latest
    from .supply_stock import consolidated_stock
    from .control_stock import organize_stock
    with closing(open_readonly(d.path)) as db:
        catalog,catalog_at,_=latest(db,d.org,"catalog")
        stock,stock_at,_=latest(db,d.org,"stock")
    if not catalog_at or not stock_at:
        return None
    rows=consolidated_stock(catalog,stock,d.org,d.audit_config(),
                            stock_at=stock_at,now=now or datetime.now(timezone.utc))
    rows,hidden=organize_stock(rows,catalog)
    units={u["id"]:u.get("name","") for u in catalog.get("units",[])}
    for row in rows:
        row["unit"]=units.get(row["unit_id"],"")
    return {"items":rows,"hidden":hidden,"stock_at":stock_at,"catalog_at":catalog_at,
            "coverage":"consolidated accounting estimate; not physical count"}


def build_supply_forecast(d,stock,calendar,today):
    """Build the same deterministic, read-only replenishment estimate for all callers."""
    from contextlib import closing
    from datetime import timedelta,datetime
    from .iiko_analytics import open_readonly,latest,day_rows
    from .iiko import MSK
    policy=d.audit_config().get("supply_policy",{})
    with closing(open_readonly(d.path)) as db:
        catalog,_,_=latest(db,d.org,"catalog")
        directory,_,_=latest(db,d.org,"directory")
        catalog["suppliers"]=directory.get("suppliers",[])
        sales,c90=day_rows(db,d.org,"sales",today-timedelta(days=90),today)
        _,c30=day_rows(db,d.org,"sales",today-timedelta(days=30),today)
        _,c7=day_rows(db,d.org,"sales",today-timedelta(days=7),today)
        invoices,_=day_rows(db,d.org,"invoices",today-timedelta(days=90),today)
    calendar_available=calendar is not None and not calendar.get("truncated")
    past=future=None
    if calendar_available:
        dates=[(datetime.fromisoformat(x["started_at"]).astimezone(MSK).date(),
                str(x["status"]).upper()) for x in calendar.get("items",[])]
        past={day for day,status in dates if day<today and status=="INACTIVE"}
        future={day for day,status in dates if day>=today and status=="ACTIVE"}
    result=plan_supply(stock,catalog,sales,invoices,policy,today,{7:c7,30:c30,90:c90},past,future)
    return {**result,"suppliers":policy.get("suppliers",{}),"mode":"planning_only",
            "calendar_available":calendar_available,
            "stock_at":stock["stock_at"],"catalog_at":stock["catalog_at"],
            "stock_coverage":stock["coverage"],"off_ledger_items":policy.get("off_ledger_items",{}),
            "notice":"Расчетные черновики, не заказы. Цена и упаковка требуют проверки. Фактическое наличие подтверждает сотрудник."}
