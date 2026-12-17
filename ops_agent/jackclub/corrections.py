"""Explicit human-approved overlay, never edits the original iiko export."""
from dataclasses import asdict,replace
from datetime import datetime
from decimal import Decimal
from collections import defaultdict
from .engine import Issue,card,stamp,classify,PHONE,FINISH,ENTRY

def _session_events(events,identity,start,end):
    """Resolve orders locally from consistent, verified identity evidence."""
    groups=defaultdict(list)
    for e in events:
        if start<=stamp(e.time)<end and e.order:
            groups[e.order].append(e)
    eligible=[]
    for order,rows in groups.items():
        explicit={card(e.card) for e in rows if str(e.card or "").strip()}
        comments={card(m.group()) for e in rows for m in PHONE.finditer(e.comment or "")}
        comments.discard(None)
        if None in explicit or len(explicit)>1 or len(comments)>1 or (explicit and comments and explicit!=comments):
            continue
        if (explicit or comments)=={identity}:
            eligible.extend(rows)
    return eligible


def propose_resumed_session(events,target,start,end,actor,reason,*,reentry_ids=()):
    """Build a source-bound proposal; no mutation or external write occurs.

    Keep the uniquely earliest primary entry and uniquely latest finish.
    A mixed Entry/Free Entry case needs an explicit separate decision.
    """
    events=list(events)
    identity=card(target)
    if not identity:
        raise ValueError("verified player identity required")
    eligible=_session_events(events,identity,start,end)
    primary=sorted((e for e in eligible if classify(e.dish)[0] in ("энтри","фриэнтри")),key=lambda e:stamp(e.time))
    finish=sorted((e for e in eligible if classify(e.dish)[0]==FINISH),key=lambda e:stamp(e.time))
    if not primary or len(finish)<2:
        raise ValueError("session evidence incomplete")
    if len({classify(e.dish)[0] for e in primary})!=1:
        raise ValueError("mixed primary entry types require review")
    if len(primary)>1 and stamp(primary[0].time)==stamp(primary[1].time):
        raise ValueError("earliest entry ambiguous")
    if stamp(primary[0].time)>=stamp(finish[0].time):
        raise ValueError("primary entry must precede initial finish")
    patch={"kind":"resumed_session","target":identity,"actor":actor,"reason":reason,
           "fields":{"primary_ids":[e.source_id for e in primary],
                     "finish_ids":[e.source_id for e in finish],
                     "keep_primary":primary[0].source_id,"keep_finish":finish[-1].source_id}}
    if reentry_ids:
        patch['fields']['reentry_ids']=list(reentry_ids)
    apply_corrections(events,[patch],start,end)
    return patch


def _resolve_session(events,target,fields,start,end):
    """Apply a reviewed selection of exact source rows; do not infer duplicates."""
    identity=card(target)
    required={"primary_ids","finish_ids","keep_primary","keep_finish"}
    if not identity or not required<=set(fields)<=required|{"reentry_ids"}:
        raise ValueError("invalid session evidence")
    for key,keep in (("primary_ids","keep_primary"),("finish_ids","keep_finish")):
        ids=fields[key]
        if not isinstance(ids,list) or not 1<=len(ids)<=100 or any(not isinstance(x,str) or not x for x in ids) or len(set(ids))!=len(ids) or fields[keep] not in ids:
            raise ValueError("exact source rows required")
    if set(fields["primary_ids"]) & set(fields["finish_ids"]):
        raise ValueError("overlapping session rows")
    eligible=_session_events(events,identity,start,end)
    primary=[e for e in eligible if classify(e.dish)[0] in ("энтри","фриэнтри")]
    finish=[e for e in eligible if classify(e.dish)[0]==FINISH]
    if len({e.order for e in primary+finish})<2 or len(finish)<2:
        raise ValueError("multiple orders and finishes required")
    for rows,key in ((primary,"primary_ids"),(finish,"finish_ids")):
        ids=[e.source_id for e in rows]
        if len(ids)!=len(set(ids)) or set(ids)!=set(fields[key]) or any(Decimal(str(e.quantity))!=1 for e in rows):
            raise ValueError("session source changed or quantities ambiguous")
    expected=set(fields["primary_ids"])|set(fields["finish_ids"])
    if any(sum(e.source_id==sid for e in events)!=1 for sid in expected):
        raise ValueError("source identity not unique")
    kept=next(e for e in finish if e.source_id==fields["keep_finish"])
    if any(stamp(e.time)>=stamp(kept.time) for e in finish if e is not kept):
        raise ValueError("latest finish must be unique")
    earlier=max(stamp(e.time) for e in finish if e is not kept)
    if not any(classify(e.dish)[0] in ENTRY and e.source_id!=fields["keep_primary"] and earlier<stamp(e.time)<stamp(kept.time) for e in eligible):
        raise ValueError("resumed play not supported by source")
    selected=next(e for e in primary if e.source_id==fields["keep_primary"])
    if stamp(selected.time)>=stamp(kept.time):
        raise ValueError("primary entry after finish")
    drop=expected-{fields["keep_primary"],fields["keep_finish"]}
    # Explicit, source-bound owner classification; old overlays remain reproducible.
    reentry_ids=fields.get("reentry_ids",[])
    if (not isinstance(reentry_ids,list) or any(not isinstance(x,str) for x in reentry_ids)
            or len(reentry_ids)!=len(set(reentry_ids))
            or not set(reentry_ids)<=set(fields["primary_ids"])-{fields["keep_primary"]}):
        raise ValueError("invalid reentry selection")
    conversion=set(reentry_ids)
    if any(classify(e.dish)[0]!="энтри" for e in primary if e.source_id in conversion):
        raise ValueError("free entry conversion requires separate classification")
    retained=[replace(e,dish="РеЭнтри") if e.source_id in conversion else e
              for e in events if e.source_id not in drop or e.source_id in conversion]
    # Do not remove the only identity evidence for any remaining gaming order.
    for order in {e.order for e in eligible}:
        rows=[e for e in retained if e.order==order and start<=stamp(e.time)<end]
        if any(classify(e.dish)[0] for e in rows):
            explicit={card(e.card) for e in rows if str(e.card or "").strip()}
            comments={card(m.group()) for e in rows for m in PHONE.finditer(e.comment or "")}
            comments.discard(None)
            if (explicit or comments)!={identity} or (explicit and comments and explicit!=comments):
                raise ValueError("correction would remove identity evidence")
    return retained

