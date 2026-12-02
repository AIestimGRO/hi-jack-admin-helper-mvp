"""Memory, media, checklist — scoped behavior and regression on real routing."""
import json
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent.ai import Finding,RuleAnalyzer
from ops_agent.bot import deliver_pending, TelegramAPI, TelegramError
from ops_agent.core import OperationsAgent,Settings,Store
from ops_agent.iiko import MSK
from ops_agent.media_v1 import analyze_images,transcribe,media_info,MAX_BYTES
from ops_agent.shift_checklist import parse_template

OWNER=101
ARTEM=201
ILYA=202
STAFF=-1001
EXPRESS=-1002
ALL=-1003
COMMENTS=-1004
JPEG=b"\xff\xd8\xff"+b"test-photo"
VOICE=b"OggS"+b"test-voice"


class Analyzer:
    model="test-model"
    def __init__(self):
        self.turns=[]
        self.client=SimpleNamespace(
            responses=SimpleNamespace(create=Mock(return_value=SimpleNamespace(output_text="На фото подготовленный стол."))),
            audio=SimpleNamespace(transcriptions=SimpleNamespace(create=Mock(return_value=SimpleNamespace(text="Проверь воду")))))
    def analyze(self,text,*,strategic=False):
        return Finding(False,"","operations")
    def dialogue_turn(self,*,role,topic,message,context,direct):
        self.turns.append(dict(role=role,topic=topic,message=message,context=context,direct=direct))
        return {"same_topic":True,"should_reply":True,"topic":"Тест","reply":"Принято, обсуждаем."}


class API:
    def __init__(self): self.calls=[];self.n=10000
    def call(self,method,payload):
        self.calls.append((method,payload))
        self.n+=1
        return {"message_id":payload.get("message_id",self.n)}


def msg(n,user,chat,text="",**extra):
    return {"update_id":n,"message":{"message_id":n,"chat":{"id":chat,"type":"private" if user==chat else "supergroup"},
        "from":{"id":user,"is_bot":False},"text":text,**extra}}


def callback(n,user,chat,mid,data):
    return {"update_id":n,"callback_query":{"data":data,"from":{"id":user,"is_bot":False},
             "message":{"chat":{"id":chat,"type":"supergroup"},"message_id":mid}}}


def now_at(hour=14,minute=0):
    return datetime.now(MSK).replace(hour=hour,minute=minute,second=0,microsecond=0)


def drain(settings,store,api):
    for _ in range(20):
        if not store.pending_outgoing(): return
        deliver_pending(api,settings,store)
    assert not store.pending_outgoing()


@pytest.fixture
def env(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_IIKO_ENABLED","false")
    # Keep checklist callback/issue timestamps in the same operating day
    # regardless of when the test runner starts.
    import ops_agent.shift_checklist as shift_module
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return now_at(14,5).astimezone(tz or MSK)
    monkeypatch.setattr(shift_module,"datetime",Clock)
    settings=Settings(owner_user_id=OWNER,operations_chat_ids=frozenset({STAFF}),
        strategy_chat_ids=frozenset({EXPRESS}),staff_chat_ids=frozenset({ALL}),
        comments_chat_ids=frozenset({COMMENTS}),multichat_enabled=True,sending_enabled=True,
        management_enabled=True,dialogue_enabled=True,dialogue_chat_ids=frozenset({STAFF,EXPRESS,ALL}),
        task_suggestions_enabled=True,task_suggestion_chat_ids=frozenset({STAFF}))
    store=Store(tmp_path/"ops.sqlite")
    a=Analyzer()
    agent=OperationsAgent(settings,store,analyzer=a,strategy_analyzer=a,dialogue_analyzer=a)
    agent.process(msg(1,OWNER,OWNER,f"/team_setup {ARTEM} {ILYA}"))
    yield settings,store,agent,a,API()
    store.conn.close()


def outgoing(store,prefix):
    return store.conn.execute("SELECT * FROM outgoing WHERE event_key LIKE ? ORDER BY id",(prefix+"%",)).fetchall()


def test_explicit_introduction_survives_restart_and_topic_expiry(env):
    s,store,a,model,api=env
    a.process(msg(2,303,EXPRESS,"Джек, меня зовут Роман"))
    for n in range(3,18):
        a.process(msg(n,304,EXPRESS,"обычная переписка"))
    with store.conn:
        store.conn.execute("UPDATE dialogue_sessions SET updated_at=datetime('now','-1 day')")
    new=OperationsAgent(s,store,analyzer=model,strategy_analyzer=model)
    new.process(msg(20,303,EXPRESS,"Джек, как меня зовут?"))
    assert outgoing(store,"dialogue:20")[0]["text"]=="Тебя зовут Роман."
    assert new.memory_v2.identity(EXPRESS,303)[0]=="Роман"


def test_recover_yesterday_intro_from_retained_observations(env):
    _,store,a,model,_=env
    with store.conn:
        store.conn.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body,first_seen) VALUES(?,?,?,?,?,datetime('now','-1 day'))",
            (EXPRESS,990,"strategy",405,"Джек, меня зовут Роксана"))
    a.process(msg(20,405,EXPRESS,"Джек, как меня зовут?"))
    assert outgoing(store,"dialogue:20")[0]["text"]=="Тебя зовут Роксана."


