"""Owner-facing rating repair and completed-day sales, without real accounts."""
import json
import sqlite3
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops_agent.agent_tools import DomainTools
from ops_agent.agent_workflows import resolve_workflow, text_data
from ops_agent.jackclub import desk as module
from ops_agent.jackclub.corrections import apply_corrections
from ops_agent.jackclub.engine import Event, Rules, MSK, calculate, digest, import_rows
from ops_agent.jackclub.finish_order import parse_intent, propose, verify_preview_result

NOW = datetime(2026, 12, 15, 17, tzinfo=MSK)
START = NOW - timedelta(days=1)
END = START + timedelta(hours=10)
A, B, C = ("900000000" + str(i) for i in range(1, 4))
OWNER = 451


def sample():
    rules = Rules("51", "Fixture", "Fixture", "jc:7:1", "fixture", 2, OWNER, "bounty", 1, Decimal(1), 5000, 10)
    events = [Event(key, "Энтри", START, Decimal(1), key, "Name" + key[-1],
                    source_id="start" + key[-1]) for key in (A, B, C)]
    events.extend([Event(A, "Реэнтри", START + timedelta(minutes=5), Decimal(1), A, source_id="again"),
                   Event(A, "Баунти грин 1", START + timedelta(minutes=6), Decimal(1), A, source_id="bounty"),
                   Event(B, "Финишгейм", START + timedelta(hours=3), Decimal(1), B, source_id="second"),
                   Event(C, "Финишгейм", START + timedelta(hours=2), Decimal(1), C, source_id="third")])
    roster = [A, B, C]
    users = [dict(id=i, nickname=f"Nick{i}", phone=k, is_active=True) for i, k in enumerate(roster, 1)]
    old = calculate(events, rules, START, END, roster)
    assert not old.publication_ready and old.bank == 5200
    snap = dict(events=[asdict(x) for x in events], roster=roster, corrections=[], source_issues=[])
    archive = Mock()
    archive.load.return_value = old, snap
    archive.file_hash.return_value = "c" * 64
    p = dict(tid=51, title="Fixture", description="Fixture", tables=2, bank_base=5000, prize_places=10,
             start=START.isoformat(), end=END.isoformat(), revision=1, corrections=[],
             mechanics=dict(knockout_mode="bounty", bounty_multiplier=1, rating_multiplier="1"),
             source_rule_hash=digest(dict(title="Fixture", description="Fixture")),
             raw_events_hash=digest(snap["events"]), source_events_hash=digest(snap["events"]),
             artifact=old.fingerprint(), file_hash=archive.file_hash.return_value)
    return archive, p, users, events


def proposal(arch, p, users, name="Nick1"):
    return propose(arch, p, users, name, "", OWNER, mode="missing_winner")


def test_winner_is_an_explicit_place_never_a_fabricated_finish_time():
    arch, p, users, events = sample()
    raw = list(events)
    old, new, patches = proposal(arch, p, users)
    assert new.ready and new.bank == 5400
    assert [x.card for x in new.players] == [A, B, C]
    assert [x.place for x in new.players] == [1, 2, 3]
    assert new.players[0].finish is None and old.players[-1].place is None
    assert new.players[0].kills == old.players[-1].kills == 1
    assert len(import_rows(new)) == 3 and new.source_hash == old.source_hash
    replay, issues = apply_corrections(events, patches, START, END)
    assert events == raw == replay and len(patches) == 1
    assert calculate(replay, old.rules, START, END, [A, B, C], source_issues=issues, corrections=patches) == new
    with pytest.raises(ValueError):
        apply_corrections(events, patches * 2, START, END)
    for changed in (events[:-1], [replace(events[0], quantity=2), *events[1:]],
                    [*events, replace(events[-1], card=A, order=A, source_id="later")]):
        with pytest.raises(ValueError):
            apply_corrections(changed, patches, START, END)


@pytest.mark.parametrize("bad", ["wrong", "collision", "stale", "partial", "extra", "wire", "foreign", "unmatched"])
def test_winner_rejects_unverified_identity_or_report(bad):
    arch, p, users, events = sample()
    if bad == "collision":
        users[2]["nickname"] = "Nick1"
    if bad == "stale":
        p["revision"] += 1
    if bad == "partial":
        users[1]["is_active"] = False
    if bad == "extra":
        old, snap = arch.load.return_value
        changed = calculate(events[:-1], old.rules, START, END, snap["roster"])
        snap["events"] = snap["events"][:-1]
        p.update(artifact=changed.fingerprint(), source_events_hash=digest(snap["events"]))
        arch.load.return_value = changed, snap
    if bad == "wire":
        p["write_wire"] = {"attempt": 1}
    if bad == "foreign":
        p["tid"] = 52
    if bad == "unmatched":
        p["source_events_hash"] = "e" * 64
    with pytest.raises(ValueError):
        proposal(arch, p, users, "Nick2" if bad == "wrong" else "Nick1")


