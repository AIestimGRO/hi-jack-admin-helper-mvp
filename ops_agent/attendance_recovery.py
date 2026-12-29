"""Conservative owner-requested recovery of missing shift observations.

Archived observations are receipt-time evidence, not proof of physical
presence. Never replay Telegram, alter existing attendance, or send old
employee prompts. Multiple inconsistent reports require a human decision.
"""
from datetime import datetime,date,time,timedelta,timezone
import re
from .shift_language import late_statement
from .staff_v14 import task_groups,explicit_arrival_clock,LATE_EXPLICIT,LATE_CLOCK,ARRIVAL,LEAVE,MSK

def decode(body,received):
    text=body.strip()
    if not text or len(text)>300 or re.search(r"\?|(?:\b(?:если|вчера|завтра|не)\b)",text,re.I):
        return None
    clock=explicit_arrival_clock(text)
    if clock:
        h,m=map(int,clock.groups())
        local=received.astimezone(MSK)
        if h>23 or m>59 or (h,m)>(local.hour,local.minute):
            return None
        return ("present","",f"{h:02}:{m:02}")
    if LEAVE.fullmatch(text):return ("left","","")
    if ARRIVAL.fullmatch(text):return ("present","","")
    matches=list(LATE_CLOCK.finditer(text))
    if late_statement(text) and LATE_EXPLICIT.search(text) and len(matches)==1:
        h,m=map(int,matches[0].groups()[1:])
        if h<24 and m<60:
            return ("late",f"{matches[0][1].casefold()} {h:02}:{m:02}","")
    return None

def recover(staff,tail,actor,now=None):
    if actor!=staff.s.owner_user_id or not staff.active():return "Восстановление явки доступно только владельцу."
    parts=tail.strip().split()
    if len(parts) not in (1,2) or (len(parts)==2 and parts[1]!="apply"):
        return "Формат: /attendance_recover ГГГГ-ММ-ДД [apply]. Без apply — проверка источников."
    try:day=date.fromisoformat(parts[0])
    except ValueError:return "Укажи дату в формате ГГГГ-ММ-ДД."
    today=(now or datetime.now(timezone.utc)).astimezone(MSK).date()
    if not today-timedelta(days=30)<=day<=today:return "Доступно восстановление за последние 30 дней."
    apply=len(parts)==2
    scope=task_groups(staff.s)-staff.s.auto_question_chat_ids-staff.s.comments_chat_ids-staff.s.channel_chat_ids
    if not scope:return "Рабочие STAFF-чаты не настроены."
    users=set(staff.team().values())
    start=datetime.combine(day,time.min,MSK).astimezone(timezone.utc)
    end=start+timedelta(days=1)
    db=staff.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='observations'").fetchone():return "Архив наблюдений отсутствует."
    # Read all scoped candidates, not a truncated sample.
    placeholders=",".join("?" for _ in scope)
    rows=db.execute(f"""SELECT id,chat_id,message_id,sender_id,body,first_seen
      FROM observations WHERE chat_id IN ({placeholders}) AND role IN ('operations','staff')
      AND edit_count=0 AND origin_chat_id IS NULL AND origin_message_id IS NULL
      AND julianday(first_seen)>=julianday(?) AND julianday(first_seen)<julianday(?)
      ORDER BY first_seen,id LIMIT 5001""",(*sorted(scope),start.isoformat(),end.isoformat())).fetchall()
    if len(rows)>5000:return "Слишком много наблюдений; восстановление не выполнено."
    found={}
    for row in rows:
        if row["sender_id"] not in users:continue
        stamp=datetime.fromisoformat(row["first_seen"])
        stamp=stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        decoded=decode(row["body"],stamp)
        if decoded:found.setdefault(row["sender_id"],[]).append((row,stamp,decoded))
    lines=[f"Явка за {day} МСК — "+("восстановление" if apply else "предпросмотр")]
    if apply:
        db.execute("""CREATE TABLE IF NOT EXISTS r14_attendance_recovery(
            day TEXT NOT NULL,user_id INTEGER NOT NULL,observation_id INTEGER NOT NULL UNIQUE,
            chat_id INTEGER NOT NULL,message_id INTEGER NOT NULL,source TEXT NOT NULL,
            received_at TEXT NOT NULL,status TEXT NOT NULL,eta TEXT NOT NULL,clock TEXT NOT NULL,
            approved_by INTEGER NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(day,user_id))""")
    for uid in sorted(users):
        name=staff.name(uid)
        if db.execute("SELECT 1 FROM r14_attendance WHERE day=? AND user_id=?",(str(day),uid)).fetchone() or db.execute("SELECT 1 FROM r14_arrivals WHERE day=? AND user_id=?",(str(day),uid)).fetchone():
            lines.append(f"{name}: существующая запись сохранена; не меняю.")
            continue
        candidates=found.get(uid,[])
        if not candidates:
            lines.append(f"{name}: однозначного сообщения не найдено.")
            continue
        if len({x[2] for x in candidates})!=1:
            lines.append(f"{name}: несколько разных сообщений; требуется сверка, ничего не меняю.")
            continue
        row,stamp,(status,eta,clock)=candidates[-1]
        if apply:
            db.execute("INSERT INTO r14_attendance(day,user_id,status,eta,updated_at) VALUES(?,?,?,?,?)",(str(day),uid,status,eta,stamp.isoformat()))
            if clock:db.execute("INSERT INTO r14_arrivals(day,user_id,clock,confirmed_at) VALUES(?,?,?,?)",(str(day),uid,clock,stamp.isoformat()))
            db.execute("INSERT INTO r14_attendance_recovery(day,user_id,observation_id,chat_id,message_id,source,received_at,status,eta,clock,approved_by) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (str(day),uid,row["id"],row["chat_id"],row["message_id"],row["body"],stamp.isoformat(),status,eta,clock,actor))
        label=("сообщил о прибытии"+(" в "+clock if clock else "") if status=="present" else "предупредил об опоздании "+eta if status=="late" else "сообщил об окончании смены")
        lines.append(f"{name}: {label}; источник #{row['message_id']}, получен {stamp.astimezone(MSK):%H:%M} МСК. "+("Сохранено." if apply else "«"+row["body"]+"»"))
    lines.append("Это восстановленные сообщения, не независимое подтверждение присутствия. Обещанное время не является прибытием.")
    if not apply:lines.append(f"/attendance_recover {day} apply — применить только однозначные отсутствующие записи.")
    return "\n".join(lines)
