import unittest
from datetime import datetime
from ops_agent.jackclub.desk import schedule_items,mechanics,config
from ops_agent.jackclub.engine import MSK

class DeskTests(unittest.TestCase):
    def test_explicit_schedule(self):
        items=schedule_items("2026-12-05 — PLO4\n2026-12-04 — Авангард",now=datetime(2026,12,2,tzinfo=MSK))
        self.assertEqual(items[0].title,"Авангард")
    def test_unknown_date_not_guessed(self):
        with self.assertRaises(ValueError):
            schedule_items("пятница — PLO4",now=datetime(2026,12,2,tzinfo=MSK))
    def test_mechanics_from_description(self):
        x=mechanics("Bounty Evolution","Двойные очки за баунти, +20% к рейтингу")
        self.assertEqual(x,{"knockout_mode":"ko","bounty_multiplier":2,"rating_multiplier":"1.2"})
    def test_avangard_counts_ko_without_bounty_points(self):
        x=mechanics("AVANGARD!", "классический Texas Holdem\nбез bounty и карточек действий\nочки рейтинга + 20%")
        self.assertEqual(x,{"knockout_mode":"ko","bounty_multiplier":0,"rating_multiplier":"1.2"})
        self.assertEqual(mechanics("Classic", "рейтинг +20%"), {"knockout_mode":"bounty","bounty_multiplier":1,"rating_multiplier":"1.2"})

    def test_off_by_default(self):
        from unittest.mock import patch
        with patch.dict("os.environ",{"HJOPS_JACKCLUB_ENABLED":"false"}):
            self.assertIsNone(config(None))

    def test_supervisor_and_stale_table_buttons(self):
        import sqlite3
        import json
        from types import SimpleNamespace
        from unittest.mock import Mock
        from ops_agent.jackclub.desk import ClubDesk
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE outgoing(target_chat_id INTEGER,sent_message_id INTEGER,reply_markup_json TEXT,event_key TEXT)")
        markup=json.dumps({"inline_keyboard":[[{"callback_data":"jc:t2:1"}]]})
        db.execute("INSERT INTO outgoing VALUES(?,?,?,?)",(-100,9,markup,"jc:tables:1:0"))
        desk=ClubDesk.__new__(ClubDesk)
        desk.cfg=True
        desk.s=SimpleNamespace(sending_enabled=True,owner_user_id=456)
        desk.staff=-100
        desk.artem=123
        desk.approvers={456,789}
        desk.reviewers={123,456,789}
        desk.db=db
        desk.store=Mock()
        desk.store.record_update.return_value=True
        desk.get=Mock(return_value=("rating","tables",{"revision":0}))
        desk.prepare_rating=Mock()
        def click(actor):
            desk.callback(actor,{"data":"jc:t2:1","from":{"id":actor},"message":{"chat":{"id":-100,"type":"supergroup"},"message_id":9}})
        click(999)
        desk.prepare_rating.assert_not_called()
        for actor in (456,789):
            click(actor)
            desk.prepare_rating.assert_called_once_with(1,{"revision":0},actor,2)
            desk.prepare_rating.reset_mock()
        desk.get.return_value=("rating","tables",{"revision":1})
        click(789)
        desk.prepare_rating.assert_not_called()

    def test_duplicate_rating_returns_existing(self):
        import sqlite3
        import json
        from unittest.mock import Mock,patch
        from ops_agent.jackclub.desk import ClubDesk
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
        start=datetime(2026,12,2,16,tzinfo=MSK)
        end=datetime(2026,12,3,4,tzinfo=MSK)
        db.execute("INSERT INTO jc_jobs VALUES(1,'rating','tables',?)",(json.dumps({"tid":125,"start":start.isoformat(),"end":end.isoformat()}),))
        desk=ClubDesk.__new__(ClubDesk)
        desk.db=db
        desk.create=Mock()
        desk.ask_tables=Mock()
        read=Mock()
        read.get.return_value={"item":{"status":"INACTIVE","title":"Test"}}
        with patch("ops_agent.jackclub.desk.clients",return_value=(read,None)):
            self.assertEqual(desk.begin_rating(125,start,end,456),1)
        desk.create.assert_not_called()
        desk.ask_tables.assert_not_called()

    def test_existing_rating_status_is_returned(self):
        import sqlite3
        import json
        from unittest.mock import patch
        from ops_agent.jackclub.desk import ClubDesk
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
        start=datetime(2026,12,2,16,tzinfo=MSK)
        db.execute("INSERT INTO jc_jobs VALUES(2,'rating','tables',?)",(json.dumps({"tid":125,"start":start.isoformat(),"title":"HONOR & MORE!"}),))
        desk=ClubDesk.__new__(ClubDesk)
        desk.db=db
        with patch("ops_agent.jackclub.desk.clients",side_effect=AssertionError("no second API call")):
            out=desk.request_rating("/jc_rating 125",456)
        self.assertIn("задача #2",out)
        self.assertIn("Ожидаю",out)
        self.assertIn("/jc_repost 125",out)


    def test_finish_rating_uses_archive_hash_and_sends_owner_approval(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        from ops_agent.jackclub.desk import ClubDesk
        desk=ClubDesk.__new__(ClubDesk)
        desk.s=SimpleNamespace(owner_user_id=456)
        desk.artem=123
        desk.approvers={456}
        desk.archive=Mock()
        desk.archive.return_value.file_hash.return_value="hash"
        desk.reviews=Mock()
        desk.save=Mock()
        desk.doc=Mock()
        p={"file_hash":"hash","artifact":"test-artifact","preview_mode":"live","preview":{"ok":True},
           "open_rows":0,"title":"Synthetic","tid":125,"revision":3}
        result=SimpleNamespace(issues=[],players=[],bank=5000,ready=True,publication_ready=True,importable_players=(),omitted_players=())
        desk.finish_rating(1,p,456,result)
        desk.reviews.return_value.submit_owner.assert_called_once_with(result,"hash")
        desk.save.assert_called_once_with(1,"owner",p,456)
        self.assertEqual([call.args[2] for call in desk.doc.call_args_list],[456,123])
        self.assertEqual(desk.doc.call_args_list[0].args[4][0][1],"jc:owner:1")
        self.assertEqual(desk.doc.call_args_list[1].args[4],[])
        self.assertTrue(desk.doc.call_args_list[1].kwargs["informational"])
        self.assertEqual(p["approval_policy"],"owner_only")
        desk.archive.return_value.file_hash.return_value="changed"
        with self.assertRaises(ValueError):
            desk.finish_rating(1,p,456,result)


    def test_finish_rating_offers_partial_upload_when_only_identity_is_missing(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        from ops_agent.jackclub.desk import ClubDesk
        from test_jackclub import calc,ev,C,C2
        from ops_agent.jackclub.engine import Issue

        result=calc([
            ev('Энтри',1,c='',order='unlinked'),
            ev('Финишгейм',90,c='',order='unlinked'),
            ev('Энтри',2,c=C,order='unknown'),
            ev('Финишгейм',80,c=C,order='unknown'),
            ev('Энтри',3,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ],known=(C2,),source_issues=(Issue('unlinked_participant','unlinked','Owner confirmed',False),))
        self.assertTrue(result.publication_ready)
        desk=ClubDesk.__new__(ClubDesk)
        desk.s=SimpleNamespace(owner_user_id=456)
        desk.artem=123
        desk.approvers={456}
        desk.archive=Mock()
        desk.archive.return_value.file_hash.return_value="hash"
        desk.reviews=Mock()
        desk.save=Mock()
        desk.doc=Mock()
        desk.queue=Mock()
        p={"file_hash":"hash","artifact":"test-artifact","preview_mode":"live","preview":{"ok":True},
           "open_rows":0,"title":"Synthetic","tid":125,"revision":3}
        desk.finish_rating(1,p,456,result)
        owner_call=desk.doc.call_args_list[0]
        self.assertEqual(owner_call.args[2],456)
        self.assertEqual(owner_call.args[4][0][0],"Утвердить частичную загрузку")
        self.assertIn("1 игроков получат рейтинг",owner_call.args[3])
        self.assertIn("останутся в общем расчёте, банке и местах",owner_call.args[3])
        desk.reviews.return_value.submit_owner.assert_called_once_with(result,"hash")
        desk.save.assert_called_once_with(1,"owner",p,456)

    def test_partial_preview_validation_preserves_original_place_and_omits_unknown_player(self):
        from test_jackclub import calc,ev,C,C2
        from ops_agent.jackclub.engine import Issue
        from ops_agent.jackclub.finish_order import verify_preview_result,FinishOrderError

        result=calc([
            ev('Энтри',1,c='',order='unlinked'),
            ev('Финишгейм',90,c='',order='unlinked'),
            ev('Энтри',2,c=C,order='unknown'),
            ev('Финишгейм',80,c=C,order='unknown'),
            ev('Энтри',3,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ],known=(C2,),source_issues=(Issue('unlinked_participant','unlinked','Owner confirmed',False),))
        player=result.importable_players[0]
        users=[{"id":42,"phone":"7"+C2,"is_active":True}]
        preview={"rows":[{"user_id":42,"points":player.rating,"knockouts":player.kills,"place":player.place}]}
        verify_preview_result(preview,result,users)
        wrong={"rows":[{"user_id":42,"points":player.rating,"knockouts":player.kills,"place":1}]}
        with self.assertRaises(FinishOrderError):
            verify_preview_result(wrong,result,users)

    def test_auto_rating_uses_previous_moscow_calendar_day_only(self):
        import sqlite3
        from types import SimpleNamespace
        from unittest.mock import Mock,patch
        from ops_agent.jackclub.desk import ClubDesk
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE jc_jobs(kind TEXT,payload TEXT)")
        desk=ClubDesk.__new__(ClubDesk)
        desk.db=db
        desk.cfg=True
        desk.s=SimpleNamespace(sending_enabled=True)
        desk.next_tick=0
        desk.begin_rating=Mock()
        now=datetime(2026,12,7,9,56,tzinfo=MSK)
        tournaments=[{"id":127,"started_at":datetime(2026,12,5,19,tzinfo=MSK),"status":"INACTIVE"},
                     {"id":129,"started_at":datetime(2026,12,7,19,10,tzinfo=MSK),"status":"IN_QUEUE"}]
        with patch.dict("os.environ",{"HJOPS_JACKCLUB_AUTO_RATING":"true"}), \
             patch("ops_agent.jackclub.desk.datetime") as clock, \
             patch("ops_agent.jackclub.desk.clients",return_value=(object(),None)), \
             patch("ops_agent.jackclub.desk.history",return_value=tournaments):
            clock.now.return_value=now
            desk.tick()
            desk.begin_rating.assert_not_called()
            tournaments.append({"id":128,"started_at":datetime(2026,12,6,19,tzinfo=MSK),"status":"INACTIVE"})
            desk.next_tick=0
            desk.tick()
            desk.begin_rating.assert_called_once_with(128,datetime(2026,12,6,16,tzinfo=MSK),datetime(2026,12,7,4,tzinfo=MSK),0)


    def test_blocked_identity_report_explains_owner_unlinked_resolution(self):
        from unittest.mock import Mock
        from types import SimpleNamespace
        from ops_agent.jackclub.desk import ClubDesk

        desk=ClubDesk.__new__(ClubDesk)
        desk.s=SimpleNamespace(owner_user_id=456)
        desk.artem=123
        desk.approvers={456,789}
        desk.staff=-100
        desk.archive=Mock()
        desk.archive.return_value.file_hash.return_value="hash"
        desk.reviews=Mock()
        desk.save=Mock()
        desk.doc=Mock()
        desk.queue=Mock()
        p={"file_hash":"hash","artifact":"test-artifact","preview_mode":"live",
           "open_rows":0,"title":"Synthetic","tid":132,"revision":3}
        result=SimpleNamespace(
            issues=[SimpleNamespace(blocking=True,code="missing_card"),
                    SimpleNamespace(blocking=True,code="unknown_player")],
            players=[],bank=5000,ready=False,publication_ready=False,
            publication_blockers=(SimpleNamespace(code="finish_count"),),importable_players=(),
        )

        desk.finish_rating(9,p,456,result)
        texts={call.args[2]:call.args[3] for call in desk.doc.call_args_list}
        self.assertIn("частичной загрузке",texts[456])
        self.assertIn("Сначала нужно устранить остальные блокирующие ошибки",texts[456])
        self.assertIn("Создавать профиль не требуется",texts[456])
        self.assertNotIn("частичной загрузке",texts[789])
        self.assertNotIn("частичной загрузке",texts[123])
        self.assertIn("Импорт пока не готов",texts[456])
