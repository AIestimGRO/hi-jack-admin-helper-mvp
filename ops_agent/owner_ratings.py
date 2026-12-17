"""Owner adapter over the same archive, review process and queue as Telegram.

No raw iiko rows, customer contacts or API credentials cross this boundary.
Network reads finish before the short transaction reserving a worker job.
"""
from datetime import datetime, timedelta
import json
import re
import time

from .agent_runtime import hash_value
from .agent_tools import DomainTools, safe_text
from .jackclub import desk, finish_order as order, rating_worker as worker
from .jackclub.engine import card, PHONE, MSK, ENTRY
from .owner_core import CoreRejected
from .owner_report_context import latest_job


def require(condition):
    if not condition:
        raise CoreRejected("rating_unavailable_or_stale")


def tournament_id(tid):
    require(type(tid) is int and 0 < tid < 10**9)
    return tid


def current(db, tid):
    found = latest_job(db, tournament_id(tid))
    if not found:
        return None, None, None
    j, p = found
    return j, p, hash_value([j["id"], j["state"], p])


def load(archive, p):
    require(archive.file_hash(p["artifact"]) == p["file_hash"])
    result, snap = archive.load(p["artifact"])
    require(result.fingerprint() == p["artifact"] and str(result.rules.tournament_id) == str(p["tid"])
            and snap.get("corrections", []) == p.get("corrections", []))
    return result, snap


def standings(result, users):
    names = {}
    seen = set()
    for u in users:
        key = card(u.get("phone"))
        if not key or u.get("is_active") is not True:
            continue
        nickname = u.get("nickname")
        if (key in seen or not isinstance(nickname, str) or not safe_text(nickname, 64)
                or PHONE.search(nickname) or "@" in nickname):
            nickname = None
        seen.add(key)
        names[key] = nickname
    return [{"player_ref": f"P{i}", "nickname": names.get(x.card), "place": x.place,
             "points": x.rating, "knockouts": x.kills, "included": x in result.importable_players}
            for i, x in enumerate(result.players, 1)]


def confirmation(tid, revision, version, result):
    return f"publish-{tid}-r{revision}-{version[:16]}-{len(result.importable_players)}-of-{len(result.players)}"


def check_preview(result, snap, p, users, read):
    preview = p.get("preview")
    require(result.publication_ready and not p.get("open_rows") and preview
            and p.get("approval_policy") == "owner_only" and snap.get("preview") == preview
            and p.get("preview_mode") == "live" and not p.get("write_wire") and not p.get("write_receipt"))
    order.verify_preview_result(preview, result, users)
    if p.get("correction_baseline"):
        order.verify_replacement_preview(preview, p["correction_baseline"])
        order.verify_publication(read, p["tid"], p["correction_baseline"])
    else:
        order.verify_initial_preview(preview)
        require(all(x.get("rankings_calculated") is False
                    for x in read.pages(f"/tournaments/{p['tid']}/participants/")))


def bank_category_counts(result):
    """The authoritative ranked-session quantities used by the bank formula."""
    return {kind:int(sum(x.quantities[i] for x in result.players if x.place is not None))
            for i,kind in enumerate(ENTRY)}


def report(core, credential, tid):
    access = core._binding(core._identity(credential), "club:read")
    jc = desk.ClubDesk(core.s, core.store, None)
    require(jc.cfg)
    j, p, version = current(core.db, tid)
    require(j)
    data = {"job_id": j["id"], "tournament_id": tid, "revision": p["revision"], "version": version,
            "state": j["state"], "publication_verified": False}
    data.update({k:p[k] for k in ("mechanics","bank_base","prize_places") if k in p})
    if p.get("artifact") and j["state"] in {"owner", "verified", "blocked", "rejected", "approved_read_only"}:
        archive = jc.archive()
        result, snap = load(archive, p)
        read = DomainTools(core.s, core.store).read_client()
        users = list(read.pages("/users/"))
        data.update(players=standings(result, users), bank=result.bank, bank_category_counts=bank_category_counts(result),
                    total_points=sum(x.rating for x in result.players), omitted=len(result.omitted_players),
                    blocking_issues=[x.code for x in result.publication_blockers],
                    replacement=bool(p.get("correction_baseline")))
        if result.point_changes:
            patch = result.point_changes[-1]
            data.update(point_adjustments=len(result.point_changes), rounding=patch["rounding"],
                        points_draft=bool(p.get("point_pending")))
            for player, before in zip(data["players"], patch["before"]):
                player.update(before_adjustment=before, delta=player["points"] - before)
        if j["state"] == "verified":
            order.verify_previous_receipt(archive, p)
            order.verify_preview_result(p["preview"], result, users)
            order.verify_publication(read, tid, p["preview"]["rows"])
            data["publication_verified"] = True
        elif j["state"] == "owner":
            try:
                check_preview(result, snap, p, users, read)
            except (ValueError, KeyError, TypeError, ArithmeticError):
                data["preview_verified"] = False
            else:
                data["preview_verified"] = True
                data["publication_confirmation"] = confirmation(tid, p["revision"], version, result)
    with core.db:
        core.db.execute("BEGIN")
        end = core._binding(core._identity(credential), "club:read")
        require((access["id"], access["version"]) == (end["id"], end["version"]))
        require(current(core.db, tid)[2] == version)
    return data


