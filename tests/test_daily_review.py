from datetime import datetime, timedelta
from html import unescape
from contextlib import ExitStack
import json
import re
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.db import transaction
from app.main import create_app
from app.services.quiz import load_db_questions, load_final_questions, public_questions

PAGE = "/master/jackside/daily"
MSK = ZoneInfo("Europe/Moscow")


def draft():
    return {
        "title": "Вечерний стол",
        "starts_at": (datetime.now(MSK) + timedelta(days=3)).strftime("%Y-%m-%dT18:14"),
        "questions": [
            {"text": "Сколько карт на флопе?", "choices": ["Две", "Три", "Четыре"],
             "correct": 2, "why": "На флопе открывают три общие карты."},
            {"deal": ["As", "Ks", "9h", "9d", "Qs", "Js", "Ts", "9c", "9s"]},
            {"text": "Сколько мастей в колоде?", "choices": ["Четыре", "Шесть"],
             "correct": 1, "why": "Пики, трефы, бубны и червы."},
        ],
    }


@pytest.fixture
def clients():
    with ExitStack() as stack:
        yield stack


def setup_client(tmp_path, monkeypatch, clients, enabled=True):
    monkeypatch.setenv("HJC_DAILY_REVIEW_ENABLED", "true" if enabled else "false")
    settings = Settings(admin_pin="2468", secret_key="test-master-secret-" * 3,
                        db_path=tmp_path / "daily.sqlite3", secure_cookie=False)
    return clients.enter_context(TestClient(create_app(settings))), settings.db_path


def hidden(page, name):
    return unescape(re.search(fr'name="{name}" value="([^"]+)"', page.text).group(1))


def login(client):
    page = client.get("/login")
    result = client.post("/login", data={"username": "master", "pin": "2468",
                         "csrf_token": hidden(page, "csrf_token")}, follow_redirects=False)
    assert result.status_code == 303


def form(client, payload):
    page = client.get(PAGE)
    assert page.status_code == 200
    return {"csrf_token": hidden(page, "csrf_token"),
            "payload": json.dumps(payload, ensure_ascii=False)}


def test_review_does_not_create_issue_then_exact_version_only_once(tmp_path, monkeypatch, clients):
    client, db = setup_client(tmp_path, monkeypatch, clients)
    login(client)
    original = draft()
    data = form(client, original)
    review = client.post(PAGE + "/preview", data=data)
    assert review.status_code == 200
    assert "Роял-флеш" in review.text and "A♠" in review.text and "18:14" in review.text
    assert "Финал" in review.text and "Три" in review.text
    data["ticket"] = hidden(review, "ticket")
    altered = draft()
    altered["questions"][0]["correct"] = 1
    assert client.post(PAGE + "/publish", data=dict(data, payload=json.dumps(altered))).status_code == 409
    assert client.post(PAGE + "/publish", data=dict(data, csrf_token="invalid")).status_code == 403
    with transaction(db) as conn:
        assert not conn.execute("SELECT id FROM jackside_issues").fetchone()
    published = client.post(PAGE + "/publish", data=data)
    assert published.status_code == 200 and "Запланирован" in published.text
    assert client.post(PAGE + "/publish", data=data).status_code == 409
    with transaction(db) as conn:
        issue, = conn.execute("SELECT * FROM jackside_issues").fetchall()
        assert (issue["status"], issue["main_question_count"], issue["final_question_count"]) == ("scheduled", 2, 1)
        assert issue["final_prize_type"] == "none"
        code = issue["campaign_code"]
        campaign = conn.execute("SELECT * FROM quiz_campaigns WHERE code=?", (code,)).fetchone()
        assert campaign["active_from"] == original["starts_at"] + ":00"
        assert campaign["is_active"] == 1 and "10 вопросов" not in campaign["welcome_text"]
        main = load_db_questions(conn, code)
        final = load_final_questions(conn, code)
        assert [x["text"] for x in main[0]["options"] if x["correct"]] == ["Три"]
        assert [x["text"] for x in main[1]["options"] if x["correct"]] == ["Игрок А"]
        assert final[0]["title"] == "Сколько мастей в колоде?"
        assert "correct" not in json.dumps(public_questions(main))
        assert not conn.execute("SELECT 1 FROM jackcoin_ledger").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM quiz_question_explanations e JOIN quiz_questions q "
                            "ON q.id=e.question_id WHERE q.campaign_code=?", (code,)).fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM admin_audit_log WHERE action='daily_review_publish'").fetchone()[0] == 1


