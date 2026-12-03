from ops_agent.bot import deliver_pending, telegram_failure, TelegramError
from ops_agent.core import Settings, Store


def setup(tmp_path):
    settings = Settings(owner_user_id=101, operations_chat_ids=frozenset({-1001}),
                        strategy_chat_ids=frozenset(), database_path=tmp_path / "ops.sqlite",
                        sending_enabled=True)
    return settings, Store(settings.database_path)


class API:
    def __init__(self, error):
        self.error = error
        self.calls = []

    def call(self, method, payload):
        self.calls.append(payload)
        if payload["chat_id"] == -1001:
            raise self.error
        return {"message_id": 88}


def test_deleted_reply_does_not_block_owner(tmp_path):
    settings, store = setup(tmp_path)
    store.queue("dialogue:media:1", -1001, "image answer", reply_to=311)
    store.queue("owner-response:2", 101, "shift")
    api = API(telegram_failure({"error_code": 400, "description": "Bad Request: message to be replied not found"}))
    assert deliver_pending(api, settings, store) == 1
    row = store.conn.execute("SELECT terminal,category FROM delivery_failures").fetchone()
    assert tuple(row) == (1, "missing_reply")
    assert store.conn.execute("SELECT sent_at FROM outgoing WHERE id=1").fetchone()[0] is None
    assert deliver_pending(api, settings, store) == 0
    assert len(api.calls) == 2


def test_transport_failure_does_not_block_owner(tmp_path):
    settings, store = setup(tmp_path)
    store.queue("dialogue:1", -1001, "answer", reply_to=1)
    store.queue("owner-response:2", 101, "shift")
    api = API(TelegramError("timeout"))
    assert deliver_pending(api, settings, store) == 1
    assert deliver_pending(api, settings, store) == 0
    assert len(api.calls) == 2


def test_rate_limit_persists_across_calls(tmp_path):
    settings, store = setup(tmp_path)
    store.queue("dialogue:1", -1001, "answer", reply_to=1)
    store.queue("owner-response:2", 101, "shift")
    api = API(telegram_failure({"error_code":429,"parameters":{"retry_after":60}}))
    assert deliver_pending(api, settings, store) == 0
    assert deliver_pending(api, settings, store) == 0
    assert len(api.calls) == 1


def test_jackclub_failed_message_uses_same_retry_queue(tmp_path, monkeypatch):
    settings, store = setup(tmp_path)
    monkeypatch.setattr("ops_agent.bot.jc_outgoing_allowed", lambda *args: True)
    store.queue("jc:notice:1", -1001, "review")
    store.queue("owner-response:2", 101, "shift")
    api = API(TelegramError("timeout"))
    assert deliver_pending(api, settings, store) == 1
    assert deliver_pending(api, settings, store) == 0
    assert len(api.calls) == 2


def test_jackclub_document_rate_limit_preserves_cooldown(tmp_path, monkeypatch):
    settings, store = setup(tmp_path)
    monkeypatch.setattr("ops_agent.bot.jc_outgoing_allowed", lambda *args: True)
    monkeypatch.setattr("ops_agent.bot.document_attachment", lambda *args: tmp_path / "fake.xlsx")
    store.queue("jc:doc:1:1:101", 101, "review")
    store.queue("owner-response:2", 101, "shift")
    api = API(None)
    def send_document(*args):
        api.calls.append("document")
        raise telegram_failure({"error_code":429,"parameters":{"retry_after":60}})
    api.send_review_document = send_document
    assert deliver_pending(api, settings, store) == 0
    assert deliver_pending(api, settings, store) == 0
    assert api.calls == ["document"]
