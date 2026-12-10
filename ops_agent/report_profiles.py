"""Versioned daily report presentation, not modification of business data."""
import json,re
from collections import defaultdict
from decimal import Decimal
from datetime import datetime, timedelta
from .iiko_analytics import day_rows,sales_metrics,fmt,number,latest
from .jackclub.integrity import accounting_positions, accounting_counts
FIELDS={"revenue":"Выручка","gaming":"Игровые позиции","cost":"Общая себестоимость","returns":"Возвраты","invoices":"Приходные документы","writeoffs":"Списания","stock":"Остатки","finance":"Финансовые проводки","rating":"Рейтинг турнира"}
DEFAULT=("revenue","cost","invoices","gaming","returns","rating")
PATTERNS={"revenue":r"выручк\w*|сумм\w* продаж","gaming":r"игров\w* позици\w*","cost":r"себестоимост\w*","returns":r"возврат\w*","invoices":r"приходн\w* документ\w*|накладн\w*","writeoffs":r"списани\w*","stock":r"остатк\w*|остаток|склад\w*","finance":r"проводк\w*","rating":r"рейтинг\w*|топ.3"}
def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS iiko_report_profiles(id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, fields TEXT, instruction TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")
def current(db):
    row=db.execute("SELECT id,fields FROM iiko_report_profiles ORDER BY id DESC LIMIT 1").fetchone()
    return (row[0],json.loads(row[1]) if row[1] else None) if row else (0,None)
def save(db,actor,fields,text):
    if fields is not None and (not fields or len(set(fields))!=len(fields) or any(x not in FIELDS for x in fields)): raise ValueError("invalid report fields")
    return db.execute("INSERT INTO iiko_report_profiles(actor,fields,instruction) VALUES(?,?,?)",(actor,json.dumps(fields) if fields is not None else None,text[:1000])).lastrowid
def change(db,actor,text,anchored=False):
    t=text.strip().casefold().replace("ё","е")
    cmd,_,tail=t.partition(" ")
    version,active=current(db)
    if cmd=="/report_profile": return "Шаблон ежедневного отчёта iiko, версия "+str(version)+": "+", ".join(FIELDS[x] for x in (active or DEFAULT))+". "+("Стандартная краткая сводка." if active is None else "Только выбранные показатели.")
    if cmd in ("/report_profile_undo","/report_profile_reset"):
        previous=db.execute("SELECT fields FROM iiko_report_profiles ORDER BY id DESC LIMIT 1 OFFSET 1").fetchone() if cmd.endswith("undo") else None
        n=save(db,actor,json.loads(previous[0]) if previous and previous[0] else None,text)
        return f"Шаблон восстановлен. Версия {n}."
    explicit=cmd=="/report_profile_set"
    scope=anchored or bool(re.search(r"\b(?:отчет\w*|сводк\w*)\b",t) and not re.search(r"\b(?:рейтинг\w*|jackside|джексайд|сотрудник\w*|задач\w*)\b",t))
    durable=bool(re.search(r"в дальнейшем|в последующем|впредь|отныне|всегда|теперь|в следующих|ежедневн\w*|больше не|запомни|выдавай|присылай|оставляй|показывай",t))
    if not explicit and not (scope and durable): return None
    if not explicit and re.search(r"например|допустим|если я|можешь ли",t): return None
    matches=[]
    for field,pattern in PATTERNS.items():
        m=re.search(pattern,tail if explicit else t)
        if m: matches.append((m.start(),field))
    fields=[f for _,f in sorted(matches)]
    if not fields: return "Назови показатели ежедневного отчёта: "+", ".join(FIELDS.values())+"."
    remove=bool(re.search(r"\b(?:убери|исключи|не (?:показывай|присылай|включай)|без)\b",t))
    add=bool(re.search(r"\b(?:добавь|включи|добавляй)\b",t))
    only=explicit or bool(re.search(r"\b(?:только|конкретно|оставь|оставляй|сократи)\b",t))
    if remove and not only: target=[x for x in (active or DEFAULT) if x not in fields]
    elif add and not only: target=list(dict.fromkeys([*(active or DEFAULT),*fields]))
    else: target=fields
    if not target: return "Укажи хотя бы один показатель."
    n=save(db,actor,target,text)
    return f"Применил шаблон ежедневного отчёта iiko, версия {n}: "+", ".join(FIELDS[x] for x in target)+". Действует со следующего отчёта и при /iiko. /report_profile_undo — вернуть предыдущий."

def render(db,org,today,fields,audit_config=None,*,rating_text=None,compact=False):
    yesterday=today-timedelta(days=1)
    sales,covered=day_rows(db,org,"sales",yesterday,today)
    totals=sales_metrics(sales) if covered else {}
    lines=[f"JACK • iiko • {yesterday:%d.%m.%Y}"]
    for field in fields:
        if field in ("revenue","cost","returns"):
            key={"revenue":"DishDiscountSumInt","cost":"ProductCostBase.ProductCost","returns":"DishReturnSum"}[field]
            value=totals.get(key)
            if field=="returns" and compact and value==0: continue
            lines.append(FIELDS[field]+" (OLAP): "+(fmt(value)+" ₽" if value is not None else "н/д"))
        elif field=="gaming":
            active, excluded, uncertain=accounting_positions(sales)
            groups=defaultdict(list)
            for row in active:
                groups[row["DishName"]].append(row)
            if not covered or uncertain:
                lines.append("Игровые позиции OLAP: н/д (нет надёжной сверки статусов)")
            elif not groups and not excluded:
                lines.append("Игровые позиции: н/д (нет распознанных строк)")
            else:
                amounts=[number(row.get("DishDiscountSumInt")) for row in active]
                amt=sum(amounts,Decimal(0)) if all(x is not None for x in amounts) else None
                qty=sum(accounting_counts(active).values(),Decimal(0))
                lines.append("Игровые позиции OLAP: "+fmt(qty)+" ед.; сумма "+fmt(amt)+" ₽ (действительные)")
                for name,rows in sorted(groups.items()):
                    q=[number(row.get("DishAmountInt")) for row in rows]
                    lines.append("  "+name+": "+fmt(sum(q,Decimal(0)) if all(x is not None for x in q) else None))
                removed=sum(accounting_counts(excluded).values(),Decimal(0))
                if removed:
                    lines.append("Удалённые игровые позиции (не входят в рейтинг): "+fmt(removed)+" ед.")
        elif field in ("invoices","writeoffs"):
            docs,c=day_rows(db,org,field,yesterday,today);lines.append(FIELDS[field]+": "+(str(len(docs)) if c else "н/д"))
        elif field=="stock":
            catalog,cat_at,_=latest(db,org,"catalog");stock,stock_at,_=latest(db,org,"stock")
            from .supply_stock import negative_control_summary
            from .iiko import MSK
            lines.append(negative_control_summary(catalog,stock,org,audit_config,stock_at=stock_at,now=datetime.now(MSK)) if cat_at and stock_at else "Отрицательные суммарные остатки: н/д")
        elif field=="rating":
            if rating_text!="":
                lines.append(rating_text or "Рейтинг: расчёт пока недоступен.")
        elif field=="finance":
            finance,at,_=latest(db,org,"finance");lines.append("Финансовые проводки: "+(str(len(finance["finance"]))+" счетов" if at else "н/д"))
    return "\n".join(lines)


def tournament_summary(db,day):
    """Leadership-only summary from the latest revision, no cards or phones."""
    from datetime import datetime
    from .jackclub.engine import MSK,PHONE
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jc_jobs'").fetchone():
        return "Рейтинг: расчёт пока недоступен."
    labels={"artem":"рассчитан, ожидает решения владельца","owner":"ожидает утверждения","approved_read_only":"утверждён, не загружен","approved_pending":"утверждён, запись не подтверждена","verified":"записан и сверён с Mini App","published":"запись требует сверки","blocked":"требуется проверка","rejected":"требуется исправление","tables":"ожидает подтверждения столов"}
    seen=set();lines=[]
    for state,raw in db.execute("SELECT state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded' ORDER BY id DESC"):
        p=json.loads(raw)
        if p["tid"] in seen or datetime.fromisoformat(p["start"]).astimezone(MSK).date()!=day: continue
        seen.add(p["tid"])
        status=labels.get(state,"ожидает проверки")
        if state=="verified" and p.get("preview_mode")!="live": status="сверен в тестовом контуре"
        lines.append("\n"+p["title"]+" — "+status)
        if state in ("artem","owner","approved_read_only","approved_pending","verified","published"):
            for x in p.get("top3",[])[:3]:
                name=" ".join(PHONE.sub("",str(x["name"])).split()) or "Игрок"
                lines.append(f"{x['place']}. {name} — {x['points']} очков")
            if not p.get("top3"): lines.append("Топ-3 пока недоступен для этой версии.")
    return "\n".join(lines).strip() if lines else "Рейтинг: завершённый расчёт за этот день пока не найден."