def test_private_by_default_explicit_role_session_and_expiry(tmp_path, monkeypatch, clients):
    client, db = setup_client(tmp_path, monkeypatch, clients, False)
    login(client)
    assert client.get(PAGE).status_code == 404
    client, db = setup_client(tmp_path, monkeypatch, clients)
    assert client.get(PAGE, follow_redirects=False).status_code in (303, 403)
    login(client)
    data = form(client, draft())
    data["ticket"] = hidden(client.post(PAGE + "/preview", data=data), "ticket")
    with monkeypatch.context() as mp:
        mp.setattr("app.daily_review.REVIEW_TTL", -1)
        assert client.post(PAGE + "/publish", data=data).status_code == 409
    login(client)
    data["csrf_token"] = hidden(client.get(PAGE), "csrf_token")
    assert client.post(PAGE + "/publish", data=data).status_code == 409
    with transaction(db) as conn:
        conn.execute("INSERT INTO admin_access_profiles(admin_id,access_role) "
                     "SELECT id,'quiz_manager' FROM admins WHERE username='master'")
    assert client.post(PAGE + "/preview", data=data).status_code == 403
    with transaction(db) as conn:
        assert not conn.execute("SELECT id FROM jackside_issues").fetchone()


def test_rejects_bad_deck_invalid_answer_rewards_duplicates_and_past(tmp_path, monkeypatch, clients):
    client, db = setup_client(tmp_path, monkeypatch, clients)
    login(client)
    q = draft()["questions"]
    for change in (
        {"questions": q[:1]}, {"starts_at": "2021-08-03T19:00"}, {"jackcoin_per_correct": 999},
        {"questions": [q[0], q[0]]}, {"questions": [q[0], dict(q[2], correct=True)]},
        {"questions": [q[0], dict(q[2], correct=0)]},
        {"questions": [q[0], dict(q[2], choices=["Туз", "  ТУЗ "])]},
        {"questions": [q[0], {"deal": ["As"] * 9}]},
        {"questions": [q[0], {"deal": ["XX", *q[1]["deal"][1:]]}]},
    ):
        result = client.post(PAGE + "/preview", data=form(client, draft() | change))
        assert result.status_code == 422 and 'name="ticket"' not in result.text
    with transaction(db) as conn:
        assert not conn.execute("SELECT id FROM jackside_issues").fetchone()


def test_schedule_race_and_failed_insert_leave_no_partial_quiz(tmp_path, monkeypatch, clients):
    client, db = setup_client(tmp_path, monkeypatch, clients)
    login(client)
    first = form(client, draft())
    second = form(client, draft() | {"title": "Другое название"})
    for data in (first, second):
        data["ticket"] = hidden(client.post(PAGE + "/preview", data=data), "ticket")
    with transaction(db) as conn:
        conn.execute("CREATE TRIGGER stop_daily BEFORE INSERT ON quiz_questions WHEN NEW.game_round='final' "
                     "BEGIN SELECT RAISE(ABORT,'no final'); END")
    assert client.post(PAGE + "/publish", data=first).status_code == 409
    with transaction(db) as conn:
        assert not conn.execute("SELECT 1 FROM quiz_campaigns WHERE title='Вечерний стол'").fetchone()
        assert not conn.execute("SELECT 1 FROM jackside_issues").fetchone()
        conn.execute("DROP TRIGGER stop_daily")
    assert client.post(PAGE + "/publish", data=first).status_code == 200
    assert client.post(PAGE + "/publish", data=second).status_code == 409
    assert client.post(PAGE + "/preview", data=second).status_code == 409


@pytest.mark.parametrize("cards,answer", [
    ("2c 4d 3h 5s As Ks Qs Js Ts", 3),
    ("7s 7d As 5d 2c 3c 4h 7h 9s", 2),
    ("As Kh Ac Qs 9h 8s 8h 2s 3d", 1),
    ("Ad 3h Jh Jd 2h 3d 3s Js 2d", 2),
])
def test_holdem_best_five_checks_kicker_wheel_full_house_and_tie(cards, answer):
    from app.daily_questions import question
    assert question({"deal": cards.split()})["correct"] == answer

