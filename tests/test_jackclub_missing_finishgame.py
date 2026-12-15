"""Synthetic missing Finishgame regressions; no network, real players or writes."""
from dataclasses import asdict,replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import unittest
from ops_agent.jackclub.engine import Event, Rules, Issue, calculate, import_rows, digest
from ops_agent.jackclub.corrections import apply_corrections

class MissingFinishgameTests(unittest.TestCase):
    def setUp(self):
        self.start=datetime(2020,1,1,10,tzinfo=timezone.utc)
        self.end=self.start+timedelta(hours=5)
        self.cards=["0000000001","0000000002","0000000003"]
        def ev(c,dish,h,sid):
            return Event("order-"+c,dish,self.start+timedelta(hours=h),D(1),c,"Synthetic","",sid)
        a,b,c=self.cards
        self.events=[ev(a,"Энтри",0,"a-entry"),ev(a,"РеЭнтри",1,"a-re"),
                     ev(b,"Энтри",0,"b-entry"),ev(b,"Финишгейм",3,"b-finish"),
                     ev(c,"Энтри",0,"c-entry"),ev(c,"Финишгейм",2,"c-finish")]
        self.rules=Rules("synthetic","Synthetic","Synthetic","1","fixture",2,1,"bounty",
                         bank_base=5000,prize_places=10)
        self.patch={"kind":"missing_finishgame","target":a,"actor":1,"reason":"synthetic owner decision",
                    "fields":{"events_hash":digest([asdict(e) for e in self.events]),"source_ids":["a-entry","a-re"],"anchor":b,
                              "anchor_finish_id":"b-finish","mode":"finish_after"}}
    def calc(self,events=None,patch=None,extra=(),cards=None):
        events=self.events if events is None else events
        patch=self.patch if patch is None else patch
        view,notes=apply_corrections(events,[patch],self.start,self.end)
        return calculate(view,self.rules,self.start,self.end,self.cards if cards is None else cards,
                         source_issues=[*notes,*extra],corrections=[patch])
    def test_winner_bank_and_raw_unchanged(self):
        old=calculate(self.events,self.rules,self.start,self.end,self.cards)
        frozen=tuple(self.events)
        new=self.calc()
        self.assertFalse(old.ready)
        self.assertTrue(new.ready)
        self.assertEqual(new.bank,old.bank+200)
        self.assertEqual(new.source_hash,old.source_hash)
        self.assertEqual(tuple(self.events),frozen)
        self.assertEqual([x.card for x in new.players],self.cards)
        self.assertIsNone(new.players[0].finish)
        self.assertEqual(new.players[0].place,1)
        self.assertEqual(len(import_rows(new)),3)
        self.assertEqual(self.calc().fingerprint(),new.fingerprint())
        for player in new.players:
            prior=next(x for x in old.players if x.card==player.card)
            self.assertEqual((player.quantities,player.kills,player.finish),
                             (prior.quantities,prior.kills,prior.finish))
    def test_middle_slot(self):
        patch={**self.patch,"fields":{**self.patch["fields"],"mode":"rank_after"}}
        self.assertEqual([x.card for x in self.calc(patch=patch).players],
                         [self.cards[1],self.cards[0],self.cards[2]])
    def test_late_real_finish_rejected(self):
        real=replace(self.events[0],dish="Финишгейм",time=self.start+timedelta(hours=4),source_id="a-finish")
        with self.assertRaises(ValueError):
            self.calc(events=[*self.events,real])
    def test_stale_rows_or_anchor_rejected(self):
        for field,value in (("source_ids",["a-entry"]),("anchor_finish_id","changed")):
            with self.subTest(field=field),self.assertRaises(ValueError):
                self.calc(patch={**self.patch,"fields":{**self.patch["fields"],field:value}})
    def test_duplicate_overlay_rejected(self):
        with self.assertRaises(ValueError):
            apply_corrections(self.events,[self.patch,self.patch],self.start,self.end)
    def test_other_blocker_or_unregistered_rejected(self):
        with self.assertRaises(ValueError):
            self.calc(extra=[Issue("open_order","synthetic","blocked")])
        with self.assertRaises(ValueError):
            self.calc(cards=self.cards[1:])
    def test_forged_note_without_correction_cannot_unblock(self):
        result=calculate(self.events,self.rules,self.start,self.end,self.cards,
                         source_issues=[Issue("manual_missing_finishgame",self.cards[0],"synthetic",False)])
        self.assertFalse(result.publication_ready)

    def test_archived_proposal_and_replay(self):
        import tempfile
        from ops_agent.jackclub.archive import Archive
        from ops_agent.jackclub.finish_order import propose, FinishOrderError
        old=calculate(self.events,self.rules,self.start,self.end,self.cards)
        users=[{"id":i+1,"phone":c,"is_active":True,"nickname":"synthetic"+str(i+1)}
               for i,c in enumerate(self.cards)]
        with tempfile.TemporaryDirectory() as root:
            archive=Archive(root)
            artifact,fh=archive.save(old,{"items":[]},self.events,self.cards)
            payload={"artifact":artifact,"file_hash":fh,"tid":"synthetic","corrections":[],
                     "source_events_hash":old.source_hash}
            _,candidate,patches=propose(archive,payload,users,"id:1","id:2",1)
            self.assertEqual(candidate.players[0].place,1)
            self.assertIsNone(candidate.players[0].finish)
            adjusted,notes=apply_corrections(self.events,patches,self.start,self.end)
            key,_=archive.save(candidate,{"items":[]},adjusted,self.cards,
                               source_issues=notes,corrections=patches)
            replay,snapshot=archive.load(key)
            self.assertEqual(replay,candidate)
            self.assertEqual(snapshot["corrections"],patches)
            with self.assertRaises(FinishOrderError):
                propose(archive,{**payload,"write_receipt":{"synthetic":True}},users,"id:1","id:2",1)
            with self.assertRaises(FinishOrderError):
                propose(archive,payload,[*users,{**users[0],"id":4}],"id:1","id:2",1)
            with self.assertRaises(FinishOrderError):
                propose(archive,payload,users,"id:2","id:1",1)

    def test_initial_preview_exact_delta_and_prior_totals(self):
        from ops_agent.jackclub.finish_order import verify_initial_preview, FinishOrderError
        preview={"preview_hash":"synthetic",
                 "rows":[{"user_id":1,"points":10,"knockouts":2,"place":1}],
                 "delta":[{"user_id":1,"points_delta":10,"knockouts_delta":2}],
                 "prior_user_totals":[{"user_id":1,"rating":100,"knockouts":5,
                                      "rating_initial":0,"knockouts_initial":0}]}
        verify_initial_preview(preview)
        for invalid in ({**preview,"prior_user_totals":[]},
                        {**preview,"delta":[{"user_id":1,"points_delta":9,"knockouts_delta":2}]},
                        {**preview,"delta":[*preview["delta"],{"user_id":2,"points_delta":1,"knockouts_delta":0}]}):
            with self.assertRaises(FinishOrderError):
                verify_initial_preview(invalid)
