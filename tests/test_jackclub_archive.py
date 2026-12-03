import tempfile,unittest
from ops_agent.jackclub.archive import Archive
from ops_agent.jackclub.transport import StageClient
from test_jackclub import calc,ev,C,C2

class ArchiveTests(unittest.TestCase):
    def test_roundtrip(self):
        rows=[ev('Энтри'),ev('Финишгейм',60)];result=calc(rows)
        with tempfile.TemporaryDirectory() as d:
            archive=Archive(d)
            key,fh=archive.save(result,{"source":"test"},rows,[C,C2])
            restored,data=archive.load(key)
            self.assertEqual(restored.fingerprint(),key)
            self.assertEqual(fh,archive.file_hash(key))
            self.assertEqual(data["source"],{"source":"test"})
    def test_stage_not_implicitly_enabled(self):
        from unittest.mock import patch
        with patch.dict("os.environ",{"HJOPS_JACKCLUB_STAGE_WRITE_ENABLED":"false"}):
            with self.assertRaises(ValueError): StageClient("https://club/api/ops/v1","x"*48,"club")