def test_profile_name_is_not_role_or_authorization(env):
    s,store,a,_,_=env
    a.process(msg(2,303,STAFF,"Джек, меня зовут Ислам"))
    assert a.memory_v2.identity(STAFF,303)==("Ислам","","представился")
    a.process(msg(3,303,STAFF,"/person_set 303 | Ислам"))
    assert not store.conn.execute("SELECT 1 FROM rmem_verified").fetchone()
    assert a.memory_v2.roster()[OWNER][1]=="владелец"


def test_verified_employee_id_overrides_false_name(env):
    _,_,a,_,_=env
    a.process(msg(2,ARTEM,STAFF,"Джек, меня зовут Роман"))
    assert a.memory_v2.identity(STAFF,ARTEM)[0]=="Артём"


def test_owner_can_confirm_names_without_changing_permissions(env):
    _,store,a,_,_=env
    a.process(msg(2,303,EXPRESS,"Привет",**{"from":{"id":303,"is_bot":False,"first_name":"Roman"}}))
    a.process(msg(3,OWNER,OWNER,"/person_set 303 | Роман"))
    assert a.memory_v2.identity(EXPRESS,303)==("Роман","","подтверждено")
    assert a.memory_v2.identity(STAFF,303)[0]=="Роман"
    assert 303 not in a.settings.task_approver_user_ids
    assert store.conn.execute("SELECT COUNT(*) FROM rmem_identity_audit WHERE source='owner'").fetchone()[0]==1


def test_forwarded_introduction_not_taken_as_sender_identity(env):
    _,_,a,_,_=env
    a.process(msg(2,303,EXPRESS,"Джек, меня зовут Роман",forward_origin={"type":"user","sender_user":{"id":444}}))
    # A legacy observation has no forward flag for user-to-user forwards.
    # Do not backfill a forwarded message from this new event.
    assert not a.memory_v2.identity(EXPRESS,303)[0]


def test_scoped_retrieval_never_leaks_express_or_comments(env):
    _,store,a,model,_=env
    with store.conn:
        for chat,role,body,n in [(EXPRESS,"strategy","РЕШЕНИЕ EXPRESS закрытая смета",901),
                                (STAFF,"operations","обсуждали смета воды",902),
                                (COMMENTS,"comments","закрытая смета комментарии",903)]:
            store.conn.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body,first_seen) VALUES(?,?,?,?,?,datetime('now','-1 day'))",(chat,n,role,303,body))
    a.process(msg(2,303,STAFF,"Джек, что вчера обсуждали про смету?"))
    context=model.turns[-1]["context"]
    assert "смета воды" in context and "РЕШЕНИЕ EXPRESS" not in context and "комментарии" not in context
    a.process(msg(3,OWNER,OWNER,f"/memory_find {EXPRESS} | смета"))
    assert any("РЕШЕНИЕ EXPRESS" in r["text"] for r in outgoing(store,"owner-response:"))
    assert "Чат не входит" in a.memory_v2.owner_command(f"/memory_find {COMMENTS} | смета")


def test_retrieval_beyond_recent_twelve(env):
    _,store,a,model,_=env
    with store.conn:
        store.conn.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body,first_seen) VALUES(?,?,?,?,?,datetime('now','-1 day'))",
                           (EXPRESS,900,"strategy",303,"Предложение: новогодний фотозонный декор"))
    for n in range(2,18): a.process(msg(n,303,EXPRESS,"нейтральные сообщения"))
    a.process(msg(20,303,EXPRESS,"Джек, вспомни фотозонный декор"))
    assert "Предложение: новогодний фотозонный декор" in model.turns[-1]["context"]


