"""Cross-branch acceptance with a real OwnerCore, an ASGI server and two temporary SQLite databases."""
import copy
import http.client
from email.message import Message
from types import SimpleNamespace

import pytest

from ops_agent import owner_quiz
from ops_agent.owner_core import CoreRejected
import test_owner_quiz as control
api = pytest.importorskip("test_quiz_publish_api", reason="Run together with the paired JACKSIDE release", exc_type=ModuleNotFoundError)

owner_session = control.owner
_live_adapter = owner_quiz._post


def test_owner_through_jackside_into_native_lobby(request, monkeypatch):
    core, substitutions, _ = request.getfixturevalue("owner_session")
    control.confirm(core, "quiz", "synthetic-owner-session")
    endpoint = api.PublisherHTTP()
    try:
        endpoint.setUp()
        site = "quiz.hijackpoker.ru"
        monkeypatch.setenv("HJC_QUIZ_API_HOST", site)
        monkeypatch.setenv("HJOPS_OWNER_QUIZ_TOKEN", endpoint.auth["Authorization"][7:])
        requests = []
        lose_response_once = [True]

        class LocalConnection:
            def __init__(self, host, timeout):
                assert host == site and 0 < timeout < 10

            def request(self, method, path, body, headers):
                assert method == "POST" and path in {api.ROOT + "preview", api.ROOT + "publish", api.ROOT + "verify"}
                requests.append(path)
                self.res = endpoint.client.post("https://" + site + path, content=body, headers=headers)
                assert self.res.status_code == 200, self.res.text
                if path.endswith("/publish") and lose_response_once:
                    lose_response_once.pop()
                    raise TimeoutError("simulated lost reply after commit")

            def getresponse(self):
                headers = Message()
                headers["Content-Type"] = self.res.headers["content-type"]
                return SimpleNamespace(status=self.res.status_code, headers=headers,
                                       read=lambda size: self.res.content[:size])

            def close(self):
                pass

        # Substitute only the transport. All parsing, authorization and storage run unchanged.
        monkeypatch.setattr(owner_quiz, "_post", _live_adapter)
        monkeypatch.setattr(owner_quiz, "http", SimpleNamespace(client=SimpleNamespace(
            HTTPSConnection=LocalConnection, HTTPException=http.client.HTTPException)))
        payload = endpoint.payload
        view = core.preview_quiz("token", control.PRE, payload)
        assert endpoint.count() == 0 and view["payload"] == payload
        assert view["terms"]["rates"]["jackside_correct"] >= 0
        wrong = copy.deepcopy(payload)
        wrong["final"]["correct"] = (wrong["final"]["correct"] + 1) % 4
        with pytest.raises(CoreRejected):
            core.publish_quiz("token", control.REQ, control.PRE, wrong, view["sha256"])
        assert endpoint.count() == 0
        args = ("token", control.REQ, control.PRE, payload, view["sha256"])
        with pytest.raises(CoreRejected, match="quiz_status_unknown_retry_same_request"):
            core.publish_quiz(*args)
        assert endpoint.count() == 1
        receipt = core.publish_quiz(*args)
        assert receipt["created"] is False and receipt["status"] == "scheduled"
        assert core.publish_quiz(*args) == receipt and endpoint.count() == 1
        assert requests == [api.ROOT + name for name in ("preview", "publish", "publish", "verify")]
        assert substitutions == []
        lobby = endpoint.client.post("/api/miniapp-bridge/v3/play", json={
            "action": "lobby", "principal": endpoint.principal},
            headers={"Authorization": "Bearer " + "n"*42})
        assert lobby.status_code == 200, lobby.text
        item = lobby.json()["issue"]
        assert item["id"] == receipt["issue_id"] and item["campaign"] == receipt["campaign"]
        assert item["main_question_count"] == 4 and payload["final"]["text"] not in lobby.text
    finally:
        endpoint.doCleanups()
