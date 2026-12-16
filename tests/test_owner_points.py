"""No network or club data. Exercise the same calculation and desk as a live job."""
import copy
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal as D
import json

import pytest

from ops_agent.jackclub import points
from ops_agent.jackclub.engine import Player, Result, Rules, Issue, digest, import_rows

BONUS = '[{"op":"percent","targets":"positive","value":"2"}]'
UNDO = '[{"op":"restore"}]'


def synthetic(values=(25, 75, 110, 0)):
    dt = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rules = Rules("9", "Fixture", "test", "jc:1:2", "fixture", 2, 1, "bounty")
    players = tuple(Player(str(i).zfill(10), "test", dt, i, (), (), D(0), D(0), D(n), D(n),
                           n, D(0), 0) for i, n in enumerate(values, 1))
    return Result(rules, dt, dt, "source", 100, players, ())


def test_preview_only_and_policies():
    r = synthetic()
    plan = points.plan(r, BONUS, "exact")
    assert not plan["ready"] and plan["exact_total"] == "214.2"
    assert plan["totals"] == {"nearest": 215, "balanced": 214, "floor": 213, "ceil": 216}
    assert [x["exact"] for x in plan["rows"]] == ["25.5", "76.5", "112.2", "0"]
    assert [x["after"] for x in points.plan(r, BONUS, "balanced")["rows"]] == [26, 76, 112, 0]
    assert [x["after"] for x in points.plan(r, BONUS, "nearest")["rows"]] == [26, 77, 112, 0]
    with pytest.raises(ValueError):
        points.adjust(r, BONUS, "exact", digest("request"))


def test_disjoint_groups_replay_undo_and_unchanged_rules():
    r = synthetic()
    rules = json.dumps([dict(op="percent", targets="positive", value=-20, exclude=["P2", "P3"]),
                        dict(op="add", places=[2], value=-5), dict(op="multiply", targets=["P3"], value="1.5"),
                        dict(op="set", targets=["P4"], value=12)])
    out = points.adjust(r, rules, "exact", digest("request"))
    assert [p.rating for p in out.players] == [20, 70, 165, 12]
    assert replace(out, point_changes=(), players=r.players) == r
    assert all(replace(p, rating=q.rating) == q for p, q in zip(out.players, r.players))
    assert points.replay(r, json.loads(json.dumps(out.point_changes))) == out
    assert points.adjust(r, rules, "exact", digest("two")).fingerprint() != out.fingerprint()
    more = points.adjust(out, BONUS, "balanced", digest("three"))
    undone = points.adjust(more, UNDO, "exact", digest("four"))
    assert undone.players == out.players and undone.fingerprint() != out.fingerprint()
    assert points.replay(r, undone.point_changes) == undone
    tampered = copy.deepcopy(out.point_changes)
    tampered[0]["before"][0] += 1
    with pytest.raises(ValueError):
        points.replay(r, tampered)
    with pytest.raises(ValueError):
        points.replay(replace(r, bank=1), out.point_changes)


@pytest.mark.parametrize("bad", [
    "[]", "false", "{}", "[0]", "[NaN]", "[", UNDO, BONUS.replace("positive", "P2"),
    BONUS.replace("positive", "unknown"), BONUS.replace('"positive"', '["P8"]'),
    BONUS.replace('"positive"', '["P2","P2"]'), BONUS.replace('"2"', "true"),
    BONUS.replace('"2"', "0.1"), BONUS.replace('"2"', '"1e10"'), BONUS.replace('"2"', "-101"),
    BONUS.replace('"2"', '1,"value":10'), BONUS.replace('"2"', '1,"place":10'),
    BONUS[:-1] + "," + BONUS[1:], BONUS.replace('"2"', '"-0.0000001"'),
    '[{"op":"set","places":[true],"value":1}]', '[{"op":"add","targets":"all","value":-1}]',
    '[{"op":"set","targets":"all","value":100000000}]', '[{"op":"add","targets":["P1"],"value":1,"exclude":["P2"]}]',
])
def test_bad_input_fails_without_changes(bad):
    with pytest.raises(ValueError):
        points.plan(synthetic(), bad, "exact")


def test_partial_results_never_target_missing_profiles():
    r = synthetic()
    r = replace(r, issues=(Issue("unknown_player", r.players[0].card, "test"),))
    with pytest.raises(ValueError):
        points.plan(r, BONUS, "balanced")
    explicit = BONUS.replace('"positive"', '["P2"]')
    new = points.adjust(r, explicit, "nearest", digest("request"))
    assert [x["Место"] for x in import_rows(new)] == [2, 3, 4]
    with pytest.raises(ValueError):
        points.plan(r, explicit, "auto")
    with pytest.raises(ValueError):
        points.adjust(r, explicit.replace('"2"', '"0"'), "exact", digest("request"))


