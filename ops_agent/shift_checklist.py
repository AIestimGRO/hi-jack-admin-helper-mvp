"""Tournament shift checklist: one pinned, editable card, no invented template."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from .iiko import MSK
from .staff_v14 import esc, clean, managers

STAGES={"open":"Открытие","pre":"Подготовка","during":"Турнир","close":"Закрытие"}
LABELS={**STAGES,"standard":"Стандарты всей смены"}
MAX_ITEMS=24
MAX_STANDARD=8


def parse_template(text):
    rows=[]
    for line in text.splitlines():
        if not line.strip(): continue
        stage,sep,body=line.partition("|")
        stage=stage.strip().casefold();body=clean(body,160)
        if not sep or stage not in LABELS or not body:
            raise ValueError("Каждая строка: open|пункт, pre|пункт, during|пункт, close|пункт, standard|правило.")
        if (stage,body) in rows: raise ValueError("Повторяющийся пункт.")
        if sum(s==stage for s,_ in rows)>=8:
            raise ValueError("Максимум 8 пунктов в одном разделе; раздели требования по этапам.")
        rows.append((stage,body))
    if not rows or sum(s!="standard" for s,_ in rows)>MAX_ITEMS or sum(s=="standard" for s,_ in rows)>MAX_STANDARD:
        raise ValueError("Нужно от 1 до 24 действий и максимум 8 постоянных стандартов.")
    if not any(s!="standard" for s,_ in rows): raise ValueError("Добавь хотя бы одно действие.")
    return rows


def active_template(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rshift_template'").fetchone():return None
    return db.execute("SELECT * FROM rshift_template WHERE status='active' ORDER BY id DESC LIMIT 1").fetchone()

def render_template(rows):
    sections=[]
    for stage,label in LABELS.items():
        items=[body for k,body in rows if k==stage]
        if items:sections.append(label+":\n"+"\n".join("• "+x for x in items))
    return "\n\n".join(sections)

class ShiftChecklist:
    def __init__(self,settings,store,staff,stock):
        self.s,self.store,self.staff,self.stock=settings,store,staff,stock
        self.db=store.conn
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS rshift_template(
          id INTEGER PRIMARY KEY AUTOINCREMENT,body TEXT NOT NULL,status TEXT NOT NULL,
          actor INTEGER NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS rshift_days(
          id INTEGER PRIMARY KEY AUTOINCREMENT,day TEXT NOT NULL,chat_id INTEGER NOT NULL,
          template_id INTEGER NOT NULL,stage TEXT NOT NULL DEFAULT 'open',version INTEGER NOT NULL DEFAULT 0,
          signature TEXT NOT NULL DEFAULT '',base_id INTEGER,UNIQUE(day,chat_id));
        CREATE TABLE IF NOT EXISTS rshift_items(
          id INTEGER PRIMARY KEY AUTOINCREMENT,shift_id INTEGER NOT NULL,stage TEXT NOT NULL,
          body TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',actor INTEGER,note TEXT NOT NULL DEFAULT '',
          updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS rshift_audit(
          id INTEGER PRIMARY KEY AUTOINCREMENT,item_id INTEGER NOT NULL,actor INTEGER NOT NULL,
          action TEXT NOT NULL,detail TEXT NOT NULL DEFAULT '',created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)

    def template(self):
        return active_template(self.db)

    def owner_command(self,text):
        cmd,_,tail=text.strip().partition(" ")
        cmd=cmd.split("@",1)[0].casefold()
        # Support a newline directly after /checklist_set.
        if text.strip().startswith("/checklist_set\n"):
            cmd="/checklist_set";tail=text.strip().split("\n",1)[1]
        if cmd not in {"/checklist_set","/checklist_confirm","/checklist_cancel","/checklist_template","/checklist_status","/checklist_reopen"}:
            return None
        if cmd=="/checklist_set":
            try: rows=parse_template(tail)
            except ValueError as exc: return str(exc)
            n=self.db.execute("INSERT INTO rshift_template(body,status,actor) VALUES(?,'pending',?)",
                              (json.dumps(rows,ensure_ascii=False),self.s.owner_user_id)).lastrowid
            return ("Проект чек-листа #"+str(n)+"\n"+self.show_template(rows)+
                    f"\n/checklist_confirm {n} — утвердить; /checklist_cancel {n} — отменить.")[:3700]
        if cmd in {"/checklist_confirm","/checklist_cancel"}:
            if not tail.strip().isdecimal(): return "Укажи номер проекта."
            n=int(tail)
            row=self.db.execute("SELECT * FROM rshift_template WHERE id=? AND status='pending'",(n,)).fetchone()
            if not row: return "Проект не найден или уже рассмотрен."
            if cmd=="/checklist_cancel":
                self.db.execute("UPDATE rshift_template SET status='cancelled' WHERE id=?",(n,))
                return "Отменено."
            self.db.execute("UPDATE rshift_template SET status='archived' WHERE status='active'")
            self.db.execute("UPDATE rshift_template SET status='active' WHERE id=?",(n,))
            return "Шаблон утверждён. Новые турнирные смены используют его; действующая карточка не меняется."
        if cmd=="/checklist_template":
            row=self.template()
            return self.show_template(json.loads(row["body"])) if row else "Шаблон не утверждён. /checklist_set"
        if cmd=="/checklist_reopen":
            if not tail.strip().isdecimal(): return "Формат: /checklist_reopen ID_ПУНКТА"
            item=self.db.execute("SELECT i.*,d.day,d.chat_id FROM rshift_items i JOIN rshift_days d ON d.id=i.shift_id WHERE i.id=?",(int(tail),)).fetchone()
            if not item or item["day"]!=self.stock.operational_day(datetime.now(timezone.utc)) or item["stage"]=="standard":
                return "Пункт не относится к текущей смене."
            self.set_item(item,self.s.owner_user_id,"pending","Возвращено руководителем")
            self.render(item["shift_id"])
            return "Пункт возвращён на проверку."
        day=self.stock.operational_day(datetime.now(timezone.utc))
        rows=self.db.execute("SELECT id FROM rshift_days WHERE day=?",(day,)).fetchall()
        return "\n\n".join(self.status(r[0]) for r in rows)[:3700] or "На текущий день карточки нет."

    def show_template(self,rows):
        return render_template(rows)[:3400]

    def status(self,shift):
        row=self.db.execute("SELECT day FROM rshift_days WHERE id=?",(shift,)).fetchone()
        items=self.db.execute("SELECT * FROM rshift_items WHERE shift_id=? ORDER BY id",(shift,)).fetchall()
        lines=[f"Чек-лист {row[0]}"]
        for stage,label in LABELS.items():
            selected=[i for i in items if i["stage"]==stage]
            if not selected: continue
            lines.append(label)
            for i in selected:
                state={"done":"✅","pending":"⬜","issue":"⚠️"}[i["state"]] if stage!="standard" else "•"
                who=self.staff.name(i["actor"]) if i["actor"] else ""
                lines.append(f"{state} #{i['id']} {i['body']}"+(f" ({who})" if who else "")+(f": {i['note']}" if i["note"] else ""))
        return "\n".join(lines)

    def make(self,day,chat,template):
        row=self.db.execute("SELECT id FROM rshift_days WHERE day=? AND chat_id=?",(day,chat)).fetchone()
        if row: return row[0]
        n=self.db.execute("INSERT INTO rshift_days(day,chat_id,template_id) VALUES(?,?,?)",(day,chat,template["id"])).lastrowid
        self.db.executemany("INSERT INTO rshift_items(shift_id,stage,body) VALUES(?,?,?)",
                            ((n,s,b) for s,b in json.loads(template["body"])))
        return n

    def render(self,shift):
        row=self.db.execute("SELECT * FROM rshift_days WHERE id=?",(shift,)).fetchone()
        if not row or not self.staff.active() or not self.s.sending_enabled or row["chat_id"] not in self.s.task_suggestion_chat_ids: return
        items=self.db.execute("SELECT * FROM rshift_items WHERE shift_id=? ORDER BY id",(shift,)).fetchall()
        day=row["day"];chat=row["chat_id"];stage=row["stage"]
        active=[i for i in items if i["stage"]!="standard"]
        count=sum(i["state"]=="done" for i in active)
        attendance={r[0]:r[1] for r in self.db.execute("SELECT user_id,status FROM r14_attendance WHERE day=?",(day,))}
        users=[u for u in self.staff.team().values() if attendance.get(u)=="present"]
        lines=[f"<b>♠ Чек-лист турнирной смены · {esc(day)}</b>",
               "На смене: "+(", ".join(self.staff.mention(u) for u in users) or "нет подтверждения"),
               f"Выполнено: {count}/{len(active)}"]
        for st,label in STAGES.items():
            sel=[i for i in active if i["stage"]==st]
            if sel: lines.append(f"{'▸ ' if st==stage else ''}{label}: {sum(i['state']=='done' for i in sel)}/{len(sel)}")
        lines+=["",f"<b>{LABELS[stage]}</b>"]
        selected=[i for i in items if i["stage"]==stage]
        buttons=[]
        for i in selected:
            icon={"done":"✅","pending":"⬜","issue":"⚠️"}[i["state"]] if stage!="standard" else "•"
            name=self.staff.name(i["actor"]) if i["actor"] else ""
            lines.append(f"{icon} #{i['id']} {esc(i['body'])}"+(f" — {esc(name)}" if name else "")+(f": {esc(i['note'][:100])}" if i["note"] else ""))
            if stage!="standard" and i["state"]!="done":
                buttons.append([{"text":f"✅ #{i['id']} {i['body'][:34]}","callback_data":f"rshift:done:{shift}:{i['id']}"}])
        if not selected: lines.append("Нет пунктов в этом разделе.")
        buttons.append([{"text":label,"callback_data":f"rshift:view:{shift}:{st}"} for st,label in STAGES.items()])
        if any(i["stage"]=="standard" for i in items):
            buttons.append([{"text":"📋 Стандарты всей смены","callback_data":f"rshift:view:{shift}:standard"}])
        lines.append("Проблема: /checklist_issue ID | описание. Постоянные стандарты не отмечаются галочкой.")
        body="\n".join(lines)
        markup={"inline_keyboard":buttons}
        signature=hashlib.sha256((body+json.dumps(markup,ensure_ascii=False)).encode()).hexdigest()
        if signature==row["signature"]: return
        base=self.db.execute("SELECT id,sent_message_id,sent_at FROM outgoing WHERE id=?",(row["base_id"],)).fetchone() if row["base_id"] else None
        if base and base["sent_at"] is None: return
        # A failed base delivery is not blindly reposted every tick.
        if base and not base["sent_message_id"]: return
        # Do not stack message edits while one is already in flight.
        if self.db.execute("SELECT 1 FROM outgoing WHERE event_key LIKE ? AND sent_at IS NULL",(f"r14:edit:shift:{shift}:%",)).fetchone(): return
        version=row["version"]+1
        if not base:
            oid=self.staff.queue(f"board:shift:{shift}",chat,body,markup,raw=True)
            self.db.execute("UPDATE rshift_days SET base_id=?,version=?,signature=? WHERE id=?",(oid,version,signature,shift))
        else:
            self.staff.queue(f"edit:shift:{shift}:{version}",chat,body,markup,reply=base["sent_message_id"],raw=True)
            self.db.execute("UPDATE rshift_days SET version=?,signature=? WHERE id=?",(version,signature,shift))

    def set_item(self,item,actor,state,note=""):
        self.db.execute("UPDATE rshift_items SET state=?,actor=?,note=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                        (state,actor,clean(note,300),item["id"]))
        self.db.execute("INSERT INTO rshift_audit(item_id,actor,action,detail) VALUES(?,?,?,?)",(item["id"],actor,state,clean(note,300)))

    def permitted(self,actor,day,stage):
        if actor in managers(self.s): return True
        if not self.staff.role(actor): return False
        row=self.db.execute("SELECT status FROM r14_attendance WHERE day=? AND user_id=?",(day,actor)).fetchone()
        return bool(row and (row[0]=="present" or (stage=="close" and row[0]=="left")))

    def callback(self,update,callback):
        data=callback.get("data") or ""
        m=re.fullmatch(r"rshift:(view|done):([1-9]\d{0,8}):([a-z]+|[1-9]\d{0,8})",data)
        src=callback.get("from") or {};msg=callback.get("message") or {};chat=msg.get("chat") or {}
        uid=src.get("id");cid=chat.get("id")
        if (not m or not self.staff.active() or not self.s.sending_enabled or src.get("is_bot") or type(uid) is not int
            or chat.get("type") not in {"group","supergroup"} or cid not in self.s.task_suggestion_chat_ids
            or not self.staff.anchor(callback,data)): return
        action,shift,arg=m[1],int(m[2]),m[3]
        row=self.db.execute("SELECT * FROM rshift_days WHERE id=? AND chat_id=?",(shift,cid)).fetchone()
        if not row or row["day"]!=self.stock.operational_day(datetime.now(timezone.utc)): return
        if not self.db.execute("SELECT 1 FROM r22_tournaments WHERE day=?",(row["day"],)).fetchone(): return
        if not self.permitted(uid,row["day"],row["stage"]) or not self.store.record_update(update): return
        if action=="view" and arg in LABELS:
            self.db.execute("UPDATE rshift_days SET stage=? WHERE id=?",(arg,shift))
        elif action=="done" and arg.isdecimal():
            item=self.db.execute("SELECT * FROM rshift_items WHERE id=? AND shift_id=?",(int(arg),shift)).fetchone()
            if item and item["stage"]==row["stage"] and item["stage"]!="standard" and item["state"]=="pending" and self.permitted(uid,row["day"],item["stage"]):
                self.set_item(item,uid,"done")
        self.render(shift)

    def handle(self,update,message,chat,sender,text):
        parts=text.strip().split(maxsplit=1)
        if not parts or parts[0].split("@",1)[0].casefold() not in {"/checklist","/checklist_issue"}: return False
        if (not self.staff.active() or not self.s.sending_enabled or chat not in self.s.task_suggestion_chat_ids
            or message.get("chat",{}).get("type") not in {"group","supergroup"}): return False
        if not (sender in managers(self.s) or self.staff.role(sender)): return True
        if not self.store.record_update(update): return True
        day=self.stock.operational_day(datetime.now(timezone.utc))
        shift=self.db.execute("SELECT * FROM rshift_days WHERE day=? AND chat_id=?",(day,chat)).fetchone()
        if not shift:
            self.staff.queue(f"group:shift:no:{update}",chat,"На сегодня ещё нет карточки. Нужен утверждённый шаблон и подтверждённый турнир.",reply=message["message_id"])
            return True
        if parts[0].split("@",1)[0].casefold()=="/checklist":
            base=self.db.execute("SELECT sent_message_id FROM outgoing WHERE id=?",(shift["base_id"],)).fetchone()
            answer="Карточка находится в закреплённых сообщениях." if base and base[0] else "Карточка ещё не доставлена."
            self.staff.queue(f"group:shift:link:{update}",chat,answer,reply=message["message_id"])
            self.render(shift["id"]);return True
        left,sep,note=(parts[1] if len(parts)>1 else "").partition("|")
        if not sep or not left.strip().isdecimal() or not note.strip(): return True
        item=self.db.execute("SELECT * FROM rshift_items WHERE id=? AND shift_id=?",(int(left.strip()),shift["id"])).fetchone()
        if not item or not self.permitted(sender,day,item["stage"]): return True
        if item["stage"]=="standard":
            self.db.execute("INSERT INTO rshift_audit(item_id,actor,action,detail) VALUES(?,?,'standard_issue',?)",(item["id"],sender,clean(note,300)))
            self.store.queue(f"shift-issue:{item['id']}:{update}",self.s.owner_user_id,
                             f"Наблюдение по стандарту {day} #{item['id']}: {item['body']}\n{clean(note,300)}\nТребуется проверка руководством; санкции не применены.")
        elif item["state"]!="issue":
            self.set_item(item,sender,"issue",note)
            self.store.queue(f"shift-issue:{item['id']}:{update}",self.s.owner_user_id,
                             f"Проблема чек-листа {day} #{item['id']}: {item['body']}\n{clean(note,300)}")
            self.render(shift["id"])
        return True

    def tick(self,now=None):
        if not self.staff.active() or not self.s.sending_enabled: return
        now=now or datetime.now(timezone.utc)
        local=now.astimezone(MSK);day=self.stock.operational_day(now)
        with self.db:
            row=self.db.execute("SELECT min(start) FROM r22_tournaments WHERE day=?",(day,)).fetchone()
            if not row or not row[0]: return
            start=datetime.fromisoformat(day+"T"+row[0]).replace(tzinfo=MSK)
            chat=min(self.s.task_suggestion_chat_ids)
            existing=self.db.execute("SELECT id FROM rshift_days WHERE day=? AND chat_id=?",(day,chat)).fetchone()
            template=self.template()
            if existing: n=existing[0]
            elif template and local.date().isoformat()==day and local.hour>=14 and local<=start+timedelta(hours=2):
                n=self.make(day,chat,template)
            else: return
            self.render(n)
            # At most one shared alert at the first start; no per-item messages.
            present=[u for u,(state,_) in self.staff.attendance(now).items() if state=="present"]
            if present and start-timedelta(minutes=30)<=local<=start:
                missing=self.db.execute("SELECT COUNT(*) FROM rshift_items WHERE shift_id=? AND stage IN ('open','pre') AND state!='done'",(n,)).fetchone()[0]
                if missing:
                    self.staff.queue(f"group:shift:pre:{n}",chat,", ".join(self.staff.mention(u) for u in present)+
                                     f", перед стартом осталось {missing} пунктов подготовки. Проверь закреплённый чек-лист.",raw=True)
            # Final private snapshot after explicit shift closure, no schedule guess.
            team=set(self.staff.team().values())
            states={r[0]:r[1] for r in self.db.execute("SELECT user_id,status FROM r14_attendance WHERE day=?",(day,))}
            if local.date().isoformat()!=day:
                for uid,state in self.db.execute("SELECT user_id,status FROM r14_attendance WHERE day=?",(local.date().isoformat(),)):
                    if state=="left" and states.get(uid)=="present": states[uid]="left"
            present={u for u in team if states.get(u)=="present"}
            left={u for u in team if states.get(u)=="left"}
            closed={r[0] for r in self.db.execute("SELECT DISTINCT sender_user_id FROM shift_reports WHERE shift_date IN (?,?) AND phase='close' AND source_chat_id=? AND created_at>=? AND created_at<?",
                (day,local.date().isoformat(),chat,start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                 (start+timedelta(hours=16)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))) if r[0] in team}
            if local>=start and ((present and present<=closed) or (not present and (closed or left))):
                self.store.queue(f"shift-summary:{n}",self.s.owner_user_id,
                    ("Итог чек-листа на момент подтверждения закрытия смены.\n"+self.status(n))[:3700])
