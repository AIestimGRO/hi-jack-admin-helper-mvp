"""Scoped STAFF request composition and task amendments.

Local read requests are independent of staff-task classification. Follow-ups
are append-only, anchored and separately approved; original tasks are retained.
"""
import json
import re
import hashlib
from datetime import datetime,timezone
from .agent_workflows import enabled
from .agent_tools import safe_text
from .staff_v14 import managers,compact

DIRECT=re.compile(r"(?:^|(?<=[.!?\n]))[ \t]*(?:джек|@[\w]+)[,:! \t]+",re.I)
STOCK=re.compile(r"\b(?:остат\w*|позиц\w*)\b",re.I)
NEG=re.compile(r"\bотрицательн\w*\b",re.I)
PAIR=re.compile(r"\b(?:дубл\w*|бш|без штрихкода)\b",re.I)
ASK=re.compile(r"\b(?:дай|выведи|покажи|пришли|скинь|сформируй|подготовь)\b",re.I)
FOLLOW=re.compile(r"^(?:(?:джек|арт[её]м|илья)[, ]+)?(?:а\s+)?(?:и\s+ещ[её]|ещ[её]\s+|также\s+|дополнени[ея]|добав(?:лю|ь)|уточн(?:ю|ение|яю)|поясн(?:ю|ение|яю)|имею\s+в\s+виду|забыл\s+добавить|по\s+(?:этой|той|предыдущей)\s+задаче|только\s+|плюс\s+|да,\s+и\s+|важный\s+момент|не\s+забудь|прич[её]м\s+|в\s+дополнение|и\s+(?:нужно|надо|обязательно)|то\s+есть|в\s+смысле|речь\s+(?:о|ид[её]т)|при\s+этом|забыл\s+сказать)",re.I)
TASK_ID=re.compile(r"(?:задач[аеуи]?\s*[#№]?\s*|поручени[еяю]\s*[#№]?\s*|[#№])([1-9]\d{0,8})\b",re.I)
CALLBACK=re.compile(r"^g62:(apply|cancel):([1-9]\d{0,18})$")
TTL=900

