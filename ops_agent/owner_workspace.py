"""Owner queries. Never infer payment, identity or presence from registration."""

from collections import Counter, defaultdict
import sqlite3
from datetime import datetime, timedelta
from .agent_tools import ToolBlocked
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
            tournament_status=t.get("status") if t else None,
        )
    rows.sort(key=lambda r: r["started_at"] or "", reverse=True)
    people = players(reader)
    check(
        uid in people
        and all(
            user.get(k) == people[uid].get(k)
            for k in ("phone", "updated_at", "is_active")
        ),
        "profile_changed",
    )
    phone = card(user.get("phone"))
    return dict(
        profile=subset(user, PROFILE),
        registrations=len(rows),
        latest=rows[:100],
        truncated=len(rows) > 100,
        attendance_flags=sum(
            r["attended"] is True and r["tournament_status"] != "CANCELLED"
            for r in rows
        ),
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
            if i != tid
            and v["started_at"] == t["started_at"]
            and "CANCELLED" not in (v.get("status"), t.get("status"))
        ),
    )


def attendance(reader, start, end):
    check(
        start < end <= datetime.now(MSK) and end - start <= timedelta(days=93),
        "invalid_period",
    )
    window = {
        i: t for i, t in catalog(reader).items() if start <= t["started_at"] < end
    }
    ids = sorted(i for i, t in window.items() if t.get("status") != "CANCELLED")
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
        excluded_cancelled_ids=sorted(window.keys() - set(ids)),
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
    ids = sorted(
        i
        for i, t in calendar.items()
        if start <= t["started_at"] < end and t.get("status") != "CANCELLED"
    )
    check(
        tid in ids and calendar[tid]["started_at"].date() == start.date(),
        "wrong_tournament_window",
    )
    report, _ = transport.source(reader, tid, start, end, include_order_number=True)
    groups = defaultdict(list)
    # The OLAP transport fetches whole service days. Do not expose lines outside
    # the requested interval, but do not ignore evidence contradicting a match.
    cards = defaultdict(set)
    numbers = defaultdict(set)
    clipped = set()
    seen = set()
    missing_numbers = 0
    for row in report["items"]:
        key = row["order"]
        raw = str(row.get("card") or "").strip()
        if raw:
            cards[key].add(card(raw) or "invalid")
        number = str(row.get("order_number") or "").strip()
        if number:
            numbers[key].add(number)
        at = datetime.fromisoformat(row["time"])
        if at.tzinfo is None:
            at = at.replace(tzinfo=MSK)
        if start <= at < end:
            check(row["source_id"] not in seen, "duplicate_source_id")
            seen.add(row["source_id"])
            missing_numbers += int(not number)
            groups[row["order"]].append(
                subset(
                    row,
                    "source_id order_number dish quantity time card name close_time",
                )
            )
        else:
            clipped.add(key)
    if field == "order_number" and seen:
        check(missing_numbers < len(seen), "order_number_unavailable")
    matches = []
    for key, lines in groups.items():
        if field == "unlinked":
            match = not cards[key]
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
                    partial_window=key in clipped,
                    conflicting_cards=len(cards[key] - {"invalid"}) > 1,
                    conflicting_order_numbers=len(numbers[key]) > 1,
                )
            )
    check(sum(len(m["items"]) for m in matches) <= 500, "narrow_query")
    return dict(
        orders=matches,
        fetched_at=report.get("fetched_at"),
        finality_verified=False,
        order_number_available=missing_numbers < len(seen),
        missing_order_number_lines=missing_numbers,
        order_number_complete=bool(seen) and not missing_numbers,
        tournament_ids_in_window=ids,
        coverage="iiko OLAP service print lines in window only. Receipt completeness and tournament attribution unverified.",
    )


