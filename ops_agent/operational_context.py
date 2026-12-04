"""Read-only operational evidence helpers. No task mutations or inferred facts."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import re

MSK = ZoneInfo("Europe/Moscow")
TEST_COMMAND = re.compile(r"^\s*/test(?:@[A-Za-z0-9_]+)?(?=\s|$)", re.I)
RELATIVE_DUE = re.compile(r"\b(сегодня|завтра|послезавтра)\s+до\s+(\d{1,2})[:.](\d{2})\b", re.I)


def is_test_source(text):
    return bool(TEST_COMMAND.match(text or ""))


def local_now(now=None):
    value = now if now is not None else datetime.now(MSK)
    if value.tzinfo is None:
        raise ValueError("timezone-aware clock required")
    return value.astimezone(MSK)


def attendance_evidence(attendance, now=None):
    local = local_now(now)
    control = local.replace(hour=14, minute=0, second=0, microsecond=0)
    return {
        "as_of_moscow": local.isoformat(),
        "control_at_moscow": control.isoformat(),
        "phase": "before_control" if local < control else "control_reached",
        "confirmation_state": attendance or (
            "not_due" if local < control else "not_confirmed"),
        "physical_absence_verified": False,
    }


def deadline_evidence(explicit, source, created_at, now=None):
    # SQLite CURRENT_TIMESTAMP is UTC. Creation is only a proxy for the
    # original message time, so inferred candidates are not authoritative.
    if explicit:
        try:
            due = datetime.fromisoformat(explicit)
            if due.tzinfo is None:
                due = due.replace(tzinfo=timezone.utc)
            return {"kind": "recorded", "at_moscow": due.astimezone(MSK).isoformat(),
                    "overdue": local_now(now) > due}
        except (ValueError, TypeError):
            return {"kind": "invalid_recorded_deadline", "overdue": None}
    matches = list(RELATIVE_DUE.finditer(source or ""))
    if len(matches) != 1:
        return {"kind": "not_recorded", "overdue": None}
    try:
        base = datetime.fromisoformat(created_at)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        day, hour, minute = matches[0].groups()
        local = base.astimezone(MSK) + timedelta(days={
            "сегодня": 0, "завтра": 1, "послезавтра": 2}[day.casefold()])
        candidate = local.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
    except (ValueError, TypeError):
        return {"kind": "not_recorded", "overdue": None}
    return {"kind": "unconfirmed_candidate_from_creation_time",
            "candidate_moscow": candidate.isoformat(), "overdue": None}
