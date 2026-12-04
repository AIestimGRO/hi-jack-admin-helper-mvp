"""Transactional source adapters and a local analytics subscriber."""
import os
import time
import json
import hashlib
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from . import event_bus

# SQL identifiers are fixed code, never external input.
SOURCES=(
 ("processed_updates","update_id",None,"telegram.update"),
 ("work_items","id","status","task.state"),
 ("jc_jobs","id","state","club.state"),
 ("jc_rating_work","id","status","rating.state"),
 ("owner_cross_jobs","id","status","owner.state"),
 ("owner_intents","id","status","owner.intent"),
 ("agent_missions","id","status","agent.mission"),
 ("agent_steps","id","state","agent.step"),
 ("knowledge_candidates","id","status","learning.state"),
 ("outgoing","id","CASE WHEN {r}.sent_at IS NULL THEN 'queued' WHEN {r}.sent_message_id IS NOT NULL THEN 'delivered' ELSE 'closed_without_receipt' END","delivery.state"),
 ("delivery_failures","outgoing_id","CASE WHEN {r}.terminal=1 THEN 'terminal' ELSE 'retry' END","delivery.failure"),
 ("rshift_audit","rowid",None,"shift.audit"),
 ("task_history","id",None,"task.audit"),
 ("observations","id",None,"memory.observation"),
 ("r14_attendance","rowid","status","attendance.state"),
 ("r14_training","id","status","training.state"),
 ("r14_occurrences","rowid",None,"task.repeat"),
 ("r22_policy_proposals","id","status","stock.policy"),
 ("r22_checks","update_id",None,"stock.check"),
 ("r22_events","update_id",None,"stock.event"),
 ("rshift_items","id","state","shift.item"),
 ("rshift_days","id","stage","shift.state"),
 ("release_requests","id","status","release.state"),
 ("rmedia_log","update_id","status","media.state"),
 ("writing_revisions","id","origin","writing.revision"),
 ("iiko_report_profiles","id",None,"report.profile"),
 ("audit","id",None,"core.audit"),
)
TOPICS=tuple(x[3] for x in SOURCES)+("integration.snapshot",)