def missing_finish_slot(events,corrections,start,end):
    """Validate one source-bound logical finish slot, not a new iiko event.

    Input events are the already corrected view. The complete raw hash and
    job/revision are independently bound by the rating desk/worker.
    """
    matches=[p for p in corrections if p.get("kind")=="missing_finishgame"]
    if not matches:
        return None
    if len(matches)!=1 or corrections[-1]!=matches[0]:
        raise ValueError("one final missing Finishgame correction required")
    patch=matches[0]
    if set(patch)!={"kind","target","fields","reason","actor"}:
        raise ValueError("invalid missing Finishgame correction")
    target=card(patch["target"]); fields=patch["fields"]
    if (not target or target!=patch["target"] or type(patch["actor"]) is not int
            or patch["actor"]<=0 or not isinstance(patch["reason"],str)
            or not 3<=len(patch["reason"])<=500 or not isinstance(fields,dict)
            or set(fields)!={"source_ids","anchor","anchor_finish_id","mode","events_hash"}):
        raise ValueError("exact missing Finishgame evidence required")
    anchor=card(fields["anchor"])
    ids=fields["source_ids"]
    if (not anchor or anchor!=fields["anchor"] or target==anchor
            or fields["mode"] not in {"finish_after","rank_after"}
            or not isinstance(ids,list) or not ids
            or any(not isinstance(x,str) or not x for x in ids)
            or len(ids)!=len(set(ids))
            or not isinstance(fields["anchor_finish_id"],str) or not fields["anchor_finish_id"]):
        raise ValueError("invalid logical finish slot")
    events=list(events)
    from .engine import digest
    if fields["events_hash"]!=digest([asdict(e) for e in events]):
        raise ValueError("logical finish events changed")
    rows=[e for e in _session_events(events,target,start,end) if classify(e.dish)[0]]
    actual=[e.source_id for e in rows]
    if len(actual)!=len(ids) or set(actual)!=set(ids) or any(
            sum(e.source_id==sid for e in events)!=1 for sid in ids):
        raise ValueError("missing Finishgame session source changed")
    if any(classify(e.dish)[0]==FINISH for e in rows):
        raise ValueError("real Finishgame exists; reconcile instead")
    primary=[e for e in rows if classify(e.dish)[0] in ("энтри","фриэнтри")]
    if len(primary)!=1 or Decimal(str(primary[0].quantity))!=1:
        raise ValueError("single verified primary Entry required")
    anchor_rows=[e for e in _session_events(events,anchor,start,end) if classify(e.dish)[0]==FINISH]
    if (len(anchor_rows)!=1 or Decimal(str(anchor_rows[0].quantity))!=1
            or anchor_rows[0].source_id!=fields["anchor_finish_id"]
            or sum(e.source_id==fields["anchor_finish_id"] for e in events)!=1):
        raise ValueError("anchor Finishgame source changed")
    return target,anchor,fields["mode"]


