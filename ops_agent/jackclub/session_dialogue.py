"""Private shared, revision-bound clarification proposals. No model or external writes."""
import json
import re

from ..owner_report_context import clean, receipt, report_doc, archived
from .corrections import propose_report_session

RESUME=re.compile(
    r"\b(?:продолж\w*|возобнов\w*|вернул\w*|верну\w*)\s+(?:(?:снова|обратно|дальше)\s+)?(?:в\s+)?игр\w*"
    r"|\b(?:вылетел|закончил|уш[её]л)\b.{0,100}\b(?:вернул\w*|продолж\w*|возобнов\w*)\b",re.I)
PAIR=re.compile(r"\b(?:вопрос\w*|ошиб\w*)\s+([1-9]\d{0,3})\s+и\s+([1-9]\d{0,3})\b",re.I)
YES=re.compile(r"(?:джек[,!:]\s*)?(?:да(?:[, ]+\s*(?:вс[её]\s+верно|пересчитай(?:\s+рейтинг)?))?|подтверждаю|вс[её]\s+верно|пересчитай\s+рейтинг)[.! ]*",re.I)
NO=re.compile(r"(?:нет|неверно|отмени(?:\s+разъяснение)?)[.! ]*",re.I)
PROPOSAL=re.compile(r"jc:session-proposal:([1-9]\d*):([1-9]\d*)")
NEGATED=re.compile(r"\bне\s+(?:продолж\w*|возобнов\w*|вернул\w*|верну\w*|один)\b",re.I)