def pack(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"))

def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS group_workflows(
        update_id INTEGER PRIMARY KEY,chat_id INTEGER NOT NULL,actor INTEGER NOT NULL,
        message_id INTEGER NOT NULL,task_id INTEGER,kind TEXT NOT NULL,
        status TEXT NOT NULL,outgoing_ids TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("""CREATE TABLE IF NOT EXISTS task_amendments(
        id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL,chat_id INTEGER NOT NULL,
        actor INTEGER NOT NULL,message_id INTEGER NOT NULL,body TEXT NOT NULL,
        fingerprint TEXT NOT NULL,status TEXT NOT NULL,prompt_id INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,approved_at TEXT)""")

def authorized(agent,message,chat,sender):
    s=agent.settings
    return (enabled() and s.sending_enabled and s.management_enabled and s.multichat_enabled
            and s.task_suggestions_enabled and agent.staff_v14.active()
            and message.get("chat",{}).get("type") in ("group","supergroup")
            and chat in s.task_suggestion_chat_ids and type(sender) is int
            and sender in managers(s) and not (message.get("from") or {}).get("is_bot")
            and not any(message.get(k) for k in ("sender_chat","forward_origin","forward_date","forward_from","forward_from_chat","is_automatic_forward","via_bot","photo","document","voice","video","audio")))

def split_request(agent,text):
    """Split only explicit final JACK clause; retain all other text for staff.
    A known stock audit may be run independently; arbitrary suffixes aren't
    executed as commands. Do not ignore qualifiers requesting mutations.
    """
    matches=[m for m in DIRECT.finditer(text) if m.group().strip().casefold().startswith("джек")
             or m.group().strip().rstrip(",:! ").casefold()=="@"+agent.settings.bot_username.lstrip("@").casefold()]
    if not matches:return text,None,None
    m=matches[-1]
    direct=text[m.start():].strip()
    staff=text[:m.start()].strip()
    if (safe_text(direct,1800) and STOCK.search(direct) and NEG.search(direct) and PAIR.search(direct) and ASK.search(direct)
        and not re.search(r"\b(?:не\s+(?:дай|покажи|выведи|пришли)|спиши\w*|удали\w*|объедини\w*|закаж\w*|оплати\w*|исправь|поменяй|обнови\w*\s+(?:остатки|уч[её]т)|вместо|если)\b",direct,re.I)):
        return staff,direct,"negative_pairs"
    return text,direct,None

def stock_rows(catalog,stock,org,config):
    from .iiko_discrepancies import _products,_quantity,_parallel_name,candidate_pairs,audit_discrepancies
    from .stock_policy import catalog_config, controlled, observation_labels
    config=catalog_config(catalog.get("products",[]),config)
    products=_products(catalog.get("products",[]))
    stores={s["id"]:s.get("name") or s["id"] for s in catalog.get("stores",[]) if s.get("id") and not s.get("deleted")}
    pairs=config.get("approved_pairs",{})
    standalone=config.get("standalone_ids",[])
    # Existing validator checks configured mappings, units and duplicate
    # source rows. It doesn't itself expose negative main + positive alias.
    audit_discrepancies(catalog.get("products",[]),catalog.get("stores",[]),stock.get("stock",[]),pairs,org,standalone_ids=standalone)
    candidates=candidate_pairs(catalog.get("products",[]),standalone_ids=standalone)
    links={}
    for alias,main in pairs.items():
        links.setdefault(alias,[]).append((main,"подтверждённая связь"))
        links.setdefault(main,[]).append((alias,"подтверждённая связь"))
    for c in candidates:
        alias=c["parallel_id"]
        if alias in pairs or alias in standalone:continue
        for main in c["candidate_ids"]:
            note="кандидат: имя и ед. изм.; связь не подтверждена" if len(c["candidate_ids"])==1 else "неоднозначный кандидат; нужна сверка"
            links.setdefault(alias,[]).append((main,note))
            links.setdefault(main,[]).append((alias,note))
    balances={}
    for row in stock.get("stock",[]):
        if row.get("storeId") in stores:
            balances[(row["storeId"],row["productId"])]=_quantity(row["quantity"])
    rows=[]
    labels=observation_labels(catalog.get("products",[]),config)
    for (sid,pid),qty in sorted(balances.items(),key=lambda x:(stores[x[0][0]],str(products.get(x[0][1],{}).get("name","")),x[0][1])):
        if qty>=0:continue
        p=products.get(pid,{})
        if not controlled(p,config):continue
        matches=[]
        for other,note in links.get(pid,[]):
            q=balances.get((sid,other))
            if q is not None and q>0 and controlled(products.get(other),config):
                matches.append(f"{products[other].get('name') or other} +{q:f} ({note})")
        name=p.get("name") or f"ID {pid} (нет активной карточки)"
        rows.append(f"{stores[sid]}: {name} {qty:f} → "+("; ".join(matches) if matches else "положительный дубль на этом складе не найден")+("; "+labels[sid,pid] if (sid,pid) in labels else ""))
    return rows

def stock_report(agent):
    from .iiko_analytics import latest,open_readonly
    from contextlib import closing
    desk=agent.iiko
    if not desk.enabled:raise ValueError("iiko отключена")
    with closing(open_readonly(desk.path)) as db:
        catalog,cat_at,_=latest(db,desk.org,"catalog")
        stock,at,_=latest(db,desk.org,"stock")
    if not at or not cat_at or not isinstance(catalog.get("products"),list) or not isinstance(catalog.get("stores"),list) or not isinstance(stock.get("stock"),list):
        raise ValueError("нет полного снимка")
    rows=stock_rows(catalog,stock,desk.org,desk.audit_config())
    header=f"Учётные остатки iiko на {at}; каталог на {cat_at}. Отрицательных строк: {len(rows)}. Не физический остаток. Кандидаты БШ требуют сверки; количества не складываю."
    return header,rows

def task_in_chat(agent,item_id,chat):
    row=agent.store.get_item(item_id)
    return row if row and agent.staff_v14.eligible(row) and agent.staff_v14.origin(row)[0]==chat else None

def publish_read(agent,update,message,chat,actor,kind,direct,task_id=None):
    db=agent.store.conn
    if db.execute("SELECT 1 FROM group_workflows WHERE update_id=?",(update,)).fetchone():return
    if task_id is None:
        ids={int(x) for x in TASK_ID.findall(direct)}
        if len(ids)==1:
            n=next(iter(ids))
            if task_in_chat(agent,n,chat):task_id=n
    label=f"JACK • Лист сверки задачи #{task_id}" if task_id else "JACK • Лист сверки остатков"
    status="queued"
    try:
        header,rows=stock_report(agent)
        # Preserve every row in normal-sized messages. Bound runaway output
        # explicitly rather than silently claiming a complete report.
        if len(rows)>300:
            raise ValueError("слишком большой список; нужен фильтр по складу")
        chunks=[];current=header
        for idx,row in enumerate(rows,1):
            line=f"\n{idx}. {row}"
            if len(line)>2700:raise ValueError("слишком длинная строка; нужен отдельный файл")
            if len(current)+len(line)>3000:chunks.append(current);current=""
            current+=line
        if not rows:current+="\nОтрицательных строк в полученном снимке нет."
        chunks.append(current)
    except Exception as exc:
        status="blocked"
        reason=str(exc) if isinstance(exc,ValueError) and str(exc) in ("iiko отключена","нет полного снимка","слишком большой список; нужен фильтр по складу","слишком длинная строка; нужен отдельный файл") else type(exc).__name__
        chunks=[f"Список не подготовлен: {reason}. Фактическую сверку по неполученному списку не считаю выполненной."]
    outgoing=[]
    for i,chunk in enumerate(chunks,1):
        outgoing.append(agent.store.queue(f"group-workflow:{update}:{i}",chat,f"{label} · {i}/{len(chunks)}\n{chunk}",reply_to=message["message_id"]))
    db.execute("INSERT INTO group_workflows(update_id,chat_id,actor,message_id,task_id,kind,status,outgoing_ids) VALUES(?,?,?,?,?,?,?,?)",(update,chat,actor,message["message_id"],task_id,kind,status,pack(outgoing)))
    if task_id:
        agent.manager._history(task_id,"jack_read_queued" if status=="queued" else "jack_read_blocked",actor,f"Список сверки, исходное сообщение {message['message_id']}; исходящие {outgoing}. Доставка не подтверждена.")

def amendments(db,item_id):
    return [dict(r) for r in db.execute("SELECT id,body,actor,message_id,approved_at FROM task_amendments WHERE item_id=? AND status='applied' ORDER BY id",(item_id,))]

def snapshot(agent,n):
    row=agent.store.get_item(n)
    native=agent.staff_v14.task(n)
    details=agent.store.conn.execute("SELECT * FROM task_details WHERE item_id=?",(n,)).fetchone()
    return hashlib.sha256(pack({"item":dict(row) if row else None,"native":dict(native) if native else None,"details":dict(details) if details else None,"amendments":amendments(agent.store.conn,n)}).encode()).hexdigest()

def candidates(agent,message,chat,actor,text):
    db=agent.store.conn
    ids={int(x) for x in TASK_ID.findall(text)}
    mid=(message.get("reply_to_message") or {}).get("message_id")
    if type(mid) is int:
        explicit=set(r[0] for r in db.execute("SELECT id FROM work_items WHERE source_chat_id=? AND source_message_id=?",(chat,mid)))
        explicit.update(r[0] for r in db.execute("SELECT p.item_id FROM task_proposals p JOIN outgoing o ON o.id=p.outgoing_id WHERE o.target_chat_id=? AND o.sent_message_id=?",(chat,mid)))
        explicit.update(r[0] for r in db.execute("SELECT r.item_id FROM r14_render r JOIN outgoing o ON o.id=r.base_id WHERE r.kind='card' AND r.chat_id=? AND o.sent_message_id=?",(chat,mid)))
        explicit.update(r[0] for r in db.execute("SELECT a.item_id FROM task_amendments a JOIN outgoing o ON o.id=a.prompt_id WHERE a.chat_id=? AND o.sent_message_id=?",(chat,mid)))
        explicit.update(r[0] for r in db.execute("SELECT item_id FROM task_amendments WHERE chat_id=? AND message_id=?",(chat,mid)))
        if not explicit:return []
        if ids and ids!=explicit:return []
        ids=explicit
    elif not ids:
        # Only the same author's recent task in this exact chat; no guessing
        # across simultaneous assignments. Original author recorded by STAFF.
        ids={r[0] for r in db.execute("""SELECT w.id FROM work_items w JOIN r14_origins o ON o.item_id=w.id
                WHERE o.chat_id=? AND o.author_id=?
                  AND (w.created_at>=datetime('now','-15 minutes') OR EXISTS(
                      SELECT 1 FROM task_amendments a WHERE a.item_id=w.id AND a.actor=? AND a.status IN ('proposed','applied') AND a.created_at>=datetime('now','-15 minutes')))""",(chat,actor,actor))}
    return sorted(n for n in ids if task_in_chat(agent,n,chat))

def model_context(agent,message,chat,actor,text):
    if not authorized(agent,message,chat,actor) or not compact() or not safe_text(text.strip(),1800) or text.startswith("/"):return []
    ids=candidates(agent,message,chat,actor,text)
    if not ids or len(ids)>8:return []
    from .multichat import observation_text
    return [{"id":n,"status":agent.store.get_item(n)["status"],
             "summary":observation_text(agent.store.get_item(n)["summary"]),
             "clarifications":[observation_text(a["body"][:350]) for a in amendments(agent.store.conn,n)[-3:]]}
            for n in ids]

def followup(agent,update,message,chat,actor,text,*,suggested_id=None,recorded=False):
    if not authorized(agent,message,chat,actor) or not compact() or not text or text.startswith("/"):return False
    # Questions, simple acknowledgement and unrelated replies remain legacy.
    explicit=bool(TASK_ID.search(text))
    reply=type((message.get("reply_to_message") or {}).get("message_id")) is int
    marked=bool(FOLLOW.match(text.strip()))
    directive=bool(re.match(r"^(?:(?:джек|арт[её]м|илья)[, ]+)?(?:проверь|посчитай|пересчитай|запиши|укажи|добавь|сделай|возьми|провести|нужно|надо)\b",text.strip(),re.I))
    if suggested_id is None and not marked and not ((reply or explicit) and directive):return False
    # Do not intercept ordinary unrelated replies unless anchored to a task.
    found=candidates(agent,message,chat,actor,text)
    if suggested_id is None:
        if not found and reply and not explicit:return False
        if not found and not explicit and not marked:return False
    elif type(suggested_id) is int and suggested_id>0 and suggested_id in found:
        found=[suggested_id]
    else:
        suggested_id=0
    db=agent.store.conn
    if not recorded and not agent.store.record_update(update):return True
    if recorded and not db.execute("SELECT 1 FROM processed_updates WHERE update_id=?",(update,)).fetchone():raise ValueError("Missing processed update")
    if len(found)!=1 or suggested_id==0:
        labels="; ".join(f"#{n} — {agent.store.get_item(n)['summary'][:100]}" for n in found[:8])
        agent.store.queue(f"group-amend-choice:{update}",chat,"Уточнение не записано: "+(("несколько возможных задач. " if len(found)>1 else "нужно уточнить связь сообщения с задачей. ")+labels if found else "не найдена однозначная задача в этом чате")+". Ответь на исходную карточку или укажи «Уточнение к задаче #номер: …».",reply_to=message["message_id"])
        return True
    n=found[0];row=agent.store.get_item(n);native=agent.staff_v14.task(n)
    if row["status"] not in ("pending","approved") or (native and native["reported_at"]):
        agent.store.queue(f"group-amend-closed:{update}",chat,f"Задача #{n} закрыта или отчёт уже на проверке. Уточнение не применено; нужно отдельное решение руководства.",reply_to=message["message_id"])
        return True
    body=text.strip()
    if not safe_text(body,800):
        agent.store.queue(f"group-amend-size:{update}",chat,"Уточнение слишком длинное или содержит недопустимые данные. Ничего не изменено.",reply_to=message["message_id"])
        return True
    if len(amendments(db,n))>=12:
        agent.store.queue(f"group-amend-limit:{update}",chat,f"У задачи #{n} уже 12 дополнений. Нужна отдельная новая редакция; ничего не изменено.",reply_to=message["message_id"])
        return True
    digest=snapshot(agent,n)
    # Merge successive, not-yet-approved corrections from the same
    # author/task/chat. Preserve each original in the journal and invalidate
    # its old card; only the newest complete text can be approved.
    prior=db.execute("SELECT id,body FROM task_amendments WHERE item_id=? AND chat_id=? AND actor=? AND status='proposed' AND fingerprint=? AND created_at>=datetime('now','-15 minutes') ORDER BY id DESC LIMIT 1",(n,chat,actor,digest)).fetchone()
    if prior:
        combined=prior["body"]+"\n"+body
        if not safe_text(combined,1600):
            agent.store.queue(f"group-amend-chain-limit:{update}",chat,f"Дополнения к #{n} слишком длинные для одной карточки. Сначала согласуй предыдущую редакцию, затем повтори новое уточнение. Ничего не изменено.",reply_to=message["message_id"])
            return True
        body=combined
        db.execute("UPDATE task_amendments SET status='superseded' WHERE id=? AND status='proposed'",(prior["id"],))
    db.execute("INSERT INTO task_amendments(id,item_id,chat_id,actor,message_id,body,fingerprint,status) VALUES(?,?,?,?,?,?,?,'proposed')",(update,n,chat,actor,message["message_id"],body,digest))
    markup={"inline_keyboard":[[{"text":"Применить уточнение","callback_data":f"g62:apply:{update}"},{"text":"Отмена","callback_data":f"g62:cancel:{update}"}]]}
    oid=agent.store.queue(f"group-amend:{update}",chat,f"Уточнение к задаче #{n}:\n{row['summary']}\n\nДополнение: {body}\n\nИсходное поручение и история сохраняются. Подтверждённое уточнение имеет приоритет при противоречии в содержании; исполнитель и формальный срок автоматически не меняются. Потребуется ознакомиться с новой редакцией.",reply_to=message["message_id"],markup=markup)
    db.execute("UPDATE task_amendments SET prompt_id=? WHERE id=?",(oid,update))
    return True

def callback(agent,update,cb):
    m=CALLBACK.fullmatch(str(cb.get("data","")))
    msg=cb.get("message") or {};actor=(cb.get("from") or {}).get("id");chat=(msg.get("chat") or {}).get("id")
    if not m or not authorized(agent,{"chat":msg.get("chat",{}),"from":cb.get("from",{})},chat,actor):return
    db=agent.store.conn
    with db:
        a=db.execute("SELECT * FROM task_amendments WHERE id=? AND status='proposed' AND chat_id=? AND actor=?",(int(m[2]),chat,actor)).fetchone()
        if not a:return
        out=db.execute("SELECT * FROM outgoing WHERE id=? AND target_chat_id=?",(a["prompt_id"],chat)).fetchone()
        if not out or type(out["sent_message_id"]) is not int or out["sent_message_id"]!=msg.get("message_id"):return
        if not any(b.get("callback_data")==cb["data"] for line in json.loads(out["reply_markup_json"] or "{}").get("inline_keyboard",[]) for b in line):return
        if not agent.store.record_update(update):return
        n=a["item_id"];row=task_in_chat(agent,n,chat);native=agent.staff_v14.task(n)
        fresh=db.execute("SELECT 1 FROM task_amendments WHERE id=? AND created_at>=datetime('now','-15 minutes')",(a["id"],)).fetchone()
        if m[1]=="cancel":
            status="cancelled";answer=f"Уточнение к #{n} отменено."
        elif not fresh or not row or row["status"] not in ("pending","approved") or (native and native["reported_at"]) or snapshot(agent,n)!=a["fingerprint"]:
            status="stale";answer=f"Задача #{n} или срок согласования изменились. Уточнение не применено; пришли его заново."
        else:
            status="applied";answer=f"Задача #{n} дополнена. Исходная формулировка сохранена; новая редакция требует ознакомления исполнителя."
            db.execute("UPDATE r14_tasks SET revision=revision+1,accepted_at=NULL WHERE item_id=?",(n,))
            db.execute("DELETE FROM r14_card_inputs WHERE item_id=?",(n,))
            db.execute("DELETE FROM r14_inputs WHERE item_id=?",(n,))
            agent.manager._history(n,"owner_task_amended",actor,a["body"])
        db.execute("UPDATE task_amendments SET status=?,approved_at=CASE WHEN ?='applied' THEN CURRENT_TIMESTAMP ELSE NULL END WHERE id=?",(status,status,a["id"]))
        agent.store.queue(f"group-amend-result:{update}",chat,answer,reply_to=msg["message_id"])
        if status=="applied":
            agent.staff_v14.refresh()
