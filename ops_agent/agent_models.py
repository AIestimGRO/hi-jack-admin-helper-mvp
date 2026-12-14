"""Versioned operator-approved model profiles. No inferred API model names."""
import json
import os
import re
from dataclasses import dataclass
from decimal import Decimal
from . import api_budget

TIERS=("fast","standard","reasoning","deep","engineering")
EFFORTS={"","minimal","low","medium","high","xhigh","none"}

@dataclass(frozen=True)
class Profile:
    tier:str
    model:str
    effort:str
    max_output:int
    rate:dict

def enabled():
    return os.getenv("HJOPS_AGENT_ENABLED")=="true"

def writes_enabled():
    return enabled() and os.getenv("HJOPS_AGENT_WRITE_ENABLED")=="true"

LOCAL_WRITES=frozenset({"task_resolve","task_resolve_group","knowledge_save","rating_abandon_local","rating_resolution_apply","inventory_approve","inventory_cancel"})

def staff_send_targets(settings):
    # The owner's explicit delegation covers internal production STAFF only.
    from .owner_control import permitted_chats
    return (permitted_chats(settings) & settings.task_suggestion_chat_ids) - (
        settings.auto_question_chat_ids | settings.comments_chat_ids | settings.channel_chat_ids)

def send_allowed(settings,target):
    return write_allowed("send_chat") and (writes_enabled() or target in staff_send_targets(settings))

def write_allowed(name):
    return writes_enabled() or (enabled() and name=="send_chat" and os.getenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED")=="true" and os.getenv("HJOPS_AGENT_DETERMINISTIC_ENABLED")=="true") or (enabled() and name in LOCAL_WRITES and
                                 os.getenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED")=="true") or (
                                 enabled() and name=="supply_draft_send" and os.getenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED")=="true" and os.getenv("HJOPS_FILES_ENABLED")=="true") or (
                                 enabled() and name=="rating_prepare"
                                 and os.getenv("HJOPS_AGENT_DETERMINISTIC_ENABLED")=="true"
                                 and os.getenv("HJOPS_AGENT_LOCAL_WRITE_ENABLED")=="true") or (
                                 enabled() and name=="tournament_create"
                                 and os.getenv("HJOPS_AGENT_SCHEDULE_WRITE_ENABLED")=="true"
                                 and os.getenv("HJOPS_JACKCLUB_SCHEDULE_WRITE_ENABLED")=="true")

def auto_reasoning():
    return os.getenv("HJOPS_AGENT_AUTO_REASONING")=="true"

def review_enabled():
    return os.getenv("HJOPS_AGENT_REVIEW_ENABLED")=="true"

def catalog():
    """Only configured exact model IDs and explicit supported effort combinations."""
    if os.getenv("HJOPS_API_BUDGET_ENABLED")!="true":
        raise ValueError("Shared API budget must be enabled")
    raw=json.loads(os.environ["HJOPS_AGENT_MODELS_JSON"])
    if not isinstance(raw,dict) or not {"fast","standard"}<=raw.keys() or not set(raw)<=set(TIERS):
        raise ValueError("Configure fast and standard profiles")
    out={}
    for tier,value in raw.items():
        if not isinstance(value,dict) or set(value)!={"model","effort","max_output"}:
            raise ValueError("Invalid model profile")
        m,e,n=value["model"],value["effort"],value["max_output"]
        if not isinstance(m,str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}",m) or e not in EFFORTS or type(n) is not int or not 256<=n<=16000:
            raise ValueError("Invalid model or effort")
        rate=api_budget.rates(m)
        for k in ("input_per_million","output_per_million"):
            d=Decimal(str(rate[k]))
            if not d.is_finite() or d<0: raise ValueError("Invalid verified rate")
        out[tier]=Profile(tier,m,e,n,rate)
    limit()
    # Zero is a valid explicit ceiling: ordinary calls must stop while local
    # automation remains available. The reservation ledger enforces the caps
    # (including the owner's monthly and mission limits) before provider calls.
    for key in ("HJOPS_API_DAILY_USD","HJOPS_API_MONTHLY_USD"):
        api_budget.micro(os.environ[key])
    return out

def limit():
    n=api_budget.micro(os.environ["HJOPS_AGENT_MISSION_USD"])
    if not 0<n<=1000000000: raise ValueError("Invalid mission budget")
    return n

def options(profiles):
    return [{"tier":p.tier,"model":p.model,"effort":p.effort or "default",
             "max_output":p.max_output,
             "usd_per_million_input":str(p.rate["input_per_million"]),
             "usd_per_million_output":str(p.rate["output_per_million"])}
            for t in TIERS if (p:=profiles.get(t))]

def kwargs(profile,**kw):
    kw.update(model=profile.model,store=False,max_output_tokens=profile.max_output)
    if profile.effort: kw["reasoning"]={"effort":profile.effort}
    return kw

def format_options(profiles):
    return "\n".join(f"{p.tier}: {p.model}, усилие {p.effort or 'default'}; вход/выход USD за млн токенов: {p.rate['input_per_million']}/{p.rate['output_per_million']}"
                     for t in TIERS if (p:=profiles.get(t)))
