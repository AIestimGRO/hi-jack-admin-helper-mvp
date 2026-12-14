"""Typed capabilities for goal-driven JACK. No shell, SQL, arbitrary URLs or
Telegram command interpreter is exposed to the model. Writes require runtime
approval and return a concrete domain receipt or a waiting dependency."""
from dataclasses import dataclass
from datetime import date,datetime,timedelta,timezone
import json
import re
import os
import time
import hashlib
from .multichat import observation_text
from .owner_control import permitted_chats,fingerprint
from .jackclub.engine import MSK

class ToolBlocked(ValueError): pass
class UncertainWrite(RuntimeError): pass

def safe_text(v,limit):
    return isinstance(v,str) and 0<len(v.strip())<=limit and observation_text(v)==v and all(ord(c)>=32 or c in "\n\t" for c in v)

@dataclass(frozen=True)
class Field:
    kind:str
    limit:int=0
    choices:tuple=()
    optional:bool=False
    def validate(self,value):
        if self.kind=="text": return safe_text(value,self.limit)
        if self.kind=="document_plan":
            from .agent_documents import parse_plan
            try: parse_plan(value);return True
            except ToolBlocked:return False
        if self.kind=="int": return type(value) is int and 0<value<=self.limit
        if self.kind=="nonnegative": return type(value) is int and 0<=value<=self.limit
        if self.kind=="bool": return type(value) is bool
        if self.kind=="enum": return isinstance(value,str) and value in self.choices
        if self.kind=="date":
            try: return isinstance(value,str) and date.fromisoformat(value).isoformat()==value
            except ValueError: return False
        return False
    def schema(self):
        if self.kind in ("int","nonnegative"): return {"type":"integer","minimum":1 if self.kind=="int" else 0,"maximum":self.limit}
        if self.kind=="bool": return {"type":"boolean"}
        if self.kind=="enum": return {"type":"string","enum":list(self.choices)}
        if self.kind=="date": return {"type":"string","format":"date"}
        return {"type":"string","maxLength":self.limit}

@dataclass(frozen=True)
class Tool:
    name:str
    description:str
    effect:str
    fields:dict
    handler:str
    def schema(self):
        return {"name":self.name,"description":self.description,"effect":self.effect,
                "parameters":{"type":"object","properties":{k:f.schema() for k,f in self.fields.items()},
                "required":[k for k,f in self.fields.items() if not f.optional],"additionalProperties":False}}
    def validate(self,args):
        if not isinstance(args,dict) or not set(args)<=self.fields.keys(): raise ToolBlocked("Некорректные поля инструмента")
        if any((k not in args and not f.optional) or (k in args and not f.validate(args[k])) for k,f in self.fields.items()):
            raise ToolBlocked("Неполные или некорректные параметры инструмента")
        return args

