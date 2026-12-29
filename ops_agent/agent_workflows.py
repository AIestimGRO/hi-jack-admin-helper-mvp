"""JACK 6.2: bounded deterministic workflows; no model client in this module.

Unknown language goes through the normal mission planner. A recognized
workflow never falls back to a model after a failed or uncertain operation.
"""
import os
import re
from datetime import date, datetime, timedelta
from .jackclub.engine import MSK

VERSION=1
MONTHS={x:i for i,x in enumerate(("января","февраля","марта","апреля","мая","июня","июля","августа","сентября","октября","ноября","декабря"),1)}
DATE=r"(?:\d{4}-\d{2}-\d{2}|\d{1,2}\.\d{1,2}(?:\.\d{4})?|\d{1,2}\s+(?:"+"|".join(MONTHS)+r")(?:\s+\d{4}(?:\s+года)?)?|завтра|сегодня|послезавтра)"
CLOCK=r"(?:[01]\d|2[0-3]):[0-5]\d"
READS=(
    (r"(?:покажи|выведи)\s+(?:список\s+)?(?:(?:все|открытые|активные|текущие)\s+)?задач[и]?|какие задачи (?:сейчас )?в работе", "tasks", {}),
    (r"кто (?:сегодня )?на смене|(?:покажи|проверь) (?:явку|статус смены)(?: сотрудников)?", "staff", {}),
    (r"(?:покажи|проверь|выведи) (?:статус|состояние) (?:агента|джека|системы|сервисов|служб)", "health", {}),
    (r"(?:покажи|выведи) остатки(?: на складе)?", "iiko_summary", {"kind":"stock"}),
    (r"(?:покажи|выведи) фактические остатки(?: на складе)?", "inventory_observations", {}),
    (r"(?:покажи|выведи) закупочные цены", "iiko_summary", {"kind":"prices"}),
    (r"(?:покажи|выведи) (?:финансы|финансовый отч[её]т)", "iiko_summary", {"kind":"finance"}),
    (r"(?:покажи|сформируй|выведи) (?:ежедневный отч[её]т iiko|отч[её]т iiko за сегодня)", "iiko_summary", {"kind":"daily"}),
    (r"(?:покажи|выведи) (?:операции|задачи) рейтинга", "rating_jobs", {}),
)

# These existing native routes do not need a model. Do not route "покажи
# рейтинг за вчера" to a calculation, since that might initiate a job.
NATIVE_READS=frozenset({"/jc_tournaments","/jc_players","/jc_rating_month","/team_list","/checklist_status","/jackside_purchases"})

def enabled():
    return os.getenv("HJOPS_AGENT_DETERMINISTIC_ENABLED")=="true"

def clean(text):
    return re.sub(r"^джек[, !:]+\s*","",text.strip(),flags=re.I).strip().rstrip(".?")

def native_command(text):
    from .owner_capabilities import resolve
    x=clean(text)
    # Yesterday requests go through the contextual review workflow first,
    # with a pinned date and publication precheck.
    m=re.fullmatch(r"(?:посчитай|рассчитай) рейтинг турнира\s*#?([1-9]\d{0,8})",x,re.I)
    if m:return "/jc_rating "+m[1]
    m=re.fullmatch(r"(?:перепроверь|пересчитай) рейтинг турнира\s*#?([1-9]\d{0,8})",x,re.I)
    # Only recheck; do not silently map "пересчитай" to a different workflow.
    if m and x.casefold().startswith("перепроверь"):return "/jc_recheck "+m[1]
    cmd=resolve(text)
    return cmd if cmd and cmd.split()[0] in NATIVE_READS else None

def parse_day(raw,today):
    raw=raw.casefold().strip()
    if raw in ("сегодня","завтра","послезавтра"):
        return today+timedelta(days=("сегодня","завтра","послезавтра").index(raw))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}",raw):return date.fromisoformat(raw)
    if "." in raw:
        parts=raw.split(".");day,month=map(int,parts[:2]);year=int(parts[2]) if len(parts)==3 else None
    else:
        parts=raw.split();day=int(parts[0]);month=MONTHS[parts[1]];year=int(parts[2]) if len(parts)>2 else None
    d=date(year or today.year,month,day)
    if year is None and d<today:d=date(today.year+1,month,day)
    return d

