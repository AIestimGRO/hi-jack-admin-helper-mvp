import tempfile
import unittest
import hashlib
from pathlib import Path
from zipfile import ZipFile
from ops_agent.jackclub.workflow import ReviewStore
from ops_agent.jackclub.excel import export_review,read_sheet
from ops_agent.jackclub.client import MiniAppClient
from test_jackclub import calc,ev,rules,C,C2
from ops_agent.jackclub.engine import Issue

class ReviewTests(unittest.TestCase):
    def test_workbook_and_review(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'review.xlsx'
            r=calc([ev('Энтри'),ev('Финишгейм',60)])
            export_review(r,p)
            h=hashlib.sha256(p.read_bytes()).hexdigest()
            self.assertEqual(list(read_sheet(p,'Импорт'))[1][1]['C'],'79990000001')
            self.assertEqual(len(list(read_sheet(p,'Рейтинг расчет'))),3)
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            self.assertEqual(db.submit(r,h),'awaiting_artem')
            with self.assertRaises(ValueError):
                db.decide('1',r.fingerprint(),h,456,True)
            self.assertEqual(db.decide('1',r.fingerprint(),h,123,True),'awaiting_owner')
            self.assertEqual(db.decide('1',r.fingerprint(),h,456,True),'approved')
            self.assertEqual(db.payload(r,h)['rows'][0]['Phone'],'79990000001')
            with self.assertRaises(ValueError):
                db.payload(r,'0'*64)
    def test_partial_workbook_lists_only_registered_players_and_explains_omissions(self):
        r=calc([
            ev('Энтри',1,c='',order='unlinked'),
            ev('Финишгейм',90,c='',order='unlinked'),
            ev('Энтри',2,c=C,order='unknown'),
            ev('Финишгейм',80,c=C,order='unknown'),
            ev('Энтри',3,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ],known=(C2,),source_issues=(Issue('unlinked_participant','unlinked','Owner confirmed',False),))
        self.assertTrue(r.publication_ready)
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'partial.xlsx'
            export_review(r,p)
            imported=list(read_sheet(p,'Импорт'))
            self.assertEqual(len(imported),2)
            self.assertEqual(imported[1][1]['C'],'7'+C2)
            self.assertEqual(imported[1][1]['D'],'3')
            check=str(list(read_sheet(p,'Проверка')))
            self.assertIn('ЧАСТИЧНЫЙ ИМПОРТ ДОСТУПЕН',check)
            self.assertIn('Частичная загрузка',check)
            self.assertIn('останутся в расчёте',check)


    def test_owner_approval_can_publish_only_registered_rows(self):
        r=calc([
            ev('Энтри',1,c=C,order='unknown'),
            ev('Финишгейм',90,c=C,order='unknown'),
            ev('Энтри',2,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ],known=(C2,))
        self.assertFalse(r.ready)
        self.assertTrue(r.publication_ready)
        with tempfile.TemporaryDirectory() as d:
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            h='a'*64
            self.assertEqual(db.submit_owner(r,h),'awaiting_owner_direct')
            self.assertEqual(db.decide_owner('1',r.fingerprint(),h,456,True),'approved_owner')
            payload=db.owner_payload(r,h)
            self.assertEqual([x['Phone'] for x in payload['rows']],['7'+C2])
            self.assertEqual([x['Место'] for x in payload['rows']],[2])
            self.assertEqual(payload['tournament_id'],'1')

    def test_blocked_export(self):
        r=calc([ev('Энтри')])
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'review.xlsx'
            export_review(r,p)
            rows=list(read_sheet(p,'Импорт'))
            self.assertIn('ЗАБЛОКИРОВАНО',rows[1][1]['A'])
            self.assertNotIn('ИГР Рейт',str(rows))
            with ZipFile(p) as z:
                self.assertIn(b'activeTab="2"',z.read('xl/workbook.xml'))
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            with self.assertRaises(ValueError):
                db.submit(r,'0'*64)
    def test_review_preview_deltas(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'review.xlsx'
            r=calc([ev('Энтри'),ev('Финишгейм',60)])
            export_review(r,p,preview={'delta':[{'user_id':123,'points_delta':-50,'knockouts_delta':1}]})
            self.assertIn({'A':'123','B':'-50','C':'1'},[x[1] for x in read_sheet(p,'Проверка')])
    def test_client_rejects_bad_host(self):
        with self.assertRaises(ValueError):
            MiniAppClient('http://club/api/ops/v1','a'*48,'club')
        with self.assertRaises(ValueError):
            MiniAppClient('https://other/api/ops/v1','a'*48,'club')

    def test_supervisor_preliminary_read_only(self):
        for reviewer in (456,789):
            with tempfile.TemporaryDirectory() as d:
                r=calc([ev('Энтри'),ev('Финишгейм',60)],rules(tables_confirmed_by=reviewer))
                db=ReviewStore(Path(d)/'review.sqlite',123,456,{789})
                h='a'*64
                fp=r.fingerprint()
                self.assertEqual(db.submit(r,h),'awaiting_artem')
                with self.assertRaises(ValueError):
                    db.decide('1',fp,h,456,True)
                with self.assertRaises(ValueError):
                    db.decide('1',fp,h,999,True,preliminary=True)
                self.assertEqual(db.decide('1',fp,h,reviewer,True,preliminary=True),'awaiting_owner')
                with self.assertRaises(ValueError):
                    db.decide('1',fp,h,789,True)
                self.assertEqual(db.decide('1',fp,h,456,True),'approved')
                self.assertEqual(db.approved_by(r,h),reviewer)
                with self.assertRaises(ValueError):
                    db.payload(r,h)

    def test_invalidate_approved_file_requires_both_reviews_again(self):
        with tempfile.TemporaryDirectory() as d:
            r=calc([ev('Энтри'),ev('Финишгейм',60)])
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            h='a'*64
            fp=r.fingerprint()
            db.submit(r,h)
            db.decide('1',fp,h,123,True)
            db.decide('1',fp,h,456,True)
            db.invalidate(1,456)
            with self.assertRaises(ValueError):
                db.approved_by(r,h)
            self.assertEqual(db.submit(r,'b'*64),'awaiting_artem')
            with self.assertRaises(ValueError):
                db.decide('1',fp,h,456,True)
            with self.assertRaises(ValueError):
                db.decide('1',fp,'b'*64,456,True)
            db.decide('1',fp,'b'*64,123,True)
            db.decide('1',fp,'b'*64,456,True)
            self.assertEqual(db.approved_by(r,'b'*64),123)

    def test_production_client_only_rating_endpoints(self):
        from unittest.mock import patch
        from ops_agent.jackclub.transport import RatingClient
        with patch.dict("os.environ",{"HJOPS_JACKCLUB_RATING_WRITE_ENABLED":"true"}):
            c=RatingClient("https://club/api/ops/v1","x"*64,"club")
            with self.assertRaises(ValueError):
                c.post("/stage/schedule/publish/",{})
            with self.assertRaises(ValueError):
                c.post("/users/1/",{})

    def test_report_latest_revision_and_privacy(self):
        import sqlite3
        import json
        from datetime import date
        from ops_agent.report_profiles import tournament_summary
        db=sqlite3.connect(":memory:")
        db.execute("CREATE TABLE jc_jobs(id INTEGER,kind TEXT,state TEXT,payload TEXT)")
        p={"tid":125,"start":"2026-12-02T16:00:00+03:00","title":"Test","top3":[{"place":1,"name":"Nickname +79990000001","points":100}],"preview_mode":"live"}
        db.execute("INSERT INTO jc_jobs VALUES(1,'rating','verified',?)",(json.dumps(p),))
        report=tournament_summary(db,date(2026,12,2))
        self.assertIn("Nickname",report)
        self.assertIn("100 очков",report)
        self.assertNotIn("79990000001",report)
        db.execute("INSERT INTO jc_jobs VALUES(2,'rating','tables',?)",(json.dumps(p),))
        self.assertNotIn("100 очков",tournament_summary(db,date(2026,12,2)))
