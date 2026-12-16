"""Adjust only awarded tournament points. Inputs use versioned row references, never names."""
from dataclasses import replace
from decimal import Decimal as D, ROUND_CEILING, ROUND_HALF_UP
import json
import re

MAX = 99_999_999


class InvalidPoints(ValueError):
    pass


def check(ok, error="points_invalid_adjustment"):
    if not ok:
        raise InvalidPoints(error)


def unique(items):
    result = dict(items)
    check(len(result) == len(items))
    return result


def refs(values, mapping):
    check(type(values) is list and values)
    selected = set()
    for value in values:
        check(type(value) is type(next(iter(mapping))) and value in mapping and mapping[value] not in selected,
              "points_unknown_or_duplicate_target")
        selected.add(mapping[value])
    return selected


def amounts(result, changes):
    check(result.publication_ready and type(changes) is str and 0 < len(changes) <= 24000)
    try:
        rules = json.loads(changes, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise InvalidPoints("points_invalid_json") from None
    check(type(rules) is list and 0 < len(rules) <= 500)
    players = result.players
    by_id = {f"P{i+1}": i for i in range(len(players))}
    places = {x.place: i for i, x in enumerate(players)}
    check(len(places) == len(players) and all(type(k) is int and k > 0 for k in places))
    included = {p.card for p in result.importable_players}
    values = [D(x.rating) for x in players]
    seen = set()
    if rules == [{"op": "restore"}]:
        check(result.point_changes, "points_no_previous_change")
        return [D(n) for n in result.point_changes[-1]["before"]]
    for rule in rules:
        check(type(rule) is dict and ("targets" in rule) != ("places" in rule))
        check(set(rule) <= {"op", "value", "targets", "places", "exclude"})
        number = rule.get("value")
        check(type(number) in (str, int) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,7})(?:\.[0-9]{1,6})?", str(number)))
        amount = D(number)
        op = rule.get("op")
        check(op in ("percent", "multiply", "add", "set"))
        check((op != "percent" or amount >= -100) and (op != "multiply" or amount >= 0))
        target = rule.get("targets")
        if "places" in rule:
            selected = refs(rule["places"], places)
        elif target in ("all", "positive"):
            selected = {i for i, x in enumerate(players) if target == "all" or x.rating > 0}
        else:
            selected = refs(target, by_id)
        if "exclude" in rule:
            excluded = refs(rule["exclude"], by_id)
            check(excluded <= selected)
            selected -= excluded
        check(selected and not seen.intersection(selected), "points_empty_or_overlapping_targets")
        seen.update(selected)
        for i in selected:
            check(players[i].card in included, "points_target_not_registered")
            old = values[i]
            values[i] = {"percent": old * (1 + amount / 100), "multiply": old * amount,
                         "add": old + amount, "set": amount}[op]
            check(0 <= values[i] <= MAX, "points_out_of_range")
    return values


def nearest(x):
    return int(x.to_integral_value(rounding=ROUND_HALF_UP))


def options(players, values):
    floors = list(map(int, values))
    ceilings = [int(x.to_integral_value(rounding=ROUND_CEILING)) for x in values]
    choices = {"nearest": list(map(nearest, values)), "floor": floors, "ceil": ceilings}
    # Largest remainders. Ties go to the better finishing place, then stable row order.
    order = sorted(range(len(values)), key=lambda i: (floors[i] - values[i], players[i].place, i))
    total = nearest(sum(values))
    balanced = floors.copy()
    for i in order[:total - sum(floors)]:
        balanced[i] += 1
    choices["balanced"] = balanced
    # For small bonuses, optionally guarantee at least one point for every
    # increase. Never invent extra points or round outside floor/ceil.
    if any(v > p.rating == n for p, n, v in zip(players, balanced, values)):
        each = [max(n, p.rating + 1) if v > p.rating else n for p, v, n in zip(players, values, floors)]
        remaining = total - sum(each)
        if remaining >= 0:
            for i in order:
                if remaining and each[i] < ceilings[i]:
                    each[i] += 1
                    remaining -= 1
            if remaining == 0:
                choices["balanced_each"] = each
    return choices


def fmt(number):
    return format(number.normalize(), "f") if number else "0"


def plan(result, changes, rounding):
    values = amounts(result, changes)
    choices = options(result.players, values)
    check(type(rounding) is str and (rounding == "exact" or rounding in choices), "points_rounding_unavailable")
    rounded = choices.get(rounding)
    if rounding == "exact" and choices["floor"] == choices["ceil"]:
        rounded = choices["floor"]
    rows = []
    for i, (p, value) in enumerate(zip(result.players, values)):
        after = rounded[i] if rounded else None
        rows.append({"player_ref": f"P{i+1}", "place": p.place, "before": p.rating, "exact": fmt(value),
                     "exact_delta": fmt(value - p.rating), "after": after,
                     "delta": None if after is None else after - p.rating})
    changed = sum(row["delta"] not in (0, None) for row in rows)
    return {"ready": bool(changed), "rounding": rounding, "needs_rounding": rounded is None,
            "changed": changed, "before": sum(p.rating for p in result.players), "exact_total": fmt(sum(values)),
            "after": sum(rounded) if rounded else None, "rows": rows,
            "totals": {k: sum(v) for k, v in choices.items()},
            "changed_counts": {k: sum(p.rating != n for p, n in zip(result.players, v)) for k, v in choices.items()}}


def adjust(result, changes, rounding, request_hash):
    check(isinstance(request_hash, str) and re.fullmatch("[a-f0-9]{64}", request_hash))
    proposal = plan(result, changes, rounding)
    check(proposal["ready"], "points_choose_rounding" if proposal["needs_rounding"] else "points_no_change")
    patch = {"source": result.fingerprint(), "request": request_hash, "changes": changes, "rounding": rounding,
             "before": [p.rating for p in result.players]}
    updated = tuple(replace(p, rating=x["after"]) for p, x in zip(result.players, proposal["rows"]))
    return replace(result, players=updated, point_changes=result.point_changes + (patch,))


def replay(result, history):
    for patch in history:
        new = adjust(result, patch["changes"], patch["rounding"], patch["request"])
        check(new.point_changes[-1] == patch, "points_history_mismatch")
        result = new
    return result
