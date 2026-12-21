from unittest.mock import Mock, patch
from unittest import TestCase
import test_owner_core
from ops_agent.owner_core import CoreRejected

class Operations(TestCase):
    setUp=test_owner_core.OwnerCoreTests.setUp
    def test_exact_lookup_and_ambiguity(self):
        reader=Mock()
        reader.pages.return_value=[dict(id=10,nickname="Nick",phone="79990000001",is_active=True,secret="hidden")]
        with patch("ops_agent.agent_tools.DomainTools.read_client",return_value=reader):
            with self.assertRaises(CoreRejected):
                self.core.owner_lookup("fixture-staff","player","Nick",0)
            reader.pages.assert_not_called()
            for query in ("Nick","9990000001","+79990000001"):
                result=self.core.owner_lookup("fixture-a","player",query,0)
                self.assertEqual(result["matches"][0]["id"],10)
                self.assertNotIn("hidden",str(result))
            reader.pages.return_value*=2
            self.assertEqual(len(self.core.owner_lookup("fixture-a","player","Nick",0)["matches"]),2)
            with self.assertRaises(CoreRejected):
                self.core.owner_lookup("fixture-a","player","",0)

    def test_order_and_window(self):
        reader=Mock()
        reader.get.side_effect=[{"item":{"id":51,"started_at":"2026-01-03T19:00:00+03:00"}},
            {"tournament_id":51,"start":"2026-01-03T16:00:00+03:00","end":"2026-01-04T04:00:00+03:00",
            "fetched_at":"2026-01-04T10:00:00+03:00","items":[dict(order="reference",order_number="5739",time=t,dish="entry",quantity=1,source_id=t) for t in ("2026-01-03T17:00:00","2026-01-04T05:00:00")]}]
        with patch("ops_agent.agent_tools.DomainTools.read_client",return_value=reader):
            result=self.core.owner_lookup("fixture-a","order","5739",51)
            self.assertEqual(reader.get.call_args.args[1]["include_order_number"],"1")
            self.assertEqual(len(result["items"]),1)
            self.assertFalse(result["finality_verified"])
            self.assertEqual(result["items"][0]["order"],"reference")

    def test_roster(self):
        reader=Mock()
        reader.pages.side_effect=lambda p: [dict(id=4,user_id=3,status="WAITLIST",tournament_id=51)] if "participants" in p else [dict(id=3,nickname="Guest",phone="79990000001")]
        with patch("ops_agent.agent_tools.DomainTools.read_client",return_value=reader):
            result=self.core.owner_lookup("fixture-a","roster","",51)
            self.assertEqual(result["items"][0]["nickname"],"Guest")
            self.assertNotIn("79990000001",str(result))

    def test_scope_and_confirm(self):
        writer=Mock()
        with patch("ops_agent.jackclub.transport.schedule_writer",return_value=writer),patch.dict("os.environ",{"HJOPS_OWNER_TOURNAMENT_MANAGE":"true"}):
            req='{"action":"edit","tournament_id":51,"changes":{"title":"Night"}}'
            with self.assertRaises(CoreRejected):
                self.core.owner_schedule("fixture-staff",req)
            with self.assertRaises(CoreRejected):
                self.core.owner_schedule("fixture-a",req,"bad","request-identifier-0001")
            writer.post.assert_not_called()
            writer.post.return_value={"preview_hash":"a"*64,"draft":{"title":"Night"}}
            self.assertEqual(self.core.owner_schedule("fixture-a",req)["preview_hash"],"a"*64)
            self.assertEqual(writer.post.call_args.args[0],"/schedule/manage/preview/")
            writer.post.return_value={"verified":True}
            for _ in range(2):
                self.assertTrue(self.core.owner_schedule("fixture-a",req,"a"*64,"request-identifier-0001")["verified"])
            self.assertEqual(writer.post.call_args_list[-1],writer.post.call_args_list[-2])
            self.assertEqual(writer.post.call_args.args[0],"/schedule/manage/apply/")

    def test_writer_flags_never_claim_publication(self):
        from ops_agent.owner_operations import readiness
        with patch.dict("os.environ",{"HJOPS_JACKCLUB_RATING_WRITE_ENABLED":"false"}):
            self.assertFalse(readiness(["rating:publish"])["rating_writer_configured"])
        with patch("ops_agent.jackclub.transport.rating_writer",return_value=Mock()):
            self.assertFalse(readiness([])["rating_writer_configured"])
            self.assertTrue(readiness(["rating:publish"])["rating_writer_configured"])
            self.assertFalse(readiness(["rating:publish"])["remote_write_verified"])

    def test_revocation_during_lookup(self):
        reader=Mock()
        def revoke(path):
            with self.db:
                self.db.execute("UPDATE owner_adapter_bindings SET active=0")
            return []
        reader.pages.side_effect=revoke
        with patch("ops_agent.agent_tools.DomainTools.read_client",return_value=reader):
            with self.assertRaises(CoreRejected):
                self.core.owner_lookup("fixture-a","player","Guest",0)
