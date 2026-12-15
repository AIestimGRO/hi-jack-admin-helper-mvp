"""Session-bound, two-stage JACKSIDE import. No machine credentials or new player routes."""
from contextlib import closing
from datetime import datetime
import hashlib
import json
import os
import sqlite3

from fastapi import Form, HTTPException, Request
from itsdangerous import BadData, URLSafeTimedSerializer

from app.daily_questions import MSK, parse
from app.db import connect, transaction
from app.product_shell import _check_csrf, _require_master
from app.services import jackside_issues as issues
from app.services.auth import audit
from app.services.daily_414 import DAILY_414_TIME_LIMIT_SECONDS
from app.services.quiz import load_db_questions, load_final_questions

PAGE = "/master/jackside/daily"
REVIEW_TTL = 900


class Stale(ValueError):
    """Draft must be reviewed again."""


def _digest(obj):
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _master(request, conn):
    from app.admin_access_control import effective_access_role, ACCESS_MASTER
    actor = request.session["admin_id"]
    row = conn.execute("SELECT role,session_version FROM admins WHERE id=? AND is_active=1",
                       (actor,)).fetchone()
    if (not row or row["session_version"] != request.session.get("admin_session_version")
            or effective_access_role(conn, admin_id=actor, base_role=row["role"]) != ACCESS_MASTER):
        raise HTTPException(403, "Только для мастер-администратора")
    return actor


def _state(conn, start):
    rows = conn.execute(
        "SELECT id, title, starts_at, status, campaign_code FROM jackside_issues "
        "WHERE issue_date=? AND status <> 'cancelled' ORDER BY id", (start.date().isoformat(),)
    ).fetchall()
    same_day = []
    for row in rows:
        try:
            when = datetime.fromisoformat(row["starts_at"])
            if not when.tzinfo:
                raise ValueError()
        except (ValueError, TypeError):
            raise Stale("Проверь время других выпусков в расписании JACKSIDE.") from None
        if abs((when - start).total_seconds()) < 60 or when.astimezone(MSK).strftime("%H:%M") == start.strftime("%H:%M"):
            raise Stale("Это время уже занято. Выбери другой старт и проверь выпуск заново.")
        same_day.append(dict(row) | {"time": when.astimezone(MSK).strftime("%H:%M")})
    rules = conn.execute(
        "SELECT id,version,title,content FROM jackside_rules_versions WHERE is_active=1 ORDER BY id DESC"
    ).fetchall()
    # Legacy scheduled dailies without an issue may still occupy the slot.
    legacy = conn.execute(
        "SELECT code,active_from FROM quiz_campaigns q WHERE campaign_type='daily_414' "
        "AND is_active=1 AND active_from LIKE ? AND NOT EXISTS "
        "(SELECT 1 FROM jackside_issues i WHERE i.campaign_code=q.code) ORDER BY code",
        (start.date().isoformat() + "%",),
    ).fetchall()
    if legacy:
        raise Stale("На эту дату есть выпуск старого формата. Проверь расписание вручную в JACKSIDE.")
    from app.jackside_multi_issue import next_issue_campaign_code
    code = next_issue_campaign_code(conn, issue_date_value=start.date(), starts_at=start)
    amounts = dict(conn.execute(
        "SELECT setting_key,amount FROM jackcoin_economy_settings WHERE setting_key LIKE 'jackside_%' "
        "OR setting_key LIKE 'ref_jackside_%' OR setting_key LIKE 'streak_%'"))
    amounts.update(dict(conn.execute(
        "SELECT setting_key,amount FROM jackcoin_economy_snapshots WHERE entity_type='jackside' AND entity_id=?",
        (code,))))
    if not {"jackside_correct", "jackside_completion", "jackside_perfect"} <= amounts.keys():
        raise Stale("Не удалось проверить начисления клуба.")
    return {"same_day": same_day, "rules": _digest([dict(r) for r in rules]), "code": code, "jc": amounts}


