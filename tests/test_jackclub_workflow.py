import tempfile,unittest,hashlib
from pathlib import Path
from zipfile import ZipFile
from ops_agent.jackclub.workflow import ReviewStore
from ops_agent.jackclub.excel import export_review,read_sheet
from ops_agent.jackclub.client import MiniAppClient
from test_jackclub import calc,ev,rules

class ReviewTests(unittest.TestCase):
    def test_workbook_and_review(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'review.xlsx';r=calc([ev('Энтри'),ev('Финишгейм',60)]);export_review(r,p)
            h=hashlib.sha256(p.read_bytes()).hexdigest()
            self.assertEqual(list(read_sheet(p,'Импорт'))[1][1]['C'],'79990000001')
            self.assertEqual(len(list(read_sheet(p,'Рейтинг расчет'))),3)
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            self.assertEqual(db.submit(r,h),'awaiting_artem')
            with self.assertRaises(ValueError): db.decide('1',r.fingerprint(),h,456,True)
            self.assertEqual(db.decide('1',r.fingerprint(),h,123,True),'awaiting_owner')
            self.assertEqual(db.decide('1',r.fingerprint(),h,456,True),'approved')
            self.assertEqual(db.payload(r,h)['rows'][0]['Phone'],'79990000001')
            with self.assertRaises(ValueError): db.payload(r,'0'*64)
    def test_blocked_export(self):
        r=calc([ev('Энтри')])
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'review.xlsx';export_review(r,p)
            rows=list(read_sheet(p,'Импорт'))
            self.assertIn('ЗАБЛОКИРОВАНО',rows[1][1]['A'])
            self.assertNotIn('ИГР Рейт',str(rows))
            with ZipFile(p) as z: self.assertIn(b'activeTab="2"',z.read('xl/workbook.xml'))
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            with self.assertRaises(ValueError): db.submit(r,'0'*64)
    def test_review_preview_deltas(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'review.xlsx';r=calc([ev('Энтри'),ev('Финишгейм',60)])
            export_review(r,p,preview={'delta':[{'user_id':123,'points_delta':-50,'knockouts_delta':1}]})
            self.assertIn({'A':'123','B':'-50','C':'1'},[x[1] for x in read_sheet(p,'Проверка')])
    def test_client_rejects_bad_host(self):
        with self.assertRaises(ValueError): MiniAppClient('http://club/api/ops/v1','a'*48,'club')
        with self.assertRaises(ValueError): MiniAppClient('https://other/api/ops/v1','a'*48,'club')

    def test_supervisor_preliminary_read_only(self):
        for reviewer in (456,789):
            with tempfile.TemporaryDirectory() as d:
                r=calc([ev('Энтри'),ev('Финишгейм',60)],rules(tables_confirmed_by=reviewer))
                db=ReviewStore(Path(d)/'review.sqlite',123,456,{789})
                h='a'*64;fp=r.fingerprint()
                self.assertEqual(db.submit(r,h),'awaiting_artem')
                with self.assertRaises(ValueError): db.decide('1',fp,h,456,True)
                with self.assertRaises(ValueError): db.decide('1',fp,h,999,True,preliminary=True)
                self.assertEqual(db.decide('1',fp,h,reviewer,True,preliminary=True),'awaiting_owner')
                with self.assertRaises(ValueError): db.decide('1',fp,h,789,True)
                self.assertEqual(db.decide('1',fp,h,456,True),'approved')
                self.assertEqual(db.approved_by(r,h),reviewer)
                with self.assertRaises(ValueError): db.payload(r,h)