def test_only_explicit_owner_statement_can_request_unplaced_winner():
    assert parse_intent("Джек, в турнире №51 у Nick1 не пробили финиш, он занял первое место.") == (51, "Nick1", "", "missing_winner")
    assert parse_intent("В рейтинге турнира #51 поставь Nick1 на первое место, пропущен Finish Game") == (51, "Nick1", "", "missing_winner")
    for x in ("Кто первый?", "Поставь Nick1 на первое место", "У Nick1 не пробили финиш",
              "Если у Nick1 нет финиша, он победил", "У Nick1 не пробили финиш, он победил?",
              "У Nick1 не пробили финиш, он победил и загрузи в приложение"):
        assert not parse_intent(x)


@pytest.mark.parametrize("extra_rows",[False,True])
def test_real_desk_prepare_makes_a_fresh_review_never_auto_approves(monkeypatch,extra_rows):
    arch, p, users, events = sample()
    p["finish_recalc"] = dict(moved="Nick1", anchor="", mode="missing_winner", prior_state="blocked",
                              file_hash=p["file_hash"], revision=1, artifact=p["artifact"], raw_hash=p["raw_events_hash"])
    _, candidate, _ = proposal(arch, p, users)
    expected = [dict(user_id=i, points=x.rating, knockouts=x.kills, place=x.place)
                for i, x in enumerate(candidate.players, 1)]
    preview = dict(rows=expected, preview_hash="f" * 64,
                   delta=[dict(user_id=x["user_id"], points_delta=x["points"], knockouts_delta=x["knockouts"])
                          for x in expected],
                   prior_user_totals=[dict(user_id=i, rating=0, knockouts=0, rating_initial=0,
                                           knockouts_initial=0) for i in range(1, 4)])
    read = Mock()
    read.get.return_value = {"item": dict(title="Fixture", general_rules="Fixture", status="INACTIVE", id=51)}
    read.pages.side_effect = lambda path: users if path == "/users/" else [dict(rankings_calculated=False)]
    writer = Mock()
    writer.post.return_value = preview
    monkeypatch.setattr(module, "clients", lambda: (read, None))
    def material(rows):
        return {"items": [{"source_id": e.source_id, "dish": e.dish, "close_time": END.isoformat()} for e in rows]}
    arch.load.return_value[1]["source"] = material(events)
    if extra_rows:
        events = [*events, Event("a1", "Лимонад", START, Decimal(1), "", source_id="bar1"),
                  Event("a2", "Вода", START, Decimal(1), "", source_id="bar2")]
    monkeypatch.setattr(module, "source", lambda *a: (material(events), events))
    monkeypatch.setattr(module, "source_integrity_issues", lambda *a, **k: [])
    monkeypatch.setattr(module, "roster", lambda read: [A, B, C])
    monkeypatch.setattr(module, "rating_writer", lambda: writer)
    desk = Mock(s=SimpleNamespace(owner_user_id=OWNER), reviewers={OWNER, 456}, artem=456)
    desk.archive.return_value = arch
    arch.save.side_effect = lambda result, *a: (result.fingerprint(), "c" * 64)
    for wrong in (dict(prior_state="verified"), dict(prior_state="owner")):
        with pytest.raises(ValueError):
            module.ClubDesk.compute_rating(desk, 7, dict(p, finish_recalc={**p["finish_recalc"], **wrong}), OWNER, 2)
    with pytest.raises(ValueError):
        module.ClubDesk.compute_rating(desk, 7, dict(p), 456, 2)
    writer.post.assert_not_called()
    prepared, res = module.ClubDesk.compute_rating(desk, 7, p, OWNER, 2)
    writer.post.assert_called_once_with("/tournaments/51/rating/preview/", {"rows": list(import_rows(res))})
    assert prepared["revision"] == 2 and "finish_recalc" not in prepared and "write_wire" not in prepared
    assert prepared["raw_events_hash"] == digest([asdict(e) for e in events]) == res.source_hash
    if extra_rows:
        assert prepared["source_refresh"]["added_non_game"] == 2
        assert prepared["source_refresh"]["prior_hash"] != res.source_hash
    assert "5200" in prepared["finish_order_summary"] and "5400" in prepared["finish_order_summary"]
    with pytest.raises(ValueError):
        verify_preview_result({"rows": [dict(expected[0], place=3), *expected[1:]]}, res, users)
    module.ClubDesk.finish_rating(desk, 7, prepared, OWNER, res)
    assert prepared["approval_policy"] == "owner_only"
    assert desk.save.call_args.args[1] == "owner"
    desk.reviews().submit_owner.assert_called_once()
    desk.reviews().decide_owner.assert_not_called()
    desk.publish_rating.assert_not_called()

    # A local fixture mimics the existing review store and Mini App. Check
    # the complete path without any real credential, delivery or remote I/O.
    arch.load.return_value = res, {"corrections": prepared["corrections"], "preview": preview}
    review = desk.reviews()
    review.owner_payload.side_effect = ValueError("unapproved")
    with pytest.raises(ValueError, match="unapproved"):
        module.ClubDesk.publish_rating(desk, 7, prepared, OWNER)
    writer.post.assert_called_once()
    review.owner_payload.side_effect = None
    review.owner_payload.return_value = {"rows": import_rows(res), "idempotency_key": res.fingerprint()}
    with pytest.raises(ValueError, match="owner required"):
        module.ClubDesk.publish_rating(desk, 7, prepared, 456)
    with pytest.raises(ValueError, match="preview"):
        module.ClubDesk.publish_rating(desk, 7, dict(prepared, preview={**preview, "preview_hash": "b"*64}), OWNER)
    writer.post.assert_called_once()
    monkeypatch.setattr("ops_agent.report_profiles.tournament_summary", lambda *a: "fixture")
    def apply(path, payload):
        assert path == "/tournaments/51/rating/apply/"
        assert payload["rows"] == list(import_rows(res)) and payload["reviewers"] == [OWNER]
        assert payload["preview_hash"] == preview["preview_hash"]
        assert payload["calculation_hash"] == res.fingerprint()
        assert payload["file_hash"] == prepared["file_hash"]
        read.pages.side_effect = lambda path: [dict(x, rankings_calculated=True) for x in expected]
        def get_item(path):
            idx = int(path.strip("/").split("/")[-1])
            return {"item": dict(expected[idx-1], id=idx, rating_initial=0, knockouts_initial=0)}
        read.get.side_effect = get_item
        return dict(staging=False, revision=payload["idempotency_key"], tournament_id=51, rows=3)
    writer.post.side_effect = apply
    module.ClubDesk.publish_rating(desk, 7, prepared, OWNER)
    assert writer.post.call_count == 2  # one preview and one mock application
    assert desk.save.call_args.args[1] == "verified"
    assert prepared["write_receipt"]["revision"] == prepared["write_wire"]["idempotency_key"]


