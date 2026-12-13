import importlib.util
import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

def module():
    p=Path(__file__).resolve().parents[1]/"deploy"/"jack6-preflight.py"
    spec=importlib.util.spec_from_file_location("jack6_preflight",p)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

def test_database_inventory_returns_counts_not_content(tmp_path):
    p=tmp_path/"test.sqlite"
    m=module()
    with sqlite3.connect(p) as db:
        db.execute("CREATE TABLE agent_missions(status TEXT,goal TEXT)")
        db.execute("INSERT INTO agent_missions VALUES('plan','PRIVATE CLUB DATA')")
    before=p.read_bytes()
    result=m.database_info({"HJOPS_DATABASE_PATH":str(p)})
    assert result["queue_counts"]["agent_missions"]=={"plan":1}
    assert "PRIVATE CLUB DATA" not in json.dumps(result)
    assert p.read_bytes()==before

def test_agent_configuration_reports_effective_profiles_and_limits_without_secrets():
    m=module()
    env={
        "HJOPS_API_BUDGET_ENABLED":"true",
        "HJOPS_AGENT_MODELS_JSON":json.dumps({
            "fast":{"model":"gpt-6.2-sol","effort":"low","max_output":2048},
            "standard":{"model":"gpt-6.2-sol","effort":"medium","max_output":4096}}),
        "HJOPS_API_RATES_JSON":json.dumps({
            "gpt-6.2-sol":{"input_per_million":2,"output_per_million":10}}),
        "HJOPS_AGENT_MISSION_USD":"1","HJOPS_API_DAILY_USD":"1","HJOPS_API_MONTHLY_USD":"31",
        "HJOPS_AI_API_KEY":"PRIVATE-SECRET"
    }
    result=m.agent_configuration(env)
    assert result["status"]=="valid"
    assert result["profiles"]["fast"]["model"]=="gpt-6.2-sol"
    assert result["profiles"]["standard"]["max_output"]==4096
    assert result["budget"]=={"enabled":True,"mission_usd":"1","daily_usd":"1","monthly_usd":"31"}
    assert "PRIVATE-SECRET" not in json.dumps(result)
    assert m.agent_configuration({**env,"HJOPS_API_RATES_JSON":"{}"})["status"]=="invalid"


def test_foundation_database_reports_budget_usage_without_mission_keys_or_writes(tmp_path):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    m=module()
    p=tmp_path/"foundation.sqlite"
    with sqlite3.connect(p) as db:
        db.execute("""CREATE TABLE api_usage(
            id INTEGER PRIMARY KEY,day TEXT,month TEXT,model TEXT,endpoint TEXT,
            reserved INTEGER,charged INTEGER,status TEXT,input_tokens INTEGER,
            output_tokens INTEGER,created REAL)""")
        db.execute("CREATE TABLE api_mission_usage(usage_id INTEGER,mission TEXT)")
        db.executemany("INSERT INTO api_usage VALUES(?,?,?,?,?,?,?,?,?,?,?)",[
            (1,"2026-12-13","2026-12","gpt-6.2-sol","responses",600000,500000,"settled",100,20,1),
            (2,"2026-12-13","2026-12","gpt-6.2-sol","responses",200000,200000,"reserved",None,None,2)])
        db.execute("INSERT INTO api_mission_usage VALUES(1,'private-mission-goal')")
    before=p.read_bytes()
    result=m.foundation_database_info({"HJOPS_FOUNDATION_DB":str(p)},
        datetime(2026,12,13,12,0,tzinfo=ZoneInfo("Europe/Moscow")))
    assert result["api_usage"]["day"]=={
        "settled_usd":"0.500000","unsettled_reserved_usd":"0.200000","calls":2,"unsettled_calls":1}
    assert result["api_usage"]["month"]["calls"]==2
    assert result["api_usage"]["by_model_month"][0]["model"]=="gpt-6.2-sol"
    assert result["api_usage"]["mission_keys_exposed"] is False
    assert "private-mission-goal" not in json.dumps(result)
    assert p.read_bytes()==before


def test_inventory_reads_agent_worker_effective_environment_not_only_bot_env():
    from types import SimpleNamespace
    from unittest.mock import patch
    m=module()
    main_env={"HJOPS_AGENT_ENABLED":"false","HJOPS_SENDING_ENABLED":"false"}
    worker_env={
        "HJOPS_AGENT_ENABLED":"true","HJOPS_AGENT_WRITE_ENABLED":"false",
        "HJOPS_API_BUDGET_ENABLED":"true",
        "HJOPS_AGENT_MODELS_JSON":json.dumps({
            "fast":{"model":"gpt-6.2-sol","effort":"low","max_output":2048},
            "standard":{"model":"gpt-6.2-sol","effort":"medium","max_output":4096}}),
        "HJOPS_API_RATES_JSON":json.dumps({
            "gpt-6.2-sol":{"input_per_million":2,"output_per_million":10}}),
        "HJOPS_AGENT_MISSION_USD":"1","HJOPS_API_DAILY_USD":"1","HJOPS_API_MONTHLY_USD":"31"}
    def fake_unit(name):
        active=name in (m.SERVICE,m.AGENT_SERVICE)
        pid="11" if name==m.SERVICE else "22" if name==m.AGENT_SERVICE else "0"
        return {"LoadState":"loaded","ActiveState":"active" if active else "inactive",
                "SubState":"running" if active else "dead","MainPID":pid}
    with patch.object(m,"unit",side_effect=fake_unit), \
         patch.object(m,"env_for",side_effect=lambda pid:main_env if str(pid)=="11" else worker_env if str(pid)=="22" else {}), \
         patch.object(m,"run",side_effect=["abc123","", "false","Python 3.12.0"]), \
         patch.object(m.shutil,"disk_usage",return_value=SimpleNamespace(free=123)):
        result=m.inventory()
    assert result["main_bot"]["flags"]["HJOPS_AGENT_ENABLED"]=="false"
    assert result["agent_worker"]["active"] is True
    assert result["agent_worker"]["configuration"]["status"]=="valid"
    assert result["agent_configuration"]["profiles"]["fast"]["model"]=="gpt-6.2-sol"
    assert result["flags"]["HJOPS_AGENT_ENABLED"]=="true"


def test_model_catalog_rejects_non_https_and_embedded_credentials():
    m=module()
    for url in ("http://example.org/v1","https://user:password@example.org/v1","https://example.org/v1?token=hidden"):
        with patch.object(m,"build_opener") as opener:
            data=m.available_models({"HJOPS_AI_BASE_URL":url,"HJOPS_AI_API_KEY":"SECRET"})
            assert "review" in data["status"]
            opener.assert_not_called()
            assert "SECRET" not in json.dumps(data)
