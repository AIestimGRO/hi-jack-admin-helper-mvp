"""Owner acknowledgement of native control questions, separate from business state."""
import json
import re
from datetime import datetime, timezone

KEY = re.compile(r"(rating|tasks):[1-9]\d{0,18}:[a-f0-9]{64}\Z")


def question_key(card):
    section = card["section"]
    binding = card.get("question_binding") or card.get("binding")
    if section not in ("rating", "tasks") or not isinstance(binding, str):
        raise ValueError("Invalid source question")
    key = f"{section}:{card['id']}:{binding}"
    if not KEY.fullmatch(key):
        raise ValueError("Invalid question identity")
    return key


def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS control_question_events (
        id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, question_key TEXT NOT NULL,
        action TEXT NOT NULL CHECK(action IN ('resolve','reopen')),
        at TEXT NOT NULL, snapshot TEXT NOT NULL)""")
    db.execute("""CREATE INDEX IF NOT EXISTS control_question_events_lookup
        ON control_question_events(actor,question_key,id)""")


def latest(db, actor):
    ensure_schema(db)
    return {r["question_key"]: r for r in db.execute("""
        SELECT e.* FROM control_question_events e
        JOIN (SELECT question_key,MAX(id) AS last_id FROM control_question_events
              WHERE actor=? GROUP BY question_key) x ON e.id=x.last_id
        WHERE e.actor=?""", (actor, actor))}


def split_questions(control, cards):
    events = latest(control.db, control.s.owner_user_id)
    active, archived = [], []
    keys = set()
    for source in cards:
        key = question_key(source)
        keys.add(key)
        card = {**source, "question_key": key}
        row = events.get(key)
        card["question_revision"] = str(row["id"]) if row else "0"
        if row is None or row["action"] != "resolve":
            active.append(card)
    for key, row in events.items():
        if row["action"] != "resolve":
            continue
        card = json.loads(row["snapshot"])
        archived.append({**card, "question_key": key, "question_revision": str(row["id"]),
                         "resolved_at": row["at"], "resolved_by": str(row["actor"]),
                         "source_current": key in keys})
    archived.sort(key=lambda c: (c["resolved_at"], int(c["question_revision"])), reverse=True)
    return active, archived


def decide_question(control, payload):
    from .control_app import Rejected
    key, action, revision = (payload.get(k) for k in ("question_key", "action", "revision"))
    if (not isinstance(key, str) or not KEY.fullmatch(key)
            or action not in ("resolve", "reopen")
            or not isinstance(revision, str) or not re.fullmatch(r"0|[1-9]\d{0,18}", revision)):
        raise Rejected(400, "Некорректное действие.")
    # Initialize the existing domain adapter before the transaction.
    control.tools.domain()
    ensure_schema(control.db)
    control.db.commit()
    with control.db:
        control.db.execute("BEGIN IMMEDIATE")
        actor = control.s.owner_user_id
        events = latest(control.db, actor)
        prior = events.get(key)
        current_revision = str(prior["id"]) if prior else "0"
        if revision != current_revision:
            raise Rejected(409, "Карточка изменилась. Обнови список.")
        cards, _ = control.native_questions()
        card = next((c for c in cards if question_key(c) == key), None)
        if card is None:
            raise Rejected(409, "Исходный вопрос изменился или больше не актуален.")
        if action == "resolve":
            if prior and prior["action"] == "resolve":
                raise Rejected(409, "Вопрос уже решён.")
            # Keep only a compact archive snapshot, no source messages or reports.
            snapshot = {k: card[k] for k in ("id", "section", "title", "kind")}
        else:
            if not prior or prior["action"] != "resolve":
                raise Rejected(409, "Вопрос уже открыт.")
            snapshot = json.loads(prior["snapshot"])
        at = datetime.now(timezone.utc).isoformat()
        control.db.execute("""INSERT INTO control_question_events
            (actor,question_key,action,at,snapshot) VALUES(?,?,?,?,?)""",
            (actor, key, action, at, json.dumps(snapshot, ensure_ascii=False)))
        return {"question_key": key, "status": "resolved" if action == "resolve" else "open",
                "at": at}