T=lambda n,optional=False:Field("text",n,optional=optional)
I=lambda n=2**31-1,optional=False:Field("int",n,optional=optional)
E=lambda *v:Field("enum",choices=v)
D=Field("date")
TOOLS=(
 Tool("health","Локальное состояние служб и очередей; не проверяет доступность провайдера","read",{},"health"),
 Tool("tasks","Открытые поручения: ID, статус, исполнитель, срок, краткое содержание","read",{},"tasks"),
 Tool("staff","Список сотрудников и подтверждённое состояние смены","read",{},"staff"),
 Tool("knowledge","Поиск утверждённых правил клуба по ключевым словам","read",{"query":T(150)},"knowledge"),
 Tool("chats","Разрешённые внутренние чаты с ролями и ID. Данные комментариев по умолчанию отключены","read",{},"chats"),
 Tool("chat_history","Последние сохранённые сообщения конкретного разрешённого чата, не полный Telegram архив","read",{"chat":T(24),"limit":I(20,True)},"chat_history"),
 Tool("iiko_summary","Сводка iiko с отметками полноты и свежести, склад, закупочные цены или проводки; не чистая прибыль","read",{"kind":E("daily","stock","stock_raw","prices","finance"),"query":T(150,True)},"iiko_summary"),
 Tool("inventory_observations","Последние утверждённые физические пересчёты и условный ориентир по снимкам iiko; не текущий фактический остаток и не основание для автоматической закупки","read",{"query":T(150,True)},"inventory_observations"),
 Tool("inventory_review","Показывает последние pending/unresolved физические пересчёты: отчёт, задача, время, позиции, причина и fingerprint. Не утверждает и не отклоняет. Можно указать report_id или limit 1–10.","read",{"report_id":I(2**53-1,True),"limit":I(10,True)},"inventory_review"),
 Tool("inventory_approve","Принять конкретный pending физический пересчёт во внутренний ledger наблюдений. Требует свежий fingerprint из inventory_review; перед записью повторно проверяются возраст, SKU, склад, единица и исходный снимок. Только после отдельного подтверждения владельца. iiko не изменяет.","write",{"report_id":I(2**53-1),"fingerprint":T(64)},"inventory_approve"),
 Tool("inventory_cancel","Отклонить конкретный pending/unresolved физический пересчёт, сохранив исходный отчёт. Требует свежий fingerprint из inventory_review и отдельное подтверждение владельца. iiko не изменяет.","write",{"report_id":I(2**53-1),"fingerprint":T(64)},"inventory_cancel"),
 Tool("supply_plan","Детерминированный прогноз пополнения по проверенным снимкам iiko, покрытию продаж, подтверждённым поставщикам и календарю турниров. Используй для вопросов «что заказать/докупить». Показывает только обоснованные suggested_qty; неизвестный остаток, неполное покрытие, неподтверждённый поставщик, единицы или цена остаются причиной проверки. Только планирование: не создаёт заказ, не отправляет поставщику и не оплачивает.","read",{"query":T(150,True)},"supply_plan"),
 Tool("supply_draft","Сформировать детерминированный XLSX-черновик из точного успешного supply_plan этой же миссии. Передай source_step из prior_steps; источник должен быть не старше 15 минут. Включает только рассчитанные количества с подтверждённым поставщиком; блокировки отдельно. Только локальный файл, не заказ, не отправка поставщику и не оплата.","local",{"source_step":I(2**53-1)},"supply_draft"),
 Tool("supply_draft_send","Отправить подготовленный XLSX-черновик только владельцу в личный Telegram. chat всегда owner; отдельное подтверждение обязательно. Никогда не отправляет поставщику.","write",{"artifact_id":I(2**53-1),"sha":T(64),"chat":E("owner"),"caption":T(800)},"supply_draft_send"),
 Tool("sales_period","Детерминированные агрегаты продаж iiko за период, конец исключён; при неполном покрытии только частичные данные","read",{"start":D,"end":D},"sales_period"),
 Tool("jackside_summary","Агрегаты покупок и погашений JC, не подтверждение фактической выдачи","read",{},"jackside_summary"),
 Tool("tournaments","Турниры Mini App за период по фактической дате МСК, конец исключён","read",{"start":D,"end":D,"title":T(64,True)},"tournaments"),
 Tool("tournament_details","Точные правила, особенности и параметры турнира Mini App по ID","read",{"id":I()},"tournament_details"),
 Tool("rating_period","Топ рейтинга Mini App за период; явно выбери учётный месяц или фактическую дату","read",{"start":D,"end":D,"basis":E("actual_date","rating_month")},"rating_period"),
 Tool("rating_jobs","Локальные операции расчёта рейтинга, не статус публикации Mini App; без личных данных игроков","read",{},"rating_jobs"),
 Tool("rating_issues","Проверенный архив рейтинга: вопросы, полный подсчёт игровых позиций проблемного игрока в affected_player_evidence (Entry, Re-entry, Add-on, баунти, Finishgame), и условные варианты при повторном Entry. Сначала используй эти факты, не спрашивай владельца о количестве уже доступных позиций. Условные варианты не являются принятыми исправлениями. player_ref привязан к версии отчёта; при продолжении используй report_message_id; [[P1]] раскрывается локально только владельцу. Без записи","read",{"tournament_id":I(),"report_message_id":I(2**53-1,True)},"rating_issues"),
 Tool("rating_identity_lookup","Поиск точного имени или ника, явно названного владельцем, среди игроков конкретной версии отчёта и активных профилей сохранённого roster. Возвращает только локальный player_ref Pn (уже учтённый) или Rn (отдельный зарегистрированный), место при наличии; при неоднозначности не угадывает. Без записи.", "read",{"tournament_id":I(),"revision":I(),"name":T(100)},"rating_identity_lookup"),
 Tool("rating_resolution_preview","Локальный проверяемый пересчёт по точным разъяснениям владельца, без записи. selections: JSON массива объектов {kind,issues:[номера]} из rating_issues; kind repeat_entry (реальный повторный вход), duplicate_entry (технический дубль), unlinked_participant (явно подтверждённый отдельный игрок учитывается в банке и местах, не импортируется), link_missing_order (один missing_card issue, дополнительное поле player_ref из rating_identity_lookup либо явно выбранное место из rating_issues). Для link_missing_order поле entry_treatment необязательно: repeat_entry или duplicate_entry только если владелец явно классифицировал второй Entry. Не считать отсутствие карты отсутствием профиля, не угадывай решения владельца. Возвращает точный хеш и остаточные вопросы.","read",{"tournament_id":I(),"revision":I(),"selections":T(2200)},"rating_resolution_preview"),
 Tool("rating_resolution_apply","Применить только точный предварительный расчёт rating_resolution_preview этой миссии к локальной операции. После единственного подтверждения владельца запускает локальный пересчёт или выбор независимых правил; ничего не публикует и не создаёт пользователей.","write",{"preview_step":I(2**53-1)},"rating_resolution_apply"),
 Tool("schedule_preview","Подготовить параметры будущего турнира по проверенному аналогу. Не создаёт турнир. Опциональные изменения задаются только явно согласованными параметрами; время по умолчанию 19:10 в будни, 19:00 в выходные","read",{"day":D,"title":T(64),"clock":T(5,True),"max_participants":I(500,True),"max_waitlist":Field("nonnegative",500,optional=True),"buy_in":Field("nonnegative",10000000,optional=True),"registerable":Field("bool",optional=True),"location":T(128,True),"rating_month":Field("date",optional=True)},"schedule_preview"),
 Tool("tournament_create","Создать турнир в production по точному подготовленному preview_step этой же миссии. Только после подтверждения владельцем, отдельного разрешения API и живого диспетчера. Проверяет ID, параметры, синхронизацию с партнёром и квитанцию брокера","write",{"preview_step":I(2**53-1)},"tournament_create"),
 Tool("task_create","Создать поручение на сотрудника или смену. Подтверждение владельца сразу утверждает поручение, без дополнительного сотрудника","write",{"assignee":T(40),"summary":T(350)},"task_create"),
 Tool("task_snapshot","Точная карточка одного поручения, история, состояние и отпечаток для согласования закрытия; включая закрытые","read",{"task_id":I()},"task_snapshot"),
 Tool("task_resolve","Закрыть конкретное поручение как выполненное либо отменённое по явному решению владельца. Сначала task_snapshot; fingerprint из свежей карточки. Отмена не означает выполнение. Требуется отдельное подтверждение","write",{"task_id":I(),"fingerprint":T(64),"outcome":E("completed","cancelled"),"reason":T(350)},"task_resolve"),
 Tool("task_resolve_group","Одним согласованием закрыть связанные задачи с индивидуальными итогами. decisions — JSON массива 2–5 объектов task_id,fingerprint,outcome,reason из свежих task_snapshot. Все переходы атомарны; не отмечай отменённое выполненным","write",{"decisions":T(1700)},"task_resolve_group"),
 Tool("knowledge_entry","Точное утверждённое правило по ключу и отпечаток текущего состояния; отсутствие правила тоже фиксируется","read",{"key":T(45)},"knowledge_entry"),
 Tool("knowledge_save","Сохранить или изменить постоянное правило только по явной просьбе владельца, после knowledge_entry и отдельного подтверждения. Не хранить разовые события как нормативы и не менять полномочия","write",{"key":T(45),"fingerprint":T(64),"value":T(1500)},"knowledge_save"),
 Tool("rating_abandon_local","Отменить только предварительную локальную операцию рейтинга в состоянии tables, revision 0; не изменяет Mini App, не подтверждает правильность рейтинга. Требуется отдельное решение владельца и отпечаток из rating_jobs","write",{"job_id":I(),"fingerprint":T(64),"reason":T(350)},"rating_abandon_local"),
 Tool("review_rating","Проверить публикацию результатов завершённого турнира за конкретную дату МСК, список кандидатов при неоднозначности и состояние локального расчёта. Не запускает расчёт","read",{"day":D},"review_rating"),
 Tool("rating_prepare","Запустить штатную подготовку расчёта одного завершённого турнира после свежей проверки отсутствия публикации и незакрытых операций. Не импортирует рейтинг; достаточно решения владельца, проверки данных обязательны","write",{"day":D,"tournament_id":I(),"fingerprint":T(64)},"rating_prepare"),
 Tool("rating_publication","Текущая публикация рейтинга конкретного турнира в Mini App: агрегированные признаки расчёта, без данных игроков; не проверка правильности очков","read",{"tournament_id":I()},"rating_publication"),
 Tool("rating_start","Запустить штатный процесс расчёта завершённого турнира. Требуется проверка исходных данных и точное решение владельца, сотрудник не обязателен","write",{"tournament_id":I()},"rating_start"),
 Tool("rating_recheck","Запустить штатную перепроверку правил существующего расчёта. Старые согласования сбрасываются только в штатном процессе","write",{"tournament_id":I()},"rating_recheck"),
 Tool("staff_checklist_message","Подготовить сообщение сотруднику в единственный разрешённый STAFF из утверждённого чек-листа, расписания и открытых поручений; только чтение","read",{"employee":E("ilya","artem"),"day":D},"staff_checklist_message"),
 Tool("shift_checklist","Утверждённый шаблон чек-листа смены; не придумывай пункты при его отсутствии","read",{},"shift_checklist"),
 Tool("send_chat","Отправить точный согласованный текст в разрешённый внутренний чат. Для ответа укажи ID исходного сообщения. Не отправляет в публичный канал или комментарии","write",{"chat":T(24),"text":T(1200),"reply_to":I(2**53-1,True)},"send_chat"),
 Tool("attachment_list","Последние временные вложения владельца (ID, имя, тип, хеш). Используй только относящиеся к цели","read",{},"attachment_list"),
 Tool("attachment_read","Чтение текста/таблиц документа по ID и фрагменту (начиная с 1); указывает ограничения и доступные сканы","read",{"source_id":I(2**53-1),"chunk":I(20,True)},"attachment_read"),
 Tool("attachment_visual","Анализ фото, выборочных кадров видео или скана PDF по ID и вопросу; не распознаёт личность и не анализирует звук видео","read",{"source_id":I(2**53-1),"question":T(800),"page":I(80,True)},"attachment_visual"),
 Tool("artifact_render","Сформировать локальный документ из результатов текущей миссии. plan — JSON title, sections [{heading,paragraphs}], tables [{name,rows}]. Не отправляет файл; возвращает ID и SHA256","local",{"format":E("docx","pdf","xlsx","pptx","csv","tsv","txt","md","json"),"name":T(60),"plan":Field("document_plan",24000)},"artifact_render"),
 Tool("artifact_send","Отправить подготовленный в этой миссии документ владельцу (chat=owner) или разрешённому внутреннему чату. Укажи точный ID, SHA256 и подпись; отдельное согласование","write",{"artifact_id":I(2**53-1),"sha":T(64),"chat":T(24),"caption":T(800)},"artifact_send"),
 Tool("skill_list","Найти ранее утверждённые составные навыки владельца, их версии и входные параметры","read",{},"skill_list"),
 Tool("skill_create","Создать повторно используемый навык из 1–4 разрешённых чтений. definition: JSON списка объектов tool,args. Для переменного аргумента задай объект input,example; пример должен соответствовать типу поля. Не допускает запись, рекурсию, shell или расширение прав. Подтверждение обязательно","write",{"name":T(40),"description":T(300),"definition":T(2200)},"skill_create"),
 Tool("skill_run","Исполнить сохранённую версию навыка по ID и JSON объекту inputs; только чтение, результаты отдельных шагов","read",{"skill_id":I(2**53-1),"inputs":T(1000)},"skill_run"),
 Tool("development_proposal","Сформировать ТЗ на недостающий инструмент и зарегистрировать предложение в существующем изолированном контуре разработки (если включён). Не публикует и не устанавливает код","write",{"specification":T(3000)},"development_proposal"),
)
REGISTRY={t.name:t for t in TOOLS}
assert len(REGISTRY)==len(TOOLS)

def schemas():
    return [t.schema() for t in TOOLS]

def bounded(value,n=6500):
    """Tool outputs are untrusted evidence. Strip obvious secrets, limit size
    without silently treating truncated lists as complete."""
    if isinstance(value,str): return observation_text(value) if len(value)<=2000 else observation_text(value[:2000])+"\n[обрезано]"
    if isinstance(value,dict): return {str(k):bounded(v) for k,v in value.items()}
    if isinstance(value,list): return [bounded(v) for v in value[:60]]
    if value is None or type(value) in (int,float,bool): return value
    return observation_text(str(value))

def result(data,*,state="done"):
    value=bounded(data)
    if len(json.dumps(value,ensure_ascii=False))>18000: raise ToolBlocked("Слишком большой результат; сузь запрос")
    return {"state":state,"data":value}

def period(args,max_days=93):
    a,z=date.fromisoformat(args["start"]),date.fromisoformat(args["end"])
    if not 0<(z-a).days<=max_days: raise ToolBlocked("Некорректный диапазон дат")
    return a,z