def test_no_media_calls_by_default_and_no_automatic_public_media(env):
    _,store,a,model,_=env
    a.media_v1.download=Mock(return_value=JPEG)
    a.process(msg(2,OWNER,OWNER,photo=[{"file_id":"f"}]))
    a.process(msg(3,303,STAFF,"Джек, посмотри",photo=[{"file_id":"f"}]))
    a.process(msg(4,303,COMMENTS,"Джек, посмотри",photo=[{"file_id":"f"}]))
    assert not a.media_v1.download.called
    assert not model.client.responses.create.called


def test_photo_private_optin_uses_actual_image_bytes_not_token_url(env):
    _,store,a,model,_=env
    a.media_v1.download=Mock(return_value=JPEG)
    a.process(msg(2,OWNER,OWNER,"/media_on"))
    a.process(msg(3,OWNER,OWNER,photo=[{"file_id":"f"}]))
    a.media_v1.download.assert_called_once_with("f",MAX_BYTES)
    payload=model.client.responses.create.call_args.kwargs
    assert payload["store"] is False
    assert payload["input"][0]["content"][1]["image_url"].startswith("data:image/jpeg;base64,")
    assert "На фото" in outgoing(store,"owner-media:3")[0]["text"]
    assert not store.conn.execute("SELECT 1 FROM work_items").fetchone()


def test_group_explicit_media_only_and_threaded_reply(env):
    s,store,a,model,api=env
    a.media_v1.download=Mock(return_value=JPEG)
    a.process(msg(2,OWNER,OWNER,f"/media_chat {STAFF} on"))
    a.process(msg(3,303,STAFF,photo=[{"file_id":"f"}]))
    a.process(msg(4,303,STAFF,"Джек, что видно?",photo=[{"file_id":"f"}]))
    a.process(msg(5,303,EXPRESS,"Джек, что видно?",photo=[{"file_id":"f"}]))
    assert a.media_v1.download.call_count==1
    row=outgoing(store,"dialogue:media:4")[0]
    assert row["target_chat_id"]==STAFF and row["reply_message_id"]==4
    drain(s,store,api)
    assert any(m=="sendMessage" and p.get("reply_parameters",{}).get("message_id")==4 for m,p in api.calls)


def test_reply_to_photo_with_vision(env):
    _,store,a,_,_=env
    a.media_v1.download=Mock(return_value=JPEG)
    a.process(msg(2,OWNER,OWNER,f"/media_chat {STAFF} on"))
    a.process(msg(3,303,STAFF,"/vision",reply_to_message={"message_id":700,"photo":[{"file_id":"photo-reply"}]}))
    a.media_v1.download.assert_called_once_with("photo-reply",MAX_BYTES)


def test_voice_is_transcribed_but_not_executed(env):
    _,store,a,model,_=env
    a.media_v1.download=Mock(return_value=VOICE)
    a.process(msg(2,OWNER,OWNER,"/media_on"))
    a.process(msg(3,OWNER,OWNER,voice={"file_id":"v","duration":5}))
    assert model.client.audio.transcriptions.create.call_count==1
    assert "Проверь воду" in outgoing(store,"owner-media:3")[0]["text"]
    assert not store.conn.execute("SELECT 1 FROM work_items").fetchone()


def test_gif_samples_frames_when_requested(env,monkeypatch):
    _,store,a,model,_=env
    import ops_agent.media_v1 as media
    extract=Mock(return_value=[("image/jpeg",JPEG),("image/jpeg",JPEG+b"2")])
    monkeypatch.setattr(media,"extract_frames",extract)
    a.media_v1.download=Mock(return_value=b"GIF89a-test")
    a.process(msg(2,OWNER,OWNER,"/media_on"))
    a.process(msg(3,OWNER,OWNER,animation={"file_id":"g","duration":2}))
    assert extract.called
    assert len(model.client.responses.create.call_args.kwargs["input"][0]["content"])==3
    assert "выборочных кадров" in outgoing(store,"owner-media:3")[0]["text"]