def workspace(core, token, kind, *args):
    scopes = (
        ("club:read", "finance:read")
        if kind in ("orders", "reconcile")
        else ("club:read",)
    )
    proof = authorize(core, token, *scopes)
    try:
        reader = DomainTools(core.s, core.store).read_client()
    except ToolBlocked:
        raise CoreRejected("miniapp_read_not_configured") from None
    if kind in ("player", "roster", "orders", "reconcile"):
        check(type(args[0]) is int and 0 < args[0] < 10**9)
    if kind in ("player", "roster"):
        result = (player if kind == "player" else roster)(reader, *args)
    elif kind == "qualify":
        result = qualification(reader, *args)
    else:
        check(kind in ("orders", "reconcile", "attendance", "calendar", "referrals"))
        start, end = map(stamp, args[-2:])
        result = (
            (orders if kind == "orders" else reconcile)(
                reader, args[0], start, end, args[1], args[2]
            )
            if kind in ("orders", "reconcile")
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
    "supply": "iiko_stock price_changes supply_plan refresh_iiko reconcile_delivery",
    "finance": "sales_period compare_sales profit_loss reconcile_till",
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
            event["started_at"] < datetime.now(MSK) and event["status"] == "INACTIVE",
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


def reconcile(reader, tid, field, value, start, end):
    result = orders(reader, tid, field, value, start, end)
    by_phone = defaultdict(list)
    for u in players(reader).values():
        number = card(u.get("phone"))
        if number:
            by_phone[number].append(subset(u, "id nickname is_active"))
    enrolled = {}
    for r in registrations(
        reader, f"/tournaments/{tid}/participants/", "tournament_id", tid
    ):
        check(r["user_id"] not in enrolled, "duplicate_registration")
        enrolled[r["user_id"]] = r["status"]
    for order in result["orders"]:
        raw = {str(r["card"] or "").strip() for r in order["items"]}
        numbers = {card(n) for n in raw if card(n)}
        candidates = [
            dict(u, registration=enrolled.get(u["id"]))
            for n in sorted(numbers)
            for u in by_phone[n]
        ]
        check(len(candidates) <= 20, "too_many_matching_profiles")
        if order["conflicting_order_numbers"]:
            status = "conflicting_order_numbers"
        elif order["conflicting_cards"]:
            status = "conflicting_cards"
        elif order["partial_window"]:
            status = "partial_window"
        elif not any(raw):
            status = "missing_card"
        elif any(not card(n) for n in raw):
            status = "incomplete_or_invalid_card"
        elif len(numbers) != 1:
            status = "conflicting_cards"
        elif not candidates:
            status = "no_profile"
        elif len(candidates) > 1:
            status = "duplicate_phone"
        elif candidates[0]["is_active"] is not True:
            status = "inactive_profile"
        elif candidates[0]["registration"] != "REGISTERED":
            status = "not_registered"
        else:
            status = "phone_and_registration_agree"
        order.update(match_status=status, candidates=candidates)
    result["attribution_verified"] = False
    result["basis"] = (
        "Exact normalized phone compared to card. Registration cannot prove order ownership."
    )
    return result


def completed_days(start, end, limit):
    from datetime import date

    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
    except (ValueError, TypeError):
        raise CoreRejected("invalid_period") from None
    check(
        a.isoformat() == start
        and b.isoformat() == end
        and a < b <= datetime.now(MSK).date()
        and (b - a).days <= limit,
        "invalid_period",
    )
    return a, b


def staff_summary(tasks):
    if tasks is None:
        return None
    rows = tasks["items"]
    return dict(
        as_of_moscow=tasks.get("as_of_moscow"),
        truncated=tasks["truncated"],
        coverage=tasks.get("coverage"),
        shown=len(rows),
        overdue_ids=[
            x["id"]
            for x in rows
            if x["deadline"].get("kind") == "recorded"
            and x["deadline"].get("overdue") is True
        ],
        unconfirmed_deadline_ids=[
            x["id"] for x in rows if x["deadline"].get("kind") != "recorded"
        ],
        items=[
            subset(x, "id summary operational_status assignee deadline") for x in rows
        ],
    )


def digest(core, token, start, end):
    scopes = ("club:read", "finance:read", "tasks:read")
    proof = authorize(core, token, *scopes)
    completed_days(start, end, 31)
    window = dict(start=start, end=end)
    data = {}
    unavailable = []
    for name, args in [
        ("sales_period", window),
        ("tournaments", window),
        ("rating_jobs", {}),
        ("tasks", {}),
    ]:
        try:
            data[name] = core.read_domain(token, name, args)["data"]
        except CoreRejected as error:
            if str(error) != "domain_read_blocked":
                raise
            unavailable.append(name)
        except (transport.ApiError, sqlite3.OperationalError):
            unavailable.append(name)
    check(proof == authorize(core, token, *scopes), "binding_changed")
    return dict(
        start=start,
        end_exclusive=end,
        read_at=datetime.now(MSK).isoformat(),
        period_sales=data.get("sales_period"),
        period_events=data.get("tournaments"),
        current_tasks=staff_summary(data.get("tasks")),
        current_rating_jobs=data.get("rating_jobs"),
        unavailable=unavailable,
        sales_coverage_complete=(data.get("sales_period") or {}).get("complete")
        is True,
    )


def diagnostics(core, token, operation):
    from .foundation_health import snapshot

    proof = authorize(core, token, "mission:read")
    if operation == "health":
        data = snapshot(core.db)
        data["source"] = "Local JACK worker heartbeats and queues only"
    else:
        check(operation == "releases")
        present = bool(
            core.db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='release_requests'"
            ).fetchone()
        )
        data = dict(
            source="JACK release requests only",
            installed_version_verified=False,
            history_available=present,
            items=[],
            truncated=False,
        )
        if present:
            rows = core.db.execute(
                """SELECT id,status,candidate_sha,previous_sha,created_at,updated_at
                 FROM release_requests WHERE requested_by=? ORDER BY id DESC LIMIT 21""",
                (core.s.owner_user_id,),
            ).fetchall()
            data["truncated"] = len(rows) > 20
            for row in rows[:20]:
                item = dict(row)
                for key in ("candidate_sha", "previous_sha"):
                    sha = item[key]
                    if not (
                        isinstance(sha, str)
                        and len(sha) == 40
                        and all(c in "0123456789abcdef" for c in sha)
                    ):
                        item[key] = None
                data["items"].append(item)
    check(proof == authorize(core, token, "mission:read"), "binding_changed")
    data["read_at"] = datetime.now(MSK).isoformat()
    return data