def point_plan(archive, read, p, result, version, changes, rounding):
    from .jackclub import points
    require(p.get("preview_mode") == "live" and not p.get("open_rows") and result.publication_ready)
    order.verify_previous_receipt(archive, p)
    users = list(read.pages("/users/"))
    order.verify_preview_result(p["preview"], result, users)
    order.verify_publication(read, p["tid"], p["preview"]["rows"])
    try:
        proposal = points.plan(result, changes, rounding)
    except points.InvalidPoints as exc:
        raise CoreRejected(str(exc)) from None
    for row, player in zip(proposal["rows"], standings(result, users)):
        row.update(nickname=player["nickname"], included=player["included"])
    if proposal["ready"]:
        proposal["draft_confirmation"] = hash_value([version, changes, rounding, proposal])
    return proposal


def preview_points(core, credential, tid, version, changes, rounding):
    initial = core._binding(core._identity(credential), "club:read")
    j, p, actual = current(core.db, tid)
    require(j and j["state"] == "verified" and version == actual)
    archive = desk.ClubDesk(core.s, core.store, None).archive()
    result, _ = load(archive, p)
    read = DomainTools(core.s, core.store).read_client()
    plan = point_plan(archive, read, p, result, version, changes, rounding)
    final = core._binding(core._identity(credential), "club:read")
    require((initial["id"], initial["version"]) == (final["id"], final["version"])
            and current(core.db, tid)[2] == actual)
    return dict(plan, tournament_id=tid, revision=p["revision"], version=version, simulation_only=True)


def prepare_points(core, jc, j, p, version, action, args, request_id):
    from .jackclub import points, point_checks
    from .jackclub.engine import Event, Issue, import_rows
    require(j and version == args["version"] and not worker.pending(core.db, j["id"]))
    archive = jc.archive()
    result, snap = load(archive, p)
    read = DomainTools(core.s, core.store).read_client()
    if action == "discard_points":
        require(j["state"] in ("owner", "rejected", "blocked", "approved_read_only")
                and not p.get("write_wire") and not p.get("write_receipt"))
        old = point_checks.previous(archive, p, result)
        order.verify_publication(read, p["tid"], old["preview"]["rows"])
        p.update(old)
        p["publication_history"].pop()
        p.pop("point_pending")
        p.pop("correction_baseline")
        p["last_point_revision"] = max(p["last_point_revision"], old["revision"])
        return p

    require(j["state"] == "verified" and not p.get("point_pending") and not p.get("correction_baseline"))
    writer = desk.rating_writer()
    require(writer is not None)
    changes, rounding = args["changes"], args["rounding"]
    plan = point_plan(archive, read, p, result, version, changes, rounding)
    require(plan["ready"] and plan["draft_confirmation"] == args["confirm"])
    extra = point_checks.validate_source(core.db, read, p, result, snap)
    new = points.adjust(result, changes, rounding, hash_value([version, request_id]))
    preview = writer.post(f"/tournaments/{p['tid']}/rating/preview/", {"rows": list(import_rows(new))})
    baseline = p["preview"]["rows"]
    order.verify_preview_result(preview, new, list(read.pages("/users/")))
    point_checks.verify_delta(preview, baseline)
    order.verify_publication(read, p["tid"], baseline)
    key, file_hash = archive.save(new, snap["source"], [Event(**x) for x in snap["events"]], snap["roster"],
                                  preview, [Issue(**x) for x in snap.get("source_issues", [])],
                                  snap.get("corrections", []))
    history = {k: p[k] for k in ("revision", "artifact", "file_hash", "preview", "write_wire", "write_receipt")}
    p.setdefault("publication_history", []).append(history)
    p.pop("write_wire")
    p.pop("write_receipt")
    revision = max(p.get("last_point_revision", 0), p["revision"]) + 1
    p.update(revision=revision, last_point_revision=revision, artifact=key, file_hash=file_hash, preview=preview,
             correction_baseline=baseline, approval_policy="owner_only",
             point_pending={"source": history["artifact"], "extra_non_game_rows": extra})
    loaded, snapshot = load(archive, p)
    require(loaded == new and snapshot["preview"] == preview)
    return p


