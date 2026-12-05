"""Activation installer regression; no real systemd or credentials."""
import importlib.util
import json
from pathlib import Path
import pytest

p=Path(__file__).resolve().parents[1]/"deploy/jack6-activate.py"
spec=importlib.util.spec_from_file_location("jack6_activation",p)
a=importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)

def test_budget_and_least_privilege():
    common,worker=a.config({"HJOPS_FOUNDATION_DB":"/var/lib/hi-jack-ops-agent-test/foundation.sqlite",
        "HJOPS_TELEGRAM_BOT_TOKEN":"never copy","HJOPS_AI_API_KEY":"allowed",
        "HJOPS_JACKCLUB_RATING_WRITE_TOKEN":"never copy","HJOPS_JACKCLUB_READ_TOKEN":"allowed"})
    assert common["HJOPS_API_DAILY_USD"]=="1"
    assert common["HJOPS_API_MONTHLY_USD"]=="31"
    assert common["HJOPS_AGENT_WRITE_ENABLED"]=="false"
    assert common["HJOPS_DEVELOPER_ENABLED"]=="false"
    assert set(json.loads(common["HJOPS_AGENT_MODELS_JSON"]))=={"fast","standard","reasoning"}
    assert "gpt-6.2-astra" not in common["HJOPS_API_RATES_JSON"]
    assert "HJOPS_TELEGRAM_BOT_TOKEN" not in worker
    assert "HJOPS_JACKCLUB_RATING_WRITE_TOKEN" not in worker
    assert worker["HJOPS_JACKCLUB_READ_TOKEN"]=="allowed"

def test_env_encoding_and_conflict():
    val='{"fast":{"model":"gpt-6.2-sol"}}'
    assert a.environment_line("CONFIG",val)=="CONFIG='"+val+"'\n"
    assert a.environment_line("CONFIG","a'\\$b")=='CONFIG="a\'\\\\\\$b"\n'
    with pytest.raises(a.Stop):
        a.environment_line("CONFIG","new\nline")
    assert a.mismatches({"A":"yes","B":"no"},{"A":"yes","B":"yes","C":"yes"})==["B","C"]

def test_environment_precedence(monkeypatch):
    monkeypatch.setattr(a,"COMMON_KEYS",("HJOPS_API_DAILY_USD",))
    monkeypatch.setattr(a,"show",lambda u,k: "/etc/base (ignore_errors=no)\n"+str(a.COMMON)+" (ignore_errors=no)" if k=="EnvironmentFiles" else "")
    a.check_order(a.MAIN)
    monkeypatch.setattr(a,"show",lambda u,k: str(a.COMMON)+" (ignore_errors=no)\n/etc/later (ignore_errors=no)")
    with pytest.raises(a.Stop,match="not last"):
        a.check_order(a.MAIN)

def test_effective_mismatch_names_only(monkeypatch):
    monkeypatch.setattr(a,"service_env",lambda u: {"HJOPS_API_DAILY_USD":"private-value"})
    with pytest.raises(a.Stop) as exc:
        a.verify_effective(a.MAIN,{"HJOPS_API_DAILY_USD":"1"})
    assert "HJOPS_API_DAILY_USD" in str(exc.value)
    assert "private-value" not in str(exc.value)


@pytest.mark.parametrize("key",sorted(a.DEFAULT_OFF))
def test_preserve_default_off_unset_environment(monkeypatch,key):
    monkeypatch.setattr(a,"COMMON_KEYS",(key,"HJOPS_API_BUDGET_ENABLED"))
    monkeypatch.setattr(a,"show",lambda u,k: str(a.COMMON)+" (ignore_errors=no)" if k=="EnvironmentFiles" else key)
    a.check_order(a.MAIN)
    expected={key:"false","HJOPS_API_BUDGET_ENABLED":"true"}
    assert a.mismatches({"HJOPS_API_BUDGET_ENABLED":"true"},expected)==[]
    assert a.mismatches({**expected,key:"true"},expected)==[key]
    assert a.mismatches({},expected)==["HJOPS_API_BUDGET_ENABLED"]
    assert a.mismatches({}, {key:"true"})==[key]

def test_required_budget_unset_still_blocks(monkeypatch):
    monkeypatch.setattr(a,"COMMON_KEYS",("HJOPS_API_DAILY_USD","HJOPS_UPDATES_ENABLED"))
    monkeypatch.setattr(a,"show",lambda u,k: str(a.COMMON)+" (ignore_errors=no)" if k=="EnvironmentFiles" else "HJOPS_UPDATES_ENABLED HJOPS_API_DAILY_USD")
    with pytest.raises(a.Stop,match="HJOPS_API_DAILY_USD"):
        a.check_order(a.MAIN)
