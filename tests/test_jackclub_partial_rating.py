"""Owner-approved partial rating imports preserve original finishing places."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from ops_agent.jackclub.engine import Event, Rules, calculate, import_rows
from ops_agent.jackclub.workflow import ReviewStore

OWNER = 456
ARTEM = 123
A = "9000000001"
B = "9000000002"
UNREGISTERED = "9000000003"
START = datetime(2026, 12, 12, 16, tzinfo=timezone.utc)
END = START + timedelta(hours=10)


def sample(*, missing_card=False):
    def row(order, dish, minute, phone, sid):
        return Event(order, dish, START + timedelta(minutes=minute), D(1),
                     phone, "Synthetic player" if phone else "", "", sid)

    rows = [
        row("a", "Энтри", 1, A, "a-entry"),
        row("a", "Финишгейм", 60, A, "a-finish"),
        row("b", "Энтри", 2, B, "b-entry"),
        row("b", "Финишгейм", 120, B, "b-finish"),
        row("c", "Энтри", 3, UNREGISTERED, "c-entry"),
        row("c", "Финишгейм", 180, UNREGISTERED, "c-finish"),
    ]
    if missing_card:
        rows.extend([
            row("d", "Энтри", 4, "", "d-entry"),
            row("d", "Финишгейм", 200, "", "d-finish"),
        ])
    rules = Rules("132", "HI LADIES", "Synthetic", "test-v1", "test",
                  2, OWNER, "bounty", bank_base=5000, prize_places=10)
    return calculate(rows, rules, START, END, [A, B])


def test_unknown_profile_is_omitted_but_bank_and_original_places_are_preserved():
    result = sample()

    assert not result.ready
    assert result.publication_ready
    assert len(result.players) == 3
    assert len(result.importable_players) == 2
    assert [(p.card, p.place) for p in result.omitted_players] == [(UNREGISTERED, 1)]

    rows = import_rows(result)
    assert rows == (
        {"ИГР Рейт": result.players[1].rating, "ИГР Кил": result.players[1].kills,
         "Phone": "7" + B, "Место": 2},
        {"ИГР Рейт": result.players[2].rating, "ИГР Кил": result.players[2].kills,
         "Phone": "7" + A, "Место": 3},
    )


def test_missing_card_order_remains_a_hard_blocker():
    result = sample(missing_card=True)

    assert any(issue.code == "missing_card" and issue.blocking for issue in result.issues)
    assert not result.publication_ready
    with pytest.raises(ValueError, match="publication blockers"):
        import_rows(result)


def test_owner_approval_journal_accepts_exact_partial_calculation(tmp_path):
    result = sample()
    file_hash = "a" * 64
    review = ReviewStore(tmp_path / "reviews.sqlite", ARTEM, OWNER)

    review.submit_owner(result, file_hash)
    review.decide_owner("132", result.fingerprint(), file_hash, OWNER, True)

    payload = review.owner_payload(result, file_hash)
    assert payload["tournament_id"] == "132"
    assert tuple(payload["rows"]) == import_rows(result)
    assert [row["Место"] for row in payload["rows"]] == [2, 3]