def test_media_limit_and_oversize_do_not_download(env):
    _,store,a,_,_=env
    a.media_v1.download=Mock(return_value=JPEG)
    a.process(msg(2,OWNER,OWNER,"/media_on"))
    a.process(msg(3,OWNER,OWNER,photo=[{"file_id":"large","file_size":MAX_BYTES+1}]))
    assert not a.media_v1.download.called
    with store.conn:
        for n in range(100,120):
            store.conn.execute("INSERT INTO rmedia_log(update_id,chat_id,sender_id,message_id,kind,status) VALUES(?,?,?,?,?,?)",(n,OWNER,OWNER,n,"image","ok"))
    a.process(msg(4,OWNER,OWNER,photo=[{"file_id":"f"}]))
    assert not a.media_v1.download.called
    assert "Лимит" in outgoing(store,"owner-media:4")[0]["text"]


def test_download_rejects_traversal_and_external_urls(monkeypatch):
    api=TelegramAPI("fake")
    for path in ["../secret","https://example.com/a","/absolute","photos/../secret","photos/%2e%2e/x"]:
        monkeypatch.setattr(api,"call",lambda *a,**k:{"file_path":path})
        with pytest.raises(TelegramError): api.download_file("id",10)


TEMPLATE="open|Чистая посуда\npre|Проверить стеки\nduring|Вести учёт\nclose|Закрыть смену\nstandard|Вежливое общение"


def schedule(a):
    day=now_at().date()
    a.stock_v22.owner_command(f"/tournament_day {day} 19:00",OWNER,now_at(10))
    return day


def approve(a):
    result=a.shift_checklist.owner_command("/checklist_set\n"+TEMPLATE)
    assert "Проект" in result
    assert "утверждён" in a.shift_checklist.owner_command("/checklist_confirm 1")


def board(env):
    s,store,a,model,api=env
    schedule(a);approve(a)
    a.staff_v14.mark_attendance(ARTEM,"На месте",now_at())
    a.staff_v14.mark_attendance(ILYA,"На месте",now_at())
    a.shift_checklist.tick(now_at())
    drain(s,store,api)
    return outgoing(store,"r14:board:shift:")[0]


def test_template_validation_standards_are_not_actions():
    rows=parse_template(TEMPLATE)
    assert len(rows)==5 and rows[-1][0]=="standard"
    with pytest.raises(ValueError): parse_template("standard|только стандарт")
    with pytest.raises(ValueError): parse_template("unknown|пункт")
    with pytest.raises(ValueError): parse_template("open|одно\nopen|одно")


def test_no_checklist_without_approved_template_or_tournament(env):
    _,store,a,_,_=env
    schedule(a)
    a.shift_checklist.owner_command("/checklist_set\n"+TEMPLATE)
    a.shift_checklist.tick(now_at())
    assert not outgoing(store,"r14:board:shift:")
    a.shift_checklist.owner_command("/checklist_confirm 1")
    a.stock_v22.owner_command(f"/tournament_day cancel {now_at().date()}",OWNER,now_at(10))
    a.shift_checklist.tick(now_at())
    assert not outgoing(store,"r14:board:shift:")


def test_one_pinned_card_for_both_and_edits_not_new_posts(env):
    s,store,a,model,api=env
    base=board(env)
    assert "tg://user?id=201" in base["text"] and "tg://user?id=202" in base["text"]
    assert any(m=="pinChatMessage" for m,p in api.calls)
    shift=store.conn.execute("SELECT id FROM rshift_days").fetchone()[0]
    item=store.conn.execute("SELECT id FROM rshift_items WHERE stage='open'").fetchone()[0]
    data=f"rshift:done:{shift}:{item}"
    # Use fixed time to avoid midnight edge in CI.
    a.process(callback(20,ARTEM,STAFF,base["sent_message_id"],data))
    drain(s,store,api)
    a.shift_checklist.tick(now_at(14,1))
    drain(s,store,api)
    assert len(outgoing(store,"r14:board:shift:"))==1
    assert store.conn.execute("SELECT state,actor FROM rshift_items WHERE id=?",(item,)).fetchone()[:]==("done",ARTEM)
    assert any(m=="editMessageText" and p["message_id"]==base["sent_message_id"] for m,p in api.calls)
    assert store.conn.execute("SELECT COUNT(*) FROM rshift_audit").fetchone()[0]==1


def test_unauthorized_or_forged_callback_never_marks_item(env):
    _,store,a,_,_=env
    base=board(env)
    shift=store.conn.execute("SELECT id FROM rshift_days").fetchone()[0]
    item=store.conn.execute("SELECT id FROM rshift_items WHERE stage='open'").fetchone()[0]
    data=f"rshift:done:{shift}:{item}"
    a.process(callback(20,999,STAFF,base["sent_message_id"],data))
    a.process(callback(21,ARTEM,STAFF,base["sent_message_id"]+99,data))
    a.process(callback(22,ARTEM,ALL,base["sent_message_id"],data))
    assert store.conn.execute("SELECT state FROM rshift_items WHERE id=?",(item,)).fetchone()[0]=="pending"


