import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ops_agent.jackclub import resolution_dialogue as dialogue


OWNER=456


def issue(code,subject):
    return SimpleNamespace(blocking=True,code=code,subject=subject)


def test_multiple_missing_identity_issues_can_be_selected_and_recalculated_locally():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    p={"tid":132,"revision":3,"artifact":"artifact-132","file_hash":"hash-132"}
    report={"id":9,"state":"blocked"}
    doc={"artifact":"artifact-132","file_hash":"hash-132"}
    result=SimpleNamespace(issues=[
        issue("missing_card","ORDER-1001"),
        issue("unknown_player","79990001122"),
        issue("entry_count","79990002233"),
    ])
    preview={
        "players":8,"importable_players":6,"bank":7500,
        "remaining_issues":[{"code":"entry_count","blocking":True}],
        "publication_ready":False,
        "publication_blockers":[{"code":"entry_count","subject":"79990002233"}],
        "resolution_hash":"resolution-hash",
    }
    desk=SimpleNamespace(
        cfg=True,
        s=SimpleNamespace(owner_user_id=OWNER,sending_enabled=True),
        artem=201,
        db=db,
        store=SimpleNamespace(record_update=Mock(return_value=True)),
        queue=Mock(),
        get=Mock(return_value=("rating","blocked",p)),
        archive=Mock(),
        accept_report_resolution=Mock(return_value="rechecking"),
    )
    resolved=(None,report,p,doc,3)
    message={"chat":{"id":OWNER,"type":"private"},"from":{"id":OWNER,"is_bot":False}}

    with patch.object(dialogue.legacy,"authorized",return_value=True), \
         patch.object(dialogue.legacy,"candidate_reports",return_value=([resolved],False)), \
         patch.object(dialogue,"receipt",side_effect=[
             None,
             {"event_key":"jc:resolution:1:10"},
             {"event_key":"jc:resolution:1:11"},
         ]), \
         patch.object(dialogue,"archived",return_value=(result,{})), \
         patch.object(dialogue,"resolution",return_value=(preview,[])) as resolve:
        # A plain factual statement starts a useful dialogue instead of
        # sending the owner to create a Mini App profile or edit iiko.
        assert dialogue.handle(desk,10,message,OWNER,OWNER,"номер одного нет в базе")
        first=desk.queue.call_args.args[2]
        assert "Вопрос №1" in first and "Вопрос №2" in first
        assert "оба" in first
        assert "Профиль создавать не нужно" in first
        row=db.execute("SELECT * FROM jc_resolution_dialogue").fetchone()
        assert row["name"]==dialogue.UNLINKED_DRAFT
        assert json.loads(row["selections"])==[]

        # The owner can select several exact issue numbers in one reply.
        assert dialogue.handle(desk,11,message,OWNER,OWNER,"оба")
        row=db.execute("SELECT * FROM jc_resolution_dialogue").fetchone()
        selections=json.loads(row["selections"])
        assert selections==[
            {"kind":"unlinked_participant","issues":[1]},
            {"kind":"unlinked_participant","issues":[2]},
        ]
        preview_text=desk.queue.call_args.args[2]
        assert "вопросы №1, №2" in preview_text
        assert "импортируемых: 6" in preview_text
        assert "частичную загрузку" in preview_text
        assert "Публикация потребует отдельного подтверждения владельца" in preview_text

        # A second explicit confirmation applies only the local resolution.
        assert dialogue.handle(desk,12,message,OWNER,OWNER,"Пересчитай рейтинг")
        desk.accept_report_resolution.assert_called_once_with(
            9,3,selections,"resolution-hash",OWNER
        )
        assert db.execute("SELECT status FROM jc_resolution_dialogue").fetchone()[0]=="accepted"
        assert "Рейтинг не опубликован" in desk.queue.call_args.args[2]
        resolve.assert_called()


