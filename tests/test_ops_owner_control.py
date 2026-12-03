import json
import time
from unittest.mock import patch, Mock
from types import SimpleNamespace
from ops_agent.core import Settings, Store
from ops_agent.multichat import MultichatDesk
from ops_agent.owner_control import OwnerControl, route, outgoing_allowed

ENV={"HJOPS_OWNER_CONTROL_ENABLED":"true","HJOPS_OWNER_CONTROL_CHAT_IDS":"-100,-200"}
def setup(tmp_path):
    s=Settings(owner_user_id=456,operations_chat_ids=frozenset({-100}),
        staff_chat_ids=frozenset({-200}),multichat_enabled=True,sending_enabled=True)
    store=Store(tmp_path/"db.sqlite")
    MultichatDesk(s,store)
    desk=OwnerControl(s,store)
    db=store.conn
    db.execute("CREATE TABLE r14_team(role TEXT,user_id INTEGER)")
    db.execute("INSERT INTO r14_team VALUES('artem',123)")
    db.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body) VALUES(-100,5,'operations',123,'Всё готово')")
    db.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body) VALUES(-200,7,'staff',999,'Другой чат')")
    db.execute("INSERT INTO owner_cross_health VALUES(1,?)",(time.time(),))
    db.commit()
    msg={"chat":{"type":"private","id":456},"from":{"id":456}}
    return s,store,desk,msg
def client_for(text):
    client=Mock()
    client.with_options.return_value.responses.create.return_value=SimpleNamespace(
        output_text=json.dumps({"text":text,"uncertainty":""}))
    return client

def test_route_separates_staff_and_all_staff():
    assert route("Ответь Артёму в ALL STAFF") == (["staff"],["artem"],"reply")
    assert route("Как бы ты ответил в STAFF?")[2] == "draft"
    assert route("Не отправляй, предложи ответ в STAFF")[2] == "draft"

def test_owner_only_async_reply_and_edit_invalidates(tmp_path):
    with patch.dict("os.environ",ENV):
        s,store,desk,msg=setup(tmp_path)
        assert not desk.accept(1,"Ответь Артёму в STAFF",{"chat":{"id":999,"type":"private"},"from":{"id":999}})
        assert not desk.accept(1,"Ответь Артёму в STAFF",dict(msg,forward_origin={"type":"user"}))
        assert desk.accept(2,"Джек, ответь Артёму в STAFF чуть строже",msg)
        store.conn.commit()
        assert store.conn.execute("SELECT status FROM owner_cross_jobs").fetchone()[0]=="pending"
        assert not store.conn.execute("SELECT 1 FROM outgoing WHERE target_chat_id<0").fetchone()
        client=client_for("Проверь ещё раз.")
        assert desk.run_one(client,"fake")
        row=store.conn.execute("SELECT * FROM outgoing WHERE target_chat_id<0").fetchone()
        assert row["target_chat_id"]==-100 and row["reply_message_id"]==5
        assert outgoing_allowed(s,store,row)
        assert "Другой чат" not in client.with_options.return_value.responses.create.call_args.kwargs["input"]
        store.conn.execute("UPDATE observations SET body='Изменено' WHERE chat_id=-100 AND message_id=5")
        assert not outgoing_allowed(s,store,row)

def test_draft_never_sends_and_ambiguity_fails_closed(tmp_path):
    with patch.dict("os.environ",ENV):
        s,store,desk,msg=setup(tmp_path)
        assert desk.accept(1,"Как бы ты ответил в STAFF?",msg)
        store.conn.commit()
        assert desk.run_one(client_for("Черновик"),"fake")
        assert not store.conn.execute("SELECT 1 FROM outgoing WHERE target_chat_id<0").fetchone()
        store.conn.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body) VALUES(-200,8,'staff',123,'Я здесь')")
        assert desk.accept(2,"Ответь Артёму на последнее сообщение",msg)
        assert store.conn.execute("SELECT COUNT(*) FROM owner_cross_jobs").fetchone()[0]==1
        assert not desk.accept(3,"Поставь задачу Артёму в STAFF",msg)


def test_forward_reference_and_contextual_reply(tmp_path):
    with patch.dict("os.environ",ENV):
        s,store,desk,msg=setup(tmp_path)
        forwarded=dict(msg,text="Всё готово",forward_origin={"type":"user","sender_user":{"id":123}})
        assert desk.capture_forward(1,forwarded)
        assert not store.conn.execute("SELECT 1 FROM outgoing WHERE target_chat_id<0").fetchone()
        assert desk.accept(2,"Ответь на это сообщение строже",msg)
        store.conn.commit()
        assert desk.run_one(client_for("Проверь повторно."),"fake")
        row=store.conn.execute("SELECT * FROM outgoing WHERE target_chat_id<0").fetchone()
        assert row["target_chat_id"]==-100 and row["reply_message_id"]==5
        store.sent(row["id"],88)
        desk.reconcile()
        assert desk.accept(3,"Нет, ответь ему мягче",msg)
        store.conn.commit()
        client=client_for("Спасибо, перепроверь, пожалуйста.")
        assert desk.run_one(client,"fake")
        request=json.loads(client.with_options.return_value.responses.create.call_args.kwargs["input"])
        assert request["reply_to"]==5 and request["previous_turn"]["answer"]=="Проверь повторно."
        assert not desk.accept(4,"Сделай отчёт по продажам",msg)

def test_ambiguous_forward_never_creates_target(tmp_path):
    with patch.dict("os.environ",ENV):
        s,store,desk,msg=setup(tmp_path)
        store.conn.execute("INSERT INTO observations(chat_id,message_id,role,sender_id,body) VALUES(-200,8,'staff',123,'Всё готово')")
        assert desk.capture_forward(1,dict(msg,text="Всё готово",forward_origin={"type":"user","sender_user":{"id":123}}))
        assert not store.conn.execute("SELECT 1 FROM owner_cross_reference").fetchone()
        assert desk.accept(2,"Ответь на это сообщение",msg)
        assert not store.conn.execute("SELECT 1 FROM owner_cross_jobs").fetchone()
