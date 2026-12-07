"""R2.2: owner-confirmed inventory modes and tournament-day perishable checklist.

Uses the existing R1.4 attendance and allowlisted outbox. No iiko write calls.
"""
from __future__ import annotations

import hashlib
import json
import re
import os
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .iiko import MSK
from .iiko_analytics import latest, open_readonly
from .staff_v14 import esc, clean, managers
from .stock_policy import MODES, LABELS, PERISHABLES, mode, norm, catalog_config, gaming_name

MODE_WORDS = {**{k:k for k in MODES}, "стандартный":"standard",
              "упрощённый":"simplified", "упрощенный":"simplified",
              "исключённый":"excluded", "исключенный":"excluded"}
OWNER_COMMANDS = {"/stock_catalog", "/stock_policy", "/stock_mode", "/stock_confirm",
                  "/stock_cancel", "/tournament_day", "/tournament_days", "/perish_status"}
STAFF_COMMANDS = {"/perish_check", "/perish_buy", "/perish_waste", "/perish_status"}
PHASES = {"open":"проверка наличия и свежести", "pre":"готовность к турниру", "close":"остатки и списания"}


def _cmd(text):
    return text.split(maxsplit=1)[0].split("@",1)[0].casefold() if text.strip() else ""


def _photo(message):
    rows=message.get("photo")
    if isinstance(rows,list) and rows and isinstance(rows[-1],dict):
        value=rows[-1].get("file_id")
        if isinstance(value,str) and 1<=len(value)<=512:
            return value
    return ""


def _day(value):
    parsed=date.fromisoformat(value)
    if parsed.isoformat()!=value: raise ValueError("Invalid date")
    return parsed


