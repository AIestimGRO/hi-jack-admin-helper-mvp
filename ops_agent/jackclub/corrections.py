"""Explicit human-approved overlay, never edits the original iiko export."""
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from .engine import Issue,card,stamp

def apply_corrections(events,corrections,start,end):
    events=list(events);issues=[]
    if not isinstance(corrections,(list,tuple)) or len(corrections)>100: raise ValueError("invalid corrections")
    for patch in corrections:
        if not isinstance(patch,dict) or set(patch)!={"kind","target","fields","reason","actor"}: raise ValueError("invalid correction")
        kind,target,fields,reason,actor=(patch[k] for k in ("kind","target","fields","reason","actor"))
        if not isinstance(target,str) or not target or not isinstance(reason,str) or not 3<=len(reason)<=500 or type(actor) is not int or actor<=0 or not isinstance(fields,dict) or not fields: raise ValueError("correction evidence required")
        if kind=="order":
            if not set(fields)<={"card","name"} or "card" not in fields: raise ValueError("order correction must identify player")
            indices=[i for i,e in enumerate(events) if e.order==target and start<=stamp(e.time)<end]
        elif kind=="event":
            if not set(fields)<={"card","name","dish","quantity","time","comment"}: raise ValueError("invalid event fields")
            indices=[i for i,e in enumerate(events) if e.source_id==target and start<=stamp(e.time)<end]
            if len(indices)!=1: raise ValueError("event correction target changed or ambiguous")
        else: raise ValueError("invalid correction kind")
        if not indices: raise ValueError("correction target not in interval")
        f=dict(fields)
        if "card" in f:
            f["card"]=card(f["card"])
            if not f["card"]: raise ValueError("invalid corrected phone")
        if "quantity" in f:
            f["quantity"]=Decimal(str(f["quantity"]))
            if not f["quantity"].is_finite() or f["quantity"]<=0 or f["quantity"]!=f["quantity"].to_integral_value(): raise ValueError("invalid corrected quantity")
        if "time" in f:
            f["time"]=stamp(datetime.fromisoformat(f["time"]))
            if not start<=f["time"]<end: raise ValueError("corrected time outside tournament")
        for field in ("name","dish","comment"):
            if field in f and (not isinstance(f[field],str) or len(f[field])>500): raise ValueError("invalid corrected text")
        for i in indices:
            events[i]=replace(events[i],**f)
        issues.append(Issue("manual_correction",target,f"Подтверждённое исправление владельца {actor}: {reason}",False))
    return events,issues