def validated_knockouts(events,patch,start,end):
    """A logical KO count, bound to the exact session; never invent an iiko event."""
    target=patch.get("target");fields=patch.get("fields")
    if (patch.get("kind")!="set_knockouts" or not target or card(target)!=target
            or type(patch.get("actor")) is not int or patch["actor"]<=0
            or not isinstance(fields,dict) or set(fields)!={"source_ids","raw_ko","knockouts"}
            or any(type(fields[k]) is not int or not 0<=fields[k]<=100000 for k in ("raw_ko","knockouts"))):
        raise ValueError("exact KO correction required")
    ids=fields["source_ids"]
    rows=[e for e in _session_events(events,target,start,end) if classify(e.dish)[0]]
    actual=[e.source_id for e in rows]
    if (not isinstance(ids,list) or not ids or any(not isinstance(x,str) or not x for x in ids)
            or len(ids)!=len(set(ids)) or len(actual)!=len(ids) or set(ids)!=set(actual)
            or any(sum(e.source_id==sid for e in events)!=1 for sid in ids)
            or sum(Decimal(str(e.quantity)) for e in rows if classify(e.dish)[0]=="ко")!=fields["raw_ko"]):
        raise ValueError("KO source session changed")
    return fields["knockouts"]


def apply_corrections(events,corrections,start,end):
    events=list(events);issues=[]
    if not isinstance(corrections,(list,tuple)) or len(corrections)>100: raise ValueError("invalid corrections")
    for patch in corrections:
        if not isinstance(patch,dict) or set(patch)!={"kind","target","fields","reason","actor"}: raise ValueError("invalid correction")
        kind,target,fields,reason,actor=(patch[k] for k in ("kind","target","fields","reason","actor"))
        if not isinstance(target,str) or not target or not isinstance(reason,str) or not 3<=len(reason)<=500 or type(actor) is not int or actor<=0 or not isinstance(fields,dict) or not fields: raise ValueError("correction evidence required")
        if kind=="missing_finishgame":
            missing_finish_slot(events,corrections,start,end)
            from .engine import digest
            issues.append(Issue("manual_missing_finishgame",target,
                "Подтверждённое место без события или времени iiko. "
                + "решение "+digest(patch),False))
            continue
        if kind=="resumed_session":
            events=_resolve_session(events,target,fields,start,end)
            issues.append(Issue("manual_correction",target,f"Подтверждённое объединение игровой сессии {actor}: {reason}",False))
            continue
        if kind=="set_knockouts":
            validated_knockouts(events,patch,start,end)
            from .engine import digest
            issues.append(Issue("manual_knockouts",target,"Владелец подтвердил итоговое количество KO; решение "+digest(patch),False))
            continue
        if kind=="reassign_identity":
            # This derives a corrected rating view only. Keep the raw iiko export intact.
            if (set(fields)!={"card","source_ids","name"} or card(target)!=target
                    or not isinstance(fields["name"],str) or len(fields["name"])>500):
                raise ValueError("exact reassignment evidence required")
            identity=card(fields["card"])
            ids=fields["source_ids"]
            selected=_session_events(events,target,start,end)
            orders={e.order for e in selected if classify(e.dish)[0]}
            rows=[e for e in selected if e.order in orders]
            actual=[e.source_id for e in rows]
            if (not identity or identity==target or not orders or not isinstance(ids,list)
                    or not ids or any(not isinstance(x,str) or not x for x in ids)
                    or len(ids)!=len(set(ids)) or len(actual)!=len(ids) or set(actual)!=set(ids)
                    or any(sum(e.source_id==sid for e in events)!=1 for sid in ids)
                    or any(e.order in orders and classify(e.dish)[0] and not start<=stamp(e.time)<end for e in events)
                    or any(classify(e.dish)[0] for e in _session_events(events,identity,start,end))):
                raise ValueError("reassignment source changed or target already playing")
            def reassigned(e):
                if e.source_id not in ids:
                    return e
                # The prior identity may live in the comments rather than the card.
                # Preserve all other text, timestamps, dishes and quantities.
                comment=PHONE.sub(lambda m: identity if card(m.group())==target else m.group(),e.comment or "")
                return replace(e,card=identity,comment=comment,name=fields["name"])
            events=[reassigned(e) for e in events]
            issues.append(Issue("manual_correction",target,"Владелец подтвердил ошибочную привязку игровой сессии",False))
            continue
        if kind in ("link_missing_order","identify_missing_order"):
            # A local overlay may identify an exact previously unidentified
            # order, but must never override an existing identity or silently
            # discard a second Entry/Finishgame.
            if set(fields)!={"source_ids","card","name"}:
                raise ValueError("exact linked order evidence required")
            identity=card(fields["card"])
            ids=fields["source_ids"]
            name=fields["name"]
            selected=[e for e in events if e.order==target and start<=stamp(e.time)<end]
            gaming=[e for e in selected if classify(e.dish)[0]]
            actual=[e.source_id for e in gaming]
            if (not identity or not isinstance(name,str) or len(name)>500
                    or not isinstance(ids,list) or not ids
                    or any(not isinstance(s,str) or not s for s in ids)
                    or len(ids)!=len(set(ids)) or len(actual)!=len(ids) or set(actual)!=set(ids)
                    or any(sum(e.source_id==sid for e in events)!=1 for sid in ids)):
                raise ValueError("linked order source changed")
            if any(str(e.card or "").strip() or PHONE.search(e.comment or "") for e in selected):
                raise ValueError("order already has identity evidence")
            if any(e.order==target for e in _session_events(events,identity,start,end)):
                raise ValueError("order already linked")
            existing=any(classify(e.dish)[0] for e in _session_events(events,identity,start,end))
            if kind=="link_missing_order" and not existing:
                raise ValueError("target player not verified in tournament")
            if kind=="identify_missing_order" and existing:
                raise ValueError("new participant already has a session")
            if any(e.order==target and classify(e.dish)[0] and not start<=stamp(e.time)<end for e in events):
                raise ValueError("order spans tournament intervals")
            events=[replace(e,card=identity,name=name) if e.order==target and start<=stamp(e.time)<end else e for e in events]
            issues.append(Issue("manual_correction",target,f"Подтверждена личность заказа: {actor}; {reason}",False))
            continue
        if kind=="unlinked_participant":
            # The owner confirms that this exact order represents one distinct
            # participant, included in gameplay but not in the account import.
            if set(fields)!={"source_ids"} or not isinstance(fields["source_ids"],list):
                raise ValueError("exact unlinked order rows required")
            ids=fields["source_ids"]
            selected=[e for e in events if e.order==target and start<=stamp(e.time)<end]
            gaming=[e for e in selected if classify(e.dish)[0]]
            actual=[e.source_id for e in gaming]
            if not ids or any(not isinstance(x,str) or not x for x in ids) or len(set(ids))!=len(ids) or set(actual)!=set(ids) or len(actual)!=len(ids):
                raise ValueError("unlinked source changed")
            if any(sum(e.source_id==sid for e in events)!=1 for sid in ids):
                raise ValueError("ambiguous unlinked source")
            if any(i.code=="unlinked_participant" and i.subject==target for i in issues):
                raise ValueError("duplicate unlinked order approval")
            issues.append(Issue("unlinked_participant",target,f"Игрок учтён в банке и местах, не импортируется; решение владельца {actor}: {reason}",False))
            continue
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

