"""Disabled legacy Telegram technical contour is not a second deploy path."""
import pytest
from ops_agent.core import Settings, Store
from ops_agent.developer import DeveloperDesk, control
from ops_agent.releases import ReleaseDesk
from ops_agent.agent_tools import DomainTools, ToolBlocked
from ops_agent.owner_capabilities import catalog
from ops_agent.ui import owner_menu


def test_disabled_telegram_controls_keep_diagnostics_only(tmp_path,monkeypatch):
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","false")
    settings=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),
                      sending_enabled=True,database_path=tmp_path/"ops.sqlite")
    store=Store(settings.database_path)
    root=tmp_path/"dev"
    for folder in ("requests","results","control","install_results"):
        (root/folder).mkdir(parents=True)
    desk=DeveloperDesk(settings,store,root)
    def command(text,n=1):
        message={"from":{"id":101},"chat":{"id":101,"type":"private"},"text":text}
        return desk.command(text,n,message=message)
    assert "ChatGPT" in command("/dev перепиши программу")
    assert "отключена" in command("/dev_resume")
    assert "отключена" in command("/dev_rollback")
    assert "отключена" in command("/dev_publish 3")
    assert "отключена" in command("/dev_model")
    assert "отключены" in command("/dev_status")
    assert "не остановка" in command("/dev_stop",2)
    assert control(root)["action"]=="stop"
    assert command("/dev_stop",3)
    assert control(root)["epoch"]==1
    assert list((root/"requests").iterdir())==[]
    assert store.conn.execute("SELECT COUNT(*) FROM dev_requests").fetchone()[0]==0
    assert "выключена" in desk.approve_install(4,{})
    releases=ReleaseDesk(settings,store)
    assert "отключено" in releases.request(5)
    assert "выключены" in releases.decide("confirm",1)
    assert store.conn.execute("SELECT COUNT(*) FROM release_requests").fetchone()[0]==0
    with pytest.raises(ToolBlocked,match="ChatGPT"):
        DomainTools(settings,store).development_proposal({"specification":"technical request"},{"id":1})
    text=catalog(legacy_development=False,legacy_updates=False)
    assert "/dev_publish" not in text and "/dev_resume" not in text
    assert "/dev_status" in text and "/dev_stop" in text and "/health" in text
    labels=[b["text"] for r in owner_menu(updates_enabled=False)["keyboard"] for b in r]
    assert "🔄 Обновления" not in labels and "🩺 Состояние" in labels
    store.conn.close()
