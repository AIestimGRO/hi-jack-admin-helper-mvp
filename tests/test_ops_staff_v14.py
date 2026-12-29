"""R1.4 end-to-end contracts; no real Telegram/OpenAI/iiko calls."""
from datetime import datetime, timedelta, timezone
import json
import hashlib

import pytest

from ops_agent.ai import Finding, RuleAnalyzer
from ops_agent.bot import deliver_pending
from ops_agent.core import OperationsAgent, Settings, Store
from ops_agent.manager import MSK

OWNER=101
STAS=102
ARTEM=201
ILYA=202
STAFF=-1001
ALL=-1002
EXPRESS=-1003
PUBLIC=-1004
COMMENTS=-1005
DEALERS=-1006


class FakeTelegram:
    def __init__(self):
        self.calls=[]
        self.number=500
    def call(self,method,payload):
        self.calls.append((method,payload))
        if method=="editMessageText":
            return {"message_id":payload["message_id"]}
        self.number+=1
        return {"message_id":self.number}


class Analyzer(RuleAnalyzer):
    def dialogue_turn(self,*,role,topic,message,context,direct):
        return {"same_topic":True,"should_reply":True,"topic":"личный диалог","reply":"Обсудим: "+message[:80]}


def msg(update,user,chat,text="",**extra):
    return {"update_id":update,"message":{"message_id":update,"chat":{"id":chat,"type":"private" if user==chat else "supergroup"},"from":{"id":user,"is_bot":False},"text":text,**extra}}


def callback(update,user,chat,message_id,data):
    return {"update_id":update,"callback_query":{"data":data,"from":{"id":user,"is_bot":False},"message":{"chat":{"id":chat,"type":"private" if user==chat else "supergroup"},"message_id":message_id}}}


def drain(settings,store,api):
    for _ in range(10):
        if not store.pending_outgoing():
            return
        deliver_pending(api,settings,store)
    assert not store.pending_outgoing()


def out(store,prefix):
    return store.conn.execute("SELECT * FROM outgoing WHERE event_key LIKE ? ORDER BY id",(prefix+"%",)).fetchall()


def button(store,chat,data):
    rows=store.conn.execute("SELECT * FROM outgoing WHERE target_chat_id=? AND sent_message_id IS NOT NULL AND reply_markup_json IS NOT NULL ORDER BY id DESC",(chat,)).fetchall()
    for r in rows:
        markup=json.loads(r["reply_markup_json"])
        if any(b.get("callback_data")==data for line in markup.get("inline_keyboard",[]) for b in line):
            return r["sent_message_id"]
    raise AssertionError("button not delivered: "+data)


@pytest.fixture
def setup(tmp_path,monkeypatch):
    monkeypatch.delenv("HJOPS_IIKO_ENABLED",raising=False)
    s=Settings(owner_user_id=OWNER,operations_chat_ids=frozenset({STAFF}),
        staff_chat_ids=frozenset({ALL}),strategy_chat_ids=frozenset({EXPRESS}),
        channel_chat_ids=frozenset({PUBLIC}),comments_chat_ids=frozenset({COMMENTS}),
        dealer_chat_ids=frozenset({DEALERS}),database_path=tmp_path/"ops.sqlite",
        multichat_enabled=True,management_enabled=True,sending_enabled=True,
        task_suggestions_enabled=True,task_suggestion_chat_ids=frozenset({STAFF}),
        task_approver_user_ids=frozenset({STAS}),routine_chat_ids=frozenset({STAFF}))
    store=Store(s.database_path)
    agent=OperationsAgent(s,store,analyzer=Analyzer())
    api=FakeTelegram()
    assert not agent.staff_v14.active()
    agent.process(msg(1,OWNER,OWNER,f"/team_setup {ARTEM} {ILYA}"))
    assert agent.staff_v14.active()
    yield s,store,agent,api
    store.conn.close()


def today(h=14,m=0):
    return datetime.now(MSK).replace(hour=h,minute=m,second=0,microsecond=0)


def create_task(setup,who="Артём",text="Проверить холодильник",origin=STAFF,author=OWNER):
    s,store,agent,api=setup
    desk=agent.staff_v14
    finding=Finding(True,text,"operations",assignee=who if who!="смена" else "")
    n=store.create_item(update_id=10,chat_id=origin,message_id=10,
        source_type="operations" if origin==STAFF else "staff",text=text,finding=finding)
    desk.remember_origin(n,origin,author)
    agent.manager.capture(n,finding,text)
    desk.assign(n,desk.resolve(who),author,who!="смена")
    store.review(n,"pending","approved",OWNER)
    agent.staff_v14.tick(today(14,1))
    drain(s,store,api)
    return n


def test_setup_private_ids_and_restarts(setup):
    s,store,agent,api=setup
    assert agent.staff_v14.team()=={"artem":ARTEM,"ilya":ILYA}
    agent.process(msg(2,ILYA,ILYA,"/team_setup 701 702"))
    assert agent.staff_v14.team()=={"artem":ARTEM,"ilya":ILYA}
    reopened=OperationsAgent(s,store)
    assert reopened.staff_v14.active()
    assert reopened.staff_v14.team()==agent.staff_v14.team()


def test_no_automatic_absence_and_single_14_prompt(setup):
    s,store,agent,api=setup
    desk=agent.staff_v14
    desk.tick(today(13,59))
    assert not out(store,"r14:attendance:ask:")
    desk.tick(today(14))
    desk.tick(today(14,1))
    assert len(out(store,"r14:attendance:ask:"))==1
    assert desk.attendance(today())=={}
    assert "не подтвердил" in desk.shift_text(today())
    desk.tick(today(14,20))
    desk.tick(today(14,25))
    assert len(out(store,"r14:private:attendance:"))==1


def test_attendance_is_verified_id_and_staff_only(setup):
    s,store,agent,api=setup
    agent.process(msg(2,999,STAFF,"Я на месте"))
    agent.process(msg(3,ARTEM,ALL,"Я на месте"))
    agent.process(msg(4,ARTEM,STAFF,"Я завтра на смене"))
    agent.process(msg(5,ARTEM,STAFF,"Я не пришёл"))
    assert agent.staff_v14.attendance()=={}
    agent.process(msg(6,ARTEM,STAFF,"Я на месте!"))
    assert agent.staff_v14.attendance()[ARTEM][0]=="present"
    assert ILYA not in agent.staff_v14.attendance()
    agent.staff_v14.tick(today())
    assert not out(store,"r14:attendance:ask:")


