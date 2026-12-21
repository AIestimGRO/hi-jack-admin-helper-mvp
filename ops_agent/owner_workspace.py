"""Owner queries. Never infer payment, identity or presence from registration."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from .owner_operations import (
    authorize,
    check,
    subset,
    DomainTools,
    transport,
    card,
    MSK,
)
from .owner_core import CoreRejected

REG = "id tournament_id user_id status attended place points knockouts table_number created_at source"
PROFILE = "id nickname first_name username phone iiko_id referrer_id points knockouts tournaments_initial created_at updated_at is_active"


def stamp(value):
    try:
        moment = datetime.fromisoformat(value)
    except (ValueError, TypeError):
        raise CoreRejected("invalid_datetime") from None
    check(moment.tzinfo is not None, "timezone_required")
    return moment.astimezone(MSK)


def catalog(reader):
    items = transport.history(reader)
    by_id = {t["id"]: t for t in items}
    check(len(by_id) == len(items), "duplicate_tournament")
    return by_id


def registrations(reader, path, key, expected):
    rows = list(reader.pages(path))
    check(all(r[key] == expected for r in rows), "registration_mismatch")
    check(len({r["id"] for r in rows}) == len(rows), "duplicate_registration")
    return [subset(r, REG) for r in rows]


def players(reader):
    rows = list(reader.pages("/users/"))
    result = {r["id"]: r for r in rows}
    check(len(result) == len(rows), "duplicate_player")
    return result


def player(reader, uid):
    user = reader.get(f"/users/{uid}/")["item"]
    check(user["id"] == uid, "player_mismatch")
    rows = registrations(reader, f"/users/{uid}/history/", "user_id", uid)
    calendar = catalog(reader)
    for r in rows:
        t = calendar.get(r["tournament_id"])
        r.update(
            title=t["title"] if t else None,
            started_at=t["started_at"].isoformat() if t else None,
        )
    rows.sort(key=lambda r: r["started_at"] or "", reverse=True)
    people = players(reader)
    phone = card(user.get("phone"))
    return dict(
        profile=subset(user, PROFILE),
        registrations=len(rows),
        latest=rows[:100],
        truncated=len(rows) > 100,
        attendance_flags=sum(r["attended"] is True for r in rows),
        referred_count=sum(u.get("referrer_id") == uid for u in people.values()),
        same_phone_ids=sorted(
            k
            for k, u in people.items()
            if k != uid and phone and card(u.get("phone")) == phone
        ),
    )


def roster(reader, tid):
    calendar = catalog(reader)
    check(tid in calendar, "unknown_tournament")
    t = calendar[tid]
    rows = registrations(
        reader, f"/tournaments/{tid}/participants/", "tournament_id", tid
    )
    check(len(rows) <= 500, "roster_too_large")
    people = players(reader)
    for r in rows:
        r.update(subset(people.get(r["user_id"], {}), "nickname phone is_active"))
    return dict(
        tournament=subset(
            t, "id title status location max_participants max_waitlist registerable"
        ),
        started_at=t["started_at"].isoformat(),
        items=rows,
        statuses=dict(Counter(r["status"] for r in rows)),
        simultaneous_ids=sorted(
            i
            for i, v in calendar.items()
            if i != tid and v["started_at"] == t["started_at"]
        ),
    )


def attendance(reader, start, end):
    check(
        start < end <= datetime.now(MSK) and end - start <= timedelta(days=93),
        "invalid_period",
    )
    ids = sorted(
        i for i, t in catalog(reader).items() if start <= t["started_at"] < end
    )
    check(len(ids) <= 60, "narrow_period")
    visits = Counter()
    statuses = Counter()
    for tid in ids:
        rows = registrations(
            reader, f"/tournaments/{tid}/participants/", "tournament_id", tid
        )
        statuses.update(r["status"] for r in rows)
        visits.update({r["user_id"] for r in rows if r["attended"] is True})
    return dict(
        tournament_ids=ids,
        statuses=dict(statuses),
        unique_flagged_players=len(visits),
        repeat_in_period=sum(v >= 2 for v in visits.values()),
        player_events=sum(visits.values()),
        source="Mini App attended flags by tournament start, not physical check-ins",
    )


def orders(reader, tid, start, end, field, value):
    check(
        field in ("order", "order_number", "card", "dish", "unlinked")
        and isinstance(value, str)
    )
    q = value.strip()
    check(len(q) <= 120 and (bool(q) == (field != "unlinked")))
    if field == "card":
        q = card(q)
        check(q, "invalid_card")
    check(
        start < end <= datetime.now(MSK) and end - start <= timedelta(hours=36),
        "invalid_period",
    )
    calendar = catalog(reader)
    ids = sorted(i for i, t in calendar.items() if start <= t["started_at"] < end)
    check(
        tid in ids and calendar[tid]["started_at"].date() == start.date(),
        "wrong_tournament_window",
    )
    report, _ = transport.source(reader, tid, start, end, include_order_number=True)
    groups = defaultdict(list)
    seen = set()
    for row in report["items"]:
        at = datetime.fromisoformat(row["time"])
        if at.tzinfo is None:
            at = at.replace(tzinfo=MSK)
        if start <= at < end:
            check(row["source_id"] not in seen, "duplicate_source_id")
            seen.add(row["source_id"])
            groups[row["order"]].append(
                subset(
                    row,
                    "source_id order_number dish quantity time card name close_time",
                )
            )
    matches = []
    for key, lines in groups.items():
        if field == "unlinked":
            match = all(not str(r["card"] or "").strip() for r in lines)
        elif field == "card":
            match = any(card(r["card"]) == q for r in lines)
        elif field == "order":
            match = key == q
        else:
            match = any(
                str(r[field] or "").strip().casefold() == q.casefold() for r in lines
            )
        if match:
            matches.append(
                dict(
                    order=key,
                    items=lines,
                    conflicting_cards=len({card(r["card"]) for r in lines} - {None})
                    > 1,
                )
            )
    check(sum(len(m["items"]) for m in matches) <= 500, "narrow_query")
    return dict(
        orders=matches,
        fetched_at=report.get("fetched_at"),
        tournament_ids_in_window=ids,
        coverage="iiko OLAP service print lines in window only. Receipt completeness and tournament attribution unverified.",
    )


def workspace(core, token, kind, *args):
    scopes = ("club:read", "finance:read") if kind == "orders" else ("club:read",)
    proof = authorize(core, token, *scopes)
    reader = DomainTools(core.s, core.store).read_client()
    if kind in ("player", "roster", "orders"):
        check(type(args[0]) is int and 0 < args[0] < 10**9)
    if kind in ("player", "roster"):
        result = (player if kind == "player" else roster)(reader, *args)
    elif kind == "qualify":
        result = qualification(reader, *args)
    else:
        check(kind in ("orders", "attendance", "calendar", "referrals"))
        start, end = map(stamp, args[-2:])
        result = (
            orders(reader, args[0], start, end, args[1], args[2])
            if kind == "orders"
            else {
                "attendance": attendance,
                "calendar": calendar_checks,
                "referrals": referral_conversion,
            }[kind](reader, start, end)
        )
        result.update(start_inclusive=start.isoformat(), end_exclusive=end.isoformat())
    check(proof == authorize(core, token, *scopes), "binding_changed")
    result["read_at"] = datetime.now(MSK).isoformat()
    return result


# Each row maps a business area to individual contracts. An absent contract
# does not imply a missing OAuth grant and must never fall back to a mission.
AREAS = {
    "tournaments": "tournaments calendar_checks prepare_tournament preview_tournament_change apply_tournament_change clone_tournament schedule_batch",
    "registrations": "find_player registration_list tournament_desk apply_tournament_change transfer_registration",
    "ratings": "rating_report rating_issues rating_player correct_rating publish_rating reverse_rating",
    "iiko": "iiko_report iiko_order iiko_order_lines reconcile_receipts",
    "access": "owner_access request_owner_access",
    "tournament_operations": "tournament_desk timer_control seat_assignment",
    "players": "find_player player_history player_notes",
    "loyalty": "jackside_summary wallet_history loyalty_compensation",
    "quiz_world": "preview_quiz publish_quiz withdraw_quiz world_invite",
    "staff": "open_tasks task_snapshot staff_roster shift_pay",
    "supply": "iiko_stock supply_plan refresh_iiko reconcile_delivery",
    "finance": "sales_period profit_loss reconcile_till",
    "communications": "audience_preview send_campaign",
    "incidents": "open_incident resolve_incident",
    "analytics": "attendance sales_period scout_report",
    "marketing": "campaign_metrics referral_conversion",
    "events": "qualification_report event_budget",
    "performance": "player_history rating_period achievement_report",
    "infrastructure": "service_health release_status",
    "owner": "list_missions get_mission search_knowledge owner_digest",
}


def coverage(catalog):
    result = {}
    for area, names in AREAS.items():
        row = {}
        for name in names.split():
            key = "jack_" + name
            row[key] = (
                catalog[key]["local_block"] or "registered_unverified"
                if key in catalog
                else "not_registered"
            )
        result[area] = row
    return result


def qualification(reader, ids, top):
    check(
        type(top) is int
        and 1 <= top <= 50
        and isinstance(ids, list)
        and 1 <= len(ids) <= 40
    )
    check(all(type(i) is int and i > 0 for i in ids) and len(ids) == len(set(ids)))
    calendar = catalog(reader)
    selected = defaultdict(list)
    issues = []
    for tid in ids:
        check(tid in calendar, "unknown_tournament")
        event = calendar[tid]
        check(
            event["started_at"] < datetime.now(MSK) and event["status"] != "CANCELLED",
            "ineligible_tournament",
        )
        rows = registrations(
            reader, f"/tournaments/{tid}/participants/", "tournament_id", tid
        )
        places = defaultdict(list)
        counts = Counter(r["user_id"] for r in rows)
        for r in rows:
            if type(r["place"]) is int and 1 <= r["place"] <= top:
                places[r["place"]].append(r)
        for pos in range(1, top + 1):
            hits = places[pos]
            if (
                len(hits) != 1
                or hits[0]["attended"] is not True
                or counts[hits[0]["user_id"]] != 1
            ):
                issues.append(dict(tournament_id=tid, place=pos, rows=len(hits)))
            else:
                selected[hits[0]["user_id"]].append(dict(tournament_id=tid, place=pos))
    people = players(reader)
    return dict(
        preview_only=True,
        unresolved=issues,
        unique_players=len(selected),
        players=[
            dict(
                user_id=uid,
                nickname=people.get(uid, {}).get("nickname"),
                results=results,
            )
            for uid, results in sorted(selected.items())
        ],
        source="Mini App flags and places only. No invitations or eligibility changes.",
    )


def calendar_checks(reader, start, end):
    check(start < end and end - start <= timedelta(days=93), "invalid_period")
    items = []
    times = defaultdict(list)
    keys = defaultdict(list)
    for t in sorted(catalog(reader).values(), key=lambda x: x["started_at"]):
        at = t["started_at"]
        if not start <= at < end:
            continue
        items.append(
            dict(
                subset(t, "id title location status registerable max_participants"),
                started_at=at.isoformat(),
            )
        )
        if t["status"] != "CANCELLED":
            times[at].append(t["id"])
            keys[
                (
                    at.date(),
                    " ".join(t["title"].casefold().split()),
                    str(t.get("location") or "").strip().casefold(),
                )
            ].append(t["id"])
    return dict(
        items=items,
        simultaneous=[x for x in times.values() if len(x) > 1],
        potential_duplicates=[x for x in keys.values() if len(x) > 1],
    )


def referral_conversion(reader, start, end):
    check(
        start < end <= datetime.now(MSK) and end - start <= timedelta(days=93),
        "invalid_period",
    )
    people = players(reader)
    referred = {
        uid: u
        for uid, u in people.items()
        if u.get("referrer_id") is not None and start <= stamp(u["created_at"]) < end
    }
    invalid = {
        uid
        for uid, u in referred.items()
        if u["referrer_id"] == uid or u["referrer_id"] not in people
    }
    valid = set(referred) - invalid
    attended = set()
    ids = [
        i
        for i, t in catalog(reader).items()
        if start <= t["started_at"] < end and t["status"] != "CANCELLED"
    ]
    check(len(ids) <= 60, "narrow_period")
    for tid in ids:
        for r in registrations(
            reader, f"/tournaments/{tid}/participants/", "tournament_id", tid
        ):
            if r["attended"] is True and r["user_id"] in valid:
                attended.add(r["user_id"])
    return dict(
        new_referred=len(valid),
        invalid_links=len(invalid),
        attended_in_window=len(attended),
        share=len(attended) / len(valid) if valid else None,
        source="Profile created and tournament started within window. Mini App attendance flags only.",
    )