def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jc_session_dialogue(
        id INTEGER PRIMARY KEY,job_id INTEGER NOT NULL,revision INTEGER NOT NULL,
        artifact TEXT NOT NULL,file_hash TEXT NOT NULL,issues TEXT NOT NULL,
        proposer INTEGER NOT NULL,reason TEXT NOT NULL,origin_update INTEGER NOT NULL UNIQUE,
        status TEXT NOT NULL DEFAULT 'proposed',decision_by INTEGER,decision_update INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,decided_at TEXT)""")

def name_matches(name,text):
    def tokens(s):
        return set(re.findall(r"[a-zа-я]+",s.casefold().replace("ё","е")))
    names,words=tokens(name),tokens(text)
    if any(len(n)>=3 and n in words for n in names):
        return True
    # Local nickname/case equivalence; the selected identity is still verified and confirmed.
    dmitry={"дмитрий","дмитрия","дмитрию","дмитрием","дима","диму","димы","диме","димой"}
    return bool(names & dmitry and words & dmitry)

def authorized(desk,message,chat,sender):
    if not desk.cfg or not desk.s.sending_enabled:
        return False
    envelope=message.get("from") or {}
    target=message.get("chat") or {}
    return (type(sender) is int and sender in {desk.s.owner_user_id,desk.artem}
            and chat==sender and target.get("id")==sender and target.get("type")=="private"
            and envelope.get("id")==sender and envelope.get("is_bot") is False
            and not any(message.get(k) for k in ("sender_chat","forward_origin","forward_from",
                "forward_from_chat","is_automatic_forward","via_bot","photo","document","voice","video","audio")))

def current(resolved):
    if not resolved:
        return False
    _,job,p,doc,revision=resolved
    return (job["state"]=="blocked" and p.get("revision")==revision
            and p.get("artifact")==doc["artifact"] and p.get("file_hash")==doc["file_hash"])

def eligible(desk,resolved,text,actor,explicit):
    if not current(resolved):
        return []
    _,job,p,doc,revision=resolved
    archive=desk.archive()
    result,_=archived(archive,doc["artifact"],doc["file_hash"],p["tid"])
    groups={}
    for n,issue in enumerate(result.issues,1):
        if issue.blocking and issue.code in ("entry_count","finish_count"):
            groups.setdefault(issue.subject,[]).append((n,issue.code))
    selected=PAIR.search(text)
    options=[]
    for player in result.players:
        pair=groups.get(player.card,[])
        if len(pair)!=2 or {code for _,code in pair}!={"entry_count","finish_count"}:
            continue
        numbers=[n for n,_ in pair]
        if selected:
            if not explicit or set(numbers)!={int(selected[1]),int(selected[2])}:
                continue
        elif not name_matches(player.name,text):
            if not explicit or not re.search(r"\bодин (?:и тот же )?игрок\b",text,re.I):
                continue
        try:
            propose_report_session(archive,p,revision,doc["artifact"],numbers,actor,clean(text,500))
        except (ValueError,KeyError,TypeError,OSError):
            continue
        name=clean(player.name,80).strip() or "игрок, карта …"+player.card[-4:]
        options.append((job["id"],p,numbers,name))
    return options

def candidate_reports(desk,sender,message):
    anchor=receipt(desk.db,sender,message)
    if message.get("reply_to_message") is not None:
        resolved=report_doc(desk.db,sender,anchor)
        return ([resolved] if resolved else []),True
    rows=desk.db.execute("""SELECT * FROM outgoing WHERE target_chat_id=?
        AND sent_message_id IS NOT NULL AND sent_at>=datetime('now','-2 days')
        AND event_key LIKE 'jc:doc:%' ORDER BY id DESC""",(sender,))
    found={}
    for row in rows:
        resolved=report_doc(desk.db,sender,row)
        if current(resolved):
            found.setdefault(resolved[1]["id"],resolved)
    return list(found.values()),False

def decision(desk,update,message,chat,sender,text):
    yes=YES.fullmatch(text)
    no=NO.fullmatch(text)
    if not (yes or no):
        return False
    # A plain 'yes' cannot take effect without a verified reply to the proposal.
    if message.get("reply_to_message") is None and not re.fullmatch(
            r"(?:да[, ]+\s*)?пересчитай\s+рейтинг[.! ]*",text,re.I):
        return False
    anchor=receipt(desk.db,sender,message,implicit=True)
    match=PROPOSAL.fullmatch(anchor["event_key"]) if anchor else None
    if not match or int(match[2])!=sender:
        return False
    if not desk.store.record_update(update):
        return True
    ensure_schema(desk.db)
    row=desk.db.execute("SELECT * FROM jc_session_dialogue WHERE id=?",(int(match[1]),)).fetchone()
    if not row or row["status"]!="proposed":
        desk.queue(f"session-decision-closed:{update}",chat,"Это разъяснение уже обработано или недоступно. Новый расчёт не запущен.")
        return True
    if no:
        status="rejected"
        response="Разъяснение отклонено. Рейтинг не изменён."
    else:
        try:
            kind,state,p=desk.get(row["job_id"])
            if (kind!="rating" or state!="blocked" or p.get("revision")!=row["revision"]
                    or p.get("artifact")!=row["artifact"] or p.get("file_hash")!=row["file_hash"]):
                raise ValueError("stale proposal")
            desk.accept_report_session(row["job_id"],row["revision"],row["artifact"],
                                       json.loads(row["issues"]),sender,row["reason"])
        except (ValueError,KeyError,TypeError,OSError):
            status="refused"
            response="Не удалось применить разъяснение к актуальной версии отчёта. Новый расчёт не запущен."
        else:
            status="accepted"
            response="Разъяснение подтверждено. Новый расчёт поставлен в очередь. Публикация рейтинга потребует отдельного согласования."
    desk.db.execute("""UPDATE jc_session_dialogue SET status=?,decision_by=?,decision_update=?,
        decided_at=CURRENT_TIMESTAMP WHERE id=?""",(status,sender,update,row["id"]))
    for actor in sorted({desk.s.owner_user_id,desk.artem}):
        desk.queue(f"session-decision:{row['id']}:{actor}",actor,response)
    return True

def handle(desk,update,message,chat,sender,text):
    text=text.strip()
    if not (YES.fullmatch(text) or NO.fullmatch(text) or RESUME.search(text)):
        return False
    if not authorized(desk,message,chat,sender):
        return False
    if decision(desk,update,message,chat,sender,text):
        return True
    if not RESUME.search(text) or NEGATED.search(text) or len(text)>500:
        return False
    # Do not interpret an unrelated draft or an unverified Telegram reply as a report.
    if message.get("reply_to_message") is None:
        if desk.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_composer'").fetchone():
            if desk.db.execute("SELECT 1 FROM owner_composer WHERE owner_id=? AND created_at>=datetime('now','-30 minutes')",(sender,)).fetchone():
                return False
    reports,explicit=candidate_reports(desk,sender,message)
    if not reports:
        return False
    options=[]
    for resolved in reports:
        try:
            options.extend(eligible(desk,resolved,text,sender,explicit))
        except (ValueError,KeyError,TypeError,OSError):
            continue
    if not options and not explicit:
        return False
    if not desk.store.record_update(update):
        return True
    if len(options)!=1:
        desk.queue(f"session-dialogue-unclear:{update}",chat,
                   "Не могу однозначно определить игрока и пару ошибок. Ответь на нужный Excel и назови игрока либо номера двух вопросов. Рейтинг не изменён.")
        return True
    i,p,pair,name=options[0]
    ensure_schema(desk.db)
    existing=desk.db.execute("""SELECT id FROM jc_session_dialogue WHERE job_id=? AND revision=?
        AND artifact=? AND issues=? AND status='proposed'""",
        (i,p["revision"],p["artifact"],json.dumps(pair))).fetchone()
    if existing:
        desk.queue(f"session-dialogue-existing:{update}",chat,
                   "Это разъяснение уже предложено вам обоим. Ответь на сообщение с предложением для подтверждения.")
        return True
    pid=desk.db.execute("""INSERT INTO jc_session_dialogue(job_id,revision,artifact,file_hash,issues,
        proposer,reason,origin_update) VALUES(?,?,?,?,?,?,?,?)""",
        (i,p["revision"],p["artifact"],p["file_hash"],json.dumps(pair),sender,clean(text,500),update)).lastrowid
    summary=(f"{clean(p.get('title','Турнир'),100)} #{p['tid']}, версия {p['revision']}. "
             f"Понял разъяснение: {name}, вопросы {pair[0]} и {pair[1]} — одна игровая сессия. "
             "Оставлю первое Entry, последнее Finishgame и все действительные Re-entry. "
             "Ответь на это сообщение «Да» или «Нет». До подтверждения рейтинг не изменён.")
    for actor in sorted({desk.s.owner_user_id,desk.artem}):
        desk.queue(f"session-proposal:{pid}:{actor}",actor,summary)
    return True