def test_late_eta_is_not_arrival_and_duplicate_does_not_change_state(setup):
    _,store,agent,_=setup
    agent.process(msg(2,ILYA,STAFF,"Опаздываю"))
    assert len(out(store,"r14:attendance:eta:"))==1
    assert agent.staff_v14.attendance()[ILYA]==("late","")
    agent.process(msg(3,ILYA,STAFF,"Через 20 минут"))
    assert agent.staff_v14.attendance()[ILYA]==("late","Через 20 минут")
    assert agent.staff_v14.recommend("Бар") is None
    agent.process(msg(4,ILYA,STAFF,"Пришёл"))
    agent.process(msg(2,ILYA,STAFF,"Опаздываю"))
    assert agent.staff_v14.attendance()[ILYA][0]=="present"
    assert len(out(store,"r14:attendance:eta:"))==1


def test_mutual_cover_and_specialization(setup):
    _,_,agent,_=setup
    desk=agent.staff_v14
    desk.mark_attendance(ARTEM,"На месте",today())
    assert desk.recommend("Кальян и бар",today())==ARTEM
    desk.mark_attendance(ILYA,"На месте",today())
    assert desk.recommend("Кальян и бар",today())==ILYA
    assert desk.recommend("Подготовить турнир",today())==ARTEM
    assert desk.recommend("Уточнить ситуацию",today()) is None
    desk.mark_attendance(ARTEM,"Смену закончил",today())
    assert desk.recommend("Подготовить турнир",today())==ILYA


def test_explicit_assignment_not_transferred(setup):
    _,store,agent,_=setup
    n=create_task(setup)
    desk=agent.staff_v14
    desk.mark_attendance(ILYA,"На месте",today())
    desk.mark_attendance(ARTEM,"Смену закончил",today())
    desk.tick(today())
    assert desk.task(n)["user_id"]==ARTEM
    assert desk.task(n)["personal"]==1


def test_unassigned_approved_task_routes_to_actual_shift(setup):
    _,store,agent,_=setup
    agent.staff_v14.mark_attendance(ILYA,"На месте",today())
    n=create_task(setup,"смена","Подготовить турнир")
    assert agent.staff_v14.task(n)["user_id"]==ILYA
    assert agent.staff_v14.task(n)["personal"]==0


def test_cards_scoped_and_boards_pinned_without_public_leaks(setup):
    s,store,agent,api=setup
    create_task(setup)
    assert {r["target_chat_id"] for r in out(store,"r14:card:")}=={STAFF}
    assert {p["chat_id"] for m,p in api.calls if m=="pinChatMessage"}=={STAFF}
    assert all(p["chat_id"] not in {PUBLIC,COMMENTS,EXPRESS,DEALERS} for m,p in api.calls)
    assert all("tg://user?id=" in r["text"] for r in out(store,"r14:card:"))
    first=len(out(store,"r14:card:"))
    agent.staff_v14.tick(today())
    assert len(out(store,"r14:card:"))==first


def test_iiko_private_and_strategy_tasks_are_not_mirrored(setup):
    s,store,agent,api=setup
    for i,typ,cid in [(60,"iiko",OWNER),(61,"strategy",EXPRESS)]:
        n=store.create_item(update_id=i,chat_id=cid,message_id=0,source_type=typ,text="финансы",
            finding=Finding(True,"Приватный отчёт "+typ,"operations"))
        agent.manager.capture(n,Finding(True,"Приватный отчёт "+typ,"operations"),"финансы")
        store.review(n,"pending","approved",OWNER)
    agent.staff_v14.tick(today())
    assert not out(store,"r14:card:")
    assert not store.conn.execute("SELECT 1 FROM r14_tasks").fetchone()
    assert all("Приватный отчёт" not in r["text"] for r in out(store,"r14:board:"))


def test_sensitive_task_not_mirrored_into_all_staff(setup):
    s,store,agent,api=setup
    create_task(setup,text="Проверить оклад и зарплату")
    assert {r["target_chat_id"] for r in out(store,"r14:card:")}=={STAFF}


