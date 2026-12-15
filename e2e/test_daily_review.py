from datetime import datetime, timedelta
import json
from zoneinfo import ZoneInfo

from playwright.sync_api import expect
import pytest
from test_jackside_welcome import jackside_server as _server

jackside_server = _server


@pytest.fixture
def daily_server(monkeypatch, request):
    monkeypatch.setenv("HJC_DAILY_REVIEW_ENABLED", "true")
    return request.getfixturevalue("jackside_server")


def test_mobile_review_and_publish(page, daily_server):
    root = daily_server["base_url"]
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(root + "/login")
    page.locator("input[name=username]").fill("master")
    page.locator("input[name=pin]").fill("2468")
    page.get_by_role("button", name="Войти", exact=True).click()
    page.wait_for_url(root + "/")
    page.goto(root + "/master/jackside")
    page.get_by_role("link", name="Квиз из ChatGPT").click(timeout=5000)
    date = datetime.now(ZoneInfo("Europe/Moscow")) + timedelta(days=4)
    draft = {"title": "Вечерний стол", "starts_at": date.strftime("%Y-%m-%dT18:14"), "questions": [
        {"text": "Сколько карт на флопе?", "choices": ["Две", "Три"], "correct": 2, "why": "Три общие карты."},
        {"deal": ["As", "Ks", "9h", "9d", "Qs", "Js", "Ts", "9c", "9s"]},
        {"text": "Какая улица после тёрна?", "choices": ["Ривер", "Флоп"], "correct": 1, "why": "Пятая карта."},
        {"text": "Сколько мастей в колоде?", "choices": ["Две", "Четыре"], "correct": 2, "why": "В колоде 4 масти."},
        {"text": "Что старше?", "choices": ["Стрит", "Флеш"], "correct": 2, "why": "Флеш старше стрита."}]}
    page.locator("textarea[name=payload]").fill(json.dumps(draft, ensure_ascii=False))
    page.get_by_role("button", name="Проверить выпуск").click()
    expect(page.locator("[data-review-question]")).to_have_count(5)
    expect(page.locator("[data-review-question]").nth(1)).to_contain_text("Роял-флеш")
    expect(page.locator("[data-review-question]").last).to_contain_text("Финал")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    page.get_by_role("button", name="Запланировать выпуск").click()
    expect(page.locator("[data-daily-success]")).to_contain_text("Вечерний стол")
    expect(page.get_by_role("button", name="Запланировать выпуск")).to_have_count(0)