def test_unlinked_resolution_rejects_issue_numbers_outside_identity_blockers():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    p={"tid":132,"revision":3,"artifact":"artifact-132","file_hash":"hash-132"}
    result=SimpleNamespace(issues=[
        issue("missing_card","ORDER-1001"),
        issue("unknown_player","79990001122"),
        issue("entry_count","79990002233"),
    ])
    desk=SimpleNamespace(
        cfg=True,s=SimpleNamespace(owner_user_id=OWNER,sending_enabled=True),artem=201,
        db=db,store=SimpleNamespace(record_update=Mock(return_value=True)),queue=Mock(),
        get=Mock(return_value=("rating","blocked",p)),archive=Mock(),
        accept_report_resolution=Mock(),
    )
    resolved=(None,{"id":9,"state":"blocked"},p,{"artifact":"artifact-132","file_hash":"hash-132"},3)
    message={"chat":{"id":OWNER,"type":"private"},"from":{"id":OWNER,"is_bot":False}}
    with patch.object(dialogue.legacy,"authorized",return_value=True), \
         patch.object(dialogue.legacy,"candidate_reports",return_value=([resolved],False)), \
         patch.object(dialogue,"receipt",side_effect=[None,{"event_key":"jc:resolution:1:10"}]), \
         patch.object(dialogue,"archived",return_value=(result,{})):
        assert dialogue.handle(desk,10,message,OWNER,OWNER,"номер одного нет в базе")
        assert dialogue.handle(desk,11,message,OWNER,OWNER,"вопрос 3")
        assert "только вопросы об отсутствующей карте или профиле" in desk.queue.call_args.args[2]
        desk.accept_report_resolution.assert_not_called()

def test_unlinked_resolution_reports_stale_archive_without_crashing_or_mutating_rating():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    p={"tid":132,"revision":3,"artifact":"artifact-132","file_hash":"hash-132"}
    report={"id":9,"state":"blocked"}
    doc={"artifact":"artifact-132","file_hash":"hash-132"}
    desk=SimpleNamespace(
        cfg=True,
        s=SimpleNamespace(owner_user_id=OWNER,sending_enabled=True),
        artem=201,
        db=db,
        store=SimpleNamespace(record_update=Mock(return_value=True)),
        queue=Mock(),
        get=Mock(return_value=("rating","blocked",p)),
        archive=Mock(),
        accept_report_resolution=Mock(),
    )
    resolved=(None,report,p,doc,3)
    message={"chat":{"id":OWNER,"type":"private"},"from":{"id":OWNER,"is_bot":False}}
    with (
        patch.object(dialogue.legacy,"authorized",return_value=True),
        patch.object(dialogue.legacy,"candidate_reports",return_value=([resolved],False)),
        patch.object(dialogue,"receipt",return_value=None),
        patch.object(dialogue,"archived",side_effect=ValueError("stale archive")),
    ):
        assert dialogue.handle(desk,20,message,OWNER,OWNER,"номер одного нет в базе")
    assert "Рейтинг не изменён" in desk.queue.call_args.args[2]
    desk.accept_report_resolution.assert_not_called()

def test_explicit_tournament_number_selects_matching_blocked_report():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    p131={"tid":131,"revision":1,"artifact":"artifact-131","file_hash":"hash-131"}
    p132={"tid":132,"revision":3,"artifact":"artifact-132","file_hash":"hash-132"}
    report131={"id":8,"state":"blocked"}
    report132={"id":9,"state":"blocked"}
    doc131={"artifact":"artifact-131","file_hash":"hash-131"}
    doc132={"artifact":"artifact-132","file_hash":"hash-132"}
    result=SimpleNamespace(issues=[
        issue("missing_card","ORDER-132"),
        issue("unknown_player","79990001122"),
    ])
    desk=SimpleNamespace(
        cfg=True,s=SimpleNamespace(owner_user_id=OWNER,sending_enabled=True),artem=201,
        db=db,store=SimpleNamespace(record_update=Mock(return_value=True)),queue=Mock(),
        get=Mock(return_value=("rating","blocked",p132)),archive=Mock(),
        accept_report_resolution=Mock(),
    )
    reports=[
        (None,report131,p131,doc131,1),
        (None,report132,p132,doc132,3),
    ]
    message={"chat":{"id":OWNER,"type":"private"},"from":{"id":OWNER,"is_bot":False}}
    with (
        patch.object(dialogue.legacy,"authorized",return_value=True),
        patch.object(dialogue.legacy,"candidate_reports",return_value=(reports,False)),
        patch.object(dialogue,"receipt",return_value=None),
        patch.object(dialogue,"archived",return_value=(result,{})) as read_archive,
    ):
        assert dialogue.handle(desk,30,message,OWNER,OWNER,"турнир #132 номер одного нет в базе")
    read_archive.assert_called_once_with(desk.archive.return_value,"artifact-132","hash-132",132)
    assert "Турнир #132" in desk.queue.call_args.args[2]