def propose_report_session(archive,payload,revision,artifact,issue_numbers,actor,reason,*,reentry_ids=()):
    """Prepare a correction only from the current immutable report and exact issue pair.

    Caller must authenticate the human and resolve the report receipt first.
    No state changes, external calls or publication are performed here.
    """
    if type(revision) is not int or payload.get("revision")!=revision or payload.get("artifact")!=artifact:
        raise ValueError("stale report revision")
    if not artifact or not payload.get("file_hash") or archive.file_hash(artifact)!=payload["file_hash"]:
        raise ValueError("report file changed")
    result,snapshot=archive.load(artifact)
    if result.fingerprint()!=artifact or str(result.rules.tournament_id)!=str(payload.get("tid")):
        raise ValueError("report identity changed")
    if (result.start!=stamp(datetime.fromisoformat(payload["start"])) or
            result.end!=stamp(datetime.fromisoformat(payload["end"]))):
        raise ValueError("report interval changed")
    if snapshot.get("corrections",[])!=payload.get("corrections",[]):
        raise ValueError("report corrections changed")
    if (not isinstance(issue_numbers,(tuple,list)) or len(issue_numbers)!=2 or
            any(type(n) is not int or not 1<=n<=len(result.issues) for n in issue_numbers) or
            len(set(issue_numbers))!=2):
        raise ValueError("exact issue pair required")
    issues=[result.issues[n-1] for n in issue_numbers]
    if (any(not i.blocking for i in issues) or
            {i.code for i in issues}!={"entry_count","finish_count"} or
            len({i.subject for i in issues})!=1):
        raise ValueError("issues do not describe one resumed session")
    identity=issues[0].subject
    if identity not in {p.card for p in result.players}:
        raise ValueError("unverified report player")
    from .engine import Event,digest
    events=[]
    for row in snapshot["events"]:
        e=dict(row)
        e["time"]=e["time"] if isinstance(e["time"],datetime) else datetime.fromisoformat(e["time"])
        e["quantity"]=Decimal(str(e["quantity"]))
        events.append(Event(**e))
    from dataclasses import asdict
    if digest([asdict(e) for e in events])!=payload.get("source_events_hash"):
        raise ValueError("report events changed")
    return propose_resumed_session(events,identity,result.start,result.end,actor,reason,reentry_ids=reentry_ids)