def prepare_input(core, jc, tid, action, args, j, p, version):
    """Validate all owner selections and live baselines before reserving work."""
    if action == "prepare":
        require(type(args["tables"]) is int and args["tables"] in (2, 3)
                and type(args["prize_places"]) is int and args["prize_places"] in (10, 15))
        if j:
            require(j["state"] == "tables" and not p.get("write_wire"))
            return p
        read = DomainTools(core.s, core.store).read_client()
        item = read.get(f"/tournaments/{tid}/")["item"]
        require(item["id"] == tid and item["status"] == "INACTIVE")
        dt = datetime.fromisoformat(item["started_at"])
        require(dt.tzinfo is not None)
        start = dt.astimezone(MSK).replace(hour=16, minute=0, second=0, microsecond=0)
        end = start + timedelta(hours=12)
        require(start <= dt < end and end <= datetime.now(MSK))
        return desk.rating_input(tid, start, end, item)
    require(j and args["version"] == version and not worker.pending(core.db, j["id"]))
    archive = jc.archive()
    if action == "set_rules":
        require(j["state"] in {"tables","blocked","rejected","artem","owner","approved_read_only"}
                and not any(p.get(k) for k in ("write_wire","write_receipt","publication_history",
                    "correction_baseline","point_pending","points_applied","finish_recalc","session_recalc")))
        require(type(args["tables"]) is int and args["tables"] in (2,3)
                and type(args["prize_places"]) is int and args["prize_places"] in (10,15)
                and safe_text(args["reason"],300))
        if p.get("artifact"):
            load(archive,p)
        else:
            require(j["state"]=="tables")
        read=DomainTools(core.s,core.store).read_client()
        require(all(x.get("rankings_calculated") is False
                    for x in read.pages(f"/tournaments/{tid}/participants/")))
        try:
            desk.override_rating_mechanics(p,args["knockout_mode"],args["bounty_multiplier"],
                                           args["rating_multiplier"],args["reason"],core.s.owner_user_id)
        except ValueError as exc:
            raise CoreRejected(str(exc)) from None
        p.update(bank_base=5000 if args["tables"]==2 else 10000,prize_places=args["prize_places"])
        p["revision"]+=1
        for k in ("artifact","file_hash","preview","write_wire","write_receipt","top3"):
            p.pop(k,None)
        return p
    result, snap = load(archive, p)
    if action == "resolve":
        require(j["state"] == "blocked" and safe_text(args["selections"], 2200)
                and re.fullmatch("[a-f0-9]{64}", args["resolution_hash"]))
        return p
    if action == "publish":
        require(j["state"] == "owner" and type(args["revision"]) is int and args["revision"] == p["revision"]
                and args["confirm"] == confirmation(tid, p["revision"], version, result))
    else:
        require(action == "correct" and j["state"] in {"owner", "verified", "blocked", "rejected", "approved_read_only"}
                and p.get("raw_events_hash") and p.get("tables") in (2, 3)
                and (not p.get("write_wire") or j["state"] == "verified"))
        require(args["mode"] in ("rank_after", "rank_swap", "finish_after", "missing_winner", "reassign_identity", "set_knockouts"))
        require(safe_text(args["moved"], 100) and (args["mode"]=="set_knockouts" or not PHONE.search(args["moved"])))
        if args["mode"] in {"reassign_identity","set_knockouts"}:
            require(j["state"]=="owner" and not any(p.get(k) for k in ("write_wire","write_receipt","publication_history","correction_baseline","point_pending","points_applied")))
            ref=re.fullmatch(r"P[1-9]\d{0,5}",args["moved"])
            if args["mode"]=="reassign_identity":
                require(ref and safe_text(args["anchor"],100) and card(args["anchor"]))
            else:
                require((ref or card(args["moved"])) and safe_text(args["anchor"],20) and re.fullmatch(r"(0|[1-9]\d{0,4}):(0|[1-9]\d{0,4})",args["anchor"]))
        elif args["mode"] == "missing_winner":
            require(j["state"] == "blocked" and args["anchor"] == "")
        else:
            require(safe_text(args["anchor"], 100) and not PHONE.search(args["anchor"]))
    read = DomainTools(core.s, core.store).read_client()
    users = list(read.pages("/users/"))
    if action == "publish":
        check_preview(result, snap, p, users, read)
    else:
        if j["state"] == "verified":
            order.verify_previous_receipt(archive, p)
            order.verify_publication(read, tid, p["preview"]["rows"])
        order.propose(archive, p, users, args["moved"], args["anchor"], core.s.owner_user_id, mode=args["mode"])
        p["finish_recalc"] = {"moved": args["moved"], "anchor": args["anchor"], "mode": args["mode"],
                              "natural": False, "prior_state": j["state"], "artifact": p["artifact"],
                              "file_hash": p["file_hash"], "revision": p["revision"], "raw_hash": p["raw_events_hash"]}
    return p


