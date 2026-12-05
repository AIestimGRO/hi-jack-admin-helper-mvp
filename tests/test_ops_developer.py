import json
from types import SimpleNamespace
from unittest.mock import Mock
import pytest
from ops_agent.developer import job_path, load, atomic
from ops_agent.developer_worker import build_proposal,run,DevError,ALLOWED
from ops_agent.core import Settings,Store,OperationsAgent

def root(tmp_path):
    p=tmp_path/"spool"
    p.mkdir()
    for d in ("requests","results"):
        (p/d).mkdir()
    return p

def test_owner_command_and_model_preference(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    s=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(s.database_path)
    agent=OperationsAgent(s,st)
    agent.developer.root=root(tmp_path)
    def msg(i,sender,text): return {"update_id":i,"message":{"message_id":i,"from":{"id":sender},"chat":{"id":sender,"type":"private"},"text":text}}
    agent.process(msg(1,999,"/dev перепиши программу"))
    assert not list((agent.developer.root/"requests").iterdir())
    agent.process(msg(2,101,"/dev_model code-test high"))
    agent.process(msg(3,101,"/dev сделай ежедневный отчёт короче и создай PDF"))
    q=load(job_path(agent.developer.root,"requests",3))
    assert q["model"]=="code-test" and q["effort"]=="high"
    atomic(job_path(agent.developer.root,"results",3),{"id":3,"status":"ready","message":"Готово","patch":"diff"})
    monkeypatch.setenv("HJOPS_FILES_ENABLED","true")
    agent.developer.tick()
    agent.developer.tick()
    assert st.conn.execute("SELECT COUNT(*) FROM outgoing WHERE event_key='dev-result:3'").fetchone()[0]==1
    assert st.conn.execute("SELECT COUNT(*) FROM file_outbox").fetchone()[0]==1
    agent.process(msg(4,101,"/dev_publish 3"))
    assert load(job_path(agent.developer.root,"requests",4))["kind"]=="publish"

def test_patch_requires_exact_anchor_and_new_test():
    p="ops_agent/report_profiles.py"
    job={"id":5,"selected_model":"test"}
    src={p:"def f():\n    return 1\n"}
    v={"summary":"change","edits":[{"path":p,"start_line":2,"end_line":2,"new":"    return 2"}],"test":"def test_example():\n    assert True\n","limitations":""}
    result=build_proposal(job,"a"*40,src,v)
    assert "return 2" in result["patch"] and result["status"]=="ready"
    assert "tests/test_ops_jackdev_5.py" in result["files"]
    v["edits"][0]["path"]="ops_agent/update_worker.py"
    with pytest.raises(DevError):
        build_proposal(job,"a"*40,src,v)
    assert "ops_agent/jackclub/engine.py" not in ALLOWED

def test_worker_uses_selected_model_and_does_not_publish(tmp_path):
    p="ops_agent/report_profiles.py"
    job={"id":5,"kind":"proposal","request":"Сократи отчёт","model":"strong-model","effort":"high"}
    gh=Mock()
    gh.head.return_value="a"*40
    gh.source.return_value="def f():\n    return 1\n"
    responses=Mock()
    responses.create.side_effect=[SimpleNamespace(output_text=json.dumps({"files":[p]})),SimpleNamespace(output_text=json.dumps({"summary":"change","edits":[{"path":p,"start_line":2,"end_line":2,"new":"    return 2"}],"test":"def test_example():\n    assert True\n","limitations":""}))]
    out=run(job,tmp_path,gh,lambda:SimpleNamespace(responses=responses))
    assert out["status"]=="ready"
    assert all(c.kwargs["model"]=="strong-model" and c.kwargs["reasoning"]=={"effort":"high"} for c in responses.create.call_args_list)
    gh.publish.assert_not_called()

def test_only_explicit_owner_private_text_can_request_code(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    s=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(s.database_path)
    agent=OperationsAgent(s,st)
    agent.developer.root=root(tmp_path)
    text="Джек, нужно доработать код: сократить заголовок отчёта."
    def event(n,sender,chat,typ,**extra):
        return {"update_id":n,"message":{"message_id":n,"from":{"id":sender},"chat":{"id":chat,"type":typ},"text":text,**extra}}
    agent.process(event(11,101,-1001,"group"))
    agent.process(event(12,999,999,"private"))
    agent.process(event(13,101,101,"private",forward_origin={"type":"hidden_user"}))
    agent.process(event(14,101,101,"private",via_bot={"id":888}))
    e=event(15,101,101,"private")
    e["message"]["caption"]=e["message"].pop("text")
    e["message"]["document"]={"file_id":"fixture"}
    agent.process(e)
    e=event(16,101,101,"private")
    e["edited_message"]=e.pop("message")
    agent.process(e)
    assert not list((agent.developer.root/"requests").iterdir())
    e=event(17,101,101,"private")
    e["message"]["text"]="Джек, исправь отчёт, слишком много информации"
    agent.process(e)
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
    gh=Mock()
    factory=Mock()
    with pytest.raises(DevError,match="защищённого модуля"):
        run({"kind":"proposal","id":9,"request":"Измени команду /dev_models"},tmp_path,gh,factory)
    factory.assert_not_called()


def test_line_ranges_use_original_coordinates_and_preserve_unedited_text():
    p="ops_agent/report_profiles.py"
    source="a = 1\nb = 2\nc = 3\nd = 4\n"
    v={"summary":"change","edits":[
        {"path":p,"start_line":1,"end_line":1,"new":"a = 10\nx = 20"},
        {"path":p,"start_line":3,"end_line":3,"new":"c = 30"}],
        "test":"def test_example():\n    assert True\n","limitations":""}
    result=build_proposal({"id":8,"selected_model":"test"},"a"*40,{p:source},v)
    assert result["files"][p]=="a = 10\nx = 20\nb = 2\nc = 30\nd = 4\n"
    v["edits"][1]["start_line"]=1
    with pytest.raises(DevError,match="пересекается"):
        build_proposal({"id":8,"selected_model":"test"},"a"*40,{p:source},v)

def test_invalid_range_automatically_repaired(tmp_path):
    p="ops_agent/manager.py"
    job={"id":6,"kind":"proposal","request":"Сократи заголовок","model":"strong-model","effort":"high"}
    gh=Mock()
    gh.head.return_value="a"*40
    gh.source.return_value="def f():\n    return 1\n"
    responses=Mock()
    def response(start,end):
        return SimpleNamespace(output_text=json.dumps({"summary":"change","edits":[{"path":p,"start_line":start,"end_line":end,"new":"    return 2"}],"test":"def test_example():\n    assert True\n","limitations":""}))
    responses.create.side_effect=[SimpleNamespace(output_text=json.dumps({"files":[p]})),response(99,99),response(2,2)]
    out=run(job,tmp_path,gh,lambda:SimpleNamespace(responses=responses))
    assert out["files"][p]=="def f():\n    return 2\n"
    assert "Попыток подготовки: 2" in out["message"]
    assert "допустимые строки 1–2" in responses.create.call_args.kwargs["input"]
    assert "0002 |     return 1" in responses.create.call_args.kwargs["input"]
    gh.publish.assert_not_called()

def test_syntax_error_is_repairable():
    p="ops_agent/manager.py"
    from ops_agent.developer_worker import PatchError
    with pytest.raises(PatchError,match="manager.py"):
        build_proposal({"id":9,"selected_model":"test"},"b"*40,{p:"x = 1\n"},
            {"summary":"test","edits":[{"path":p,"start_line":1,"end_line":1,"new":"if:"}],
             "test":"def test_sanity():\n    assert True\n","limitations":""})


def test_api_timeout_retry_preserves_selected_model(monkeypatch):
    from ops_agent.developer_worker import ask,PLAN
    class APITimeoutError(Exception):
        pass
    responses=Mock()
    responses.create.side_effect=[APITimeoutError(),SimpleNamespace(output_text=json.dumps({"files":["ops_agent/manager.py"]}))]
    monkeypatch.setattr("ops_agent.developer_worker.time.sleep",lambda n:None)
    out=ask(SimpleNamespace(responses=responses),"strong-model","high","test",PLAN,"jack_dev_plan")
    assert out["files"]==["ops_agent/manager.py"]
    assert responses.create.call_count==2
    assert all(c.kwargs["model"]=="strong-model" and c.kwargs["reasoning"]=={"effort":"high"} and c.kwargs["timeout"]==240 for c in responses.create.call_args_list)

def test_quota_error_does_not_retry():
    from ops_agent.developer_worker import ask,PLAN
    class RateLimitError(Exception):
        status_code=429
        code="insufficient_quota"
    responses=Mock()
    responses.create.side_effect=RateLimitError()
    with pytest.raises(DevError,match="HTTP 429"):
        ask(SimpleNamespace(responses=responses),"strong-model","high","test",PLAN,"jack_dev_plan")
    assert responses.create.call_count==1