def install(db):
    event_bus.schema(db)
    # Automatic fanout includes SQL-triggered events in the same commit.
    db.execute("""CREATE TRIGGER IF NOT EXISTS foundation_event_fanout AFTER INSERT ON foundation_events
      BEGIN INSERT OR IGNORE INTO foundation_deliveries(consumer,event_id)
      SELECT consumer,NEW.id FROM foundation_subscriptions WHERE topic=NEW.topic; END""")
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table,ident,state,topic in SOURCES:
        if table not in tables: continue
        def value(prefix):
            if state is None: return "'created'"
            return state.format(r=prefix) if "{r}" in state else prefix+"."+state
        def statement(kind):
            new=value("NEW")
            return f"""INSERT INTO foundation_events(event_key,topic,entity,payload,created)
               VALUES('{table}:{kind}:'||lower(hex(randomblob(16))),'{topic}',NEW.{ident},
                  json_object('state',{new}),CAST(strftime('%s','now') AS REAL));"""
        db.execute(f"CREATE TRIGGER IF NOT EXISTS foundation_{table}_insert AFTER INSERT ON {table} BEGIN {statement('insert')} END")
        if state is not None:
            db.execute(f"CREATE TRIGGER IF NOT EXISTS foundation_{table}_update AFTER UPDATE ON {table} WHEN ({value('OLD')}) IS NOT ({value('NEW')}) BEGIN {statement('update')} END")
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_metrics(
      day TEXT NOT NULL, topic TEXT NOT NULL, state TEXT NOT NULL, count INTEGER NOT NULL,
      PRIMARY KEY(day,topic,state))""")
    for topic in TOPICS: event_bus.subscribe(db,"analytics",topic)

def drain(store,limit=80):
    db=store.conn
    for _ in range(limit):
        e=event_bus.claim(db,"analytics")
        if e is None: break
        try:
            with db:
                # The effect and ack are atomic; stale lease cannot increment a counter.
                if not event_bus.ack(db,"analytics",e): continue
                day=datetime.fromtimestamp(e["created"],ZoneInfo("Europe/Moscow")).date().isoformat()
                db.execute("""INSERT INTO foundation_metrics VALUES(?,?,?,1)
                   ON CONFLICT(day,topic,state) DO UPDATE SET count=count+1""",
                   (day,e["topic"],str(e["payload"].get("state","unknown"))))
        except Exception:
            with db: event_bus.fail(db,"analytics",e)
            break

def status(db):
    rows=db.execute("SELECT state,COUNT(*) FROM foundation_deliveries GROUP BY state").fetchall()
    return "Шина событий: "+str(db.execute("SELECT COUNT(*) FROM foundation_events").fetchone()[0])+"; "+(", ".join(f"{r[0]}={r[1]}" for r in rows) or "нет доставок")

def risks(db):
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    findings=[]
    def count(query,args=()):
        return db.execute(query,args).fetchone()[0]
    if "jc_rating_work" in tables:
        n=count("SELECT COUNT(*) FROM jc_rating_work w JOIN jc_jobs j ON j.id=w.job_id WHERE w.status='uncertain' AND j.state='approved_pending'")
        if n: findings.append(f"Неопределённый результат импорта рейтинга: {n}. Нужна сверка, не автоматический повтор.")
        n=count("SELECT COUNT(*) FROM jc_rating_work WHERE status IN ('pending','running') AND created<?",(time.time()-900,))
        if n: findings.append(f"Рейтинговые операции старше 15 минут: {n}. Проверь worker.")
    if "agent_missions" in tables:
        n=count("SELECT COUNT(*) FROM agent_missions WHERE status='uncertain'")
        if n: findings.append(f"Миссии с неопределённым исполнением: {n}. Не повторять без сверки.")
    if "owner_intents" in tables:
        n=count("SELECT COUNT(*) FROM owner_intents WHERE status='uncertain'")
        if n: findings.append(f"Поручения владельца с неопределённой передачей: {n}. Не повторять без сверки.")
    if "task_details" in tables:
        n=count("""SELECT COUNT(*) FROM work_items w JOIN task_details t ON w.id=t.item_id
            WHERE w.status='approved' AND t.due_at_utc IS NOT NULL
            AND julianday(t.due_at_utc)<julianday('now')""")
        if n: findings.append(f"Просроченные утверждённые задачи: {n}. Проверить /board.")
    if "delivery_failures" in tables:
        n=count("SELECT COUNT(*) FROM delivery_failures f JOIN outgoing o ON o.id=f.outgoing_id WHERE f.terminal=1 AND o.sent_at IS NULL AND o.event_key NOT LIKE 'foundation-risk%'")
        if n:
            findings.append(f"Неподтверждённые доставки: {n}. Не отправлять повторно без сверки.")
            for r in db.execute("""SELECT o.id,o.target_chat_id,f.category,f.http_code,f.attempts
                FROM delivery_failures f JOIN outgoing o ON o.id=f.outgoing_id
                WHERE f.terminal=1 AND o.sent_at IS NULL AND o.event_key NOT LIKE 'foundation-risk%' ORDER BY o.id DESC LIMIT 5"""):
                findings.append(f"Доставка #{r[0]} · чат {r[1]} · {r[2]} · HTTP {r[3] if r[3] is not None else 'нет ответа'} · попыток {r[4]}.")
    n=count("SELECT COUNT(*) FROM foundation_deliveries WHERE state='dead'")
    if n: findings.append(f"События в dead-letter: {n}.")
    return findings

def stock_projection(catalog,snapshots,now,config=None):
    """Estimate time to configured minimum from observed net depletion only.
    Requires three fresh, chronological, monotonically declining snapshots.
    Restocks/unknown values invalidate the estimate; never authorizes purchasing.
    """
    from .iiko_analytics import minimum_for_store,number
    from .stock_policy import mode
    from decimal import Decimal
    if len(snapshots)!=3: return []
    snapshots=sorted(snapshots,key=lambda x:x[0])
    times=[x[0] for x in snapshots]
    age=(now-times[-1]).total_seconds()
    if not 0<=age<=16*3600:return []
    spans=[(times[i+1]-times[i]).total_seconds()/3600 for i in range(2)]
    if not all(6<=x<=18 for x in spans):return []
    maps=[]
    for _,data in snapshots:
        rows={}
        for row in data.get("stock",[]):
            key=(row.get("storeId"),row.get("productId"))
            if key in rows:return []
            rows[key]=number(row.get("quantity"))
        maps.append(rows)
    products={p["productId"]:p for p in catalog.get("products",[]) if not p.get("isDeleted")}
    stores={s["id"]:s for s in catalog.get("stores",[]) if not s.get("deleted")}
    output=[]
    for (sid,pid),c in maps[-1].items():
        a,b=maps[0].get((sid,pid)),maps[1].get((sid,pid))
        p=products.get(pid)
        if not p or sid not in stores or p.get("type")!="GOODS" or mode(p,config)!="standard" or any(x is None for x in (a,b,c)):continue
        minimum=minimum_for_store(p,sid)
        if minimum is None or not a>b>c>minimum>0:continue
        rate=(a-c)/Decimal(str(sum(spans)))
        hours=(c-minimum)/rate
        if hours<=24:
            output.append((float(hours),str(stores[sid].get("name",""))[:70],str(p.get("name",""))[:100]))
    return sorted(output)[:10]

def business(iiko,now):
    if not iiko.enabled: return []
    from .iiko_analytics import open_readonly,latest,day_rows,sales_metrics,stock_issues,fmt
    from contextlib import closing
    from decimal import Decimal
    lines=[]
    with closing(open_readonly(iiko.path)) as db:
        cat,cat_at,_=latest(db,iiko.org,"catalog")
        stock,at,_=latest(db,iiko.org,"stock")
        if not cat_at or not at: lines.append("Склад: нет подтверждённого снимка.")
        else:
            age=(now-datetime.fromisoformat(at)).total_seconds()/3600
            if age>16 or age<0: lines.append("Склад: снимок устарел или имеет неверное время. Прогноз не строится.")
            else:
                config=iiko.audit_config()
                issues=stock_issues(cat,stock,include_low=True,audit_config=config)
                if issues: lines.append(f"Склад: {len(issues)} позиций ниже порога или отрицательны. Сверить фактическое наличие; закупку не оформляю.")
                rows=db.execute("SELECT requested_at,payload FROM iiko_sync_runs WHERE organization_id=? AND job=\'stock\' AND status=\'ok\' ORDER BY slot_at DESC LIMIT 3",(iiko.org,)).fetchall()
                forecast=stock_projection(cat,[(datetime.fromisoformat(t),json.loads(raw)) for t,raw in rows],now,config)
                if forecast:
                    lines.append("Риск снижения ниже минимума при сохранении чистого расхода (не прогноз спроса):")
                    lines.extend(f"• {name}, {place}: примерно {hours:.0f} ч." for hours,place,name in forecast)
        end=now.astimezone(ZoneInfo("Europe/Moscow")).date()
        recent,coverage=day_rows(db,iiko.org,"sales",end-timedelta(days=7),end)
        prior,old_coverage=day_rows(db,iiko.org,"sales",end-timedelta(days=14),end-timedelta(days=7))
        key="DishDiscountSumInt"
        a=sales_metrics(recent)[key];b=sales_metrics(prior)[key]
        if coverage==old_coverage==7 and a is not None and b is not None and b>0:
            pct=(a-b)/b*100
            lines.append(f"OLAP за 7 завершённых дней: {fmt(a)} против {fmt(b)}, изменение {pct:+.1f}%. Это сырая мера, не чистая прибыль.")
        else: lines.append(f"Сравнение продаж: покрытие {coverage}/7 и {old_coverage}/7 дней; надёжного сравнения нет.")
    return lines

def capture_snapshots(agent):
    """External caches have their own DB; only publish committed snapshot markers."""
    import hashlib
    from contextlib import closing
    from .iiko_analytics import open_readonly
    stamps=[]
    if agent.iiko.enabled:
        try:
            with closing(open_readonly(agent.iiko.path)) as db:
                rows=db.execute("""SELECT job,MAX(slot_at) FROM iiko_sync_runs
                    WHERE organization_id=? AND status='ok' GROUP BY job""",(agent.iiko.org,)).fetchall()
                stamps.extend(("iiko."+job,stamp) for job,stamp in rows if isinstance(job,str) and isinstance(stamp,str))
        except Exception: pass
    if agent.jackside.enabled:
        try:
            with closing(open_readonly(agent.jackside.path)) as db:
                row=db.execute("SELECT value FROM js_meta WHERE key='last_success'").fetchone()
                if row and isinstance(row[0],str): stamps.append(("jackside",row[0]))
        except Exception: pass
    with agent.store.conn:
        for service,stamp in stamps:
            if service not in {"iiko.catalog","iiko.stock","iiko.sales","iiko.invoices","iiko.writeoffs","iiko.finance","jackside"}: continue
            key="snapshot:"+hashlib.sha256((service+":"+stamp).encode()).hexdigest()
            event_bus.publish(agent.store.conn,key,"integration.snapshot",0,{"service":service,"state":"ok"})

def notify_risk_changes(store,owner,problems):
    """Persist the latest risk state across restarts. Never clear failures.
    API spend counters fluctuate; only threshold/category changes are alerts."""
    db=store.conn
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_risk_notice(
       owner INTEGER PRIMARY KEY,fingerprint TEXT NOT NULL,revision INTEGER NOT NULL,
       active INTEGER NOT NULL,updated REAL NOT NULL)""")
    stable=sorted(x.split(" — ",1)[0] if x.startswith("API:") else x for x in problems)
    fingerprint=hashlib.sha256(json.dumps(stable,ensure_ascii=False).encode()).hexdigest()
    prior=db.execute("SELECT fingerprint,revision,active FROM foundation_risk_notice WHERE owner=?",(owner,)).fetchone()
    if prior and prior[0]==fingerprint:return
    rev=(prior[1] if prior else 0)+1
    if problems:
        store.queue(f"foundation-risk-change:{owner}:{rev}",owner,"JACK • изменение рисков\n"+"\n".join(problems)[:3000]+"\nНеизменившиеся риски — в ежедневной сводке.")
    elif prior and prior[2]:
        store.queue(f"foundation-risk-change:{owner}:{rev}",owner,"JACK • контроль рисков\nРанее обнаруженные риски больше не выявляются. Это не подтверждает доставку ранее неотправленных сообщений.")
    db.execute("""INSERT INTO foundation_risk_notice VALUES(?,?,?,?,?)
      ON CONFLICT(owner) DO UPDATE SET fingerprint=excluded.fingerprint,revision=excluded.revision,
      active=excluded.active,updated=excluded.updated""",(owner,fingerprint,rev,int(bool(problems)),time.time()))