class DomainTools:
    def __init__(self,settings,store):
        self.s,self.store,self.db=settings,store,store.conn
        self._agent=None
    def domain(self):
        # The worker does not poll Telegram or initialize a remote model client.
        # Instantiate existing deterministic services only when a tool needs them.
        if self._agent is None:
            from types import SimpleNamespace
            from .ai import RuleAnalyzer
            from .manager import Manager
            from .staff_v14 import StaffDesk
            from .iiko_bridge import IikoDesk
            from .jackside import JacksideDesk
            from .jackclub.desk import ClubDesk
            from .developer import DeveloperDesk
            manager=Manager(self.s,self.store)
            self._agent=SimpleNamespace(staff_v14=StaffDesk(self.s,self.store,manager,RuleAnalyzer()),
                iiko=IikoDesk(self.s,self.store),jackside=JacksideDesk(self.s,self.store),
                jackclub=ClubDesk(self.s,self.store,RuleAnalyzer()),developer=DeveloperDesk(self.s,self.store))
            self.db.commit()
        return self._agent
    def read_client(self):
        from .jackclub.desk import config
        from .jackclub.transport import clients
        if not config(self.s): raise ToolBlocked("Mini App не подключён")
        read,_=clients()
        return read
    def chat(self,value):
        if not isinstance(value,str) or not re.fullmatch(r"-[1-9]\d{0,17}",value): raise ToolBlocked("Нужен ID из списка чатов")
        c=int(value)
        if c not in permitted_chats(self.s): raise ToolBlocked("Чат не разрешён")
        return c
    def invoke(self,name,args,step):
        tool=REGISTRY.get(name)
        if not tool: raise ToolBlocked("Неизвестный инструмент")
        tool.validate(args)
        if step["actor"]!=self.s.owner_user_id or not self.s.sending_enabled: raise ToolBlocked("Нет полномочий")
        from .agent_models import write_allowed
        if tool.effect=="write" and not write_allowed(name):raise ToolBlocked("Запись в агентном ядре выключена")
        return getattr(self,tool.handler)(args,step)
    def health(self,a,s):
        from .foundation_health import snapshot
        return result(snapshot(self.db))
    def tasks(self,a,s):
        from .operational_context import is_test_source, deadline_evidence, local_now
        now=local_now()
        desk=self.domain().staff_v14
        rows=self.db.execute("""SELECT w.id,w.summary,w.status,w.source_text,w.created_at,
            w.source_chat_id,w.source_message_id,t.assignee,t.due_at_utc,t.reported_at,t.report
            FROM work_items w LEFT JOIN task_details t ON w.id=t.item_id
            WHERE w.status IN ('pending','approved') ORDER BY w.id DESC""")
        items=[];excluded=0;truncated=False
        for row in rows:
            if is_test_source(row["source_text"]):
                excluded+=1
                continue
            if len(items)>=40:
                truncated=True
                continue
            item=dict(row)
            item["source_text"]=item["source_text"][:600]
            item["summary"]=item["summary"][:350]
            item["report"]=(item["report"] or "")[:350]
            item["deadline"]=deadline_evidence(row["due_at_utc"],row["source_text"],row["created_at"],now)
            native=desk.task(row["id"])
            if native:
                item.update({"operational_status":desk.status(native),
                             "issue":(native["issue"] or "")[:350],
                             "accepted_at":native["accepted_at"],
                             "request_due":native["request_due"]})
            else:
                item["operational_status"]="legacy_task"
            item["recent_history"]=[{"action":h["action"],"detail":(h["detail"] or "")[:220],
                                     "created_at":h["created_at"]} for h in self.db.execute(
                "SELECT action,detail,created_at FROM task_history WHERE item_id=? ORDER BY id DESC LIMIT 4",
                (row["id"],))]
            from .group_workflows import amendments
            item["approved_amendments"]=amendments(self.db,row["id"])
            item["history_coverage"]="latest_four_events_only"
            # Stay under the existing tool size ceiling, mark incomplete results.
            if len(json.dumps(bounded(items+[item]),ensure_ascii=False))>15000:
                truncated=True
                continue
            items.append(item)
        return result({"items":items,"truncated":truncated,"excluded_explicit_tests":excluded,
                       "as_of_moscow":now.isoformat(),
                       "coverage":"local_open_tasks_only; closure outside task workflow not verified"})
    def staff(self,a,s):
        from .operational_context import attendance_evidence, local_now
        d=self.domain().staff_v14
        if not d.active(): raise ToolBlocked("Управление персоналом отключено")
        now=local_now()
        status=d.attendance(now)
        return result({"employees":[{"id":u,"name":d.name(u),
                       **attendance_evidence(status.get(u,("",None))[0],now),
                       "eta":status.get(u,("",None))[1]} for u in d.team().values()],
                       "shift":d.shift_text(now),
                       "coverage":"employee confirmations, not physical attendance verification"})
    def knowledge(self,a,s):
        terms=a["query"].casefold().split()
        rows=[{"key":r[0],"value":r[1][:1200]} for r in self.db.execute("SELECT key,value FROM knowledge ORDER BY key") if all(t in (r[0]+" "+r[1]).casefold() for t in terms)]
        return result({"items":rows[:10],"truncated":len(rows)>10})
    def chats(self,a,s):
        return result([{"id":str(c),"role":self.s.source_role(c,"supergroup")} for c in sorted(permitted_chats(self.s))])
    def chat_history(self,a,s):
        c=self.chat(a["chat"])
        rows=self.db.execute("SELECT message_id,sender_id,body,first_seen FROM observations WHERE chat_id=? ORDER BY message_id DESC LIMIT ?",(c,a.get("limit",12))).fetchall()
        from .operational_context import is_test_source
        return result({"chat":str(c),"coverage":"saved_messages_only",
                       "excluded_explicit_tests":sum(is_test_source(r["body"]) for r in rows),
                       "messages":[dict(r) for r in reversed(rows) if not is_test_source(r["body"])]})
    def iiko_summary(self,a,s):
        desk=self.domain().iiko
        if not desk.enabled: raise ToolBlocked("iiko отключена")
        from .iiko_analytics import open_readonly,report
        from contextlib import closing
        with closing(open_readonly(desk.path)) as db:
            if a["kind"]=="daily": text=desk.daily_report(db,datetime.now(MSK).date(),desk.audit_config())
            else: text=report(db,desk.org,datetime.now(MSK).date(),a["kind"],desk.audit_config(),a.get("query",""))
        return result({"source":"iiko cache","report":text})
    def inventory_observations(self,a,s):
        return result({"text":self.domain().iiko.inventory.status(a.get("query","")),"purchase_authorized":False})
    def inventory_review(self,a,s):
        d=self.domain().iiko
        if not d.enabled:raise ToolBlocked("iiko отключена")
        return result(d.inventory.pending_reports(a.get("report_id"),a.get("limit",5)))
    def inventory_approve(self,a,s):
        d=self.domain().iiko
        if not d.enabled or s["actor"]!=self.s.owner_user_id:raise ToolBlocked("Нет полномочий")
        row=self.db.execute("SELECT * FROM physical_inventory_reports WHERE id=? AND organization_id=? AND status='pending'",
                            (a["report_id"],d.org)).fetchone()
        from .inventory_ledger import report_fingerprint
        if not row or report_fingerprint(row)!=a["fingerprint"]:
            raise ToolBlocked("Отчёт изменился, устарел или не ожидает подтверждения. Сначала заново проверь inventory_review.")
        with self.db:
            message=d.inventory.owner_command(f"/inventory_confirm {a['report_id']}",s["actor"])
            updated=self.db.execute("SELECT status FROM physical_inventory_reports WHERE id=? AND organization_id=?",
                                    (a["report_id"],d.org)).fetchone()
        if not updated or updated["status"]!="approved":
            raise ToolBlocked(message or "Пересчёт не принят; внутренний ledger не изменён.")
        return result({"report_id":a["report_id"],"status":"approved",
            "positions_count":len(json.loads(row["rows_json"])),"message":message,
            "ledger_only":True,"iiko_changed":False})
    def inventory_cancel(self,a,s):
        d=self.domain().iiko
        if not d.enabled or s["actor"]!=self.s.owner_user_id:raise ToolBlocked("Нет полномочий")
        row=self.db.execute("SELECT * FROM physical_inventory_reports WHERE id=? AND organization_id=? AND status IN ('pending','unresolved')",
                            (a["report_id"],d.org)).fetchone()
        from .inventory_ledger import report_fingerprint
        if not row or report_fingerprint(row)!=a["fingerprint"]:
            raise ToolBlocked("Отчёт изменился или уже обработан. Сначала заново проверь inventory_review.")
        with self.db:
            message=d.inventory.owner_command(f"/inventory_cancel {a['report_id']}",s["actor"])
            updated=self.db.execute("SELECT status FROM physical_inventory_reports WHERE id=? AND organization_id=?",
                                    (a["report_id"],d.org)).fetchone()
        if not updated or updated["status"]!="cancelled":
            raise ToolBlocked(message or "Пересчёт не отклонён.")
        return result({"report_id":a["report_id"],"status":"cancelled",
            "message":message,"source_preserved":True,"ledger_only":True,"iiko_changed":False})
    def supply_plan(self,a,s):
        """Reuse the already-tested JACK CONTROL forecast; no supplier write path."""
        from datetime import datetime,timedelta
        from .control_supply import read_stock_snapshot,build_supply_forecast
        from .iiko import MSK
        d=self.domain().iiko
        if not d.enabled: raise ToolBlocked("iiko отключена")
        today=datetime.now(MSK).date()
        stock=read_stock_snapshot(d)
        if stock is None: raise ToolBlocked("Нет снимка iiko")
        calendar=None
        try:
            response=self.tournaments({"start":str(today-timedelta(days=30)),
                                       "end":str(today+timedelta(days=15))},s)
            calendar=response.get("data") if isinstance(response,dict) and response.get("state")=="done" else None
        except Exception:
            # Tournament calendar is optional; the forecast remains an explicit
            # non-calendar baseline when the Mini App read is unavailable.
            calendar=None
        data=build_supply_forecast(d,stock,calendar,today)
        query=(a.get("query") or "").strip().casefold()
        forecast=data.get("forecast",[])
        baskets=data.get("baskets",[])
        supplier_directory=data.get("suppliers",{})
        def supplier_match(code):
            details=supplier_directory.get(code,{}) if isinstance(supplier_directory,dict) else {}
            return query in str(code or "").casefold() or query in str(details.get("name","")).casefold()
        if query:
            forecast=[x for x in forecast if query in str(x.get("name","")).casefold()
                      or query in str(x.get("category","")).casefold()
                      or supplier_match(x.get("supplier"))]
            matched_ids={x.get("product_id") for x in forecast}
            baskets=[b for b in baskets if query in str(b.get("name","")).casefold()
                     or supplier_match(b.get("supplier"))
                     or any(x.get("product_id") in matched_ids
                            or query in str(x.get("name","")).casefold()
                            or query in str(x.get("category","")).casefold()
                            for x in b.get("lines",[]))]
        if query:
            recommended=[x for x in forecast if x.get("suggested_qty")]
            blocked=[x for x in forecast if not x.get("suggested_qty") and x.get("reasons")]
            recommended.sort(key=lambda x:(-(x.get("suggested_qty") or 0),str(x.get("name","")).casefold()))
            blocked.sort(key=lambda x:(len(x.get("reasons",[])),str(x.get("name","")).casefold()))
        else:
            recommended=[x for x in forecast if x.get("suggested_qty")]
            blocked=[x for x in forecast if not x.get("suggested_qty") and x.get("reasons")]
            recommended.sort(key=lambda x:(-(x.get("suggested_qty") or 0),str(x.get("name","")).casefold()))
            blocked.sort(key=lambda x:(len(x.get("reasons",[])),str(x.get("name","")).casefold()))
        shown=[("recommended",x) for x in recommended[:20]]+[("blocked",x) for x in blocked[:20]]
        fields=("product_id","name","category","unit","balance","sales","daily_rate",
                "tournament_rate","other_day_rate","days_left","target","target_days",
                "minimum","suggested_qty","supplier","historical_unit_price","price_date","reasons")
        items=[{"planning_status":kind,**{k:x.get(k) for k in fields if k in x}} for kind,x in shown]
        basket_fields=("supplier","name","status","units","estimated_total","minimum_rub",
                       "known_frozen_units","approx_free_space","reasons")
        basket_rows=[]
        for b in baskets:
            row={k:b.get(k) for k in basket_fields if k in b}
            row["lines"]=[{k:x.get(k) for k in fields if k in x} for x in b.get("lines",[])[:20]]
            row["lines_truncated"]=len(b.get("lines",[]))>20
            basket_rows.append(row)
        supplier_policy=data.get("suppliers",{})
        safe_suppliers={key:{k:v[k] for k in ("name","expected_delivery_days","minimum_rub",
            "indicative_minimum_range_rub","minimum_total_units","line_multiple",
            "approximate_freezer_capacity_units") if k in v}
            for key,v in supplier_policy.items() if isinstance(v,dict)}
        return result({"date":str(today),"stock_at":data.get("stock_at"),
            "catalog_at":data.get("catalog_at"),"stock_coverage":data.get("stock_coverage"),
            "coverage":data.get("coverage"),"horizon_days":data.get("horizon_days"),
            "calendar_available":data.get("calendar_available",False),
            "method":data.get("method"),"items":items,"items_total":len(forecast),
            "items_truncated":len(recommended)>20 or len(blocked)>20,"baskets":basket_rows,
            "suppliers":safe_suppliers,"supplier_policy_configured":bool(safe_suppliers),
            "supplier_routing_configured":any(x.get("supplier") for x in forecast),
            "off_ledger_items":data.get("off_ledger_items",{}),
            "mode":"planning_only","order_submission":False,"notice":data.get("notice"),
            "coverage_warning":"Смотри coverage и reasons; отсутствие строки не означает нулевой остаток."})
    def supply_draft(self,a,s):
        """Create a deterministic XLSX from the exact successful plan step."""
        if s["actor"]!=self.s.owner_user_id:
            raise ToolBlocked("Черновик закупки доступен только владельцу")
        if os.getenv("HJOPS_FILES_ENABLED")!="true":
            raise ToolBlocked("Создание файлов отключено")
        source=self.db.execute("""SELECT tool,args,state,result,updated FROM agent_steps
            WHERE id=? AND mission_id=?""",(a["source_step"],s["mission_id"])).fetchone()
        age=time.time()-source["updated"] if source else None
        latest=self.db.execute("""SELECT id FROM agent_steps
            WHERE mission_id=? AND tool='supply_plan' AND state='done' ORDER BY id DESC LIMIT 1""",
            (s["mission_id"],)).fetchone()
        if (not source or source["tool"]!="supply_plan" or source["state"]!="done"
                or not latest or latest["id"]!=a["source_step"]
                or age is None or age<0 or age>900):
            raise ToolBlocked("Нужен последний успешный supply_plan этой миссии не старше 15 минут")
        try:
            source_result=json.loads(source["result"] or "")
            data=source_result["data"]
            query=json.loads(source["args"] or "{}").get("query","")
        except (ValueError,TypeError,KeyError):
            raise ToolBlocked("Результат supply_plan повреждён или неполон") from None
        from .supply_draft import build_document_plan
        from .agent_documents import render
        try:
            plan,meta=build_document_plan(data,query or "")
        except (ValueError,TypeError,KeyError) as exc:
            raise ToolBlocked("Нельзя безопасно сформировать полный черновик: "+str(exc)[:180]) from None
        day=str(data["date"]).replace("-","")
        rendered=render(self,{"format":"xlsx","name":f"jack_supply_{day}_{s['id']}",
                              "plan":json.dumps(plan,ensure_ascii=False)},s)
        if rendered.get("state")!="done":
            return rendered
        return result({**rendered["data"],**meta,"kind":"procurement_draft",
            "date":data["date"],"mode":"draft_only","order_submission":False,
            "supplier_notified":False,"payment_performed":False,"iiko_write":False,
            "source_step":a["source_step"],"owner_review_required":True,
            "notice":"Локальный XLSX-черновик. Перед заказом вручную проверь фактический остаток, цену, упаковку и доставку. Поставщику ничего не отправлено."})

    def supply_draft_send(self,a,s):
        """Deliver a prepared draft only to the authenticated owner."""
        if s["actor"]!=self.s.owner_user_id or a.get("chat")!="owner":
            raise ToolBlocked("Черновик можно отправить только владельцу")
        from .agent_documents import send
        return send(self,a,s)

    def sales_period(self,a,s):
        desk=self.domain().iiko
        if not desk.enabled: raise ToolBlocked("iiko отключена")
        from .iiko_analytics import open_readonly,day_rows,sales_metrics
        from contextlib import closing
        start,end=period(a)
        if end>datetime.now(MSK).date(): raise ToolBlocked("Только завершённые дни")
        with closing(open_readonly(desk.path)) as db: rows,covered=day_rows(db,desk.org,"sales",start,end)
        return result({"source":"iiko OLAP","start":str(start),"end_exclusive":str(end),"covered_days":covered,
                       "expected_days":(end-start).days,"complete":covered==(end-start).days,
                       "totals":sales_metrics(rows) if covered else None,"net_profit":None})
    def jackside_summary(self,a,s):
        d=self.domain().jackside
        if not d.enabled: raise ToolBlocked("JACKSIDE отключён")
        from .jackside import open_cache,meta
        from contextlib import closing
        with closing(open_cache(d.path)) as db:
            if not meta(db,"last_success"): raise ToolBlocked("Нет синхронизации JACKSIDE")
        return result({"source":"JACKSIDE cache","report":d.command("/jackside")})
    def tournaments(self,a,s):
        from .jackclub.transport import history
        start,end=period(a,366)
        rows=[r for r in history(self.read_client()) if start<=r["started_at"].date()<end and a.get("title","").casefold() in r["title"].casefold()]
        rows.sort(key=lambda r:r["started_at"])
        return result({"items":[{"id":r["id"],"title":r["title"],"started_at":r["started_at"].isoformat(),"status":r["status"],"rating_month":r.get("rating_month")} for r in rows[:60]],"total":len(rows),"truncated":len(rows)>60})
    def tournament_details(self,a,s):
        row=self.read_client().get(f"/tournaments/{a['id']}/")["item"]
        fields=("id","title","started_at","rating_month","status","location","max_participants","max_waitlist","general_rules","features","buy_in","currency","registerable","icon")
        return result({k:row[k] for k in fields if k in row})
    def rating_period(self,a,s):
        start,end=period(a,366)
        data=self.read_client().get("/ratings/",{"from":str(start),"to":str(end),"basis":a["basis"],"limit":40})
        if data.get("basis")!=a["basis"]: raise ToolBlocked("API не подтвердил способ учёта рейтинга")
        return result({"source":"Mini App","basis":a["basis"],"items":[{k:r[k] for k in ("nickname","points","knockouts") if k in r} for r in data["items"][:40]],"top_limit":40,"historical_coverage":"not_verified"})
    def rating_issues(self,a,s):
        from .owner_report_context import read_latest,read_receipt
        try:
            # When a mission is anchored to a delivered report, the exact
            # revision is authoritative even if the model omits the receipt.
            anchor=a.get("report_message_id")
            if s.get("mission_id"):
                m=self.db.execute("SELECT actor,context FROM agent_missions WHERE id=?",(s["mission_id"],)).fetchone()
                if m and m["actor"]==self.s.owner_user_id:
                    refs={x["report_message_id"] for x in json.loads(m["context"])
                          if isinstance(x,dict) and x.get("tournament_id")==a["tournament_id"] and type(x.get("report_message_id")) is int}
                    if len(refs)>1:raise ValueError("ambiguous report revision")
                    if refs:
                        expected=next(iter(refs))
                        if anchor is not None and anchor!=expected:raise ValueError("conflicting report revision")
                        anchor=expected
            archive=self.domain().jackclub.archive()
            data=read_receipt(self.db,archive,self.s.owner_user_id,anchor,a["tournament_id"]) if anchor is not None else read_latest(self.db,archive,a["tournament_id"])
            return result(data)
        except (OSError,ValueError,TypeError,KeyError):raise ToolBlocked("Проверенный архив расчёта недоступен или версия не совпадает") from None
    def _current_rating_report(self,a,s):
        from .owner_report_context import latest_job
        found=latest_job(self.db,a["tournament_id"])
        if not found:
            raise ValueError("report unavailable")
        j,p=found
        if j["state"]!="blocked" or p["revision"]!=a["revision"]:
            raise ValueError("stale revision")
        if s.get("mission_id"):
            m=self.db.execute("SELECT actor,context FROM agent_missions WHERE id=?",(s["mission_id"],)).fetchone()
            if m:
                if m["actor"]!=self.s.owner_user_id:
                    raise ValueError("unauthorized mission")
                refs={(x.get("tournament_id"),x.get("report_revision")) for x in json.loads(m["context"])
                      if isinstance(x,dict) and type(x.get("report_message_id")) is int
                      and (not x.get("context_candidate") or x.get("tournament_id")==a["tournament_id"])}
                if refs and refs!={(a["tournament_id"],a["revision"])}:
                    raise ValueError("report receipt is for another revision")
        return j,p
    def rating_identity_lookup(self,a,s):
        from .jackclub.report_facts import resolve_identity
        try:
            _,p=self._current_rating_report(a,s)
            archive=self.domain().jackclub.archive()
            if archive.file_hash(p["artifact"])!=p["file_hash"]:
                raise ValueError("changed report")
            old,snapshot=archive.load(p["artifact"])
            return result({"tournament_id":p["tid"],"revision":p["revision"],
                           **resolve_identity(old,snapshot,list(self.read_client().pages("/users/")),a["name"])})
        except (ValueError,TypeError,KeyError,OSError) as exc:
            raise ToolBlocked("Игрок не определён однозначно в актуальной версии. Уточни точный ник или место: "+type(exc).__name__) from None
    def rating_resolution_preview(self,a,s):
        from .jackclub.resolution import resolution
        try:
            j,p=self._current_rating_report(a,s)
            selections=json.loads(a["selections"])
            preview,_=resolution(self.domain().jackclub.archive(),p,selections,self.s.owner_user_id)
            return result({**preview,"job_id":j["id"]})
        except (ValueError,TypeError,KeyError,OSError) as exc:
            raise ToolBlocked("Разъяснение не соответствует актуальному отчёту или требует точного выбора: "+type(exc).__name__) from None
    def rating_resolution_apply(self,a,s):
        row=self.db.execute("SELECT result,updated FROM agent_steps WHERE id=? AND mission_id=? AND tool='rating_resolution_preview' AND state='done'",(a["preview_step"],s["mission_id"])).fetchone()
        if not row or time.time()-row["updated"]>900:
            raise ToolBlocked("Нужен свежий точный предварительный расчёт этой миссии")
        d=json.loads(row["result"])["data"]
        if s["actor"]!=self.s.owner_user_id:
            raise ToolBlocked("Требуется владелец")
        with self.db:
            try:
                state=self.domain().jackclub.accept_report_resolution(d["job_id"],d["revision"],d["selections"],d["resolution_hash"],s["actor"])
            except (ValueError,TypeError,KeyError,OSError) as exc:
                raise ToolBlocked("Локальная операция недоступна или требует сверки: "+type(exc).__name__) from None
        return result({"job_id":d["job_id"],"tournament_id":d["tournament_id"],"local_state":state,"publication_performed":False})
    def rating_jobs(self,a,s):
        rows=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' ORDER BY id DESC LIMIT 30").fetchall()
        return result([{"job_id":r[0],"state":r[1],
                        "fingerprint":self.state_hash({"job_id":r[0],"state":r[1],"payload":r[2]}),
                        "state_scope":"local_workflow_only",
                        "current_miniapp_publication":"not_checked",
                        **{k:v for k,v in json.loads(r[2]).items() if k in ("tid","title","revision","start","end")}} for r in rows])
    def schedule_preview(self,a,s):
        from .jackclub.schedule import ScheduleItem,prepare,legacy_buy_in
        from .jackclub.transport import history,schedule_writer
        day=date.fromisoformat(a["day"]);now=datetime.now(MSK)
        if not now.date()<=day<=now.date()+timedelta(days=60): raise ToolBlocked("Дата вне будущих 60 дней")
        aliases=json.loads(os.getenv("HJOPS_JACKCLUB_ALIASES","{}"))
        drafts=prepare([ScheduleItem(day,a["title"])],history(self.read_client()),aliases,production=True)
        d=drafts[0]
        if d["status"]!="draft": return result({"draft":d,"production_write_available":False})
        start=datetime.fromisoformat(d["started_at"])
        if a.get("clock"):
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",a["clock"]):raise ToolBlocked("Время ЧЧ:ММ")
            hour,minute=map(int,a["clock"].split(":"));start=start.replace(hour=hour,minute=minute)
        if start<=now: raise ToolBlocked("Время начала уже прошло")
        overrides={k:v for k,v in a.items() if k not in ("day","title","clock")}
        # The tournament month follows the Moscow calendar of the new event,
        # not the template's month. Explicit owner overrides remain supported.
        overrides.setdefault("rating_month",start.astimezone(MSK).date().replace(day=1).isoformat())
        if date.fromisoformat(overrides["rating_month"]).day!=1:
            raise ToolBlocked("Турнирный месяц указывается первым числом месяца")
        request={"source_id":d["source_id"],"started_at":start.isoformat(),"overrides":overrides}
        writer=schedule_writer()
        if not writer:
            return result({"draft":d,"requested_overrides":overrides,"requested_start":start.isoformat(),"production_write_available":False,"note":"Подготовка, не создание. Рабочий API записи расписания не настроен."})
        if "buy_in" not in overrides and d["fields"].get("buy_in") is None:
            amount=legacy_buy_in(d["fields"])
            if amount is None:raise ToolBlocked("В образце #"+str(d["source_id"])+" отсутствует цена. Укажи бай-ин явно; турнир не создан.")
            overrides["buy_in"]=amount
        from .jackclub.client import ApiError
        try:p=writer.post("/schedule/preview/",request)
        except ApiError as exc:
            detail=str(exc)
            # Do not expose arbitrary response content or credentials.
            if not re.fullmatch(r"HTTP [1-5]\d\d|circuit open|schema mismatch|invalid API response or connection",detail):detail="ошибка протокола или соединения"
            raise ToolBlocked("Mini App отклонил подготовку турнира: "+detail+". Публикация не запрошена.") from None
        draft=p.get("draft");ph=p.get("preview_hash")
        if p.get("production") is not True or not isinstance(draft,dict) or draft.get("source_id")!=d["source_id"] or not isinstance(ph,str) or not re.fullmatch(r"[a-f0-9]{64}",ph):
            raise ToolBlocked("Сервер не подтвердил точный preview")
        expected={**d["fields"],**overrides}
        if datetime.fromisoformat(draft["started_at"])!=start or any(draft["fields"].get(k)!=v for k,v in expected.items()):
            raise ToolBlocked("Параметры preview отличаются")
        raw=json.dumps(draft,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)
        if len(raw.encode())>65536:raise ToolBlocked("Образец слишком большой")
        if hashlib.sha256(raw.encode()).hexdigest()!=ph:raise ToolBlocked("Хеш preview не совпадает")
        with self.db:
            self.db.execute("INSERT INTO agent_schedule_previews(step_id,mission_id,request,draft,preview_hash,created) VALUES(?,?,?,?,?,?)",
                (s["id"],s["mission_id"],json.dumps(request,ensure_ascii=False),raw,ph,time.time()))
        return result({"draft":draft,"preview_step":s["id"],"production_write_available":p.get("dispatcher_ready") is True,"note":"До подтверждения ничего не создано."})
    def tournament_create(self,a,s):
        from .jackclub.transport import schedule_writer
        writer=schedule_writer()
        if not writer:raise ToolBlocked("Production API расписания не включён")
        r=self.db.execute("""SELECT p.* FROM agent_schedule_previews p JOIN agent_steps x ON x.id=p.step_id
            WHERE p.step_id=? AND p.mission_id=? AND x.state='done' AND x.tool='schedule_preview'""",(a["preview_step"],s["mission_id"])).fetchone()
        if not r or time.time()-r["created"]>900:raise ToolBlocked("Нужен новый подтверждённый preview")
        request=json.loads(r["request"])
        check=writer.post("/schedule/preview/",request)
        if check.get("preview_hash")!=r["preview_hash"] or check.get("dispatcher_ready") is not True:
            raise ToolBlocked("Образец изменился или диспетчер не готов")
        key=hashlib.sha256(f"jack6-schedule:{s['actor']}:{s['mission_id']}:{s['id']}:{r['preview_hash']}".encode()).hexdigest()
        with self.db:
            self.db.execute("INSERT INTO agent_schedule_writes(step_id,preview_step,operation_key,status,updated) VALUES(?,?,?,'requested',?)",(s["id"],r["step_id"],key,time.time()))
        # Checkpoint before POST. No automatic replay. On any ambiguous reply
        # only query the receipt endpoint with the exact idempotency key.
        try:
            v=writer.post("/schedule/publish/",{"request":request,"preview_hash":r["preview_hash"],"idempotency_key":key,"owner_id":s["actor"]})
            tid=v.get("created_id")
            if v.get("production") is not True or v.get("preview_hash")!=r["preview_hash"] or type(tid) is not int or tid<=0:raise ValueError("Invalid publish receipt")
            with self.db:self.db.execute("UPDATE agent_schedule_writes SET status='receipt',tournament_id=? WHERE step_id=?",(tid,s["id"]))
        except Exception:
            pass
        return result({"operation_key":key,"preview_step":r["step_id"],"note":"Публикация запрошена; сверяю запись и независимые квитанции"},state="waiting_schedule")
    def schedule_status(self,s):
        from .jackclub.transport import schedule_writer
        r=self.db.execute("""SELECT w.*,p.draft,p.preview_hash FROM agent_schedule_writes w JOIN agent_schedule_previews p ON p.step_id=w.preview_step WHERE w.step_id=?""",(s["id"],)).fetchone()
        if not r:return {"state":"uncertain","data":{"reason":"Нет контрольной записи"}}
        if time.time()-r["updated"]<10:return None
        try:
            writer=schedule_writer()
            if not writer:raise ValueError("writer disabled")
            v=writer.post("/schedule/status/",{"idempotency_key":r["operation_key"],"owner_id":s["actor"]})
            expected=json.loads(r["draft"]);tid=v.get("created_id")
            actual=v.get("current");original=v.get("original")
            if v.get("production") is not True or v.get("preview_hash")!=r["preview_hash"] or type(tid) is not int or tid<=0 or (r["tournament_id"] is not None and tid!=r["tournament_id"]):
                raise ValueError("wrong receipt")
            if not isinstance(actual,dict) or not isinstance(original,dict):raise ValueError("missing tournament")
            for x in (original,actual):
                if x["id"]!=tid or datetime.fromisoformat(x["started_at"])!=datetime.fromisoformat(expected["started_at"]) or any(x.get(k)!=val for k,val in expected["fields"].items()):
                    raise ValueError("tournament parameters changed")
            dispatch=v["dispatch"]
            if not isinstance(dispatch,list) or len(dispatch)!=2 or {x["kind"] for x in dispatch}!={"start","partner"}:raise ValueError("missing dispatch")
            states={x["kind"]:x["state"] for x in dispatch}
            data={"tournament_id":tid,"created":True,"parameters_verified":True,"dispatch":states,
                  "note":"Квитанция брокера подтверждает постановку запуска, не фактический будущий старт."}
            with self.db:self.db.execute("UPDATE agent_schedule_writes SET tournament_id=?,status='receipt',updated=?,checks=0 WHERE step_id=?",(tid,time.time(),s["id"]))
            if all(x=="accepted" for x in states.values()):return {"state":"done","data":data}
            if any(x in ("blocked","uncertain") for x in states.values()):return {"state":"uncertain","data":data}
            return None
        except Exception as exc:
            with self.db:self.db.execute("UPDATE agent_schedule_writes SET updated=?,checks=checks+1 WHERE step_id=?",(time.time(),s["id"]))
            if r["checks"]>=2:return {"state":"uncertain","data":{"tournament_id":r["tournament_id"],"operation_key":r["operation_key"],"reason":type(exc).__name__}}
            return None
    @staticmethod
    def state_hash(value):
        return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,
                                         separators=(",",":"),allow_nan=False).encode()).hexdigest()
    def task_record(self,task_id):
        desk=self.domain().staff_v14
        row=self.store.get_item(task_id)
        if not desk.active() or not desk.eligible(row):
            raise ToolBlocked("Поручение недоступно")
        native=desk.task(task_id)
        details=self.db.execute("SELECT * FROM task_details WHERE item_id=?",(task_id,)).fetchone()
        history=self.db.execute("SELECT id,action,detail,created_at FROM task_history WHERE item_id=? ORDER BY id DESC LIMIT 10",(task_id,)).fetchall()
        from .operational_context import is_test_source
        from .group_workflows import amendments
        state={"item":dict(row),"approved_amendments":amendments(self.db,task_id),"native":dict(native) if native else None,
               "details":dict(details) if details else None,"history":[dict(x) for x in history]}
        return {"task_id":task_id,"summary":row["summary"],"source_text":row["source_text"],
                "source_chat_id":row["source_chat_id"],"source_message_id":row["source_message_id"],
                "status":row["status"],"operational_status":desk.status(native) if native else row["status"],
                "issue":native["issue"] if native else None,
                "report":details["report"] if details else None,
                "history":state["history"],"approved_amendments":state["approved_amendments"],"explicit_test":is_test_source(row["source_text"]),
                "fingerprint":self.state_hash(state)}
    def task_snapshot(self,a,s):
        return result(self.task_record(a["task_id"]))
    def _resolve_tasks(self,decisions,actor):
        desk=self.domain().staff_v14
        if not 1<=len(decisions)<=5:raise ToolBlocked("Нужно от 1 до 5 поручений")
        ids=[a["task_id"] for a in decisions]
        if len(set(ids))!=len(ids):raise ToolBlocked("Поручение указано повторно")
        receipts=[]
        with self.db:
            # Acquire the write lock before reading approval-bound snapshots.
            self.db.execute("UPDATE work_items SET status=status WHERE id=?",(ids[0],))
            # Validate the whole group before applying any transition.
            planned=[]
            for a in decisions:
                current=self.task_record(a["task_id"])
                if current["fingerprint"]!=a["fingerprint"]:
                    raise ToolBlocked("Поручение изменилось после проверки; нужно новое согласование")
                if current["explicit_test"] and a["outcome"]=="completed":
                    raise ToolBlocked("Тестовое поручение нельзя подтверждать как выполненную работу клуба")
                old=current["status"]
                target="done" if a["outcome"]=="completed" else "rejected"
                if old not in ("approved","pending") or (target=="done" and old!="approved"):
                    raise ToolBlocked("Недопустимый переход состояния")
                planned.append((a,old,target))
            for a,old,target in planned:
                if not self.store.review(a["task_id"],old,target,actor):
                    raise ToolBlocked("Статус изменился; нужна сверка")
                desk.manager._history(a["task_id"],"owner_completed" if target=="done" else "owner_cancelled",actor,a["reason"])
                self.db.execute("UPDATE r14_tasks SET revision=revision+1 WHERE item_id=?",(a["task_id"],))
                receipts.append({"task_id":a["task_id"],"status":target,"outcome":a["outcome"],
                                 "reason":a["reason"],"previous_status":old,
                                 "physical_completion_independently_verified":False})
        return receipts
    def task_resolve(self,a,s):
        return result(self._resolve_tasks([a],s["actor"])[0])
    def task_resolve_group(self,a,s):
        try:decisions=json.loads(a["decisions"])
        except (ValueError,TypeError):raise ToolBlocked("Некорректный список поручений") from None
        if not isinstance(decisions,list) or not 2<=len(decisions)<=5:
            raise ToolBlocked("Укажи от 2 до 5 поручений")
        for item in decisions:REGISTRY["task_resolve"].validate(item)
        return result({"items":self._resolve_tasks(decisions,s["actor"]),"atomic":True})
    def knowledge_record(self,key):
        from .manager import _KEY
        if not _KEY.fullmatch(key):raise ToolBlocked("Недопустимый ключ правила")
        row=self.db.execute("SELECT key,value,approved_by,updated_at FROM knowledge WHERE key=?",(key,)).fetchone()
        current=dict(row) if row else None
        return {"key":key,"current":current,"fingerprint":self.state_hash({"key":key,"current":current})}
    def knowledge_entry(self,a,s):
        return result(self.knowledge_record(a["key"]))
    def knowledge_save(self,a,s):
        if len(a["value"].strip())<10:raise ToolBlocked("Правило слишком короткое")
        with self.db:
            self.db.execute("UPDATE knowledge SET value=value WHERE key=?",(a["key"],))
            current=self.knowledge_record(a["key"])
            if current["fingerprint"]!=a["fingerprint"]:
                raise ToolBlocked("Правило изменилось; нужно новое согласование")
            self.db.execute("""INSERT INTO knowledge(key,value,approved_by) VALUES(?,?,?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value,approved_by=excluded.approved_by,
                updated_at=CURRENT_TIMESTAMP""",(a["key"],a["value"],s["actor"]))
            return result({"key":a["key"],"saved":True,"scope":"business_knowledge_only",
                           "permissions_changed":False})
    def rating_abandon_local(self,a,s):
        desk=self.domain().jackclub
        if not desk.cfg:raise ToolBlocked("Mini App не подключён")
        with self.db:
            self.db.execute("UPDATE jc_jobs SET state=state WHERE id=?",(a["job_id"],))
            row=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE id=? AND kind='rating'",(a["job_id"],)).fetchone()
            if not row:raise ToolBlocked("Операция не найдена")
            if self.state_hash({"job_id":row[0],"state":row[1],"payload":row[2]})!=a["fingerprint"]:
                raise ToolBlocked("Операция изменилась; нужна новая сверка")
            p=json.loads(row[2])
            if row[1]!="tables" or p.get("revision")!=0 or p.get("write_wire") or p.get("write_receipt"):
                raise ToolBlocked("Можно отменить только предварительную операцию без попытки записи")
            if self.db.execute("SELECT 1 FROM jc_rating_work WHERE job_id=? LIMIT 1",(a["job_id"],)).fetchone():
                raise ToolBlocked("У операции есть история worker; нужна отдельная сверка")
            p["abandoned_reason"]=a["reason"]
            desk.save(a["job_id"],"superseded",p,s["actor"])
            return result({"job_id":row[0],"tournament_id":p.get("tid"),"local_state":"superseded",
                           "miniapp_changed":False,"correctness_verified":False,"reason":a["reason"]})
    def review_rating(self,a,s):
        from .jackclub.transport import history
        day=date.fromisoformat(a["day"])
        if day>=datetime.now(MSK).date():raise ToolBlocked("Нужна прошедшая дата МСК")
        read=self.read_client()
        rows=[r for r in history(read) if r["started_at"].date()==day]
        candidates=[{"id":r["id"],"title":r["title"],"status":r["status"],"start":r["started_at"].isoformat()} for r in rows]
        if not rows:
            return result({"day":a["day"],"candidates":[],"can_prepare":False,"no_tournament":True,"reason":"В расписании Mini App на эту дату турниров нет; рейтинг не требуется"})
        if len(rows)!=1 or rows[0]["status"]!="INACTIVE":
            return result({"day":a["day"],"candidates":candidates,"can_prepare":False,"reason":"Нужен один завершённый турнир; расчёт не запущен"})
        t=rows[0];tid=t["id"]
        item=read.get(f"/tournaments/{tid}/")["item"]
        if item.get("id")!=tid or item.get("status")!="INACTIVE" or datetime.fromisoformat(item["started_at"]).astimezone(MSK).date()!=day:
            raise ToolBlocked("Турнир изменился при проверке")
        seen=set();calculated=0;unknown=0;places=[];facts=[]
        for r in read.pages(f"/tournaments/{tid}/participants/"):
            uid=r.get("user_id")
            if type(uid) is not int or uid in seen or r.get("tournament_id",tid)!=tid:raise ToolBlocked("Некорректный список участников")
            seen.add(uid)
            flag=r.get("rankings_calculated")
            if flag is True:
                calculated+=1
                if type(r.get("place")) is int and 1<=r["place"]<=3:places.append({"place":r["place"],"points":r.get("points"),"knockouts":r.get("knockouts")})
            elif flag is not False:unknown+=1
            facts.append([uid,flag,r.get("place"),r.get("points"),r.get("knockouts")])
        jobs=[]
        for j in self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' ORDER BY id DESC"):
            p=json.loads(j["payload"])
            if p.get("tid")==tid and j["state"]!="superseded":
                jobs.append({"id":j["id"],"state":j["state"],"revision":p.get("revision")})
        # The backend's attended flag is only publication evidence, not proof
        # of correct points. Also block if any existing local workflow exists.
        can=bool(seen) and calculated==0 and unknown==0 and not jobs
        state={"day":a["day"],"tournament_id":tid,"status":item["status"],"title":item["title"],
            "started_at":item["started_at"],"registration_facts":sorted(facts,key=lambda v:v[0]),"jobs":jobs,
            "olap_report_completed":item.get("olap_report_completed")}
        # Never suggest a recalculation if the backend already reports OLAP complete.
        can=can and item.get("olap_report_completed") is not True
        return result({"day":a["day"],"candidates":candidates,"tournament_id":tid,"title":item["title"],
            "participant_records":len(seen),"calculated_records":calculated,"unknown_flags":unknown,
            "places":sorted(places,key=lambda v:v["place"]),"local_jobs":jobs,"can_prepare":can,
            "fingerprint":self.state_hash(state),"correctness_verified":False,
            "olap_report_completed":item.get("olap_report_completed")})
    def rating_prepare(self,a,s):
        # This scope only prepares a local review job; no external write.
        # Re-read publication before creating any native workflow.
        current=self.review_rating({"day":a["day"]},s)["data"]
        if current.get("tournament_id")!=a["tournament_id"] or current.get("fingerprint")!=a["fingerprint"] or current.get("can_prepare") is not True:
            raise ToolBlocked("Публикация или операция изменилась; нужен новый отчёт")
        desk=self.domain().jackclub
        if not desk.cfg:raise ToolBlocked("Mini App не подключён")
        with self.db:
            # Serialize local job creation with the existing OPS DB lock.
            self.db.execute("UPDATE agent_steps SET updated=updated WHERE id=?",(s["id"],))
            for j in self.db.execute("SELECT state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded'"):
                if json.loads(j["payload"]).get("tid")==a["tournament_id"]:raise ToolBlocked("Уже есть локальная операция")
            answer=desk.request_rating("/jc_rating "+str(a["tournament_id"]),s["actor"])
            for j in self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded' ORDER BY id DESC"):
                if json.loads(j["payload"]).get("tid")==a["tournament_id"]:
                    return result({"job_id":j["id"],"tournament_id":a["tournament_id"],"local_state":j["state"],"note":answer,"publication_verified":False})
            raise ToolBlocked("Не подтверждено создание операции")
    def rating_publication(self,a,s):
        tid=a["tournament_id"]
        read=self.read_client()
        item=read.get(f"/tournaments/{tid}/")["item"]
        if item.get("id")!=tid:raise ToolBlocked("Mini App вернул другой турнир")
        seen=set();calculated=0;unknown=0
        for row in read.pages(f"/tournaments/{tid}/participants/"):
            uid=row.get("user_id")
            if type(uid) is not int or uid in seen:raise ToolBlocked("Некорректный список участников")
            seen.add(uid)
            flag=row.get("rankings_calculated")
            if flag is True:calculated+=1
            elif flag is not False:unknown+=1
        return result({"source":"Mini App live read","as_of_moscow":datetime.now(MSK).isoformat(),
                       "tournament_id":tid,"tournament_status":item.get("status"),
                       "participant_records":len(seen),"calculated_records":calculated,
                       "unknown_calculated_flag":unknown,
                       "publication_evidence":"calculated_rows_present" if calculated else "no_calculated_rows_observed",
                       "correctness_verified":False})
    def task_create(self,a,s):
        desk=self.domain().staff_v14
        if not desk.active(): raise ToolBlocked("Персонал не настроен")
        if "|" in a["assignee"] or (not desk.resolve(a["assignee"]) and a["assignee"].casefold()!="смена"): raise ToolBlocked("Неизвестный исполнитель")
        if "|" in a["summary"]: raise ToolBlocked("Некорректное описание")
        uid=-(2**60+s["id"])
        with self.db:
            row=self.db.execute("SELECT id,summary,status FROM work_items WHERE update_id=?",(uid,)).fetchone()
            if not row:
                answer=desk.newtask(self.s.owner_user_id,uid,a["assignee"]+" | "+a["summary"],approved_by_owner=True)
                row=self.db.execute("SELECT id,summary,status FROM work_items WHERE update_id=?",(uid,)).fetchone()
                if not row: raise ToolBlocked(answer or "Поручение не создано")
            if row["status"]=="pending":
                self.store.review(row["id"],"pending","approved",self.s.owner_user_id)
                desk.refresh()
                row=self.db.execute("SELECT id,summary,status FROM work_items WHERE update_id=?",(uid,)).fetchone()
            return result({"task_id":row["id"],"summary":row["summary"],"status":row["status"],"delivery":"not_verified"})
    def rating_start(self,a,s):
        desk=self.domain().jackclub
        if not desk.cfg: raise ToolBlocked("Mini App не подключён")
        tid=a["tournament_id"]
        # Native workflow obtains authoritative tournament and enforces inactive
        # state, duplicate detection and independent employee/owner review.
        with self.db:
            answer=desk.request_rating("/jc_rating "+str(tid),self.s.owner_user_id)
            rows=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded' ORDER BY id DESC").fetchall()
            row=next((r for r in rows if json.loads(r[2]).get("tid")==tid),None)
            if not row: raise ToolBlocked(answer)
            return result({"job_id":row[0],"tournament_id":tid,"state":row[1],"workflow":"rating","note":answer,"min_revision":json.loads(row[2])["revision"]},state="waiting_domain" if row[1]!="verified" else "done")
    def rating_recheck(self,a,s):
        desk=self.domain().jackclub
        from .jackclub.rating_worker import enqueue,enabled
        if not desk.cfg or not enabled(): raise ToolBlocked("Рабочий процесс рейтинга недоступен")
        with self.db:
            rows=self.db.execute("SELECT id,state,payload FROM jc_jobs WHERE kind='rating' AND state!='superseded' ORDER BY id DESC").fetchall()
            row=next((r for r in rows if json.loads(r[2]).get("tid")==a["tournament_id"]),None)
            if not row: raise ToolBlocked("Нет исходного расчёта")
            if row[1] in ("approved_pending","published","calculating","rechecking"): raise ToolBlocked("Сначала сверка текущей операции")
            if not enqueue(desk,row[0],json.loads(row[2]),self.s.owner_user_id,"recheck"): raise ToolBlocked("Уже есть активная операция")
            return result({"job_id":row[0],"tournament_id":a["tournament_id"],"state":"rechecking","workflow":"rating","min_revision":json.loads(row[2])["revision"]+1},state="waiting_domain")
    def staff_checklist_message(self,a,s):
        from .agent_models import staff_send_targets
        from .operational_context import is_test_source
        from .shift_checklist import active_template,render_template
        day=date.fromisoformat(a["day"])
        if day!=datetime.now(MSK).date():raise ToolBlocked("Чек-лист только на текущий день МСК")
        targets=staff_send_targets(self.s)
        if len(targets)!=1:raise ToolBlocked("Нет единственного разрешённого производственного STAFF; уточни чат")
        c=next(iter(targets))
        domain=self.domain()
        staff=domain.staff_v14
        uid=staff.team().get(a["employee"])
        if not uid:raise ToolBlocked("Сотрудник не настроен")
        row=active_template(self.db)
        if not row:raise ToolBlocked("Чек-лист смены не утверждён; ничего не отправлено")
        schedule=self.tournaments({"start":day.isoformat(),"end":(day+timedelta(days=1)).isoformat()},s)["data"]
        games=[x for x in schedule["items"] if x["status"] in ("IN_QUEUE","ACTIVE")]
        if not games or schedule["truncated"]:raise ToolBlocked("Не подтверждён предстоящий или активный турнир на сегодня; ничего не отправлено")
        tasks=[r for r in staff.task_rows(uid,include_pending=True) if not is_test_source(r["source_text"])]
        # Old legacy assignments without a numeric ID cannot establish absence.
        legacy=self.db.execute("""SELECT t.assignee,w.source_text FROM work_items w JOIN task_details t ON w.id=t.item_id
            LEFT JOIN r14_tasks r ON r.item_id=w.id WHERE w.status IN ('pending','approved')
            AND r.user_id IS NULL""").fetchall()
        uncertain=any(staff.name(uid).casefold() in str(r["assignee"] or "").casefold()
                      and not is_test_source(r["source_text"]) for r in legacy)
        task_text=("По локальному списку персональных поручений: "+", ".join("#"+str(r["id"]) for r in tasks)+". Проверь карточки." if tasks else
                   "Персональных поручений в учёте сейчас нет." if not uncertain else "Наличие старых персональных поручений требует сверки.")
        rows=json.loads(row["body"])
        # Render the full approved template rather than silently truncating.
        body=render_template(rows)
        text=staff.name(uid)+", сегодня по расписанию "+", ".join(x["title"]+" в "+datetime.fromisoformat(x["started_at"]).astimezone(MSK).strftime("%H:%M") for x in games)+". Нужно подготовиться. "+task_text+"\n\n"+body
        if not safe_text(text,1200):raise ToolBlocked("Полный утверждённый чек-лист не помещается в одну карточку отправки или содержит недопустимые данные; нужен отдельный документ")
        return result({"chat":str(c),"text":text,"template_id":row["id"],"employee":a["employee"],"day":str(day)})
    def shift_checklist(self,a,s):
        from .shift_checklist import active_template,render_template
        row=active_template(self.db)
        if not row:raise ToolBlocked("Чек-лист смены не утверждён")
        text=render_template(json.loads(row["body"]))
        if len(text)>2000:raise ToolBlocked("Полный шаблон слишком длинный для одного результата инструмента; используй штатный чек-лист")
        return result({"template_id":row["id"],"text":text})
    def send_chat(self,a,s):
        c=self.chat(a["chat"])
        from .agent_models import send_allowed
        if not send_allowed(self.s,c):raise ToolBlocked("Разрешена отправка только в согласованный производственный STAFF")
        if c in self.s.comments_chat_ids or c in self.s.channel_chat_ids: raise ToolBlocked("Публичная отправка запрещена")
        if re.search(r"(?<!\d)(?:\+?7|8)[\s().-]*(?:\d[\s().-]*){10}(?!\d)",a["text"]): raise ToolBlocked("Возможные персональные данные в сообщении")
        anchor=a.get("reply_to");anchor_hash=None
        with self.db:
            if anchor:
                row=self.db.execute("SELECT body FROM observations WHERE chat_id=? AND message_id=? AND first_seen>=datetime('now','-7 days')",(c,anchor)).fetchone()
                if not row: raise ToolBlocked("Исходное сообщение недоступно")
                anchor_hash=fingerprint(row[0])
            oid=self.store.queue(f"agent-send:{s['id']}",c,a["text"],reply_to=anchor)
            self.db.execute("INSERT OR IGNORE INTO agent_delivery(step_id,outgoing_id,anchor_hash,status) VALUES(?,?,?,'pending')",(s["id"],oid,anchor_hash))
            return result({"outgoing_id":oid,"chat":str(c),"delivery":"pending"},state="waiting_delivery")
    def attachment_list(self,a,s):
        from .agent_documents import sources
        return result(sources(self.db,s["actor"]))
    def attachment_read(self,a,s):
        from .agent_documents import read
        return read(self,a,s)
    def attachment_visual(self,a,s):
        from .agent_documents import visual
        return visual(self,a,s)
    def artifact_render(self,a,s):
        from .agent_documents import render
        return render(self,a,s)
    def artifact_send(self,a,s):
        from .agent_documents import send
        return send(self,a,s)
    def skill_list(self,a,s):
        from .agent_skills import listing
        return listing(self.db,s["actor"])
    def skill_create(self,a,s):
        from .agent_skills import create
        return create(self.db,a,s)
    def skill_run(self,a,s):
        from .agent_skills import run
        return run(self,a,s)
    def development_proposal(self,a,s):
        from .developer import enabled
        if not enabled(): raise ToolBlocked("Разработка через Telegram отключена. Передай техническое задание в ChatGPT.")
        uid=2**61+s["id"]
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO agent_dev_bridge(step_id,request_id,specification,status,updated) VALUES(?,?,?,'pending',?)",(s["id"],uid,a["specification"],time.time()))
        return result({"request_id":uid,"status":"submitted_to_gateway","deployment":"not_authorized"},state="waiting_developer")
