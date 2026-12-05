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

def test_model_catalog_rejects_non_https_and_embedded_credentials():
    m=module()
    for url in ("http://example.org/v1","https://user:password@example.org/v1","https://example.org/v1?token=hidden"):
        with patch.object(m,"build_opener") as opener:
            data=m.available_models({"HJOPS_AI_BASE_URL":url,"HJOPS_AI_API_KEY":"SECRET"})
            assert "review" in data["status"]
            opener.assert_not_called()
            assert "SECRET" not in json.dumps(data)
