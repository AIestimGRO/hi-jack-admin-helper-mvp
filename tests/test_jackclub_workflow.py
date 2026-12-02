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
            self.assertIn('ЗАБЛОКИРОВАНО',list(read_sheet(p,'Импорт'))[1][1]['A'])
            db=ReviewStore(Path(d)/'review.sqlite',123,456)
            with self.assertRaises(ValueError): db.submit(r,'0'*64)
    def test_client_rejects_bad_host(self):
        with self.assertRaises(ValueError): MiniAppClient('http://club/api/ops/v1','a'*48,'club')
        with self.assertRaises(ValueError): MiniAppClient('https://other/api/ops/v1','a'*48,'club')
