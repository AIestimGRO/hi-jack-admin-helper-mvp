"""Read-only plan plus replay of owner-confirmed KO count; synthetic records."""
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

from ops_agent.jackclub.archive import Archive
from ops_agent.jackclub.engine import Event, Rules, calculate, digest
from ops_agent.jackclub.corrections import apply_corrections
from ops_agent.jackclub.finish_order import propose


class RatingKnockoutTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.archive=Archive(Path(tmp.name)/'archive')
        self.start=datetime(2026,12,12,16,tzinfo=timezone.utc)
        self.end=self.start+timedelta(hours=5)
        self.a,self.b,self.c=['900000000'+str(i) for i in range(1,4)]
        self.roster=[self.a,self.b,self.c]
        self.users=[dict(id=i,phone='7'+x,nickname='Synthetic '+str(i),is_active=True) for i,x in enumerate(self.roster,1)]
        self.rules=Rules('134','Synthetic','Synthetic','jc:11:5','test',3,123,'ko',0,D('1.2'),10000,15)
        def e(order,dish,minute,identity,sid,q=1):
            return Event(order,dish,self.start+timedelta(minutes=minute),D(q),identity,'Synthetic','',sid)
        self.raw=[e('a','Энтри',1,self.a,'a1'),e('a','КО',20,self.a,'a2',3),e('a','Финишгейм',200,self.a,'a3'),e('b','Энтри',2,self.b,'b1'),e('b','Финишгейм',240,self.b,'b2'),e('c','Энтри',3,self.c,'c1')]
        self.logical={'kind':'missing_finishgame','target':self.c,'actor':123,'reason':'Owner approved missing finish','fields':{'source_ids':['c1'],'anchor':self.b,'anchor_finish_id':'b2','mode':'rank_after','events_hash':digest([asdict(x) for x in self.raw])}}
        events,issues=apply_corrections(self.raw,[self.logical],self.start,self.end)
        self.old=calculate(events,self.rules,self.start,self.end,self.roster,source_issues=issues,corrections=[self.logical])
        artifact,fh=self.archive.save(self.old,{},events,self.roster,source_issues=issues,corrections=[self.logical])
        self.p=dict(tid=134,artifact=artifact,file_hash=fh,corrections=[self.logical],source_events_hash=digest([asdict(x) for x in events]))
        self.ref=next('P'+str(i) for i,x in enumerate(self.old.players,1) if x.card==self.a)

    def plan(self, value='3:5', source=None):
        return propose(self.archive,self.p,self.users,source or ('7'+self.a),value,123,mode='set_knockouts')

    def test_exact_ko_adjustment_only_changes_kills_and_retains_prior_slot(self):
        old,new,patches=self.plan()
        self.assertEqual(patches[-1],self.logical)
        replay,notes=apply_corrections(self.raw,patches,self.start,self.end)
        self.assertEqual(replay,self.raw)
        actual=calculate(replay,self.rules,self.start,self.end,self.roster,source_issues=notes,corrections=patches)
        self.assertEqual(actual,new)
        self.assertEqual(old.bank,new.bank)
        self.assertEqual([replace(x,ko=D(5),kills_raw=D(5),kills=5) if x.card==self.a else x for x in old.players],list(new.players))
        self.assertEqual(old.source_hash,new.source_hash)

    def test_wrong_expected_count_and_unknown_phone_rejected(self):
        for value,source in [('2:5','7'+self.a),('3:5','79000000009'),('3:-5','7'+self.a)]:
            with self.subTest(value=value,source=source), self.assertRaises(ValueError):
                self.plan(value,source)

    def test_source_rows_changed_rejected(self):
        _,_,patches=self.plan()
        changed=[replace(x,quantity=D(2)) if x.source_id=='a2' else x for x in self.raw]
        with self.assertRaises(ValueError):
            apply_corrections(changed,patches,self.start,self.end)

    def test_ref_selector_and_inactive_profile(self):
        self.assertEqual(self.plan(source=self.ref)[1].players,self.plan()[1].players)
        self.users[0]['is_active']=False
        with self.assertRaises(ValueError):
            self.plan()

    def test_worker_makes_fresh_ko_preview_only(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from unittest.mock import Mock, patch
        from ops_agent.jackclub import desk as module
        from ops_agent.jackclub.engine import import_rows
        _,planned,_=self.plan()
        by_card={u['phone'][1:]:u['id'] for u in self.users}
        expected=[dict(user_id=by_card[p.card],points=p.rating,knockouts=p.kills,place=p.place) for p in planned.players]
        preview=dict(rows=expected,preview_hash='f'*64,
                     delta=[dict(user_id=x['user_id'],points_delta=x['points'],knockouts_delta=x['knockouts']) for x in expected],
                     prior_user_totals=[dict(user_id=x['user_id'],rating=0,knockouts=0,rating_initial=0,knockouts_initial=0) for x in expected])
        p=dict(self.p,title='Synthetic',description='Synthetic',tables=3,bank_base=10000,prize_places=15,revision=5,
               start=self.start.isoformat(),end=self.end.isoformat(),raw_events_hash=self.p['source_events_hash'],
               source_rule_hash=digest(dict(title='Synthetic',description='Synthetic')),
               mechanics=dict(knockout_mode='ko',bounty_multiplier=0,rating_multiplier='1.2'))
        p['finish_recalc']=dict(moved='7'+self.a,anchor='3:5',mode='set_knockouts',prior_state='owner',
                                artifact=p['artifact'],file_hash=p['file_hash'],revision=5,raw_hash=p['raw_events_hash'])
        reader=Mock()
        reader.pages.side_effect=lambda path:self.users if path=='/users/' else [dict(rankings_calculated=False)]
        reader.get.return_value=dict(item=dict(title='Synthetic',general_rules='Synthetic',id=134))
        writer=Mock()
        writer.post.return_value=preview
        desk=Mock(s=SimpleNamespace(owner_user_id=123),reviewers={123,124},artem=124)
        desk.archive.return_value=self.archive
        report=dict(items=[dict(source_id=e.source_id,dish=e.dish,close_time=self.end.isoformat()) for e in self.raw])
        with ExitStack() as stack:
            stack.enter_context(patch.object(module,'clients',return_value=(reader,None)))
            stack.enter_context(patch.object(module,'source',return_value=(report,self.raw)))
            stack.enter_context(patch.object(module,'source_integrity_issues',return_value=[]))
            stack.enter_context(patch.object(module,'roster',return_value=self.roster))
            stack.enter_context(patch.object(module,'rating_writer',return_value=writer))
            with self.assertRaises(ValueError):
                module.ClubDesk.compute_rating(desk,11,dict(p),124,3)
            writer.post.assert_not_called()
            prepared,result=module.ClubDesk.compute_rating(desk,11,p,123,3)
            module.ClubDesk.finish_rating(desk,11,prepared,123,result)
        self.assertEqual(prepared['revision'],6)
        self.assertEqual(prepared['preview'],preview)
        self.assertNotIn('finish_recalc',prepared)
        self.assertEqual(self.archive.load(prepared['artifact'])[0],result)
        writer.post.assert_called_once_with('/tournaments/134/rating/preview/',{'rows':list(import_rows(result))})
        self.assertEqual(desk.save.call_args.args[1],'owner')
        desk.reviews().decide_owner.assert_not_called()
        desk.publish_rating.assert_not_called()

    def test_reassign_then_ko_preserves_previous_identity_and_slot(self):
        # Reassign a different player's session; then correct our first player's KO.
        target='9000000004'
        self.roster.append(target)
        self.users.append(dict(id=4,phone='7'+target,nickname='Synthetic 4',is_active=True))
        adjusted,notes=apply_corrections(self.raw,[self.logical],self.start,self.end)
        # Build a saved roster including the destination before both changes.
        old=calculate(adjusted,self.rules,self.start,self.end,self.roster,source_issues=notes,corrections=[self.logical])
        # The result hash doesn't include unused roster entries, so use a separate archive.
        archive=Archive(self.archive.root.parent/'combined')
        artifact,fh=archive.save(old,{},adjusted,self.roster,source_issues=notes,corrections=[self.logical])
        p=dict(self.p,artifact=artifact,file_hash=fh)
        ref=next('P'+str(i) for i,x in enumerate(old.players,1) if x.card==self.b)
        _,first,patches=propose(archive,p,self.users,ref,'7'+target,123,mode='reassign_identity')
        corrected,notes=apply_corrections(self.raw,patches,self.start,self.end)
        new_archive=Archive(self.archive.root.parent/'combined-next')
        artifact,fh=new_archive.save(first,{},corrected,self.roster,source_issues=notes,corrections=patches)
        p.update(artifact=artifact,file_hash=fh,corrections=patches,source_events_hash=digest([asdict(x) for x in corrected]))
        _,final,patches=propose(new_archive,p,self.users,'7'+self.a,'3:5',123,mode='set_knockouts')
        corrected,notes=apply_corrections(self.raw,patches,self.start,self.end)
        self.assertEqual(calculate(corrected,self.rules,self.start,self.end,self.roster,source_issues=notes,corrections=patches).players,final.players)
        self.assertEqual([x.card for x in first.players],[x.card for x in final.players])
        self.assertEqual(final.bank,first.bank)
        self.assertEqual(next(x.kills for x in final.players if x.card==self.a),5)

    def test_owner_report_exposes_authoritative_bank_category_counts(self):
        from ops_agent.owner_ratings import bank_category_counts
        self.assertEqual(bank_category_counts(self.old),{'энтри':3,'фриэнтри':0,'реэнтри':0,'фриреэнтри':0,'адон':0,'фриадон':0})
        self.assertEqual(self.old.bank,10000+100*sum(bank_category_counts(self.old).values()))