def price_changes(core, token, start, end, query):
    """Compare weighted unit prices across distinct dated deliveries in a single read snapshot."""
    from contextlib import closing
    from .iiko_analytics import open_readonly, day_rows, latest, purchase_prices

    proof = authorize(core, token, "supply:read")
    check(isinstance(query, str) and len(query) <= 100)
    a, b = completed_days(start, end, 93)
    desk = DomainTools(core.s, core.store).domain().iiko
    check(desk.enabled and desk.org, "iiko_disabled")
    captures = []
    with closing(open_readonly(desk.path)) as db:
        db.execute("BEGIN")
        docs, covered = day_rows(db, desk.org, "invoices", a, b, captures=captures)
        products, cat_at, _ = latest(db, desk.org, "catalog")
        directory, dir_at, _ = latest(db, desk.org, "directory")
    names = {r["productId"]: r.get("name") for r in products.get("products", [])}
    suppliers = {r["id"]: r.get("name") for r in directory.get("suppliers", [])}
    items = []
    single = 0
    for (pid, unit, container, supplier), values in purchase_prices(docs).items():
        name = names.get(pid) or pid
        if query.strip().casefold() not in name.casefold():
            continue
        dates = defaultdict(list)
        for day, price, qty in values:
            dates[day[:10]].append((price, qty))
        if len(dates) < 2:
            single += 1
            continue

        def weighted(day):
            return sum(p * q for p, q in dates[day]) / sum(q for _, q in dates[day])

        first, last = sorted(dates)[-2:]
        old, new = weighted(first), weighted(last)
        items.append(
            dict(
                product_id=pid,
                product=name,
                supplier_id=supplier,
                supplier=suppliers.get(supplier),
                unit_id=unit,
                container_id=container,
                previous_day=first,
                latest_day=last,
                previous_price=str(old),
                latest_price=str(new),
                change_percent=str(round(100 * (new - old) / old, 2)) if old else None,
            )
        )
    items.sort(
        key=lambda i: (i["latest_day"], i["product_id"], i["supplier_id"]), reverse=True
    )
    dates_read = [stamp(v) for v in captures]
    check(proof == authorize(core, token, "supply:read"), "binding_changed")
    return dict(
        start=start,
        end_exclusive=end,
        covered_days=covered,
        expected_days=(b - a).days,
        complete=covered == (b - a).days,
        oldest_capture=min(dates_read).isoformat() if dates_read else None,
        newest_capture=max(dates_read).isoformat() if dates_read else None,
        catalog_requested_at=cat_at,
        directory_requested_at=dir_at,
        one_day_groups=single,
        items=items[:60],
        truncated=len(items) > 60,
        source="iiko cached posted invoices, last two observed days per product, supplier, unit and container",
    )


def compare_sales(core, token, start, end):
    from .iiko_analytics import number

    proof = authorize(core, token, "finance:read")
    a, b = completed_days(start, end, 93)
    current = core.read_domain(token, "sales_period", dict(start=start, end=end))[
        "data"
    ]
    previous = core.read_domain(
        token, "sales_period", dict(start=(a - (b - a)).isoformat(), end=start)
    )["data"]
    deltas = {}
    if current.get("complete") is True and previous.get("complete") is True:
        for key, value in (current.get("totals") or {}).items():
            old = number((previous.get("totals") or {}).get(key))
            new = number(value)
            if old is not None and new is not None:
                deltas[key] = dict(
                    change=str(new - old),
                    percent=str(round(100 * (new - old) / old, 2)) if old > 0 else None,
                )
    check(proof == authorize(core, token, "finance:read"), "binding_changed")
    return dict(
        previous=previous,
        current=current,
        deltas=deltas,
        basis="Raw iiko OLAP measures for two adjacent equal intervals. No inferred profit or missing-day estimates.",
    )
