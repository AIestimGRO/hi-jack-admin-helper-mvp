"""Owner-only, bounded Mini App queries and schedule operations."""
from datetime import datetime, timedelta
import json
import os
import re
from .agent_tools import DomainTools
from .agent_runtime import hash_value
from .jackclub import transport
from .jackclub.engine import card, MSK
from .owner_core import CoreRejected, REQUEST_ID


def check(ok, reason="invalid_owner_operation"):
    if not ok:
        raise CoreRejected(reason)


def authorize(core, token, *scopes):
    principal=core._identity(token)
    rows=[core._binding(principal,scope) for scope in scopes]
    return tuple((row["id"],row["version"]) for row in rows)


def subset(row, fields):
    return {key:row.get(key) for key in fields.split()}


def lookup(core, token, kind, query, tid):
    check(kind in ("player","order","roster") and isinstance(query,str) and len(query)<=100)
    scopes=("club:read","finance:read") if kind=="order" else ("club:read",)
    initial=authorize(core,token,*scopes)
    reader=DomainTools(core.s,core.store).read_client()
    q=query.strip()
    if kind=="player":
        check(q and tid==0)
        number=card(q)
        matches=[]
        for user in reader.pages("/users/"):
            if ((number and number==card(user.get("phone"))) or
                    (not number and q.casefold()==str(user.get("nickname") or "").strip().casefold())):
                matches.append(subset(user,"id nickname phone first_name is_active points knockouts"))
                check(len(matches)<=20,"too_many_matches_use_exact_phone")
        result={"matches":matches,"unique":len(matches)==1}
    else:
        check(type(tid) is int and 0<tid<10**9)
        if kind=="roster":
            check(not q)
            rows=list(reader.pages(f"/tournaments/{tid}/participants/"))
            check(len(rows)<=500 and all(x["tournament_id"]==tid for x in rows))
            names={u["id"]:u.get("nickname") for u in reader.pages("/users/")}
            result={"tournament_id":tid,"items":[dict(subset(x,"id user_id status attended table_number"),
                       nickname=names.get(x["user_id"])) for x in rows]}
        else:
            check(q)
            t=reader.get(f"/tournaments/{tid}/")["item"]
            dt=datetime.fromisoformat(t["started_at"])
            check(t["id"]==tid and dt.tzinfo is not None)
            start=dt.astimezone(MSK).replace(hour=16,minute=0,second=0,microsecond=0)
            end=start+timedelta(hours=12)
            check(start<=dt<end<=datetime.now(MSK),"completed_club_window_required")
            report,_=transport.source(reader,tid,start,end,include_order_number=True)
            items=[]
            for row in report["items"]:
                at=datetime.fromisoformat(row["time"])
                if at.tzinfo is None:
                    at=at.replace(tzinfo=MSK)
                if start<=at<end and q in (str(row["order"]),str(row.get("order_number") or "")):
                    items.append(subset(row,"order order_number time dish quantity name card close_time"))
                    check(len(items)<=300,"too_many_order_lines")
            result={"tournament_id":tid,"items":items,"start":start.isoformat(),"end":end.isoformat(),
                    "fetched_at":report.get("fetched_at"),"finality_verified":False,
                    "order_number_available":any(x.get("order_number") for x in report["items"]),
                    "distinct_orders":len({str(x["order"]) for x in items})}
    check(initial==authorize(core,token,*scopes),"binding_changed")
    return result


def schedule(core,token,request,confirm="",request_id=""):
    scopes=("club:read","mission:approve")
    initial=authorize(core,token,*scopes)
    check(os.getenv("HJOPS_OWNER_TOURNAMENT_MANAGE")=="true" and core.s.sending_enabled,
          "owner_tournament_management_disabled")
    check(isinstance(request,str) and 0<len(request)<=12000)
    try:
        body=json.loads(request)
    except ValueError:
        raise CoreRejected("invalid_schedule_json") from None
    check(isinstance(body,dict) and body.get("action") in ("edit","cancel","delete","register","unregister")
          and type(body.get("tournament_id")) is int and body["tournament_id"]>0)
    writer=transport.schedule_writer()
    check(writer is not None,"schedule_writer_disabled")
    payload={"request":body,"owner_id":core.s.owner_user_id}
    operation="preview"
    if request_id or confirm:
        check(isinstance(request_id,str) and REQUEST_ID.fullmatch(request_id)
              and isinstance(confirm,str) and re.fullmatch("[a-f0-9]{64}",confirm))
        payload.update(preview_hash=confirm,idempotency_key=hash_value(["owner_schedule",core.s.owner_user_id,request_id]))
        operation="apply"
    check(initial==authorize(core,token,*scopes),"binding_changed")
    response=writer.post(f"/schedule/manage/{operation}/",payload)
    check(initial==authorize(core,token,*scopes),"binding_changed")
    return response


def readiness(scopes):
    """Report only local configuration. Never claim remote publication readiness."""
    def available(client):
        try:
            return client() is not None
        except (KeyError,ValueError,RuntimeError):
            return False
    return {"rating_writer_configured":"rating:publish" in scopes and available(transport.rating_writer),
            "schedule_manage_configured":{"mission:approve","club:read"}<=set(scopes)
                and os.getenv("HJOPS_OWNER_TOURNAMENT_MANAGE")=="true" and available(transport.schedule_writer),
            "remote_write_verified":False}