def test_minimum_one_if_feasible_and_no_impossible_promises():
    r = synthetic((15, 85, 90, 0))
    plan = points.plan(r, BONUS, "balanced_each")
    assert plan["after"] == 194 and plan["changed"] == 3
    assert [x["delta"] for x in plan["rows"]] == [1, 1, 2, 0]
    with pytest.raises(ValueError):
        points.plan(synthetic((1, 2, 3)), BONUS, "balanced_each")


def test_late_bar_orders_allow_exact_reproduction_only():
    from dataclasses import asdict
    from test_jackclub_owner_winner import sample
    from ops_agent.jackclub.point_checks import anchored_events
    _, p, _, events = sample()
    raw = [asdict(x) for x in events]
    snap = {"source": {"items": raw}}
    more = events + [replace(events[0], source_id="bar", dish="Лимонад")]
    assert anchored_events(snap, {"items": [asdict(e) for e in more]}, more, p["raw_events_hash"]) == events
    for wrong in (events[1:], events + [events[0]], more[:-1] + [replace(more[-1], dish="Энтри")],
                  events[1:] + [replace(events[0], quantity=D(2))]):
        with pytest.raises(ValueError):
            anchored_events(snap, {"items": [asdict(e) for e in wrong]}, wrong, p["raw_events_hash"])


