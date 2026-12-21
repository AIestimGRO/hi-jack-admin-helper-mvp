"""Schedule a four-question JACKSIDE quiz and its separate final.

For an already authenticated master administrator. Approval is the SHA-256 of
the exact preview, not a credential. Both methods expect app.db.connect()
connections. Publication owns the write transaction, including audit and
readback. Only staged JACKSIDE raster files are supported; no URLs are fetched.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from app import quiz_art
from app import jackside_multi_issue as multi, miniapp_native_media as media
from app.jackside_multi_runtime import create_issue_multi_guarded
from app.services import daily_414 as clock, jackside_issues as issues, quiz
from app.services.auth import audit

MSK = ZoneInfo("Europe/Moscow")
ACTION = "publish_quiz_4_1"
ENTITY = "jackside_issue"


class QuizPublishError(ValueError):
    """Stable reason codes, without question texts, operator details or SQL."""


def _check(condition, reason):
    if not condition:
        raise QuizPublishError(reason)


def _line(value, minimum=1, maximum=300):
    _check(isinstance(value, str) and value.isprintable(), "invalid_text")
    text = value.strip()
    _check(minimum <= len(text) <= maximum, "invalid_text")
    return text


def _time(value):
    _check(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?\+03:00", value),
        "invalid_moscow_time")
    try:
        start = datetime.fromisoformat(value).astimezone(MSK)
        end = start + timedelta(seconds=clock.DAILY_414_FINAL_TABLE_DELAY_SECONDS +
                               clock.DAILY_414_FINAL_QUESTION_SECONDS)
    except (ValueError, OverflowError):
        raise QuizPublishError("invalid_moscow_time") from None
    _check(end.date() == start.date(), "final_after_midnight")
    return start


def _image_hash(conn, campaign, path):
    match = media.MEDIA_PATTERN.fullmatch(path) if isinstance(path, str) else None
    _check(match and match[1] == campaign, "invalid_quiz_image")
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    _check(db_path and not (Path(db_path).parent / "quiz-media").is_symlink(), "invalid_media_root")
    try:
        photo = media.raster(db_path, campaign, path)
        return hashlib.sha256(base64.b64decode(photo["data"], validate=True)).hexdigest()
    except (HTTPException, OSError, ValueError, RuntimeError):
        raise QuizPublishError("invalid_quiz_image") from None


def _question(conn, campaign, q):
    required = {"text", "options", "correct"}
    _check(type(q) is dict and required <= set(q) <= required | {"image_path","cards","image_png"}, "invalid_question")
    text = _line(q["text"], 2)
    _check(not text.startswith(("*", "-")), "invalid_question")
    _check(type(q["options"]) is list and 2 <= len(q["options"]) <= 30, "invalid_options")
    options = [_line(value) for value in q["options"]]
    correct = q["correct"]
    _check(type(correct) is int and 0 <= correct < len(options), "invalid_answer")
    _check(len(set(s.casefold() for s in options)) == len(options), "duplicate_options")
    result = {"text": text, "options": options, "correct": correct}
    _check(len(set(q) & {"image_path","cards","image_png"}) <= 1, "conflicting_artwork")
    if "cards" in q or "image_png" in q:
        try:
            digest = hashlib.sha256(quiz_art.render(q)).hexdigest()
        except ValueError:
            raise QuizPublishError("invalid_quiz_image") from None
        result.update(image_sha256=digest, image_path=f"/quiz-media/{campaign}/{digest[:32]}.png")
    if "image_path" in q:
        result["image_sha256"] = _image_hash(conn, campaign, q["image_path"])
        result["image_path"] = q["image_path"]
    return result


def _digest(obj):
    message = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(message.encode("utf-8")).hexdigest()


def _prepare(conn, payload, now):
    _check(type(payload) is dict and set(payload) == {"title", "starts_at", "main", "final"}, "invalid_payload")
    _check(type(payload["main"]) is list and len(payload["main"]) == 4, "four_main_required")
    start = _time(payload["starts_at"])
    day = start.date()
    existing = multi.same_day_issues(conn, issue_date_value=day)
    _check(len(existing) <= 1, "date_occupied")
    campaign = existing[0]["campaign_code"] if existing else multi.next_issue_campaign_code(
        conn, issue_date_value=day, starts_at=start)
    main = [_question(conn, campaign, q) for q in payload["main"]]
    final = _question(conn, campaign, payload["final"])
    _check(len({q["text"].casefold() for q in main+[final]}) == 5, "duplicate_questions")
    result = {
        "title": _line(payload["title"], maximum=100),
        "starts_at": start.isoformat(timespec="seconds"),
        "main": main, "final": final,
        "main_seconds": clock.DAILY_414_TIME_LIMIT_SECONDS,
        "wait_seconds": clock.DAILY_414_FINAL_LOBBY_SECONDS,
        "final_seconds": clock.DAILY_414_FINAL_QUESTION_SECONDS,
    }
    # The next campaign code changes after cancellation. A stale approval must
    # not recreate the old quiz even if a later release uses the same date.
    result["campaign"] = campaign
    rules = conn.execute("""SELECT id,version,title,content FROM jackside_rules_versions
                            WHERE is_active=1 ORDER BY id DESC LIMIT 1""").fetchone()
    _check(rules, "no_active_rules")
    rates = dict(conn.execute("""SELECT setting_key,amount FROM jackcoin_economy_settings
        WHERE setting_key LIKE 'jackside_%' OR setting_key LIKE 'streak_%'
        OR setting_key LIKE 'ref_jackside_%' ORDER BY setting_key"""))
    result["terms"] = {"rules_id": rules[0], "version": rules[1], "rules_sha256": _digest(list(rules)),
                       "rates": rates, "final_prize_type":"none", "max_attempts":1,
                       **{k:v for k,v in result.items() if k.endswith("_seconds")}}
    digest = _digest(result)
    result["sha256"] = digest
    receipt = conn.execute(
        "SELECT entity_id FROM admin_audit_log WHERE action=? AND entity_type=? AND details=?",
        (ACTION, ENTITY, json.dumps({"sha256": digest})),
    ).fetchone()
    if receipt is not None:
        _check(existing and existing[0]["id"] == receipt["entity_id"], "published_issue_changed")
        _readback(conn, result, receipt["entity_id"])
        return result, receipt["entity_id"]
    _check(not existing, "date_occupied")
    current = datetime.now(timezone.utc) if now is None else now
    _check(isinstance(current, datetime) and current.utcoffset() is not None and current < start,
           "start_must_be_future")
    return result, None


def preview(conn, payload, *, now=None):
    """Return owner-only preview, including answer indices. Never create a draft."""
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN")
    try:
        return _prepare(conn, payload, now)[0]
    finally:
        if own:
            conn.rollback()


def _master(conn, admin_id):
    _check(type(admin_id) is int and 0 < admin_id < 2**63, "master_required")
    master = conn.execute(
        """SELECT a.display_name FROM admins a
           WHERE a.id=? AND a.is_active=1 AND a.role='master_admin'
             AND NOT EXISTS(SELECT 1 FROM admin_access_profiles p WHERE p.admin_id=a.id)""",
        (admin_id,),
    ).fetchone()
    _check(master, "master_required")
    return master["display_name"]


def _insert(conn, campaign, admin_id, q, position, stage):
    # The complete-question writer is private to the FastAPI form handler.
    # Reuse the normal bulk-question parser and the same two builder tables.
    raw = "\n".join([q["text"]] + [
        ("* " if n == q["correct"] else "- ") + option for n, option in enumerate(q["options"])])
    [parsed] = quiz.parse_quick_questions(raw)
    question_id = conn.execute(
        """INSERT INTO quiz_questions(campaign_code,code,type,title,visual_type,image_path,
               game_round,required,points,time_limit_seconds,position,is_active,created_by_admin_id)
           VALUES(?,?,?,?,?,?,?,1,1,?,?,1,?)""",
        (campaign, "q_" + uuid.uuid4().hex[:10], parsed["question_type"], parsed["title"],
         "photo" if q.get("image_path") else "standard", q.get("image_path"), stage,
         clock.DAILY_414_FINAL_QUESTION_SECONDS if stage == "final" else None, position*10, admin_id),
    ).lastrowid
    conn.executemany("INSERT INTO quiz_options(question_id,code,text,is_correct,position) VALUES(?,?,?,?,?)",
                     [(question_id, "o_" + uuid.uuid4().hex[:10], option["text"], int(option["is_correct"]), n*10)
                      for n, option in enumerate(parsed["options"], 1)])


def _readback(conn, result, issue_id):
    code = result["campaign"]
    row = issues.get_issue(conn, issue_id)
    start = datetime.fromisoformat(result["starts_at"])
    changed = "published_issue_changed"
    _check(row and row["campaign_code"] == code and row["status"] == "scheduled"
           and row["published_at"] and row["title"] == result["title"]
           and datetime.fromisoformat(row["starts_at"]) == start
           and row["main_question_count"] == 4 and row["final_question_count"] == 1
           and row["final_question_time_seconds"] == result["final_seconds"], changed)
    campaign = conn.execute(
        """SELECT * FROM quiz_campaigns WHERE code=? AND is_active=1 AND current_version=1
           AND campaign_type='daily_414' AND archived_at IS NULL AND deleted_at IS NULL""", (code,)
    ).fetchone()
    terms = result["terms"]
    rates = terms["rates"]
    end = start.replace(hour=23,minute=59,second=59)
    _check(campaign and datetime.fromisoformat(row["ends_at"]) == end
           and campaign["active_until"] == end.replace(tzinfo=None).isoformat()
           and campaign["max_attempts"] == 1 and campaign["verification_required"] == 1
           and row["rules_version_id"] == terms["rules_id"] and row["rules_version"] == terms["version"], changed)
    for record in (row, campaign):
        _check(record["jackcoin_per_correct"] == rates.get("jackside_correct")
               and record["jackcoin_completion_bonus"] == rates.get("jackside_completion")
               and record["jackcoin_perfect_bonus"] == rates.get("jackside_perfect")
               and record["final_prize_type"] == "none" and record["final_prize_jackcoin_amount"] == 0
               and record["final_prize_catalog_reward_id"] is None, changed)
    for kind, key, expected in (("jackside",code,rates), ("jackside_day",start.date().isoformat(),
                                   {k:v for k,v in rates.items() if k.startswith("streak_")})):
        _check(dict(conn.execute("""SELECT setting_key,amount FROM jackcoin_economy_snapshots
                    WHERE entity_type=? AND entity_id=?""",(kind,key))) == expected, changed)
    _check(campaign and campaign["title"] == result["title"]
           and campaign["active_from"] == start.replace(tzinfo=None).isoformat()
           and campaign["quiz_time_limit_seconds"] == result["main_seconds"]
           and campaign["final_question_time_seconds"] == result["final_seconds"], changed)
    main = quiz.load_db_questions(conn, code)
    final = quiz.load_final_questions(conn, code)
    _check(len(main) == 4 and len(final) == 1, changed)
    for index, (saved, q) in enumerate(zip(main + final, result["main"] + [result["final"]], strict=True)):
        is_final = index == len(main)
        _check(saved["campaign"] == code and saved["type"] == "single_choice"
               and saved["required"] and saved["points"] == 1
               and saved["time_limit_seconds"] == (result["final_seconds"] if is_final else None)
               and saved["visual_type"] == ("photo" if q.get("image_path") else "standard")
               and saved["title"] == q["text"] and saved["image_path"] == q.get("image_path")
               and [o["text"] for o in saved["options"]] == q["options"]
               and [i for i, o in enumerate(saved["options"]) if o["correct"]] == [q["correct"]], changed)
        if saved["image_path"]:
            _check(_image_hash(conn, code, saved["image_path"]) == q["image_sha256"], changed)


def _other_issues(conn, new_id=None):
    """Snapshot the shared rules and existing releases, excluding player data.

    The standard creator may migrate a legacy ruleset and reassign other
    unfinished issues. A single-quiz approval cannot authorize that migration.
    """
    rules = conn.execute("""SELECT id,version,title,content,is_active
                            FROM jackside_rules_versions ORDER BY id""").fetchall()
    releases = conn.execute("""SELECT id,campaign_code,status,rules_version_id,rules_version,
                                      issue_date,title,starts_at,ends_at,published_at,updated_at
                               FROM jackside_issues WHERE ? IS NULL OR id<>? ORDER BY id""",
                            (new_id, new_id)).fetchall()
    return rules, releases


def _schedule(conn, result, admin_id, name):
    start = datetime.fromisoformat(result["starts_at"])
    previous = _other_issues(conn)
    issue = create_issue_multi_guarded(conn, issue_date_value=start.date(), starts_at=start,
                                       admin_id=admin_id, title=result["title"],
                                       final_question_time_seconds=result["final_seconds"])
    campaign = issues.ensure_issue_campaign(conn, issue=issue)
    code = campaign["code"]
    _check(code == result["campaign"], "campaign_changed")
    conn.execute("UPDATE quiz_campaigns SET welcome_text=? WHERE code=?",
                 ("Четыре вопроса за общие 4:14. Для выхода в финал нужны четыре верных ответа.", code))
    for position, question in enumerate(result["main"], 1):
        _insert(conn, code, admin_id, question, position, "main")
    _insert(conn, code, admin_id, result["final"], 1, "final")
    issues.schedule_issue(conn, issue_id=issue["id"])
    _check(previous == _other_issues(conn, issue["id"]), "other_issues_changed")
    _readback(conn, result, issue["id"])
    audit(conn, admin_id=admin_id, admin_name=name, action=ACTION,
          entity_type=ENTITY, entity_id=issue["id"], details={"sha256": result["sha256"]})
    return issue["id"]


def verify_receipt(conn, payload, *, approval):
    conn.execute("BEGIN")
    try:
        result, existing = _prepare(conn, payload, None)
        _check(existing is not None and hmac.compare_digest(approval,result["sha256"]), "receipt_changed")
        return {"sha256":approval, "issue_id":existing, "campaign":result["campaign"],
                "status":"scheduled", "created":False}
    finally:
        conn.rollback()


def publish(conn, payload, *, approval, admin_id, now=None):
    """Atomically publish or return the unchanged receipt. Never republish a cancelled issue."""
    _check(not conn.in_transaction, "transaction_already_open")
    _check(isinstance(approval, str) and re.fullmatch(r"[a-f0-9]{64}", approval), "approval_required")
    staged = []
    try:
        conn.execute("BEGIN IMMEDIATE")
        name = _master(conn, admin_id)
        result, existing = _prepare(conn, payload, now)
        _check(hmac.compare_digest(approval, result["sha256"]), "approval_changed")
        if existing is None:
            base = Path(conn.execute("PRAGMA database_list").fetchone()[2]).parent
            for q, spec in zip(payload["main"]+[payload["final"]],result["main"]+[result["final"]],strict=True):
                if "cards" in q or "image_png" in q:
                    quiz_art.save(base, spec["image_path"], quiz_art.render(q), staged)
        issue_id = existing if existing is not None else _schedule(conn, result, admin_id, name)
        conn.commit()
        return {"sha256": approval, "issue_id": issue_id, "campaign": result["campaign"],
                "status": "scheduled", "created": existing is None}
    except QuizPublishError:
        raise
    except (OSError, ValueError, sqlite3.Error, OverflowError):
        raise QuizPublishError("publication_failed") from None
    finally:
        if conn.in_transaction:
            for file in staged:
                file.unlink(missing_ok=True)
            conn.rollback()