def tick(agent):
    if os.getenv("HJOPS_FOUNDATION_ENABLED")!="true": return
    db=agent.store.conn
    # Subscriber processing is bounded per poll, no external API calls.
    with db: install(db)
    if time.monotonic()-getattr(agent,"_last_foundation_snapshot", -1000)>=60:
        capture_snapshots(agent)
        agent._last_foundation_snapshot=time.monotonic()
    drain(agent.store)
    if os.getenv("HJOPS_PROACTIVE_ENABLED")!="true" or not agent.settings.sending_enabled: return
    now=datetime.now(timezone.utc)
    with db:
        problems=risks(db)
        from .api_budget import risk_summary
        problems.extend(risk_summary())
        notify_risk_changes(agent.store,agent.settings.owner_user_id,problems)
    day=now.astimezone(ZoneInfo("Europe/Moscow")).date().isoformat()
    key="foundation-business:"+day
    if now.astimezone(ZoneInfo("Europe/Moscow")).hour<13 or db.execute("SELECT 1 FROM outgoing WHERE event_key=?",(key,)).fetchone(): return
    try: lines=business(agent.iiko,now)
    except (OSError,ValueError,KeyError,TypeError):
        lines=["Бизнес-аналитика: данные недоступны; выводы не формируются."]
    except Exception:
        lines=["Бизнес-аналитика: ошибка чтения/проверки данных; выводы не формируются."]
    if problems:lines=list(lines)+["Нерешённые риски:"]+problems
    if lines:
        with db: agent.store.queue(key,agent.settings.owner_user_id,"JACK • аналитика\n"+"\n".join(lines)[:3500])