def test_recompute_rejects_replaced_or_changed_game_events():
    from ops_agent.jackclub.finish_order import verify_non_game_additions
    arch, p, users, events = sample()
    old, snap = arch.load.return_value
    def rows(ev):
        return {"items": [{"dish": e.dish, "source_id": e.source_id} for e in ev]}
    snap["source"] = rows(events)
    water = Event("bar", "Вода", START, Decimal(1), "", source_id="water")
    extra = [*events, water]
    assert verify_non_game_additions(old, snap, rows(extra), extra, [A,B,C], []) == 1
    for changed in ([*events[:-1], water], [*events, replace(water, dish="Энтри")],
                    [*events, replace(water, source_id="start2")],
                    [replace(events[0], name="someone else"), *events[1:], water]):
        with pytest.raises(ValueError):
            verify_non_game_additions(old, snap, rows(changed), changed, [A,B,C], [])
    bad = rows(extra)
    bad["items"][0]["comment"] = "changed"
    with pytest.raises(ValueError):
        verify_non_game_additions(old, snap, bad, extra, [A,B,C], [])


def test_iiko_plain_language_and_coverage(tmp_path, monkeypatch):
    for text in ("Джек, сколько выручки за вчера по иико?", "Покажи продажи iiko за вчера", "Выручка за вчера"):
        workflow = resolve_workflow(text, NOW)
        assert workflow and workflow["kind"] == "read" and workflow["tool"] == "sales_period"
        assert workflow["args"] == {"start": "2026-12-14", "end": "2026-12-15"}
    for query in ("выручка за сегодня", "выручка за вчера и отправь в STAFF", "продажи за 31.02.2026"):
        assert (resolve_workflow(query, NOW) or {}).get("tool") != "sales_period"
    path = tmp_path / "iiko.db"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE iiko_sync_runs (organization_id,job,status,payload,finished_at)")
    def capture(lo, hi, value, timestamp):
        snapshot = {"window": [{"from": lo, "to": hi}], "sales": [{"OpenDate.Typed": lo,
                    "DishDiscountSumInt": value, "DishReturnSum": 10, "ProductCostBase.ProductCost": 42}]}
        db.execute("INSERT INTO iiko_sync_runs VALUES ('club','sales','ok',?,?)", (json.dumps(snapshot), timestamp))
    capture("2026-12-14", "2026-12-15", 900, "2026-12-15T00:00:00+00:00")
    capture("2026-12-14", "2026-12-15", 1200, "2026-12-15T12:00:00+00:00")
    capture("2026-12-15", "2026-12-16", 800, "2026-12-16T12:00:00+00:00")
    db.commit()
    db.close()
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr("ops_agent.agent_tools.datetime", Clock)
    tools = DomainTools(None, SimpleNamespace(conn=None))
    tools._agent = SimpleNamespace(iiko=SimpleNamespace(enabled=True, org="club", path=path))
    data = tools.sales_period(workflow["args"], {})["data"]
    assert data["totals"]["DishDiscountSumInt"] == "1200"
    assert data["as_of_moscow"].startswith("2026-12-15T15:00:00")
    rendered = text_data("sales_period", data)
    assert "1 200" in rendered and "15:00" in rendered and "возврат" in rendered.lower()
    partial = tools.sales_period({"start": "2026-12-13", "end": "2026-12-15"}, {})["data"]
    assert not partial["complete"] and "1 из 2" in text_data("sales_period", partial)
    assert "1200" not in text_data("sales_period", partial).replace(" ", "")
