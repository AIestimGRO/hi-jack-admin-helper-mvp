"""Render the existing Mini App and drive it through the real WSGI auth boundary."""
from contextlib import closing
from dataclasses import replace
import hashlib
import hmac
from io import BytesIO
import json
import time
from urllib.parse import urlencode, urlsplit

from playwright.sync_api import expect

from ops_agent.control_app import make_app
from ops_agent.core import Settings, Store
from ops_agent.owner_core import OwnerCore, VerifiedIdentity
from ops_agent.owner_pairing import challenge, PROFILES


def test_owner_link_consent_and_revocation(page, tmp_path):
    origin = "https://control.example.test"
    token = "local-telegram-fixture"
    settings = Settings(456, frozenset({-1}), database_path=tmp_path / "ops.sqlite")
    store = Store(settings.database_path)
    now = int(time.time())
    user = VerifiedIdentity("https://id.test", "synthetic", "chatgpt", "client", "https://test.example/mcp",
                            now, now + 800, frozenset({"jack:connect", "mission:read"}))
    with closing(store.conn):
        core = OwnerCore(settings, store, lambda _: user)
        proof = challenge(core, "oauth-fixture")
        control = make_app(settings, token, origin)
        session = 0

        def serve(route):
            nonlocal session
            req = route.request
            if req.url == "https://telegram.org/js/telegram-web-app.js":
                session += 1
                values = {"user": '{"id":456}', "query_id": str(session), "auth_date": str(now)}
                material = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
                key = hmac.digest(b"WebAppData", token.encode(), "sha256")
                values["hash"] = hmac.new(key, material.encode(), hashlib.sha256).hexdigest()
                route.fulfill(content_type="text/javascript", body="window.Telegram={WebApp:{initData:" +
                              json.dumps(urlencode(values)) + "}}")
                return
            assert req.url.startswith(origin + "/")
            body = (req.post_data or "").encode()
            env = {"REQUEST_METHOD": req.method, "PATH_INFO": urlsplit(req.url).path,
                   "CONTENT_TYPE": req.headers.get("content-type", ""), "CONTENT_LENGTH": str(len(body)),
                   "HTTP_ORIGIN": req.headers.get("origin", ""),
                   "HTTP_AUTHORIZATION": req.headers.get("authorization", ""), "wsgi.input": BytesIO(body)}
            response = []
            raw = b"".join(control(env, lambda status, headers: response.append((status, headers))))
            status, headers = response[0]
            route.fulfill(status=int(status.split()[0]), headers=dict(headers), body=raw)

        page.route("**/*", serve)
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(origin)
        def click(label):
            page.get_by_role("button", name=label, exact=True).filter(visible=True).first.click(timeout=5500)
        click("Ещё")
        page.get_by_text("JACK OWNER2", exact=True).filter(visible=True).first.click()
        page.get_by_label("Код подключения JACK OWNER2").fill(proof["code"])
        click("Сверить код")
        expect(page.get_by_role("dialog")).to_contain_text(proof["fingerprint"])
        click("Отмена")
        assert store.conn.execute("SELECT COUNT(*) FROM owner_adapter_bindings").fetchone()[0] == 0
        page.get_by_label("Код подключения JACK OWNER2").fill(proof["code"])
        click("Сверить код")
        click("Разрешить чтение")
        expect(page.get_by_text("Чтение разрешено", exact=True)).to_be_visible()
        assert core.list_missions("fixture") == []
        page.reload()
        click("Ещё")
        page.get_by_text("JACK OWNER2", exact=True).filter(visible=True).first.click()
        click("Разрешить чтение данных клуба")
        expect(page.get_by_role("dialog")).to_contain_text("продажи iiko")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        click("Разрешить чтение клуба")
        expect(page.get_by_text("Чтение клуба", exact=True)).to_be_visible()
        assert core.list_missions("fixture") == []
        assert store.conn.execute("SELECT COUNT(*) FROM owner_link_audit").fetchone()[0] == 2
        full = replace(user, scopes=user.scopes | set(PROFILES["operate"]))
        operator = OwnerCore(settings, store, lambda _: full)
        proof = challenge(operator, "operator-token", operation="operate")
        page.reload()
        click("Ещё")
        page.get_by_text("JACK OWNER2", exact=True).filter(visible=True).first.click()
        page.get_by_label("Код подключения JACK OWNER2").fill(proof["code"])
        click("Сверить код управления")
        expect(page.get_by_role("dialog")).to_contain_text("rating:publish")
        click("Разрешить управление")
        expect(page.get_by_text("Управление клубом", exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.reload()
        click("Ещё")
        page.get_by_text("JACK OWNER2", exact=True).filter(visible=True).first.click()
        click("Оставить только поручения")
        click("Ограничить")
        expect(page.get_by_text("Чтение разрешено", exact=True)).to_be_visible()
        page.reload()
        click("Ещё")
        page.get_by_text("JACK OWNER2", exact=True).filter(visible=True).first.click()
        click("Отозвать доступ")
        click("Подтвердить отзыв")
        expect(page.get_by_text("Доступ отозван", exact=True).first).to_be_visible()
        assert store.conn.execute("SELECT active FROM owner_adapter_bindings").fetchone()[0] == 0
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
