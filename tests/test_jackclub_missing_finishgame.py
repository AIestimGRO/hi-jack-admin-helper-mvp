"""Synthetic missing Finishgame regressions; no network, real players or writes."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
import unittest
from ops_agent.jackclub.engine import Event, Rules, Issue, calculate, import_rows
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
                    "fields":{"source_ids":["a-entry","a-re"],"anchor":b,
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