class StockDesk:
    def __init__(self, settings, store, iiko, staff):
        self.s,self.store,self.iiko,self.staff=settings,store,iiko,staff
        self.db=store.conn
        self._calendar_snapshot=None
        self._calendar_checked=None
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS r22_policy(
          organization_id TEXT NOT NULL,kind TEXT NOT NULL CHECK(kind IN ('products','groups')),
          selector TEXT NOT NULL,mode TEXT NOT NULL CHECK(mode IN ('standard','simplified','excluded')),
          actor INTEGER NOT NULL,updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(organization_id,kind,selector));
        CREATE TABLE IF NOT EXISTS r22_policy_proposals(
          id INTEGER PRIMARY KEY AUTOINCREMENT,organization_id TEXT NOT NULL,kind TEXT NOT NULL,
          selector TEXT NOT NULL,mode TEXT NOT NULL,preview TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',
          actor INTEGER NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS r22_policy_audit(
          id INTEGER PRIMARY KEY AUTOINCREMENT,proposal_id INTEGER NOT NULL,actor INTEGER NOT NULL,
          old_mode TEXT,new_mode TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS r22_tournaments(
          day TEXT NOT NULL,start TEXT NOT NULL,actor INTEGER NOT NULL,
          PRIMARY KEY(day,start));
        CREATE TABLE IF NOT EXISTS r22_checks(
          day TEXT NOT NULL,phase TEXT NOT NULL,actor INTEGER NOT NULL,body TEXT NOT NULL,
          update_id INTEGER NOT NULL UNIQUE,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          PRIMARY KEY(day,phase));
        CREATE TABLE IF NOT EXISTS r22_events(
          update_id INTEGER PRIMARY KEY,day TEXT NOT NULL,actor INTEGER NOT NULL,
          kind TEXT NOT NULL,product TEXT NOT NULL,quantity TEXT NOT NULL,
          amount_rub TEXT,reason TEXT NOT NULL DEFAULT '',photo_file_id TEXT NOT NULL DEFAULT '',
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS r22_reminders(
          day TEXT NOT NULL,phase TEXT NOT NULL,user_id INTEGER NOT NULL,
          PRIMARY KEY(day,phase,user_id));
        """)

    def products(self):
        if not self.iiko.enabled: raise ValueError("Интеграция iiko выключена.")
        with open_readonly(self.iiko.path) as conn:
            data,stamp,_=latest(conn,self.iiko.org,"catalog")
        if not stamp: raise ValueError("Каталог iiko пока не синхронизирован.")
        return [p for p in data.get("products",[]) if not p.get("isDeleted")]

    def catalog(self,query):
        products=self.products()
        config=catalog_config(products,self.iiko.audit_config())
        # A query may be a partial name, exact ID, or group ID; only preview.
        query=norm(query)
        groups={}
        for p in products:
            gid=p.get("parentGroupId")
            if gid: groups.setdefault(gid,[]).append(p)
        if not query:
            lines=["Группы номенклатуры (ID; примеры позиций):"]
            group_names={p["productId"]:p.get("name","") for p in products}
            for gid,items in sorted(groups.items(),key=lambda x:(-len(x[1]),x[0]))[:25]:
                name=group_names.get(gid)
                lines.append(f"{gid} · {len(items)} · "+(str(name)[:45]+" · " if name else "")+", ".join(str(p.get("name",""))[:45] for p in items[:3]))
            lines.append("Поиск: /stock_catalog entry или /stock_catalog <ID группы>.")
            return "\n".join(lines)[:3600]
        matches=[p for p in products if query in norm(p.get("name")) or
                 query==norm(p.get("productId")) or query==norm(p.get("parentGroupId"))]
        lines=[f"Найдено: {len(matches)}. Режимы относятся только к складскому контролю."]
        for p in matches[:20]:
            lines.append(f"{p.get('name','')} [{LABELS[mode(p,config)]}]\nID {p['productId']} · группа {p.get('parentGroupId') or 'н/д'}")
        if len(matches)>20: lines.append("Уточни запрос, показаны первые 20.")
        return "\n".join(lines)[:3700]

    def policy(self):
        products=self.products()
        config=catalog_config(products,self.iiko.audit_config())
        lines=["Режимы складского контроля (история и продажи сохранены)."]
        for key in ("standard","simplified","excluded"):
            rows=[p for p in products if mode(p,config)==key]
            lines.append(f"{LABELS[key]}: {len(rows)}")
            if key!="standard":
                lines.extend("• "+str(p.get("name","")) for p in rows[:25])
                if len(rows)>25: lines.append(f"… ещё {len(rows)-25}")
        lines.append("Изменить: /stock_mode excluded group:ID или /stock_mode simplified product:ID.")
        return "\n".join(lines)[:3700]

    def preview(self,tail,actor):
        word,sep,selector=tail.strip().partition(" ")
        target=MODE_WORDS.get(word.casefold())
        if not sep or not target or not selector:
            return "Формат: /stock_mode excluded group:ID; /stock_mode simplified product:ID; /stock_mode standard НАЗВАНИЕ."
        products=self.products()
        selector=selector.strip()
        if selector.startswith("group:"):
            kind,key="groups",selector[6:].strip()
            matches=[p for p in products if p.get("parentGroupId")==key]
        elif selector.startswith("product:"):
            kind,key="products",selector[8:].strip()
            matches=[p for p in products if p["productId"]==key]
        else:
            matches=[p for p in products if norm(p.get("name"))==norm(selector)]
            if len(matches)!=1:
                return "Название должно совпасть с одной активной позицией. Используй /stock_catalog для поиска ID."
            kind,key="products",matches[0]["productId"]
        if not matches or not key:
            return "В актуальном каталоге нет такой позиции или прямой группы."
        config=catalog_config(products,self.iiko.audit_config())
        if target!="excluded" and any(gaming_name(p.get("name")) or p["productId"] in config["gaming_catalog_ids"] for p in matches):
            return "Игровые позиции исключены из физического складского контроля по правилу клуба. Продажи и рейтинг не изменяются."
        names=sorted((p["productId"],str(p.get("name",""))) for p in matches)
        n=self.db.execute("INSERT INTO r22_policy_proposals(organization_id,kind,selector,mode,preview,actor) VALUES(?,?,?,?,?,?)",
            (self.iiko.org,kind,key,target,json.dumps(names,ensure_ascii=False),actor)).lastrowid
        examples="\n".join(f"• {name}" for _,name in names[:25])
        scope="Прямая группа; новые позиции этой группы также получат режим (кроме явных индивидуальных правил)." if kind=="groups" else "Одна позиция."
        return (f"Предложение #{n}: {LABELS[target]}\n{scope}\nПозиций сейчас: {len(names)}\n{examples}\n"
                f"/stock_confirm {n} — применить, /stock_cancel {n} — отменить. История iiko не меняется.")[:3700]

    def decide(self,tail,actor,confirm):
        if not tail.strip().isdecimal(): return "Укажи номер предложения."
        n=int(tail)
        row=self.db.execute("SELECT * FROM r22_policy_proposals WHERE id=? AND organization_id=? AND status='pending' AND created_at>=datetime('now','-1 day')",(n,self.iiko.org)).fetchone()
        if not row: return "Предложение не найдено, уже обработано или устарело."
        if not confirm:
            self.db.execute("UPDATE r22_policy_proposals SET status='cancelled' WHERE id=?",(n,))
            return "Отменено."
        products=self.products()
        field="parentGroupId" if row["kind"]=="groups" else "productId"
        config=catalog_config(products,self.iiko.audit_config())
        if row["mode"]!="excluded" and any(p.get(field)==row["selector"] and (gaming_name(p.get("name")) or p["productId"] in config["gaming_catalog_ids"]) for p in products):
            self.db.execute("UPDATE r22_policy_proposals SET status='expired' WHERE id=?",(n,))
            return "Игровые позиции исключены из физического контроля. Старое предложение отменено."
        names=sorted((p["productId"],str(p.get("name",""))) for p in products if p.get(field)==row["selector"])
        if json.dumps(names,ensure_ascii=False)!=row["preview"]:
            self.db.execute("UPDATE r22_policy_proposals SET status='expired' WHERE id=?",(n,))
            return "Каталог изменился. Создай новое предложение, чтобы проверить состав."
        old=self.db.execute("SELECT mode FROM r22_policy WHERE organization_id=? AND kind=? AND selector=?",
            (self.iiko.org,row["kind"],row["selector"])).fetchone()
        self.db.execute("""INSERT INTO r22_policy(organization_id,kind,selector,mode,actor) VALUES(?,?,?,?,?)
            ON CONFLICT(organization_id,kind,selector) DO UPDATE SET mode=excluded.mode,actor=excluded.actor,
            updated_at=CURRENT_TIMESTAMP""",(self.iiko.org,row["kind"],row["selector"],row["mode"],actor))
        self.db.execute("INSERT INTO r22_policy_audit(proposal_id,actor,old_mode,new_mode) VALUES(?,?,?,?)",(n,actor,old[0] if old else None,row["mode"]))
        self.db.execute("UPDATE r22_policy_proposals SET status='approved' WHERE id=?",(n,))
        return f"Применено: {LABELS[row['mode']]}. Проверь /iiko_stock. Старые задачи сверки не удалены автоматически."

    def schedule(self,tail,actor,now):
        parts=tail.split()
        try:
            if len(parts)==2 and parts[0]=="cancel":
                day=_day(parts[1])
                self.db.execute("DELETE FROM r22_tournaments WHERE day=?",(day.isoformat(),))
                return f"Напоминания на {day} отменены."
            if len(parts)!=2 or not re.fullmatch(r"\d{2}:\d{2}",parts[1]): raise ValueError
            day=_day(parts[0])
            clock=datetime.strptime(parts[1],"%H:%M").strftime("%H:%M")
            today=now.astimezone(MSK).date()
            if not today<=day<=today+timedelta(days=120): raise ValueError
        except ValueError:
            return "Формат: /tournament_day 2026-12-03 19:00 (МСК); /tournament_day cancel 2026-12-03."
        self.db.execute("INSERT OR IGNORE INTO r22_tournaments VALUES(?,?,?)",(day.isoformat(),clock,actor))
        return f"Подтверждён турнир {day:%d.%m.%Y} в {clock} МСК. Напоминания — только в этот день."

    def schedule_list(self,now):
        rows=self.db.execute("SELECT day,start FROM r22_tournaments WHERE day>=? ORDER BY day,start LIMIT 30",(now.astimezone(MSK).date().isoformat(),)).fetchall()
        return "Подтверждённые турниры (МСК):\n"+("\n".join(f"{r['day']} {r['start']}" for r in rows) or "Нет. /tournament_day ДАТА ВРЕМЯ")

    def owner_command(self,text,actor,now=None):
        if getattr(self.iiko,"inventory",None):
            answer=self.iiko.inventory.owner_command(text,actor)
            if answer is not None:return answer
        cmd=_cmd(text)
        if cmd not in OWNER_COMMANDS: return None
        if actor!=self.s.owner_user_id: return "Доступно только владельцу."
        now=now or datetime.now(timezone.utc)
        tail=text.strip().partition(" ")[2]
        try:
            if cmd=="/stock_catalog": return self.catalog(tail)
            if cmd=="/stock_policy": return self.policy()
            if cmd=="/stock_mode": return self.preview(tail,actor)
            if cmd in {"/stock_confirm","/stock_cancel"}: return self.decide(tail,actor,cmd=="/stock_confirm")
            if cmd=="/tournament_day": return self.schedule(tail,actor,now)
            if cmd=="/tournament_days": return self.schedule_list(now)
            return self.status(now)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            # No raw file paths, payloads, or secrets in Telegram.
            return "Не удалось выполнить запрос. Проверь доступность каталога и формат параметров."
        except Exception:
            return "Данные временно недоступны. Проверь синхронизацию iiko."

    def confirmed_start(self,day):
        """Read existing schedule only; do not generate or modify tournaments.
        Cache the successful calendar for ten minutes. Unavailable data is
        never interpreted as an empty verified calendar.
        """
        row=self.db.execute("SELECT min(start) FROM r22_tournaments WHERE day=?",(day,)).fetchone()
        starts=[row[0]] if row and row[0] else []
        if os.getenv("HJOPS_JACKCLUB_ENABLED")=="true":
            tick=time.monotonic()
            if self._calendar_checked is None or tick-self._calendar_checked>=600:
                self._calendar_checked=tick
                try:
                    from .jackclub.transport import clients,history
                    read,_=clients()
                    self._calendar_snapshot=history(read)
                except Exception:
                    self._calendar_snapshot=None
            for t in self._calendar_snapshot or []:
                start=t["started_at"].astimezone(MSK)
                if start.date().isoformat()==day and t["status"] in {"IN_QUEUE","ACTIVE","INACTIVE"}:
                    starts.append(start.strftime("%H:%M"))
        return min(starts) if starts else None

    def operational_day(self,now):
        local=now.astimezone(MSK)
        day=local.date().isoformat()
        prev=(local.date()-timedelta(days=1)).isoformat()
        # Close after midnight may belong to the previous confirmed tournament.
        if local.hour<6 and self.confirmed_start(prev):
            return prev
        return day

    def status(self,now):
        day=self.operational_day(now)
        checks={r["phase"]:r for r in self.db.execute("SELECT * FROM r22_checks WHERE day=?",(day,))}
        lines=[f"Скоропорт · {day}"]
        for phase,label in PHASES.items():
            row=checks.get(phase)
            lines.append(f"{label}: "+(f"{self.staff.name(row['actor'])} — {row['body']}" if row else "нет отчёта"))
        total=Decimal(0)
        for row in self.db.execute("SELECT * FROM r22_events WHERE day=? ORDER BY created_at,update_id",(day,)):
            if row["kind"]=="buy":
                total+=Decimal(row["amount_rub"])
                lines.append(f"Закупка: {row['product']} {row['quantity']} — {row['amount_rub']} руб. ({self.staff.name(row['actor'])})")
            else:
                lines.append(f"Списание: {row['product']} {row['quantity']}; {row['reason'] or 'причина не указана'}")
        lines.append(f"Заявленные оперативные закупки: {total} руб. (не прибавлять к iiko без сверки чека/накладной).")
        return "\n".join(lines)[:3700]

    def can_report(self,day,phase,actor):
        row=self.db.execute("SELECT status FROM r14_attendance WHERE day=? AND user_id=?",(day,actor)).fetchone()
        return bool(row and (row[0]=="present" or (phase=="close" and row[0]=="left")))

    def record_check(self,day,phase,actor,body,update):
        if phase not in PHASES or not body: return False
        return self.db.execute("INSERT OR IGNORE INTO r22_checks(day,phase,actor,body,update_id) VALUES(?,?,?,?,?)",
            (day,phase,actor,clean(body,800),update)).rowcount==1

    def _record_event(self,cmd,tail,message,actor,update,day):
        parts=[p.strip() for p in tail.split("|")]
        if len(parts)!=3: return "Формат: /perish_buy молоко | 2 л | 240 или /perish_waste молоко | 0.3 л | испортилось."
        product=norm(parts[0])
        if product not in PERISHABLES:
            return "Укажи молоко, сметана, лимон или лайм."
        quantity=clean(parts[1],80)
        if not re.fullmatch(r"\d{1,6}(?:[.,]\d{1,3})?\s*(?:л|мл|кг|г|шт|уп|упак\.?|упаковок|упаковки)",quantity,re.I):
            return "Количество с единицей: 2 л, 300 мл, 1 кг, 2 шт, 1 уп."
        if Decimal(re.match(r"[\d.,]+",quantity)[0].replace(",","."))<=0:
            return "Количество должно быть положительным."
        amount=None;reason=""
        if cmd=="/perish_buy":
            if not re.fullmatch(r"\d{1,7}(?:[.,]\d{1,2})?",parts[2]):
                return "Стоимость укажи числом в рублях, например 240."
            amount=Decimal(parts[2].replace(",","."))
            if amount<=0: return "Стоимость должна быть положительной."
            amount=str(amount)
        else:
            reason=clean(parts[2],300)
            if not reason: return "Укажи причину списания."
        self.db.execute("INSERT OR IGNORE INTO r22_events(update_id,day,actor,kind,product,quantity,amount_rub,reason,photo_file_id) VALUES(?,?,?,?,?,?,?,?,?)",
            (update,day,actor,"buy" if cmd=="/perish_buy" else "waste",product,quantity,amount,reason,_photo(message)))
        return "Записано в оперативный журнал JACK. Документы iiko не создавались."

    def handle(self,update,message,chat,sender,text,now=None):
        cmd=_cmd(text)
        if cmd not in STAFF_COMMANDS or not self.staff.active(): return False
        group=message.get("chat",{}).get("type") in {"group","supergroup"} and chat in self.s.task_suggestion_chat_ids
        if not group: return False
        if not self.staff.role(sender):
            return True # only verified staff members; never fall back to AI for these commands
        if not self.store.record_update(update): return True
        now=now or datetime.now(timezone.utc)
        day=self.operational_day(now)
        tail=text.strip().partition(" ")[2]
        if cmd=="/perish_check":
            phase,sep,body=tail.partition("|")
            phase=phase.strip().casefold();body=clean(body,800)
            if not sep or phase not in PHASES or not body:
                answer="Формат: /perish_check open | что есть и что докупить; pre | готовность; close | остатки и списания."
            elif not self.confirmed_start(day):
                answer="На эту дату нет подтверждённого турнира. Закупки и списания можно записывать отдельно."
            elif not self.can_report(day,phase,sender):
                answer="Сначала подтверди фактический выход на смену в STAFF."
            elif not self.record_check(day,phase,sender,body,update):
                answer="Этап уже подтверждён коллегой. Второй отчёт не нужен; закупки и списания записывай отдельно."
            else:
                answer="Принято, этап закрыт для всей смены."
        elif cmd=="/perish_status": answer=self.status(now)
        else: answer=self._record_event(cmd,tail,message,sender,update,day)
        self.staff.queue(f"group:perish:response:{update}",chat,answer,reply=message.get("message_id"))
        return True

    def callback(self,update,callback):
        data=callback.get("data")
        if not isinstance(data,str) or not data.startswith("r22:"): return False
        src=callback.get("from") or {}
        msg=callback.get("message") or {}
        chat=msg.get("chat") or {}
        uid=src.get("id");cid=chat.get("id")
        match=re.fullmatch(r"r22:(open|pre|close):(ok|buy|waste|report):(\d{4}-\d{2}-\d{2})",data)
        if (not self.staff.active() or not self.s.sending_enabled or not match or src.get("is_bot")
            or type(uid) is not int or not self.staff.role(uid) or chat.get("type") not in {"group","supergroup"}
            or cid not in self.s.task_suggestion_chat_ids or not self.staff.anchor(callback,data)):
            return True
        phase,action,day=match.groups()
        now=datetime.now(timezone.utc)
        if day!=self.operational_day(now) or not self.db.execute("SELECT 1 FROM r22_tournaments WHERE day=?",(day,)).fetchone():
            return True
        if not self.store.record_update(update): return True
        if action=="ok" and phase!="close":
            # A verified person must have confirmed attendance on the relevant day.
            if not self.can_report(day,phase,uid): return True
            body="Проверены молоко, сметана, лимон и лайм: в наличии, пригодны."
            ok=self.record_check(day,phase,uid,body,update)
            answer="Принято, этап закрыт для всей смены." if ok else "Этап уже подтверждён коллегой."
        elif action=="buy":
            answer="Для покупки: /perish_buy молоко | 2 л | 240. Можно добавить фото чека с этой подписью. После проверки: /perish_check "+phase+" | что есть и что нужно докупить."
        elif action=="waste":
            answer="Для списания: /perish_waste молоко | 300 мл | испортилось. По окончании: /perish_check close | фактические остатки."
        else:
            answer=f"/perish_check {phase} | фактические остатки, недостающее и списания"
        self.staff.queue(f"group:perish:callback:{update}",cid,answer,reply=msg.get("message_id"))
        return True

    def remind_phase(self,day,phase,users,chat):
        if self.db.execute("SELECT 1 FROM r22_checks WHERE day=? AND phase=?",(day,phase)).fetchone():
            return
        missing=sorted(u for u in users if not self.db.execute(
            "SELECT 1 FROM r22_reminders WHERE day=? AND phase=? AND user_id=?",(day,phase,u)).fetchone())
        if not missing: return
        label={"open":"Проверь наличие и свежесть перед турниром.",
               "pre":"Проверь, докупили ли недостающее и всё ли готово к турниру.",
               "close":"Укажи фактические остатки и списания при закрытии смены."}[phase]
        products="Сметана • лимон • лайм." if phase=="close" else "Молоко • сметана • лимон • лайм."
        text=", ".join(self.staff.mention(u) for u in missing)+", "+esc(label)+"\n"+products+"\nДостаточно одного отчёта на смену."
        buttons=[]
        if phase!="close": buttons.append([{"text":"✅ Всё в наличии","callback_data":f"r22:{phase}:ok:{day}"}])
        buttons.append([{"text":"🛒 Докупить","callback_data":f"r22:{phase}:buy:{day}"},
                        {"text":"🗑 Списать","callback_data":f"r22:{phase}:waste:{day}"}])
        buttons.append([{"text":"📋 Отчёт","callback_data":f"r22:{phase}:report:{day}"}])
        key=hashlib.sha256(",".join(map(str,missing)).encode()).hexdigest()[:12]
        oid=self.staff.queue(f"group:perish:{day}:{phase}:{key}",chat,text,{"inline_keyboard":buttons},raw=True)
        if oid:
            self.db.executemany("INSERT OR IGNORE INTO r22_reminders VALUES(?,?,?)",((day,phase,u) for u in missing))

    def tick(self,now=None):
        if not self.staff.active() or not self.s.sending_enabled: return
        now=now or datetime.now(timezone.utc)
        local=now.astimezone(MSK);day=self.operational_day(now)
        with self.db:
            clock=self.confirmed_start(day)
            if not clock: return
            start=datetime.fromisoformat(day+"T"+clock).replace(tzinfo=MSK)
            chat=min(self.s.task_suggestion_chat_ids)
            attendance={r["user_id"]:r["status"] for r in self.db.execute("SELECT user_id,status FROM r14_attendance WHERE day=?",(day,))}
            team=set(self.staff.team().values())
            if local.date().isoformat()!=day:
                # The R1.4 register writes a departure after midnight under
                # the new calendar day. Apply only that explicit departure to
                # the previous tournament, not a new-day arrival or ETA.
                for uid,status in self.db.execute("SELECT user_id,status FROM r14_attendance WHERE day=?",(local.date().isoformat(),)):
                    if uid in team and status=="left" and attendance.get(uid)=="present":
                        attendance[uid]="left"
            present={u for u in team if attendance.get(u)=="present"}
            # Before start: no schedule guesses, no attendance guesses.
            if local.date().isoformat()==day and 14<=local.hour and local<=start+timedelta(hours=2):
                if present:
                    self.remind_phase(day,"open",present,chat)
                    # Do not send duplicate opening/pre-start messages in the same tick.
                    open_checked=self.db.execute("SELECT 1 FROM r22_checks WHERE day=? AND phase='open'",(day,)).fetchone()
                    if open_checked and start-timedelta(hours=2)<=local<=start:
                        self.remind_phase(day,"pre",present,chat)
                elif local.hour>=15 and local<=start and not any(s=="late" for s in attendance.values()):
                    self.staff.queue(f"group:perish:unknown:{day}",chat,"Кто сейчас на смене? Нужно проверить молоко, сметану, лимон и лайм перед турниром.")
            # At explicit end of shift, not guessed clock time. Include the
            # confirmed team if a closing report arrived before attendance flips.
            # /shift close for all known on-duty employees or last departure;
            # one person's early departure must not trigger the team close.
            closed={r[0] for r in self.db.execute("SELECT DISTINCT sender_user_id FROM shift_reports WHERE shift_date IN (?,?) AND phase='close' AND source_chat_id=? AND created_at>=? AND created_at<?",
                (day,local.date().isoformat(),chat,start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                 (start+timedelta(hours=16)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"))) if r[0] in team}
            left={u for u in team if attendance.get(u)=="left"}
            if local>=start and ((present and present<=closed) or (not present and (closed or left))):
                self.remind_phase(day,"close",present or (closed|left),chat)