def _publish(conn, draft, start, actor, name, revision, insert, normalized, state):
    issue = issues.create_issue(conn, issue_date_value=start.date(), starts_at=start,
                                title=draft["title"], admin_id=actor, timezone_name=MSK.key)
    campaign = issues.ensure_issue_campaign(conn, issue=issue, timezone_name=MSK.key)
    code = campaign["code"]
    count = len(normalized) - 1
    conn.execute("UPDATE quiz_campaigns SET welcome_text=? WHERE id=?",
                 (f"Основная игра · {count}. Общий таймер 4:14. Затем финал.", campaign["id"]))
    for source, item in zip(draft["questions"], normalized, strict=True):
        qid = insert(conn, campaign_code=code, question=item, admin_id=actor)
        conn.execute("INSERT INTO quiz_question_explanations(question_id,explanation) VALUES (?,?)",
                     (qid, source["why"]))
    published = issues.schedule_issue(conn, issue_id=issue["id"], timezone_name=MSK.key)
    check = conn.execute("SELECT * FROM quiz_campaigns WHERE id=?", (campaign["id"],)).fetchone()
    jc = state["jc"]
    expected_jc = (jc["jackside_correct"], jc["jackside_completion"], jc["jackside_perfect"])
    if (code != state["code"] or published["status"] != "scheduled" or not check["is_active"]
            or check["active_from"] != draft["starts_at"] + ":00"
            or check["quiz_time_limit_seconds"] != DAILY_414_TIME_LIMIT_SECONDS
            or (published["main_question_count"], published["final_question_count"]) != (count, 1)
            or (published["final_question_time_seconds"], published["final_prize_type"]) != (30, "none")
            or any((row["jackcoin_per_correct"], row["jackcoin_completion_bonus"],
                    row["jackcoin_perfect_bonus"]) != expected_jc for row in (check, published))):
        raise Stale("Параметры выпуска изменились. Проверь настройки JACKSIDE.")
    visible = load_db_questions(conn, code) + load_final_questions(conn, code)
    for saved, q in zip(visible, draft["questions"], strict=True):
        options = [(opt["text"], opt["correct"]) for opt in saved["options"]]
        expected = [(text, i == q["correct"]) for i, text in enumerate(q["choices"], 1)]
        if saved["title"] != q["text"] or options != expected:
            raise Stale("Сохранённые ответы отличаются от просмотра.")
    audit(conn, admin_id=actor, admin_name=name, action="daily_review_publish",
          entity_type="jackside_issue", entity_id=published["id"],
          details={"version": revision, "campaign": code, "main": count, "final": 1})
    return {"id": published["id"], "code": code}


def install_daily_review(app, templates, context, normalize, insert):
    settings = app.state.settings
    app.state.daily_review_enabled = (
        os.getenv("HJC_DAILY_REVIEW_ENABLED") == "true"
        and settings.timezone_name == MSK.key and len(settings.secret_key) >= 32
    )
    if not app.state.daily_review_enabled:
        return
    signer = URLSafeTimedSerializer(settings.secret_key, salt="jackside.daily-review.v1")

    def render(request, status=200, **values):
        return templates.TemplateResponse(
            request, "daily_review.html", context(request, **values), status_code=status,
            headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
        )

    @app.get(PAGE)
    def editor(request: Request):
        _require_master(request)
        with closing(connect(settings.db_path)) as conn:
            _master(request, conn)
        return render(request)

    def review(request, payload, csrf_token, ticket=None, extra=False):
        _require_master(request)
        _check_csrf(request, csrf_token)
        commit = ticket is not None
        try:
            # Confirmation always reads the current schedule and rights under BEGIN IMMEDIATE.
            with (transaction(settings.db_path) if commit else closing(connect(settings.db_path))) as conn:
                actor = _master(request, conn)
                draft = parse(payload)
                start = datetime.fromisoformat(draft["starts_at"]).replace(tzinfo=MSK)
                state = _state(conn, start)
                normalized = [normalize({
                    "title": item["text"], "question_type": "single_choice",
                    "game_round": "final" if i == len(draft["questions"]) else "main",
                    "options": [{"text": t, "is_correct": j == item["correct"]}
                                for j, t in enumerate(item["choices"], 1)],
                }) for i, item in enumerate(draft["questions"], 1)]
                revision = _digest([draft, normalized, state])
                proof = [actor, _digest(csrf_token), revision]
                if not commit:
                    return render(request, draft=draft, payload=payload, same_day=state["same_day"],
                                  ticket=signer.dumps(proof), version=revision[:12], jc=state["jc"])
                if (len(ticket) > 1024 or signer.loads(ticket, max_age=REVIEW_TTL) != proof
                        or (state["same_day"] and not extra)):
                    raise Stale("Обнови проверку выпуска и подтверди точную версию.")
                result = _publish(conn, draft, start, actor, request.session["admin_name"],
                                  revision, insert, normalized, state)
            return render(request, draft=draft, receipt=result, version=revision[:12])
        except Stale as exc:
            return render(request, 409, payload=payload, error=str(exc))
        except (BadData, sqlite3.Error):
            return render(request, 409, payload=payload,
                          error="Публикация не подтверждена. Сверь расписание и заново проверь выпуск.")
        except ValueError as exc:
            return render(request, 409 if commit else 422, payload=payload,
                          error="Нужна новая проверка выпуска." if commit else str(exc))

    @app.post(PAGE + "/preview")
    def preview(request: Request, payload: str = Form(...), csrf_token: str = Form(...)):
        return review(request, payload, csrf_token)

    @app.post(PAGE + "/publish")
    def publish(request: Request, payload: str = Form(...), csrf_token: str = Form(...),
                ticket: str = Form(...), extra: str = Form("")):
        return review(request, payload, csrf_token, ticket, extra == "yes")
