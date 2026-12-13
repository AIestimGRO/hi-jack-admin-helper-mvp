"""Source-bound report resolution, shared by local dialogue and typed tools.

A plan is a deterministic calculation, never publication authority. Exact
owner decisions classify rows; missing identities remain unlinked participants.
"""
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from .engine import Event, Issue, calculate, classify, digest, card, ENTRY, COLORS
from .corrections import propose_report_session, propose_resumed_session, apply_corrections, _session_events
import re

def snapshot_events(snapshot):
    rows=[]
    for row in snapshot["events"]:
        e=dict(row)
        e["time"]=e["time"] if isinstance(e["time"],datetime) else datetime.fromisoformat(e["time"])
        e["quantity"]=Decimal(str(e["quantity"]))
        rows.append(Event(**e))
    return rows

def resolution(archive,p,selections,actor):
    if type(actor) is not int or actor<=0 or not isinstance(selections,list) or not 1<=len(selections)<=20:
        raise ValueError("invalid resolution scope")
    artifact=p["artifact"]
    if archive.file_hash(artifact)!=p["file_hash"]:
        raise ValueError("changed review attachment")
    old,snapshot=archive.load(artifact)
    if old.fingerprint()!=artifact or str(old.rules.tournament_id)!=str(p["tid"]) or snapshot.get("corrections",[])!=p.get("corrections",[]):
        raise ValueError("changed report")
    events=snapshot_events(snapshot)
    if digest([asdict(e) for e in events])!=p.get("source_events_hash"):
        raise ValueError("changed source rows")
    patches=[];seen=set();affected=set()
    for selection in selections:
        if (not isinstance(selection,dict) or
                set(selection) != ({"kind","issues","player_ref"} | ({"entry_treatment"} if "entry_treatment" in selection else set())
                    if selection.get("kind")=="link_missing_order" else {"kind","issues"})):
            raise ValueError("invalid selection")
        kind,nums=selection["kind"],selection["issues"]
        if not isinstance(nums,list) or not nums or any(type(n) is not int or not 1<=n<=len(old.issues) for n in nums) or len(set(nums))!=len(nums) or seen.intersection(nums):
            raise ValueError("exact distinct issue numbers required")
        seen.update(nums)
        issues=[old.issues[n-1] for n in nums]
        if any(not i.blocking for i in issues):
            raise ValueError("only unresolved issues may be resolved")
        if kind in ("repeat_entry","duplicate_entry"):
            patch=propose_report_session(archive,p,p["revision"],artifact,nums,actor,"Классификация повторного Entry владельцем")
            later=[sid for sid in patch["fields"]["primary_ids"] if sid!=patch["fields"]["keep_primary"]]
            if len(later)!=1:
                raise ValueError("classify each of the multiple later entries separately")
            if kind=="repeat_entry":
                patch=propose_report_session(archive,p,p["revision"],artifact,nums,actor,"Владелец подтвердил реальный повторный вход",reentry_ids=later)
            else:
                patch["reason"]="Владелец подтвердил технический дубль Entry"
            affected.add(patch["target"]);patches.append(patch)
        elif kind=="link_missing_order":
            if len(issues)!=1 or issues[0].code!="missing_card":
                raise ValueError("one missing-card issue required")
            ref=selection["player_ref"]
            match=re.fullmatch(r"([PR])([1-9]\d{0,5})",ref) if isinstance(ref,str) else None
            if not match:
                raise ValueError("verified report player reference required")
            index=int(match[2])-1
            if match[1]=="P" and index<len(old.players):
                player=old.players[index]
                identity=card(player.card)
                name=player.name
                patch_kind="link_missing_order"
            elif match[1]=="R":
                roster=sorted({card(c) for c in snapshot["roster"] if card(c)})
                if index>=len(roster):
                    raise ValueError("verified roster player reference required")
                identity=roster[index]
                if identity in {p.card for p in old.players}:
                    raise ValueError("use the existing report player reference")
                name=""
                patch_kind="identify_missing_order"
            else:
                raise ValueError("verified player reference required")
            if not identity:
                raise ValueError("target player has no verified identity")
            order=issues[0].subject
            rows=[e for e in events if e.order==order and old.start<=e.time<old.end and classify(e.dish)[0]]
            patch={"kind":patch_kind,"target":order,
                   "fields":{"source_ids":[e.source_id for e in rows],"card":identity,"name":name},
                   "actor":actor,"reason":"Подтверждена принадлежность заказа существующему игроку"}
            linked,_=apply_corrections(events,[patch],old.start,old.end)
            patches.append(patch);affected.add(identity)
            treatment=selection.get("entry_treatment")
            if treatment is not None:
                if treatment not in ("duplicate_entry","repeat_entry"):
                    raise ValueError("explicit entry classification required")
                session=propose_resumed_session(linked,identity,old.start,old.end,actor,
                                               "Подтверждена классификация повторного Entry")
                later=[sid for sid in session["fields"]["primary_ids"] if sid!=session["fields"]["keep_primary"]]
                if len(later)!=1:
                    raise ValueError("exactly one later entry required for this classification")
                if treatment=="repeat_entry":
                    session=propose_resumed_session(linked,identity,old.start,old.end,actor,
                                                   "Подтверждён реальный повторный вход",reentry_ids=later)
                patches.append(session)
        elif kind=="unlinked_participant":
            if len(issues)!=1 or issues[0].code not in ("missing_card","unknown_player"):
                raise ValueError("one unlinked participant issue required")
            issue=issues[0]
            if issue.code=="missing_card":
                order=issue.subject
                rows=[e for e in events if e.order==order and old.start<=e.time<old.end]
            else:
                rows=_session_events(events,issue.subject,old.start,old.end)
                orders={e.order for e in rows}
                if len(orders)!=1:
                    raise ValueError("unlinked session spans multiple orders")
                order=next(iter(orders))
            ids=[e.source_id for e in rows if classify(e.dish)[0]]
            patches.append({"kind":"unlinked_participant","target":order,"fields":{"source_ids":ids},
                "actor":actor,"reason":"Учитывать игрока в банке и местах без загрузки профиля"})
            affected.add("unlinked:"+order)
        else:
            raise ValueError("unsupported resolution")
    adjusted,notes=apply_corrections(events,patches,old.start,old.end)
    source_issues=[Issue(**x) for x in snapshot.get("source_issues",[])]+notes
    result=calculate(adjusted,old.rules,old.start,old.end,snapshot["roster"],source_issues=source_issues)
    key=digest({"tournament_id":p["tid"],"revision":p["revision"],"artifact":artifact,"file_hash":p["file_hash"],
                "selections":selections,"actor":actor,"result":result.fingerprint()})
    refs={v.card:f"P{n}" for n,v in enumerate(old.players,1)}
    for n,identity in enumerate(sorted({card(c) for c in snapshot["roster"] if card(c)}),1):
        refs.setdefault(identity,f"R{n}")
    players=[]
    for x in result.players:
        if x.card not in affected:
            continue
        players.append({"player_ref":refs.get(x.card,"unlinked"),"place":x.place,
            "gaming_quantities":{k:str(v) for k,v in zip(ENTRY,x.quantities)},
            "bounty":{k:str(v) for k,v in zip(COLORS,x.bounty)},
            "finish_msk":x.finish.isoformat() if x.finish else None,"rating":x.rating,"kills":x.kills,
            "importable":x in result.importable_players})
    public={"tournament_id":p["tid"],"revision":p["revision"],"resolution_hash":key,"selections":selections,
            "players":len(result.players),"importable_players":sum(bool(card(x.card)) for x in result.players),
            "bank":result.bank,"bank_base":old.rules.bank_base,"prize_places":old.rules.prize_places,
            "legacy_rule_grid":old.rules.prize_places is None,"affected_players":players,
            "remaining_issues":[{"code":i.code,"blocking":i.blocking} for i in result.issues if i.blocking],
            "ready":result.ready,"publication_ready":result.publication_ready,
            "publication_blockers":[{"code":i.code,"subject":refs.get(i.subject,"[локальная ссылка]" if card(i.subject) else i.subject)} for i in result.publication_blockers],
            "importable_players":len(result.importable_players),"omitted_players":len(result.omitted_players),
            "publication_performed":False}
    return public,patches