def reserve(jc, j, p, actor, action, args):
    i = j["id"] if j else jc.create("rating", "tables", p, actor)
    if action in ("stage_points", "discard_points"):
        result, snapshot = load(jc.archive(), p)
        require(snapshot["preview"] == p["preview"])
        if action == "stage_points":
            require(jc.reviews().submit_owner(result, p["file_hash"]) == "awaiting_owner_direct")
            jc.save(i, "owner", p, actor)
        else:
            jc.reviews().invalidate(p["tid"], actor)
            jc.save(i, "verified", p, actor)
    elif action == "set_rules":
        jc.reviews().invalidate(p["tid"],actor)
        jc.save(i,"tables",p,actor)
        require(worker.enqueue(jc,i,p,actor,"prepare",tables=args["tables"]))
    elif action == "resolve":
        jc.accept_report_resolution(i, p["revision"], json.loads(args["selections"]), args["resolution_hash"], actor)
    elif action == "publish":
        # The same immutable file and owner-only policy as the Telegram button.
        # Reserve first. A failed review rolls the uncommitted reservation back.
        require(jc.archive().file_hash(p["artifact"]) == p["file_hash"])
        jc.save(i, "approved_pending", p, actor)
        require(worker.enqueue(jc, i, p, actor, "publish"))
        jc.reviews().decide_owner(str(p["tid"]), p["artifact"], p["file_hash"], actor, True)
    else:
        if action == "prepare":
            p.update(bank_base=5000 if args["tables"] == 2 else 10000, prize_places=args["prize_places"])
        else:
            require(jc.archive().file_hash(p["artifact"]) == p["file_hash"])
        require(worker.enqueue(jc, i, p, actor, "prepare", tables=args.get("tables", p.get("tables"))))
    jc.audit(i, actor, "owner_adapter_" + action)
    _, state, after = jc.get(i)
    return {"job_id": i, "tournament_id": p["tid"], "state": state, "revision": after["revision"],
            "publication_verified": action == "discard_points"}


def action_request(core, credential, request_id, tid, action, args):
    from . import agent_models as models
    from .owner_core import REQUEST_ID
    scope = "rating:publish" if action == "publish" else "rating:prepare"
    access = core._binding(core._identity(credential), scope)
    require(isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id)
            and action in ("prepare", "correct", "resolve", "publish", "stage_points", "discard_points", "set_rules") and isinstance(args, dict))
    actor = core.s.owner_user_id
    fingerprint = hash_value([tournament_id(tid), action, args])
    db = core.db

    def receipt():
        row = db.execute("SELECT * FROM owner_rating_requests WHERE owner_id=? AND request_id=?",
                         (actor, request_id)).fetchone()
        if row:
            require(row["payload_hash"] == fingerprint and row["binding_id"] == access["id"])
            return json.loads(row["response"])

    saved = receipt()
    if saved:
        return saved
    require(core.s.sending_enabled and worker.enabled() and models.enabled())
    if action != "publish":
        require(models.write_allowed("rating_resolution_apply" if action == "resolve" else "rating_prepare"))
    else:
        require(desk.rating_writer() is not None)
    jc = desk.ClubDesk(core.s, core.store, None)
    require(jc.cfg)
    j, p, version = current(db, tid)
    if action in ("stage_points", "discard_points"):
        from .jackclub.points import InvalidPoints
        try:
            prepared = prepare_points(core, jc, j, p, version, action, args, request_id)
        except InvalidPoints as exc:
            raise CoreRejected(str(exc)) from None
    else:
        prepared = prepare_input(core, jc, tid, action, args, j, p, version)
    with db:
        db.execute("BEGIN IMMEDIATE")
        after = core._binding(core._identity(credential), scope)
        require((access["id"], access["version"]) == (after["id"], after["version"]))
        saved = receipt()
        if saved:
            return saved
        require(current(db, tid)[2] == version)
        require(not j or not worker.pending(db, j["id"]))
        response = reserve(jc, j, prepared, actor, action, args)
        db.execute("""INSERT INTO owner_rating_requests
            (owner_id,request_id,binding_id,binding_version,action,payload_hash,response,created)
            VALUES(?,?,?,?,?,?,?,?)""",
                   (actor, request_id, after["id"], after["version"], action, fingerprint,
                    json.dumps(response), time.time()))
        return response