def test_continuous_standard_issue_is_audit_not_sanction(env):
    _,store,a,_,_=env
    board(env)
    item=store.conn.execute("SELECT id FROM rshift_items WHERE stage='standard'").fetchone()[0]
    a.process(msg(20,ARTEM,STAFF,f"/checklist_issue {item} | требуется проверка"))
    assert store.conn.execute("SELECT state FROM rshift_items WHERE id=?",(item,)).fetchone()[0]=="pending"
    assert store.conn.execute("SELECT action FROM rshift_audit").fetchone()[0]=="standard_issue"
    assert "санкции не применены" in outgoing(store,"shift-issue:")[0]["text"]


def test_template_update_does_not_change_open_shift(env):
    _,store,a,_,_=env
    board(env)
    a.shift_checklist.owner_command("/checklist_set open|Новый пункт")
    a.shift_checklist.owner_command("/checklist_confirm 2")
    a.shift_checklist.tick(now_at(15))
    assert store.conn.execute("SELECT COUNT(*) FROM rshift_items").fetchone()[0]==5


def test_prestart_reminder_only_once(env):
    _,store,a,_,_=env
    board(env)
    a.shift_checklist.tick(now_at(18,30))
    a.shift_checklist.tick(now_at(18,31))
    assert len(outgoing(store,"r14:group:shift:pre:"))==1


def test_close_summary_only_after_last_departure(env):
    _,store,a,_,_=env
    board(env)
    a.staff_v14.mark_attendance(ARTEM,"Смену закончил",now_at(20))
    a.shift_checklist.tick(now_at(20))
    assert not outgoing(store,"shift-summary:")
    a.staff_v14.mark_attendance(ILYA,"Смену закончил",now_at(21))
    a.shift_checklist.tick(now_at(21))
    a.shift_checklist.tick(now_at(21,1))
    assert len(outgoing(store,"shift-summary:"))==1


def test_voice_apply_creates_pending_task_only_once(env):
    _,store,a,model,_=env
    model.client.audio.transcriptions.create.return_value=SimpleNamespace(text="Джек, поставь задачу Артёму проверить воду")
    a.media_v1.download=Mock(return_value=VOICE)
    a.process(msg(2,OWNER,OWNER,"/media_on"))
    a.process(msg(3,OWNER,OWNER,voice={"file_id":"v","duration":5}))
    assert not store.conn.execute("SELECT 1 FROM work_items").fetchone()
    a.process(msg(4,OWNER,OWNER,"/voice_apply 3"))
    a.process(msg(5,OWNER,OWNER,"/voice_apply 3"))
    rows=store.conn.execute("SELECT status FROM work_items").fetchall()
    assert len(rows)==1 and rows[0][0]=="pending"
    assert store.conn.execute("SELECT status FROM rmedia_log WHERE update_id=3").fetchone()[0]=="applied"


def test_voice_apply_rejects_transcribed_service_command(env):
    _,store,a,model,_=env
    model.client.audio.transcriptions.create.return_value=SimpleNamespace(text="/update")
    a.media_v1.download=Mock(return_value=VOICE)
    a.process(msg(2,OWNER,OWNER,"/media_on"))
    a.process(msg(3,OWNER,OWNER,voice={"file_id":"v","duration":5}))
    a.process(msg(4,OWNER,OWNER,"/voice_apply 3"))
    assert not store.conn.execute("SELECT 1 FROM release_requests").fetchone()
    assert "не выполняются" in outgoing(store,"owner-response:4")[0]["text"]


def test_media_summary_only_in_same_chat_context(env):
    _,store,a,model,_=env
    a.media_v1.download=Mock(return_value=JPEG)
    a.process(msg(2,OWNER,OWNER,f"/media_chat {EXPRESS} on"))
    a.process(msg(3,303,EXPRESS,"Джек, посмотри",photo=[{"file_id":"f"}]))
    a.process(msg(4,303,EXPRESS,"Джек, что мы видели?"))
    assert "подготовленный стол" in model.turns[-1]["context"]
    a.process(msg(5,303,STAFF,"Джек, что мы видели?"))
    assert "подготовленный стол" not in model.turns[-1]["context"]