def test_confirm_never_reprices_a_reviewed_quiz(tmp_path, monkeypatch, clients):
    client, db = setup_client(tmp_path, monkeypatch, clients)
    login(client)
    with transaction(db) as conn:
        conn.execute("UPDATE jackcoin_economy_settings SET amount=17 WHERE setting_key='jackside_correct'")
    data = form(client, draft())
    first = client.post(PAGE + "/preview", data=data)
    assert "17 JC" in first.text
    data["ticket"] = hidden(first, "ticket")
    with transaction(db) as conn:
        conn.execute("UPDATE jackcoin_economy_settings SET amount=19 WHERE setting_key='jackside_correct'")
    assert client.post(PAGE + "/publish", data=data).status_code == 409
    with transaction(db) as conn:
        assert not conn.execute("SELECT id FROM jackside_issues").fetchone()
    second = client.post(PAGE + "/preview", data=data)
    assert "19 JC" in second.text
    data["ticket"] = hidden(second, "ticket")
    assert client.post(PAGE + "/publish", data=data).status_code == 200
    with transaction(db) as conn:
        assert conn.execute("SELECT jackcoin_per_correct FROM jackside_issues").fetchone()[0] == 19


def test_second_issue_same_day_requires_explicit_choice(tmp_path, monkeypatch, clients):
    client, db = setup_client(tmp_path, monkeypatch, clients)
    login(client)
    original = draft()
    first = form(client, original)
    first["ticket"] = hidden(client.post(PAGE + "/preview", data=first), "ticket")
    assert client.post(PAGE + "/publish", data=first).status_code == 200
    original["starts_at"] = original["starts_at"][:11] + "21:45"
    original["title"] = "Поздний выпуск"
    later = form(client, original)
    review = client.post(PAGE + "/preview", data=later)
    assert "Вечерний стол" in review.text and 'name="extra"' in review.text
    later["ticket"] = hidden(review, "ticket")
    assert client.post(PAGE + "/publish", data=later).status_code == 409
    assert client.post(PAGE + "/publish", data=dict(later, extra="yes")).status_code == 200
    with transaction(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM jackside_issues").fetchone()[0] == 2


def test_four_plus_final_uses_real_qualification_and_deadline(tmp_path, monkeypatch, clients):
    from app.services.daily_414 import daily_main_round_completed, final_table_candidate_eligible
    client, db = setup_client(tmp_path, monkeypatch, clients)
    login(client)
    payload = draft()
    payload["questions"][2:2] = [
        {"text": "Какая улица после флопа?", "choices": ["Тёрн", "Ривер"],
         "correct": 1, "why": "Четвёртая общая карта открывается на тёрне."},
        {"text": "Как называется пара тузов в руке?", "choices": ["Ракеты", "Утки"],
         "correct": 1, "why": "Два туза называют ракетами."},
    ]
    data = form(client, payload)
    preview = client.post(PAGE + "/preview", data=data)
    assert preview.status_code == 200 and "4 из 4" in preview.text
    data["ticket"] = hidden(preview, "ticket")
    assert client.post(PAGE + "/publish", data=data).status_code == 200
    with transaction(db) as conn:
        row = conn.execute("SELECT campaign_code FROM jackside_issues").fetchone()
        code = row["campaign_code"]
        campaign = conn.execute("SELECT * FROM quiz_campaigns WHERE code=?", (code,)).fetchone()
        main = load_db_questions(conn, code)
        assert len(main) == 4 and len(load_final_questions(conn, code)) == 1
        start = datetime.fromisoformat(campaign["active_from"])
        good = {q["id"]: next(opt["id"] for opt in q["options"] if opt["correct"]) for q in main}
        wrong = next(o["id"] for o in main[1]["options"] if not o["correct"])
        for answers, elapsed, allowed in ((good, 200, True), (good | {main[1]["id"]: wrong}, 200, False),
                                          (good, 255, False)):
            completed = daily_main_round_completed(timed_out=False, questions=main, answers=answers)
            assert completed
            assert final_table_candidate_eligible(
                campaign, started_at=start, finished_at=start + timedelta(seconds=elapsed),
                main_round_completed=completed,
            ) is allowed