def test_points_revision_lifecycle(tmp_path, monkeypatch):
    """Real file archive, reviews, SQLite queue and owner gate. Only remote data is synthetic."""
    from unittest.mock import Mock
    from test_jackclub_owner_winner import sample, proposal, OWNER
    from ops_agent import agent_models
    from ops_agent.agent_tools import DomainTools
    from ops_agent.core import Store, Settings
    from ops_agent.owner_core import OwnerCore, CoreRejected, identity_hash, VerifiedIdentity, SCOPES
    from ops_agent.jackclub import desk, point_checks, rating_worker, corrections
    from ops_agent.jackclub.excel import read_sheet

    arch, p, users, events = sample()
    _, r, patches = proposal(arch, p, users)
    report = {"items": [dict(source_id=e.source_id, dish=e.dish, close_time=r.end.isoformat()) for e in events]}
    extra = replace(events[0], dish="Лимонад", source_id="bar")
    live = {"items": report["items"] + [{"source_id": extra.source_id, "dish": extra.dish}]}
    source_events = events + [extra]
    profiles = [u["phone"] for u in users]
    rows = [dict(user_id=i, points=x.rating, knockouts=x.kills, place=x.place)
            for i, x in enumerate(r.players, 1)]
    before = copy.deepcopy(rows)
    totals = [dict(user_id=x["user_id"], rating=x["points"]+100, knockouts=x["knockouts"]+10,
                   rating_initial=0, knockouts_initial=0) for x in rows]
    calls = []

    def get(path):
        if path.startswith("/users/"):
            row = totals[int(path.split("/")[2])-1]
            return {"item": dict(row, points=row["rating"])}
        return {"item": dict(title="Fixture", general_rules="Fixture", status="INACTIVE", id=51)}

    def post(path, body):
        calls.append(path)
        assert path in ("/tournaments/51/rating/preview/", "/tournaments/51/rating/apply/")
        updated = [dict(row, points=wire["ИГР Рейт"]) for row, wire in zip(rows, body["rows"])]
        delta = [dict(user_id=b["user_id"], points_delta=b["points"]-a["points"], knockouts_delta=0)
                 for a, b in zip(rows, updated)]
        if path.endswith("/preview/"):
            return dict(rows=updated, preview_hash=digest(updated), delta=delta,
                        prior_user_totals=copy.deepcopy(totals))
        assert body["preview_hash"] == digest(updated)
        for t, d in zip(totals, delta):
            t["rating"] += d["points_delta"]
        rows[:] = updated
        return dict(staging=False, revision=body["idempotency_key"], rows=len(rows), tournament_id=51)

    read = Mock()
    read.get.side_effect = get
    read.pages.side_effect = lambda path: users if path == "/users/" else [dict(x, rankings_calculated=True) for x in rows]
    writer = Mock()
    writer.post.side_effect = post
    monkeypatch.setattr(desk, "config", lambda s: (-1, -2, 2, {OWNER}))
    monkeypatch.setattr(desk, "rating_writer", lambda: writer)
    monkeypatch.setattr(desk, "clients", lambda: (read, None))
    monkeypatch.setattr(desk.ClubDesk, "queue", lambda *a, **k: None)
    monkeypatch.setattr(DomainTools, "read_client", lambda self: read)
    monkeypatch.setattr(point_checks, "source", lambda *a: (live, source_events))
    monkeypatch.setattr(point_checks, "roster", lambda client: profiles)
    monkeypatch.setattr(point_checks, "source_integrity_issues", lambda *a, **k: [])
    monkeypatch.setattr(agent_models, "enabled", lambda: True)
    monkeypatch.setattr(agent_models, "write_allowed", lambda x: True)
    monkeypatch.setenv("HJOPS_RATING_WORKER_ENABLED", "true")
    monkeypatch.setenv("HJOPS_JACKCLUB_ARCHIVE_DIR", str(tmp_path / "private"))
    settings = Settings(OWNER, frozenset({-1}), ai_enabled=True, sending_enabled=True)
    store = Store(tmp_path / "ops.sqlite")
    db = store.conn
    ident = VerifiedIdentity("fixture", "owner", "chatgpt")
    core = OwnerCore(settings, store, {"token": ident}.get)
    jc = desk.ClubDesk(settings, store, None)
    preview = dict(rows=copy.deepcopy(rows), preview_hash=digest(rows))
    corrected, issues = corrections.apply_corrections(events, patches, r.start, r.end)
    key, fh = jc.archive().save(r, report, corrected, profiles, preview, issues, patches)
    p.update(artifact=key, file_hash=fh, corrections=patches, preview=preview, preview_mode="live",
             approval_policy="owner_only", write_wire=dict(file_hash=fh, calculation_hash=key,
             preview_hash=digest(rows), rows=list(import_rows(r)), idempotency_key="original"),
             write_receipt=dict(staging=False, revision="original", tournament_id=51, rows=len(rows)))
    with db:
        db.execute("INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) "
                   "VALUES(?,?,?,?,1,1)", (identity_hash(ident), ident.channel, OWNER, json.dumps(sorted(SCOPES))))
        job = jc.create("rating", "verified", p, OWNER)

    def now():
        return core.rating_report("token", 51)

    def stage(request, version, changes=BONUS):
        proposal = core.preview_rating_points("token", 51, version, changes, "nearest")
        assert "phone" not in str(proposal) and all(u["phone"] not in str(proposal) for u in users)
        args = dict(changes=changes, rounding="nearest", confirm=proposal["draft_confirmation"], version=version)
        with pytest.raises(CoreRejected):
            core.rating_action("token", request, 51, "stage_points", dict(args, confirm="no"))
        receipt = core.rating_action("token", request, 51, "stage_points", args)
        assert receipt["state"] == "owner" and not receipt["publication_verified"]
        assert receipt == core.rating_action("token", request, 51, "stage_points", args)
        return now()

    def publish(draft, request):
        args = dict(version=draft["version"], revision=draft["revision"], confirm=draft["publication_confirmation"])
        receipt = core.rating_action("token", request, 51, "publish", args)
        assert receipt["state"] == "approved_pending"
        assert receipt == core.rating_action("token", request, 51, "publish", args)
        assert rating_worker.run_one(jc, jc)
        assert now()["publication_verified"]

    original = now()
    with pytest.raises(CoreRejected):
        core.preview_rating_points("bad", 51, original["version"], BONUS, "nearest")
    first = stage("stage-request-001", original["version"])
    assert first["preview_verified"] and first["points_draft"] and first["revision"] == 2
    assert len(calls) == 1 and rows == before
    assert read_sheet(jc.archive().location(jc.get(job)[2]["artifact"], ".xlsx"), "Правки очков")
    core.rating_action("token", "discard-request-001", 51, "discard_points", dict(version=first["version"]))
    assert now()["publication_verified"] and rows == before
    with pytest.raises(CoreRejected):
        core.preview_rating_points("token", 51, original["version"], BONUS, "nearest")
    second = stage("stage-request-002", now()["version"])
    assert second["revision"] > first["revision"] and second["publication_confirmation"] != first["publication_confirmation"]
    with pytest.raises(CoreRejected):
        core.rating_action("token", "publish-request-001", 51, "publish",
                           dict(version=first["version"], revision=first["revision"], confirm=first["publication_confirmation"]))
    publish(second, "publish-request-002")
    assert rows != before and [x["place"] for x in rows] == [1, 2, 3]
    assert [x["points"] for x in rows] == [x["points"] for x in second["players"]]
    undo = stage("restore-request-001", now()["version"], UNDO)
    publish(undo, "publish-request-003")
    assert rows == before and now()["point_adjustments"] == 2
    assert len(jc.get(job)[2]["publication_history"]) == 2
    assert sum(x.endswith("/apply/") for x in calls) == 2
    # Another tournament changed the cumulative rating after review. Even an
    # unchanged preview hash cannot authorize a different cumulative delta.
    stale = stage("stage-request-003", now()["version"])
    args = dict(version=stale["version"], revision=stale["revision"], confirm=stale["publication_confirmation"])
    core.rating_action("token", "publish-request-004", 51, "publish", args)
    totals[0]["rating"] += 1
    rating_worker.run_one(jc, jc)
    stopped = now()
    assert stopped["state"] == "blocked" and rows == before
    assert sum(x.endswith("/apply/") for x in calls) == 2
    core.rating_action("token", "discard-request-002", 51, "discard_points", dict(version=stopped["version"]))
    assert now()["publication_verified"] and now()["point_adjustments"] == 2
    db.close()