def test_wrong_assignee_and_forged_callback_denied(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    mid=button(store,STAFF,f"r14:accept:{n}")
    agent.process(callback(20,ILYA,STAFF,mid,f"r14:accept:{n}"))
    agent.process(callback(21,ARTEM,STAFF,999999,f"r14:accept:{n}"))
    agent.process(callback(23,ARTEM,ALL,mid,f"r14:accept:{n}"))
    assert agent.staff_v14.task(n)["accepted_at"] is None
    agent.process(callback(22,ARTEM,STAFF,mid,f"r14:accept:{n}"))
    assert agent.staff_v14.task(n)["accepted_at"]
    agent.staff_v14.tick(today())
    drain(s,store,api)
    assert any(m=="editMessageText" for m,p in api.calls)


def test_non_assignee_report_not_accepted(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    agent.process(msg(20,ILYA,STAFF,f"/report {n} готово"))
    agent.process(msg(21,777,STAFF,f"/report {n} готово"))
    assert agent.staff_v14.task(n)["reported_at"] is None
    agent.process(msg(22,ARTEM,ALL,f"/report {n} готово"))
    assert agent.staff_v14.task(n)["reported_at"] is None
    agent.process(msg(23,ARTEM,STAFF,f"/report {n} готово"))
    assert agent.staff_v14.task(n)["reported_by"]==ARTEM
    assert store.get_item(n)["status"]=="approved"


def test_photo_report_and_manager_review(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    mid=button(store,STAFF,f"r14:report:{n}")
    agent.process(callback(20,ARTEM,STAFF,mid,f"r14:report:{n}"))
    drain(s,store,api)
    prompt=out(store,"r14:prompt:20")[0]["sent_message_id"]
    agent.process(msg(21,ARTEM,STAFF,"",photo=[{"file_id":"test-file-id"}],reply_to_message={"message_id":prompt}))
    assert agent.staff_v14.task(n)["reported_by"]==ARTEM
    drain(s,store,api)
    assert any(m=="sendPhoto" and p["chat_id"]==OWNER for m,p in api.calls)
    assert not any(m=="sendPhoto" and p["chat_id"] in {STAFF,ALL} for m,p in api.calls)
    data=f"r14:close:{n}:{agent.staff_v14.task(n)['revision']}"
    mid=button(store,OWNER,data)
    agent.process(callback(22,OWNER,OWNER,mid,data))
    assert store.get_item(n)["status"]=="done"
    agent.staff_v14.tick(today())
    assert not agent.staff_v14.task_rows()


def test_report_return_and_stas_authorization(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    agent.process(msg(20,STAS,STAS,"/start"))
    agent.process(msg(21,ARTEM,STAFF,f"/report {n} сделал"))
    drain(s,store,api)
    assert not any(r["target_chat_id"]==STAS for r in out(store,"r14:review:"))
    agent.staff_v14.tick(today())
    drain(s,store,api)
    data=f"r14:return:{n}:{agent.staff_v14.task(n)['revision']}"
    mid=button(store,STAFF,data)
    agent.process(callback(22,STAS,STAFF,mid,data))
    assert agent.staff_v14.task(n)["reported_at"] is None
    assert store.get_item(n)["status"]=="approved"
    agent.process(msg(23,STAS,STAS,"/update"))
    assert not out(store,"release-request:")


def test_personal_list_is_filtered_and_private_start_required(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    agent.process(msg(20,ILYA,ILYA,"/start"))
    agent.process(msg(21,ARTEM,ARTEM,"/start"))
    drain(s,store,api)
    assert button(store,ARTEM,f"r14:open:{n}")
    assert f"#{n}" not in out(store,"r14:personal:20")[0]["text"]


def test_deadline_request_manager_approval(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    mid=button(store,STAFF,f"r14:due:{n}")
    agent.process(callback(20,ARTEM,STAFF,mid,f"r14:due:{n}"))
    drain(s,store,api)
    prompt=out(store,"r14:prompt:20")[0]["sent_message_id"]
    date=(datetime.now(timezone.utc)+timedelta(days=2)).isoformat()
    agent.process(msg(21,ARTEM,STAFF,date,reply_to_message={"message_id":prompt}))
    assert agent.staff_v14.task(n)["due_at_utc"] is None
    assert agent.staff_v14.task(n)["request_due"]
    drain(s,store,api)
    token=hashlib.sha256(agent.staff_v14.task(n)["request_due"].encode()).hexdigest()[:10]
    data=f"r14:approve_due:{n}:{token}"
    mid=button(store,OWNER,data)
    agent.process(callback(22,OWNER,OWNER,mid,data))
    assert agent.staff_v14.task(n)["due_at_utc"]
    assert not agent.staff_v14.task(n)["request_due"]


def test_reminders_idempotent_and_stop_after_report(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    desk=agent.staff_v14
    now=datetime.now(timezone.utc)
    due=(now+timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    store.conn.execute("UPDATE task_details SET due_at_utc=? WHERE item_id=?",(due,n))
    desk.tick(now)
    desk.tick(now)
    assert len(out(store,"r14:group:reminder:soon:"))==1
    desk.tick(now+timedelta(hours=2))
    assert len(out(store,"r14:group:reminder:late:"))==1
    agent.process(msg(50,ARTEM,STAFF,f"/report {n} выполнено"))
    desk.tick(now+timedelta(days=2))
    assert not out(store,"r14:private:overdue:")


def test_training_only_after_private_owner_confirmation(setup):
    s,store,agent,api=setup
    agent.process(msg(20,OWNER,OWNER,"Джек, запомни, что оба сотрудника могут заменить друг друга."))
    assert not store.conn.execute("SELECT 1 FROM knowledge WHERE key LIKE 'r14_%'").fetchone()
    n=store.conn.execute("SELECT id FROM r14_training").fetchone()[0]
    drain(s,store,api)
    mid=button(store,OWNER,f"r14:train_yes:{n}")
    agent.process(callback(21,ILYA,OWNER,mid,f"r14:train_yes:{n}"))
    assert not store.conn.execute("SELECT 1 FROM knowledge WHERE key LIKE 'r14_%'").fetchone()
    agent.process(callback(22,OWNER,OWNER,mid,f"r14:train_yes:{n}"))
    row=store.conn.execute("SELECT key,value FROM knowledge WHERE key LIKE 'r14_%'").fetchone()
    assert row and "заменить" in row["value"]
    agent.process(msg(23,OWNER,OWNER,"/knowledge_delete "+row["key"]))
    drain(s,store,api)
    n=store.conn.execute("SELECT max(id) FROM r14_training").fetchone()[0]
    agent.process(callback(24,OWNER,OWNER,button(store,OWNER,f"r14:train_yes:{n}"),f"r14:train_yes:{n}"))
    assert not store.conn.execute("SELECT 1 FROM knowledge WHERE key LIKE 'r14_%'").fetchone()


def test_private_dialogue_and_iiko_commands_keep_precedence(setup):
    s,store,agent,api=setup
    agent.process(msg(20,OWNER,OWNER,"Джек, как лучше организовать работу?"))
    assert "Обсудим" in out(store,"r14:personal:20")[0]["text"]
    agent.process(msg(21,OWNER,OWNER,"Джек, покажи остатки"))
    assert "iiko" in out(store,"owner-response:21")[0]["text"]
    assert not out(store,"r14:personal:21")


def test_recurring_template_runs_once_per_day(setup):
    s,store,agent,api=setup
    agent.process(msg(20,OWNER,OWNER,"/repeat daily 14:00 смена | Проверить воду"))
    agent.staff_v14.tick(today(14,1))
    agent.staff_v14.tick(today(14,2))
    assert store.conn.execute("SELECT COUNT(*) FROM r14_occurrences").fetchone()[0]==1
    assert store.conn.execute("SELECT COUNT(*) FROM work_items WHERE source_type='r14'").fetchone()[0]==1


def test_migration_preserves_existing_task_and_knowledge(setup):
    s,store,agent,api=setup
    n=store.create_item(update_id=60,chat_id=STAFF,message_id=60,source_type="operations",
        text="Артём проверит воду",finding=Finding(True,"Проверить воду","operations",assignee="Артём"))
    agent.manager.capture(n,Finding(True,"Проверить воду","operations",assignee="Артём"),"Артём проверит воду")
    store.review(n,"pending","approved",OWNER)
    store.conn.execute("INSERT INTO knowledge(key,value,approved_by) VALUES('legacy','Прежнее правило клуба',?)",(OWNER,))
    agent.staff_v14.tick(today())
    assert agent.staff_v14.task(n)["user_id"]==ARTEM
    assert store.conn.execute("SELECT value FROM knowledge WHERE key='legacy'").fetchone()[0]=="Прежнее правило клуба"
    assert store.conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"


def test_public_destination_cannot_use_r14_prefix(setup):
    s,store,agent,api=setup
    store.queue("r14:group:forged",COMMENTS,"forbidden")
    drain(s,store,api)
    assert not any(p["chat_id"]==COMMENTS for m,p in api.calls)


def test_late_reports_do_not_trigger_duplicate_group_question(setup):
    _,store,agent,_=setup
    desk=agent.staff_v14
    assert desk.mark_attendance(ARTEM,"Буду в 14:30 заказывать воду",today(14)) is None
    assert desk.mark_attendance(ARTEM,"Через 20 минут",today(19)) is None
    assert desk.mark_attendance(ARTEM,"Опаздываю, через 20 минут",today(13,59))
    desk.tick(today(14))
    assert not out(store,"r14:attendance:ask:")
    desk.tick(today(14,20))
    assert len(out(store,"r14:private:attendance:"))==1
    assert desk.attendance(today())[ARTEM][0]=="late"
    desk.mark_attendance(ARTEM,"Я на месте, буду готовить зал",today(14,21))
    assert desk.attendance(today())[ARTEM][0]=="present"


def test_legacy_proposal_assignment_overrides_tentative_name(setup):
    s,store,agent,api=setup
    finding=Finding(True,"Проверить воду","operations",assignee="Артём")
    n=store.create_item(update_id=60,chat_id=STAFF,message_id=60,source_type="operations",
        text="Артём, проверь воду",finding=finding)
    agent.manager.capture(n,finding,"Артём, проверь воду")
    assert agent.dialogue.suggest(item_id=n,role="operations",chat_id=STAFF,message_id=60,text="Артём, проверь воду",finding=finding)
    agent.staff_v14.tick(today())
    assert agent.staff_v14.task(n)["user_id"]==ARTEM
    drain(s,store,api)
    data=f"hj:task:ilya:{n}"
    agent.process(callback(61,STAS,STAFF,button(store,STAFF,data),data))
    agent.staff_v14.tick(today())
    assert agent.staff_v14.task(n)["user_id"]==ILYA
    assert agent.staff_v14.task(n)["assigned_by"]==STAS
    assert store.get_item(n)["status"]=="approved"


def test_stale_report_review_cannot_close_a_new_report(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    agent.process(msg(20,ARTEM,STAFF,f"/report {n} первый отчёт"))
    drain(s,store,api)
    rev=agent.staff_v14.task(n)["revision"]
    old=f"r14:close:{n}:{rev}"
    old_mid=button(store,OWNER,old)
    ret=f"r14:return:{n}:{rev}"
    agent.process(callback(21,OWNER,OWNER,button(store,OWNER,ret),ret))
    agent.process(msg(22,ARTEM,STAFF,f"/report {n} новый отчёт"))
    drain(s,store,api)
    agent.process(callback(23,OWNER,OWNER,old_mid,old))
    assert store.get_item(n)["status"]=="approved"
    current=f"r14:close:{n}:{agent.staff_v14.task(n)['revision']}"
    agent.process(callback(24,OWNER,OWNER,button(store,OWNER,current),current))
    assert store.get_item(n)["status"]=="done"


def test_reminder_channel_switch_is_not_duplicate(setup):
    s,store,agent,api=setup
    create_task(setup)
    assert len(out(store,"r14:group:reminder:assigned:"))==1
    agent.process(msg(20,ARTEM,ARTEM,"/start"))
    agent.staff_v14.tick(today())
    assert not out(store,"r14:personal:reminder:assigned:")


def test_other_group_members_can_read_shared_board_but_not_report(setup):
    s,store,agent,api=setup
    n=create_task(setup)
    agent.process(msg(20,666,ALL,"/tasks"))
    assert f"#{n}" not in out(store,"r14:group:20")[0]["text"]
    agent.process(msg(21,666,ALL,f"/report {n} сделано"))
    assert agent.staff_v14.task(n)["reported_at"] is None


def test_natural_task_without_colon_is_pending(setup):
    s,store,agent,api=setup
    agent.process(msg(20,OWNER,OWNER,"Джек, поставь задачу Артёму проверить турнир"))
    row=store.conn.execute("SELECT id,status,summary FROM work_items").fetchone()
    assert row["status"]=="pending" and row["summary"]=="проверить турнир"
    assert agent.staff_v14.task(row["id"])["user_id"]==ARTEM


def test_all_staff_task_only_stays_in_all_staff(setup):
    s,store,a,api=setup
    n=create_task(setup,origin=ALL,author=STAS)
    assert {r["target_chat_id"] for r in out(store,"r14:card:")}=={ALL}
    a.process(msg(20,STAS,STAS,"/start"))
    a.process(msg(21,ARTEM,ALL,f"/report {n} результат для ALL"))
    a.staff_v14.tick(today())
    assert {r["target_chat_id"] for r in out(store,"r14:review:")}=={STAS}
    assert not out(store,"r14:origin_report:")
    assert not any(r["target_chat_id"]==STAFF and "результат для ALL" in r["text"] for r in store.pending_outgoing())


def test_private_report_goes_to_origin_and_creator_only(setup):
    s,store,a,api=setup
    n=create_task(setup,author=STAS)
    a.process(msg(20,STAS,STAS,"/start"))
    a.process(msg(21,ARTEM,ARTEM,"/start"))
    a.process(msg(22,ARTEM,ARTEM,f"/report {n} отчёт из лички",photo=[{"file_id":"proof-file"}]))
    assert {r["target_chat_id"] for r in out(store,"r14:origin_report:")}=={STAFF}
    assert {r["target_chat_id"] for r in out(store,"r14:review:")}=={STAS}
    assert {r["target_chat_id"] for r in out(store,"r14:proof:")}=={STAFF,STAS}
    drain(s,store,api)
    assert {p["chat_id"] for m,p in api.calls if m=="sendPhoto"}=={STAFF,STAS}
    assert not any(p["chat_id"]==ALL for m,p in api.calls)


def test_private_task_stays_private_and_report_only_to_author(setup):
    s,store,a,api=setup
    a.process(msg(20,STAS,STAS,"/start"))
    a.process(msg(21,STAS,STAS,"/newtask Артём | Частное поручение"))
    n=store.conn.execute("SELECT id FROM work_items").fetchone()[0]
    assert a.staff_v14.origin(a.staff_v14.task(n))==(STAS,STAS)
    store.review(n,"pending","approved",OWNER)
    a.staff_v14.tick(today())
    assert not out(store,"r14:card:")
    assert out(store,"r14:private:undelivered:")
    a.process(msg(22,ARTEM,ARTEM,"/start"))
    a.staff_v14.tick(today())
    a.process(msg(23,ARTEM,STAFF,f"/report {n} готово"))
    assert not a.staff_v14.task(n)["reported_at"]
    a.process(msg(24,ARTEM,ARTEM,f"/report {n} приватный результат"))
    assert {r["target_chat_id"] for r in out(store,"r14:review:")}=={STAS}
    assert not out(store,"r14:origin_report:")


def test_reassign_does_not_change_report_recipient(setup):
    _,store,a,_=setup
    n=create_task(setup,author=STAS)
    a.process(msg(20,STAS,STAS,"/start"))
    a.staff_v14.assign(n,ILYA,OWNER)
    a.process(msg(21,ILYA,STAFF,f"/report {n} новый исполнитель"))
    assert {r["target_chat_id"] for r in out(store,"r14:review:")}=={STAS}


def test_unknown_legacy_author_no_guessed_dm(setup):
    _,store,a,_=setup
    finding=Finding(True,"Проверить воду","operations",assignee="Артём")
    n=store.create_item(update_id=50,chat_id=STAFF,message_id=50,source_type="operations",text="Артём, проверить воду",finding=finding)
    a.manager.capture(n,finding,"Артём, проверить воду")
    store.review(n,"pending","approved",OWNER)
    a.staff_v14.tick(today())
    a.process(msg(51,ARTEM,STAFF,f"/report {n} готово"))
    assert a.staff_v14.task(n)["reported_at"]
    assert not out(store,"r14:review:")


def test_legacy_mirrored_card_redacted_not_reposted(setup):
    s,store,a,api=setup
    n=create_task(setup)
    # Simulate an old R1.4 card that has already been delivered.
    with store.conn:
        oid=store.queue(f"r14:card:{ALL}:{n}:1",ALL,"Старая карточка STAFF")
        store.sent(oid,999)
        store.conn.execute("INSERT INTO r14_render(kind,chat_id,item_id,version,signature,base_id) VALUES('card',?,?,?,?,?)",(ALL,n,1,"legacy",oid))
    a.staff_v14.tick(today())
    drain(s,store,api)
    assert any(m=="editMessageText" and p["chat_id"]==ALL and p["message_id"]==999 and "перенесена" in p["text"] for m,p in api.calls)
    assert not any(m=="sendMessage" and p["chat_id"]==ALL for m,p in api.calls)


def test_old_pending_review_to_wrong_manager_is_blocked(setup):
    s,store,a,api=setup
    n=create_task(setup)
    a.process(msg(20,STAS,STAS,"/start"))
    drain(s,store,api)
    with store.conn:
        store.queue(f"r14:review:{n}:60:{STAS}",STAS,"старый дубль отчёта")
    drain(s,store,api)
    assert not any("старый дубль" in p.get("text","") for m,p in api.calls)


def test_live_group_origin_captured_from_sender_not_approver(setup):
    _,store,a,_=setup
    a.process(msg(20,STAS,STAFF,"Артём, нужно проверить воду"))
    row=store.conn.execute("SELECT id FROM work_items WHERE update_id=20").fetchone()
    assert row is not None
    item=store.get_item(row[0])
    assert a.staff_v14.origin(item)==(STAFF,STAS)


def compact_proposal(setup,update,summary,action):
    s,store,agent,api=setup
    finding=Finding(True,summary,"operations")
    n=store.create_item(update_id=update,chat_id=STAFF,message_id=update,source_type="operations",text=summary,finding=finding)
    agent.staff_v14.remember_origin(n,STAFF,OWNER)
    agent.manager.capture(n,finding,summary)
    assert agent.dialogue.suggest(item_id=n,role="operations",chat_id=STAFF,message_id=update,text=summary,finding=finding)
    drain(s,store,api)
    data=f"hj:task:{action}:{n}"
    mid=button(store,STAFF,data)
    agent.process(callback(update+1,OWNER,STAFF,mid,data))
    agent.staff_v14.tick(today())
    drain(s,store,api)
    return n,mid

def test_compact_proposal_and_two_independent_problem_replies(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,m=compact_proposal(setup,20,"Проверить ящик пива","artem")
    q,k=compact_proposal(setup,30,"Проверить холодильник","artem")
    assert n!=q and m!=k
    assert not out(store,"task-decision:")
    assert not out(store,"r14:card:")
    assert button(store,STAFF,f"r14:issue:{n}")==m
    before=len([x for x in api.calls if x[0]=="sendMessage" and x[1]["chat_id"]==STAFF])
    a.process(callback(40,ARTEM,STAFF,m,f"r14:issue:{n}"))
    a.process(callback(41,ARTEM,STAFF,k,f"r14:issue:{q}"))
    drain(s,store,api)
    assert store.conn.execute("SELECT COUNT(*) FROM r14_card_inputs").fetchone()[0]==2
    a.process(msg(42,ARTEM,STAFF,"Ящик уже принят",reply_to_message={"message_id":m}))
    a.process(msg(43,ARTEM,STAFF,"Не охлаждает",reply_to_message={"message_id":k}))
    a.staff_v14.tick(today())
    drain(s,store,api)
    assert a.staff_v14.task(n)["issue"]=="Ящик уже принят"
    assert a.staff_v14.task(q)["issue"]=="Не охлаждает"
    assert not out(store,"r14:prompt:")
    assert len([x for x in api.calls if x[0]=="sendMessage" and x[1]["chat_id"]==STAFF])==before
    assert any(x[0]=="editMessageText" and x[1]["message_id"]==m and "Ящик уже принят" in x[1]["text"] for x in api.calls)

def test_compact_shift_waits_for_confirmed_arrival_and_records_time(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,m=compact_proposal(setup,20,"Проверить поставку","shift")
    assert a.staff_v14.task(n)["user_id"] is None
    a.process(msg(30,ARTEM,STAFF,"Я тут"))
    a.process(msg(31,ARTEM,STAFF,"Я тут"))
    assert not a.staff_v14.attendance()
    assert len(out(store,"r14:attendance:clarify:"))==1
    drain(s,store,api)
    prompt=out(store,"r14:attendance:clarify:")[0]["sent_message_id"]
    arrival=(datetime.now(MSK)-timedelta(minutes=1)).strftime("%H:%M")
    if arrival>datetime.now(MSK).strftime("%H:%M"):
        arrival="00:00"
    a.process(msg(32,ILYA,STAFF,"Да, в "+arrival,reply_to_message={"message_id":prompt}))
    assert a.staff_v14.task(n)["user_id"] is None
    a.process(msg(33,ARTEM,STAFF,"Да, в "+arrival,reply_to_message={"message_id":prompt}))
    assert a.staff_v14.attendance()[ARTEM][0]=="present"
    assert a.staff_v14.task(n)["user_id"]==ARTEM
    assert store.conn.execute("SELECT clock FROM r14_arrivals WHERE user_id=?",(ARTEM,)).fetchone()[0]==arrival
    a.staff_v14.mark_attendance(ILYA,"На месте")
    a.staff_v14.sync()
    assert a.staff_v14.task(n)["user_id"]==ARTEM
    drain(s,store,api)
    assert any(x[0]=="editMessageText" and x[1]["message_id"]==prompt for x in api.calls)

def test_compact_roster_and_first_claim_wins(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    a.process(msg(5,OWNER,OWNER,"/team_add 203 Роман"))
    assert a.staff_v14.team()["u203"]==203
    assert a.staff_v14.active()
    n,m=compact_proposal(setup,20,"Проверить воду","u203")
    assert a.staff_v14.task(n)["user_id"]==203
    q,k=compact_proposal(setup,30,"Проверить посуду","claimshift")
    a.process(callback(40,ARTEM,STAFF,k,f"r14:take:{q}"))
    assert a.staff_v14.task(q)["user_id"] is None
    a.staff_v14.mark_attendance(ARTEM,"На смене")
    a.staff_v14.mark_attendance(203,"На смене")
    a.process(callback(41,203,STAFF,k,f"r14:take:{q}"))
    a.process(callback(42,ARTEM,STAFF,k,f"r14:take:{q}"))
    assert a.staff_v14.task(q)["user_id"]==203
    assert a.staff_v14.task(q)["accepted_at"]

def test_compact_assignment_and_deadline_digest_not_message_per_task(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,_=compact_proposal(setup,20,"Проверить воду","artem")
    q,_=compact_proposal(setup,30,"Проверить холодильник","artem")
    now=datetime.now(timezone.utc)
    due=(now+timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
    store.conn.execute("UPDATE task_details SET due_at_utc=? WHERE item_id IN (?,?)",(due,n,q))
    a.staff_v14.tick(now)
    a.staff_v14.tick(now)
    rows=out(store,"r14:group:compact-digest:")
    assert len(rows)==1
    assert f"#{n}" in rows[0]["text"] and f"#{q}" in rows[0]["text"]
    assert not out(store,"r14:group:reminder:assigned:")


def test_compact_plain_reply_is_task_note_not_a_status_change(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,m=compact_proposal(setup,20,"Проверить ящик","artem")
    a.process(msg(32,ARTEM,STAFF,"Ящик был принят вчера",reply_to_message={"message_id":20}))
    assert a.staff_v14.task(n)["status"]=="approved"
    assert not a.staff_v14.task(n)["reported_at"]
    assert store.conn.execute("SELECT body FROM r14_task_comments WHERE item_id=?",(n,)).fetchone()[0]=="Ящик был принят вчера"
    drain(s,store,api)
    assert any(x[0]=="editMessageText" and x[1]["message_id"]==m and "Ящик был принят вчера" in x[1]["text"] for x in api.calls)
    a.process(callback(33,ARTEM,STAFF,m,f"r14:issue:{n}"))
    drain(s,store,api)
    a.process(msg(34,ARTEM,STAFF,"Нет накладной",reply_to_message={"message_id":m}))
    drain(s,store,api)
    a.process(callback(35,ILYA,STAFF,m,f"r14:resolved:{n}"))
    assert a.staff_v14.task(n)["issue"]=="Нет накладной"
    a.process(callback(36,ARTEM,STAFF,m,f"r14:resolved:{n}"))
    assert not a.staff_v14.task(n)["issue"]
    assert a.staff_v14.task(n)["status"]=="approved"
    assert not out(store,"r14:prompt:")

def test_compact_stale_reassignment_menu_cannot_override_new_assignment(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,m=compact_proposal(setup,20,"Проверить воду","artem")
    a.process(callback(30,OWNER,STAFF,m,f"r14:choose:{n}"))
    drain(s,store,api)
    data=f"r14:pick:{n}:{ILYA:x}"
    menu=button(store,OWNER,data)
    a.staff_v14.assign(n,ILYA,OWNER)
    a.staff_v14.assign(n,ARTEM,OWNER)
    a.process(callback(31,OWNER,OWNER,menu,data))
    assert a.staff_v14.task(n)["user_id"]==ARTEM

def test_compact_unrelated_reply_does_not_infer_attendance(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    a.process(msg(30,ARTEM,STAFF,"Я тут",reply_to_message={"message_id":29,"text":"Кто в общем чате?"}))
    assert not a.staff_v14.attendance()
    assert not out(store,"r14:attendance:clarify:")
    a.process(msg(31,ARTEM,STAFF,"Я тут"))
    drain(s,store,api)
    a.process(msg(32,ARTEM,STAFF,"Нет"))
    assert not a.staff_v14.attendance()
    assert not store.conn.execute("SELECT 1 FROM r14_attendance_query").fetchone()


def test_owner_progress_only_substantial_scoped_and_deduplicated(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,m=compact_proposal(setup,20,"Проверить поставку","artem")
    a.process(callback(30,ARTEM,STAFF,m,f"r14:accept:{n}"))
    a.process(msg(31,ARTEM,STAFF,"Ок, посмотрю",reply_to_message={"message_id":m}))
    a.process(msg(32,ARTEM,STAFF,"Ещё не заказал",reply_to_message={"message_id":m}))
    assert not out(store,"r14:owner-progress:")
    a.process(msg(33,ARTEM,STAFF,"Поставщик подтвердил замену ящика",reply_to_message={"message_id":m}))
    a.process(msg(34,ARTEM,STAFF,"Поставщик подтвердил замену ящика",reply_to_message={"message_id":m}))
    rows=out(store,"r14:owner-progress:")
    assert len(rows)==1 and rows[0]["target_chat_id"]==OWNER
    assert "Поставщик подтвердил замену ящика" in rows[0]["text"]
    assert a.staff_v14.task(n)["status"]=="approved"
    assert not a.staff_v14.task(n)["reported_at"]
    drain(s,store,api)
    assert button(store,OWNER,f"r14:open:{n}")
    a.process(callback(35,ARTEM,STAFF,m,f"r14:progress:{n}"))
    drain(s,store,api)
    a.process(msg(36,ARTEM,STAFF,"Согласование на втором этапе",reply_to_message={"message_id":m}))
    assert len(out(store,"r14:owner-progress:"))==2
    other=create_task(setup,author=STAS)
    other_mid=button(store,STAFF,f"r14:issue:{other}")
    a.process(msg(37,ARTEM,STAFF,"Получил товар",reply_to_message={"message_id":other_mid}))
    assert len(out(store,"r14:owner-progress:"))==2

def test_owner_progress_shift_assignment_and_existing_report_no_double_notice(setup,monkeypatch):
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    s,store,a,api=setup
    n,m=compact_proposal(setup,20,"Проверить воду","shift")
    assert not out(store,"r14:owner-progress:")
    a.staff_v14.mark_attendance(ARTEM,"На смене")
    a.staff_v14.tick(today())
    a.staff_v14.tick(today())
    drain(s,store,api)
    assert len(out(store,"r14:owner-progress:"))==1
    a.process(msg(40,ARTEM,STAFF,f"/report {n} Вода проверена"))
    assert len(out(store,"r14:owner-progress:"))==1
    assert len([r for r in out(store,f"r14:review:{n}:") if r["target_chat_id"]==OWNER])==1
    drain(s,store,api)
    data=f"r14:close:{n}:{a.staff_v14.task(n)['revision']}"
    a.staff_v14.tick(today())
    drain(s,store,api)
    a.process(callback(41,STAS,STAFF,button(store,STAFF,data),data))
    assert a.staff_v14.task(n)["status"]=="done"
    assert len(out(store,"r14:owner-progress:"))==2


@pytest.mark.parametrize("message",[
    "13:55 пришел","В 13:55 пришёл","Я в 13:55 уже в клубе",
    "13:55 на месте","Пришёл в 13:55","Я приехал в клуб в 13:55",
])
def test_explicit_arrival_clock_word_order(setup,monkeypatch,message):
    from ops_agent.staff_v14 import explicit_arrival_clock
    from ops_agent.attendance_recovery import decode
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED","true")
    monkeypatch.setenv("HJOPS_AGENT_DETERMINISTIC_ENABLED","true")
    s,store,agent,api=setup
    desk=agent.staff_v14
    now=today(13,58)
    assert explicit_arrival_clock(message).groups()==("13","55")
    assert decode(message,now)==("present","","13:55")
    assert desk.clarify_attendance(200,{"message_id":200},STAFF,ARTEM,message,now)
    assert desk.attendance(now)[ARTEM][0]=="present"
    assert store.conn.execute("SELECT clock FROM r14_arrivals WHERE user_id=?",(ARTEM,)).fetchone()[0]=="13:55"
    desk.tick(today(14))
    prompts=out(store,"r14:attendance:ask:")
    assert len(prompts)==1 and "Илья" in prompts[0]["text"] and "Артём" not in prompts[0]["text"]

@pytest.mark.parametrize("message",[
    "13:55 приду","13:55 буду на месте","13:55 не пришел",
    "13:55 пришел Артём","Вчера в 13:55 пришел","13:55 пришел?",
])
def test_explicit_arrival_does_not_infer_from_future_or_third_person(message):
    from ops_agent.staff_v14 import explicit_arrival_clock
    from ops_agent.attendance_recovery import decode
    assert explicit_arrival_clock(message) is None
    assert decode(message,today(13,58)) is None


@pytest.fixture
def opening(setup, monkeypatch):
    from ops_agent import staff_v14, operational_context
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 25, 15, 2, tzinfo=MSK).astimezone(tz)
    monkeypatch.setattr(staff_v14, "datetime", Clock)
    monkeypatch.setattr(operational_context, "datetime", Clock)
    monkeypatch.setenv("HJOPS_STAFF_COMPACT_ENABLED", "true")
    monkeypatch.setenv("HJOPS_AGENT_DETERMINISTIC_ENABLED", "true")
    return setup


@pytest.mark.parametrize("phrase", [
    "Пришел 13.50", "Я пришёл в 13:50", "В 13:50 пришёл в клуб",
    "На месте с 13:50", "Я уже в клубе с 13:50", "Я пришла в 13:50",
    "Привет, я пришёл в 13:50", "Пришел в 13:50, открываю клуб",
    "Я пришёл в клуб в 13:50", "Пришёл 13:50 ✅",
    "Я сегодня с 13:50 на смене", "В клуб приехал в 13:50",
])
def test_opening_natural_time(opening, phrase):
    s, store, a, api = opening
    a.process(msg(10, ARTEM, STAFF, phrase))
    assert a.staff_v14.attendance() == {ARTEM: ("present", "")}
    assert "13:50" in a.staff_v14.arrival_label(ARTEM)
    assert a.staff_v14.shift_sources()[0]["message_id"] == 10


@pytest.mark.parametrize("phrase", [
    "Я на месте, но сегодня не работаю", "Я в пути домой", "В пути за льдом",
    "Илья сказал, что опаздываю", "Я на месте, но смена завтра",
    "Если я пришёл в 13:50", "Глеб в пути", "Я не на смене",
    "Я пришла в 16:30", "Я уже в клубе с 13:50?", "В 13:50",
    "Мы ещё не пришли к 13:50", "Я пришёл в 13:50 или 14:00",
    "Я на месте, шучу", "Я на месте, но только за вещами",
])
def test_no_false_self_report(opening, phrase):
    _, _, a, _ = opening
    a.process(msg(10, ARTEM, STAFF, phrase))
    assert not a.staff_v14.attendance()


@pytest.mark.parametrize("speaker", [ILYA, OWNER, STAS])
def test_other_report_private_scope_and_repeat(opening, speaker):
    from ops_agent.agent_tools import DomainTools
    s, store, a, api = opening
    update = msg(10, speaker, STAFF, "артём глеб пришли к 13:50")
    a.process(update)
    a.process(update)
    assert not a.staff_v14.attendance()
    owner = DomainTools(s, store).staff({}, None)["data"]
    rows = owner["sources"]
    assert {r["person"] for r in rows} == {"Артём", "Глеб"}
    assert len(rows) == 2 and all(r["sender_id"] == speaker for r in rows)
    assert all(r["source"] == ("manager_report" if speaker != ILYA else "peer_report") for r in rows)
    assert "к 13:50" in owner["shift"] and "Глеб" in owner["shift"]
    assert "Глеб" not in a.staff_v14.shift_text()
    assert not store.conn.execute("SELECT 1 FROM work_items").fetchone()


def test_we_split_without_marking_colleague(opening):
    s, store, a, api = opening
    a.process(msg(10, ARTEM, STAFF, "Мы с Глебом на месте с 13:50"))
    assert a.staff_v14.attendance() == {ARTEM: ("present", "")}
    assert "13:50" in a.staff_v14.arrival_label(ARTEM)
    assert {r["source"] for r in a.staff_v14.shift_sources()} == {"self", "peer_report"}
    a.staff_v14.remind(datetime(2026,12,25,14,30,tzinfo=MSK))
    note = out(store,"r14:attendance:ask:")[0]["text"]
    assert "Артём" not in note and "Илья" in note


@pytest.mark.parametrize("reply", ["В 13:50", "Да, в 13:50", "13.50"])
def test_opening_targeted_answer(opening, reply):
    s, store, a, api = opening
    a.process(msg(10, ARTEM, STAFF, "Я на месте"))
    a.process(msg(11, ARTEM, STAFF, "Я на месте"))
    assert len(out(store,"r14:attendance:clarify:")) == 1
    drain(s,store,api)
    a.process(msg(12, ILYA, STAFF, reply))
    a.process(msg(13, ARTEM, STAFF, reply, reply_to_message={"message_id":3456}))
    assert not a.staff_v14.attendance()
    a.process(msg(14, ARTEM, STAFF, reply))
    assert a.staff_v14.attendance() == {ARTEM: ("present", "")}
    assert "13:50" in a.staff_v14.arrival_label(ARTEM)


def test_late_does_not_cancel_arrival(opening):
    _, _, a, _ = opening
    for i, t in enumerate(["Я пришёл в 13:50","Я в пути домой","Глеб в пути","Опаздываю"], 10):
        a.process(msg(i, ARTEM, STAFF, t))
    assert a.staff_v14.attendance() == {ARTEM: ("present", "")}
    assert "13:50" in a.staff_v14.arrival_label(ARTEM)


def test_bounds_not_minutes(opening):
    _, _, a, _ = opening
    a.process(msg(10, ARTEM, STAFF, "Я приехал к 13:50"))
    assert a.staff_v14.attendance() == {ARTEM: ("present", "")}
    assert not a.staff_v14.arrival_label(ARTEM)
    assert "к 13:50" in a.staff_v14.shift_text(include_sources=True)


def test_no_cross_scope_or_forward(opening, monkeypatch):
    _, _, a, _ = opening
    for i, mode in enumerate(("true","false"), 10):
        monkeypatch.setenv("HJOPS_AGENT_DETERMINISTIC_ENABLED",mode)
        a.process(msg(i, ARTEM, STAFF, "Я на смене",forward_date=123))
        a.process(msg(i+10, ILYA, ALL, "Я пришёл в 13:50"))
        a.process(msg(i+20, 999, STAFF, "Артём в пути"))
    assert not a.staff_v14.attendance()
    assert not a.staff_v14.shift_sources()


def test_triage_is_not_an_order(opening):
    from ops_agent.task_admission import explicit_action, incident_signal
    s, store, a, _ = opening
    for i,t in enumerate(["Лёд кончился","Закончился лёд","Касса опять легла"], 10):
        assert incident_signal(t)
        a.process(msg(i, ILYA, STAFF, t))
    assert not incident_signal("В маршрутке не работает интернет")
    assert not explicit_action("Только не закажи опять лишнего")
    assert not store.conn.execute("SELECT 1 FROM work_items").fetchone()
    assert explicit_action("Илья, глянь, сколько там колы осталось")
    a.process(msg(20,OWNER,STAFF,"Илья, глянь, сколько там колы осталось"))
    assert store.conn.execute("SELECT COUNT(*) FROM work_items").fetchone()[0] == 1


def test_model_only_prompts_then_human_confirms(opening, monkeypatch):
    from dataclasses import replace
    s,store,a,api = opening
    a.staff_v14.s = a.settings = replace(s, dialogue_enabled=True,dialogue_chat_ids=frozenset({STAFF}))
    monkeypatch.setenv("HJOPS_API_BUDGET_ENABLED","true")
    calls = []
    def classify(text):
        assert not store.conn.in_transaction
        calls.append(text)
        return "ask_arrival"
    monkeypatch.setattr(a.staff_v14.analyzer,"shift_hint",classify,raising=False)
    for i, t in enumerate(["Я в пути домой", "Глеб в пути", "Я пока не на смене",
                           "Я уже у стойки, клуб открыл", "Я уже у стойки, клуб открыл"],10):
        a.process(msg(i, ARTEM, STAFF, t))
    assert calls == ["Я уже у стойки, клуб открыл"]
    assert not a.staff_v14.attendance()
    assert len(out(store,"r14:attendance:clarify:")) == 1
    drain(s,store,api)
    a.process(msg(25,ARTEM,STAFF,"В 13:47"))
    assert "13:47" in a.staff_v14.arrival_label(ARTEM)


@pytest.mark.parametrize("reason",["unavailable","wrong","no_budget","forward","other_chat","ordinary"])
def test_model_fails_closed(opening, monkeypatch, reason):
    from dataclasses import replace
    s,store,a,api = opening
    a.staff_v14.s = a.settings = replace(s, dialogue_enabled=True,dialogue_chat_ids=frozenset({STAFF}))
    monkeypatch.setenv("HJOPS_API_BUDGET_ENABLED","false" if reason=="no_budget" else "true")
    calls = []
    def classify(text):
        calls.append(text)
        if reason == "unavailable":
            raise TimeoutError()
        return {"mark":"present"}
    monkeypatch.setattr(a.staff_v14.analyzer,"shift_hint",classify,raising=False)
    a.process(msg(10,ARTEM,ALL if reason=="other_chat" else STAFF,
                  "Спасибо, до встречи" if reason=="ordinary" else "Я у стойки, клуб открыл",
                  **({"forward_date":123} if reason=="forward" else {})))
    assert bool(calls) == (reason in {"unavailable","wrong"})
    assert not a.staff_v14.attendance()
    assert not out(store,"r14:attendance:clarify:")


def test_same_time_bound_not_self_and_no_rewriting(opening):
    s,store,a,api = opening
    a.process(msg(10,ILYA,STAFF,"Артём пришёл на смену в 13:50"))
    assert not a.staff_v14.attendance()
    assert a.staff_v14.shift_sources()[0]["person"] == "Артём"
    a.process(msg(11,ARTEM,STAFF,"Я пришла в 13:57"))
    a.process(msg(12,ARTEM,STAFF,"Я уже в клубе с 13:45"))
    assert "13:57" in a.staff_v14.arrival_label(ARTEM)
    assert len(out(store,"r14:attendance:correction:"))==1
    a.process(msg(13,OWNER,OWNER,"/onshift"))
    drain(s, store, api)
    assert any(p.get("chat_id")==OWNER and "№10" in p.get("text","") for _,p in api.calls)


def test_archived_third_person_never_means_author():
    from ops_agent.attendance_recovery import decode
    assert decode("Глеб в пути, будет к 14:50",today(14)) is None


def test_time_reply_not_reused_for_another_day_or_thread(opening):
    s,store,a,api = opening
    a.process(msg(10,ARTEM,STAFF,"Я на месте"))
    drain(s,store,api)
    store.conn.execute("UPDATE r14_attendance_query SET created_at=datetime('now','-31 minutes')")
    a.process(msg(11,ARTEM,STAFF,"В 13:15"))
    a.process(msg(12,ARTEM,STAFF,"Я на месте",reply_to_message={"message_id":8888}))
    a.process(msg(13,ARTEM,STAFF,"Я на месте",date=1))
    assert not a.staff_v14.attendance()


def test_source_and_confirmation_not_duplicated_for_same_message(opening):
    s,store,a,api = opening
    request=msg(10,ARTEM,STAFF,"Привет, я пришла в 13:55")
    a.process(request)
    a.process({**request,"update_id":11})
    assert len(a.staff_v14.shift_sources())==1
    assert len(out(store,"r14:attendance:present:"))==1


def test_forecast_not_a_clock_or_arrival(opening):
    s,store,a,api = opening
    a.process(msg(10,ARTEM,STAFF,"Я буду в 15:10"))
    assert a.staff_v14.attendance()[ARTEM]==("late","в 15:10")
    a.process(msg(11,ARTEM,STAFF,"Я приехал около 14:50"))
    assert not a.staff_v14.arrival_label(ARTEM)
    assert "около 14:50" in a.staff_v14.shift_text(include_sources=True)
    assert a.staff_v14.attendance()[ARTEM]==("present","")


def test_only_current_chat_message_time_is_valid(opening):
    s,store,a,api = opening
    stamp=int(datetime(2026,12,25,13,30,tzinfo=MSK).timestamp())
    a.process(msg(12,ARTEM,STAFF,"Я на месте"))
    drain(s,store,api)
    a.process(msg(13,ARTEM,STAFF,"В 13:50",date=stamp))
    assert not a.staff_v14.attendance()


def test_rule_engine_cannot_auto_accept_a_quoted_command(opening):
    from ops_agent.task_admission import explicit_action
    assert not explicit_action("Он сказал «проверь кассу»")
    assert not explicit_action("Не надо заказывать лёд")
    assert explicit_action("Илья, посмотри, сколько осталось воды")
