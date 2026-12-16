"""Extra proofs for replacing an already verified publication without changing the game."""
from dataclasses import asdict

from . import finish_order as order
from .corrections import apply_corrections
from .engine import calculate, classify, digest
from .integrity import source_integrity_issues
from .points import check, replay
from .transport import roster, source


def anchored_events(snapshot, report, events, expected):
    """Late non-gaming lines may be appended, never change or remove an original row."""
    def indexed(rows):
        by_id = {x["source_id"]: x for x in rows}
        check(len(by_id) == len(rows) and all(by_id), "points_ambiguous_source")
        return by_id

    prior = indexed(snapshot["source"]["items"])
    live = indexed(report["items"])
    current = indexed([asdict(e) for e in events])
    check(prior and set(current) == set(live) and all(live.get(i) == row for i, row in prior.items()),
          "points_original_rows_changed")
    extra = live.keys() - prior.keys()
    check(not any(classify(live[i]["dish"])[0] or classify(current[i]["dish"])[0] for i in extra),
          "points_game_rows_added")
    original = [e for e in events if e.source_id in prior]
    check(digest([asdict(e) for e in original]) == expected, "points_event_hash_changed")
    return original


def validate_source(db, read, p, result, snapshot):
    item = read.get(f"/tournaments/{p['tid']}/")["item"]
    desc = (item.get("general_rules", "") + "\n" + "\n".join(item.get("features", []))).strip()
    check(item.get("id") == p["tid"] and item["status"] == "INACTIVE"
          and digest({"title": item["title"], "description": desc}) == p["source_rule_hash"],
          "points_rules_or_status_changed")
    report, events = source(read, p["tid"], result.start, result.end)
    original = anchored_events(snapshot, report, events, p["raw_events_hash"])
    ids = {e.source_id for e in original if result.start <= e.time < result.end and classify(e.dish)[0]}
    check(all(x.get("close_time") for x in report["items"] if x["source_id"] in ids), "points_open_order")
    patches = p.get("corrections", [])
    check(snapshot.get("corrections", []) == patches, "points_source_patches_changed")
    view, issues = apply_corrections(original, patches, result.start, result.end)
    issues.extend(source_integrity_issues(events, result.start, result.end, ops_db=db))
    base = calculate(view, result.rules, result.start, result.end, roster(read), source_issues=issues, corrections=patches)
    current = replay(base, result.point_changes)
    check(current.publication_ready and current.fingerprint() == result.fingerprint(), "points_calculation_changed")
    return len(events) - len(original)


def previous(archive, p, result):
    check(p.get("point_pending") and p.get("publication_history") and result.point_changes)
    old = p["publication_history"][-1]
    check(result.point_changes[-1]["source"] == old["artifact"]
          and old["preview"]["rows"] == p["correction_baseline"], "points_baseline_changed")
    order.verify_previous_receipt(archive, dict(old, tid=p["tid"]))
    return old


def verify_delta(preview, baseline):
    order.verify_replacement_preview(preview, baseline)
    places = {x["user_id"]: x["place"] for x in baseline}
    check(all(x["place"] == places[x["user_id"]] for x in preview["rows"]), "points_places_changed")
    check(all(x["user_id"] in places for x in preview["delta"]), "points_extra_player")


def refresh_preview(writer, tid, result, baseline, accepted):
    from .engine import import_rows
    new = writer.post(f"/tournaments/{tid}/rating/preview/", {"rows": list(import_rows(result))})
    verify_delta(new, baseline)
    check(new["preview_hash"] == accepted["preview_hash"], "points_changed_preview")
    for field in ("rows", "delta", "prior_user_totals"):
        check(sorted(new[field], key=lambda x: x["user_id"]) == sorted(accepted[field], key=lambda x: x["user_id"]),
              "points_changed_totals")