def resolve_workflow(text,now=None):
    if not isinstance(text,str) or not text.strip() or len(text)>800 or "\n" in text:return None
    x=clean(text)
    from .agent_intents import classify
    # Explicit, single-purpose STAFF checklist delegation. Other phrasings
    # use the planner with the same authoritative checklist and send tools.
    brief=re.fullmatch(r"(?:отправь|скинь|пришли)\s+(илье|артему|артёму)\s+в\s+(?:чат\s+)?(?:staff|стаф|стафф)\s+чек[- ]?лист\s+(?:турнирного дня|на турнирный день|который нужно (?:провести|выполнить) в турнирный день)(?:\s+на сегодня)?(?:[.,]?\s*и скажи[,]?\s+что персональных поручений нет[,]?\s+но сегодня турнир и нужно к нему подготовиться)?",x,re.I)
    if brief:
        employee="ilya" if brief[1].casefold()=="илье" else "artem"
        return {"version":VERSION,"kind":"staff_brief","args":{"employee":employee,"day":(now or datetime.now(MSK)).date().isoformat()}}
    intent=classify(x,now)
    if intent:return {"version":VERSION,"kind":"review",**intent}
    # Resolve only the full request. Keep compound questions with the planner.
    sales=re.fullmatch(
        r"(?:(?:покажи|сколько|посчитай|какая|какие)\s+)?(?:продаж[и]?|выручк[аиу])"
        r"(?:\s+(?:(?:в|по|из)\s+)?(?:iiko|айко|иико))?\s+(?:за\s+)?"
        r"(вчера|позавчера|последние\s+([1-9]\d?)\s+(?:дня|дней)|\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})"
        r"(?:\s+(?:в|по|из)\s+(?:iiko|айко|иико))?",x,re.I)
    if sales:
        today=(now or datetime.now(MSK)).astimezone(MSK).date()
        if sales[2]:
            if int(sales[2])>93:return None
            start,end=today-timedelta(days=int(sales[2])),today
        else:
            raw=sales[1].casefold()
            try:
                start=(today-timedelta(days=1 if raw=="вчера" else 2)
                       if raw in ("вчера","позавчера") else parse_day(raw,today))
            except ValueError:return None
            if start>=today:return None
            end=start+timedelta(days=1)
        return {"version":VERSION,"kind":"read","tool":"sales_period",
                "args":{"start":start.isoformat(),"end":end.isoformat()}}
    for pattern,tool,args in READS:
        if re.fullmatch(pattern,x,re.I):
            return {"version":VERSION,"kind":"read","tool":tool,"args":dict(args)}
    m=re.fullmatch(r"(?:покажи|проверь) (?:параметры|карточку) турнира\s*#?([1-9]\d{0,8})",x,re.I)
    if m:return {"version":VERSION,"kind":"read","tool":"tournament_details","args":{"id":int(m[1])}}
    m=re.fullmatch(r"проверь публикацию рейтинга турнира\s*#?([1-9]\d{0,8})",x,re.I)
    if m:return {"version":VERSION,"kind":"read","tool":"rating_publication","args":{"tournament_id":int(m[1])}}
    m=re.fullmatch(r"(отмени|отметь выполненной)\s+(?:задачу|поручение)\s*#?([1-9]\d{0,8})\s*[:—]\s*(.{1,350})",x,re.I)
    if m:return {"version":VERSION,"kind":"resolve_task","task_id":int(m[2]),"outcome":"cancelled" if m[1].casefold()=="отмени" else "completed","reason":m[3]}
    m=re.fullmatch(r"(создай|добавь|подготовь)\s+(?:пожалуйста[,\s]+)?(?:новый\s+)?(?:турнир\s+)?(.+)",x,re.I)
    if not m:return None
    verb,tail=m.groups()
    patterns=(
        rf"(?:на\s+)?(?P<day>{DATE})(?:\s+(?:в\s+)?(?P<clock>{CLOCK})(?:\s+мск)?)?\s*[—–,:]?\s+(?:турнир\s+)?(?P<title>.+)",
        rf"(?P<title>.+?)\s+(?:на\s+)?(?P<day>{DATE})(?:\s+(?:в\s+)?(?P<clock>{CLOCK})(?:\s+мск)?)?",
    )
    for pattern in patterns:
        p=re.fullmatch(pattern,tail,re.I)
        if not p and tail.endswith("!"):
            p=re.fullmatch(pattern,tail[:-1],re.I)
        if not p:continue
        title=p["title"].strip().strip('«»"').strip()
        # Multiple instructions, dates, and proposed overrides need the
        # ordinary planner, never silently discard the additional wording.
        if not 1<=len(title)<=64 or re.search(DATE,title,re.I) or re.search(CLOCK,title) or re.search(r";|(?:\b(?:но|кроме|поменяй|увеличь|уменьши|вместо|если)\b)",title,re.I):
            continue
        today=(now or datetime.now(MSK)).date()
        try:d=parse_day(p["day"],today)
        except (ValueError,KeyError,IndexError):return None
        a={"day":d.isoformat(),"title":title}
        if p["clock"]:a["clock"]=p["clock"]
        return {"version":VERSION,"kind":"schedule","args":a,"publish":verb.casefold()!="подготовь"}
    return None

