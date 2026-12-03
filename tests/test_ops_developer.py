import json
from types import SimpleNamespace
from unittest.mock import Mock,patch
import pytest
from ops_agent.developer import DeveloperDesk,job_path,load,atomic
from ops_agent.developer_worker import build_proposal,run,DevError,ALLOWED
from ops_agent.core import Settings,Store,OperationsAgent

def root(tmp_path):
    p=tmp_path/"spool";p.mkdir()
    for d in ("requests","results"): (p/d).mkdir()
    return p

def test_owner_command_and_model_preference(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    s=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(s.database_path);agent=OperationsAgent(s,st)
    agent.developer.root=root(tmp_path)
    def msg(i,sender,text): return {"update_id":i,"message":{"message_id":i,"from":{"id":sender},"chat":{"id":sender,"type":"private"},"text":text}}
    agent.process(msg(1,999,"/dev перепиши программу"));assert not list((agent.developer.root/"requests").iterdir())
    agent.process(msg(2,101,"/dev_model code-test high"))
    agent.process(msg(3,101,"/dev сделай ежедневный отчёт короче и создай PDF"))
    q=load(job_path(agent.developer.root,"requests",3));assert q["model"]=="code-test" and q["effort"]=="high"
    atomic(job_path(agent.developer.root,"results",3),{"id":3,"status":"ready","message":"Готово","patch":"diff"})
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    agent.developer.tick();agent.developer.tick()
    assert st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key='dev-result:3'").fetchone()[0]==1
    assert st.conn.execute("SELECT COUNT(*) FROM file_outbox").fetchone()[0]==1
    agent.process(msg(4,101,"/dev_publish 3"))
    assert load(job_path(agent.developer.root,"requests",4))["kind"]=="publish"

def test_patch_requires_exact_anchor_and_new_test():
    p="ops_agent/report_profiles.py";job={"id":5,"selected_model":"test"}
    src={p:"def f():\n    return 1\n"}
    v={"summary":"change","edits":[{"path":p,"old":"return 1","new":"return 2"}],"test":"def test_example():\n    assert True\n","limitations":""}
    result=build_proposal(job,"a"*40,src,v)
    assert "return 2" in result["patch"] and result["status"]=="ready"
    assert "tests/test_ops_jackdev_5.py" in result["files"]
    v["edits"][0]["path"]="ops_agent/update_worker.py"
    with pytest.raises(DevError): build_proposal(job,"a"*40,src,v)
    assert "ops_agent/jackclub/engine.py" not in ALLOWED

def test_worker_uses_selected_model_and_does_not_publish(tmp_path):
    p="ops_agent/report_profiles.py";job={"id":5,"kind":"proposal","request":"Сократи отчёт","model":"strong-model","effort":"high"}
    gh=Mock();gh.head.return_value="a"*40;gh.source.return_value="def f():\n    return 1\n"
    responses=Mock();responses.create.side_effect=[SimpleNamespace(output_text=json.dumps({"files":[p]})),SimpleNamespace(output_text=json.dumps({"summary":"change","edits":[{"path":p,"old":"return 1","new":"return 2"}],"test":"def test_example():\n    assert True\n","limitations":""}))]
    out=run(job,tmp_path,gh,lambda:SimpleNamespace(responses=responses))
    assert out["status"]=="ready"
    assert all(c.kwargs["model"]=="strong-model" and c.kwargs["reasoning"]=={"effort":"high"} for c in responses.create.call_args_list)
    gh.publish.assert_not_called()

def test_only_explicit_owner_private_text_can_request_code(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    s=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(s.database_path);agent=OperationsAgent(s,st)
    agent.developer.root=root(tmp_path)
    text="Джек, нужно доработать код: сократить заголовок отчёта."
    def event(n,sender,chat,typ,**extra):
        return {"update_id":n,"message":{"message_id":n,"from":{"id":sender},"chat":{"id":chat,"type":typ},"text":text,**extra}}
    agent.process(event(11,101,-1001,"group"))
    agent.process(event(12,999,999,"private"))
    agent.process(event(13,101,101,"private",forward_origin={"type":"hidden_user"}))
    agent.process(event(14,101,101,"private",via_bot={"id":888}))
    e=event(15,101,101,"private");e["message"]["caption"]=e["message"].pop("text");e["message"]["document"]={"file_id":"fixture"};agent.process(e)
    e=event(16,101,101,"private");e["edited_message"]=e.pop("message");agent.process(e)
    assert not list((agent.developer.root/"requests").iterdir())
    e=event(17,101,101,"private");e["message"]["text"]="Джек, исправь отчёт, слишком много информации";agent.process(e)
    assert not list((agent.developer.root/"requests").iterdir())
    agent.process(event(18,101,101,"private"))
    q=load(job_path(agent.developer.root,"requests",18))
    assert q["request"]=="сократить заголовок отчёта."
    assert len(list((agent.developer.root/"requests").iterdir()))==1

def test_model_catalog_contains_all_gpt_ids_and_selected():
    from ops_agent.developer_worker import model_catalog
    ids=["gpt-4o-"+str(i) for i in range(60)]+["gpt-6.2-astra","gpt-5.3-codex","other-model"]
    result=model_catalog(ids,"gpt-6.2-astra")
    assert "Присутствует в списке API: да" in result
    assert "Всего GPT ID: 62" in result
    assert all(mid in result for mid in ids[:-1])
    assert "other-model" not in result
    assert result.index("GPT-6.2")<result.index("GPT-5.3")

def test_empty_patch_reason_and_protected_request(tmp_path):
    p="ops_agent/report_profiles.py"
    with pytest.raises(DevError,match="Модуль недоступен"):
        build_proposal({"id":5,"selected_model":"test"},"a"*40,{p:"pass\n"},{"edits":[],"limitations":"Модуль недоступен"})
    gh=Mock();factory=Mock()
    with pytest.raises(DevError,match="защищённого модуля"):
        run({"kind":"proposal","id":9,"request":"Измени команду /dev_models"},tmp_path,gh,factory)
    factory.assert_not_called()