def native_record(db,update,command,now):
    db.execute("INSERT OR IGNORE INTO agent_native_routes(update_id,command,created) VALUES(?,?,?)",(update,command.split()[0],now))

def text_data(tool,data):
    if tool=="sales_period":
        from .iiko_analytics import fmt,number
        first=date.fromisoformat(data["start"])
        last=date.fromisoformat(data["end_exclusive"])-timedelta(days=1)
        period=first.strftime("%d.%m.%Y") if first==last else f"{first:%d.%m.%Y} – {last:%d.%m.%Y}"
        if not data["complete"]:
            return f"iiko за {period}. Есть данные за {data['covered_days']} из {data['expected_days']} дней. Полный итог пока недоступен."
        totals=data.get("totals") or {}
        lines=[f"iiko за {period}"]
        for label,key in [("Продажи после скидок","DishDiscountSumInt"),("Возвраты","DishReturnSum"),
                          ("Себестоимость","ProductCostBase.ProductCost")]:
            value=number(totals.get(key))
            lines.append(label+" — "+(fmt(value)+" ₽" if value is not None else "нет данных"))
        if data.get("as_of_moscow"):
            when=datetime.fromisoformat(data["as_of_moscow"])
            label="Самая ранняя выгрузка" if data.get("latest_capture_moscow")!=data["as_of_moscow"] else "Выгрузка"
            lines.append(f"{label} {when:%d.%m.%Y в %H:%M} МСК.")
        return "\n".join(lines)
    if tool=="tasks":
        rows=data["items"]
        body="Открытые поручения:\n"+"\n".join(f"#{r['id']} — {r['summary']} · {r['operational_status']} · {r.get('assignee') or 'исполнитель не указан'}" for r in rows) if rows else "Открытых реальных поручений в локальном списке нет."
        return body+("\nСписок ограничен; показана часть." if data["truncated"] else "")+"\nЯвные тесты исключены: "+str(data["excluded_explicit_tests"])+"."
    if tool=="staff":return str(data["shift"])+"\nУказаны сообщения сотрудников. Физическое присутствие не проверено."
    if tool=="health":
        lines=[f"{k}: {v.get('phase','?')}, обновление {v.get('age_seconds','?')} с назад" for k,v in data.get("components",{}).items()]
        return "Локальное состояние сервисов:\n"+"\n".join(lines)+"\nОчереди: "+str(data.get("queues",{}))[:1600]+"\nДоступность внешних систем этим не проверена."
    if tool=="rating_jobs":
        return "Локальные операции рейтинга:\n"+("\n".join(f"#{r['job_id']} — турнир {r.get('tid','?')}, {r['state']}, {r.get('title','')}" for r in data) or "Нет операций.")+"\nНе является проверкой публикации."
    if tool=="inventory_observations":return data["text"]
    if tool=="iiko_summary" and isinstance(data,dict):
        import json
        return "\n".join(f"{k}: {v if isinstance(v,str) else json.dumps(v,ensure_ascii=False)}" for k,v in data.items())[:3100]
    import json
    return json.dumps(data,ensure_ascii=False,indent=2)[:3000]


# A single FAST routing call may identify an unfamiliar wording of a known
# READ workflow. The model supplies only an enum, never executable arguments,
# a date, an approval, or a mutation. More complex goals retain the planner.
MODEL_READS={"tasks":("tasks",{}),"staff":("staff",{}),"stock":("iiko_summary",{"kind":"stock"}),"health":("health",{})}
MODEL_INTENTS=("none","review_yesterday_ask","review_yesterday_rating","review_yesterday_finance","review_yesterday_both",*MODEL_READS)

def from_model_intent(name,goal,now=None):
    if name not in MODEL_INTENTS or name=="none" or not isinstance(goal,str) or len(goal)>280:
        return None
    from .agent_intents import normalize,YESTERDAY,BLOCK
    x=normalize(goal)
    if any(c in goal for c in ('\n',';','"','«','»','/')) or BLOCK.search(x):
        return None
    if name.startswith("review_yesterday_") and YESTERDAY.search(x):
        mode=name.removeprefix("review_yesterday_")
        return {"version":VERSION,"kind":"review","mode":mode,
                "day":((now or datetime.now(MSK)).astimezone(MSK).date()-timedelta(days=1)).isoformat(),
                "allow_prepare":False,"intent":"yesterday_tournament_review","source":"model_route"}
    # A model-proposed ordinary read must not silently ignore explicit dates,
    # numbers or scope. The deterministic tool receives only fixed arguments.
    if name in MODEL_READS and not re.search(r"\d|\b(?:вчера|вчерашн\w*|утром|вечером|сегодняшн\w*|завтра|прошл\w*|период\w*|только|отдельно)\b",x):
        tool,args=MODEL_READS[name]
        return {"version":VERSION,"kind":"read","tool":tool,"args":dict(args),"source":"model_route"}
    return None
