"""Owner reassignment keeps all gameplay, fixtures use synthetic profiles."""
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D
from pathlib import Path

from ops_agent.jackclub.archive import Archive
from ops_agent.jackclub.engine import Event, Rules, calculate, digest
from ops_agent.jackclub.corrections import apply_corrections
from ops_agent.jackclub import finish_order


class RatingReassignmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.archive = Archive(Path(self.tmp.name) / 'archive')
        self.start = datetime(2026, 12, 12, 16, tzinfo=timezone.utc)
        self.end = self.start + timedelta(hours=5)
        self.wrong, self.right, self.other, self.missing = ['900000000'+str(i) for i in range(1,5)]
        self.roster = [self.wrong,self.right,self.other,self.missing]
        self.users = [dict(id=i, phone='7'+c, nickname='Synthetic '+str(i), is_active=True) for i,c in enumerate(self.roster,1)]
        self.rules = Rules('134','Synthetic','Synthetic','jc:11:5','test',3,123,'ko',0,D('1.2'),10000,15)
        def e(order,dish,minute,identity,sid,comment=''):
            return Event(order,dish,self.start+timedelta(minutes=minute),D(1),identity,'Synthetic',comment,sid)
        self.raw = [e('a','Энтри',1,self.wrong,'a1','+7 (900) 000-00-01'),e('a','КО',20,self.wrong,'a2'),e('a','Финишгейм',200,self.wrong,'a3'),e('b','Энтри',2,self.other,'b1'),e('b','Финишгейм',240,self.other,'b2'),e('c','Энтри',4,self.missing,'c1')]
        self.logical = {'kind':'missing_finishgame','target':self.missing,'actor':123,'reason':'Owner approved missing finish','fields':{'source_ids':['c1'],'anchor':self.other,'anchor_finish_id':'b2','mode':'rank_after','events_hash':digest([asdict(x) for x in self.raw])}}
        events,issues = apply_corrections(self.raw,[self.logical],self.start,self.end)
        self.old = calculate(events,self.rules,self.start,self.end,self.roster,source_issues=issues,corrections=[self.logical])
        self.assertTrue(self.old.ready)
        artifact,fh = self.archive.save(self.old,{},events,self.roster,source_issues=issues,corrections=[self.logical])
        self.p = {'tid':134,'artifact':artifact,'file_hash':fh,'corrections':[self.logical],'source_events_hash':digest([asdict(x) for x in events])}
        self.ref = next('P'+str(i) for i,x in enumerate(self.old.players,1) if x.card==self.wrong)

    def plan(self, target=None):
        return finish_order.propose(self.archive,self.p,self.users,self.ref,target or ('7'+self.right),123,mode='reassign_identity')

    def test_exact_reassignment_preserves_game_and_prior_logical_finish(self):
        old,planned,patches = self.plan()
        self.assertEqual(patches[-1]['kind'],'missing_finishgame')
        self.assertEqual(self.p['corrections'],[self.logical])
        adjusted,notes = apply_corrections(self.raw,patches,self.start,self.end)
        actual = calculate(adjusted,self.rules,self.start,self.end,self.roster,source_issues=notes,corrections=patches)
        self.assertEqual(actual,planned)
        self.assertEqual(old.bank,actual.bank)
        before=next(x for x in old.players if x.card==self.wrong)
        after=next(x for x in actual.players if x.card==self.right)
        self.assertEqual(before,replace(after,card=before.card,name=before.name))
        self.assertNotIn(self.wrong,[x.card for x in actual.players])
        self.assertEqual([x for x in old.players if x.card!=self.wrong],[x for x in actual.players if x.card!=self.right])
        self.assertEqual(self.raw[0].card,self.wrong)
        self.assertEqual(self.raw[0].comment,'+7 (900) 000-00-01')

    def test_rejects_target_already_in_game(self):
        with self.assertRaises(ValueError):
            self.plan('7'+self.other)

    def test_rejects_inactive_target(self):
        self.users[1]['is_active']=False
        with self.assertRaises(ValueError):
            self.plan()

    def test_rejects_conflicting_target_profiles(self):
        self.users.append(dict(self.users[1],id=99))
        with self.assertRaises(ValueError):
            self.plan()

    def test_replay_rejects_changed_source(self):
        _,_,patches=self.plan()
        with self.assertRaises(ValueError):
            apply_corrections(self.raw+[replace(self.raw[1],source_id='new')],patches,self.start,self.end)

    def test_comment_only_session_preserves_source_name(self):
        rows=[replace(e,card='',name='',comment='Synthetic +7 (900) 000-00-01') if e.order=='a' else e for e in self.raw]
        # Rebuild synthetic reviewed report with comment-only identity evidence.
        from copy import deepcopy
        logical=deepcopy(self.logical)
        logical['fields']['events_hash']=digest([asdict(x) for x in rows])
        adjusted,notes=apply_corrections(rows,[logical],self.start,self.end)
        old=calculate(adjusted,self.rules,self.start,self.end,self.roster,source_issues=notes,corrections=[logical])
        artifact,fh=self.archive.save(old,{},adjusted,self.roster,source_issues=notes,corrections=[logical])
        p=dict(self.p,artifact=artifact,file_hash=fh,corrections=[logical],source_events_hash=logical['fields']['events_hash'])
        ref=next('P'+str(i) for i,x in enumerate(old.players,1) if x.card==self.wrong)
        _,new,patches=finish_order.propose(self.archive,p,self.users,ref,'7'+self.right,123,mode='reassign_identity')
        self.assertEqual(next(x.name for x in new.players if x.card==self.right),'Synthetic')
        self.assertEqual([x.card for x in new.players].count(self.right),1)

    def test_worker_recomputes_fresh_preview_without_publishing(self):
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
        p['finish_recalc']=dict(moved=self.ref,anchor='7'+self.right,mode='reassign_identity',prior_state='owner',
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

    def test_owner_adapter_gates_and_queues_exact_version_once(self):
        from contextlib import ExitStack
        from unittest.mock import Mock, patch
        import json
        from ops_agent.core import Settings, Store
        from ops_agent.owner_core import OwnerCore, CoreRejected, VerifiedIdentity, identity_hash, SCOPES
        from ops_agent.jackclub import desk as module
        settings=Settings(123,frozenset({-1}),ai_enabled=True,sending_enabled=True)
        store=Store(Path(self.tmp.name)/'ops.sqlite')
        self.addCleanup(store.conn.close)
        identity=VerifiedIdentity('synthetic-issuer','owner','chatgpt')
        core=OwnerCore(settings,store,lambda token:identity if token=='owner' else None)
        db=store.conn
        db.execute('INSERT INTO owner_adapter_bindings(identity_hash,channel,owner_id,scopes,active,version) VALUES(?,?,?,?,1,1)',(identity_hash(identity),'chatgpt',123,json.dumps(sorted(SCOPES))))
        db.commit()
        p=dict(self.p,title='Synthetic',description='Synthetic',tables=3,bank_base=10000,prize_places=15,revision=5,
               start=self.start.isoformat(),end=self.end.isoformat(),raw_events_hash=self.p['source_events_hash'],
               source_rule_hash=digest(dict(title='Synthetic',description='Synthetic')),
               mechanics=dict(knockout_mode='ko',bounty_multiplier=0,rating_multiplier='1.2'))
        reader=Mock()
        reader.pages.return_value=self.users
        with ExitStack() as stack:
            stack.enter_context(patch.object(module,'config',return_value=(-1,-2,124,{123})))
            stack.enter_context(patch.object(module.ClubDesk,'archive',return_value=self.archive))
            stack.enter_context(patch('ops_agent.agent_tools.DomainTools.read_client',return_value=reader))
            stack.enter_context(patch.dict('os.environ',{'HJOPS_RATING_WORKER_ENABLED':'true'}))
            stack.enter_context(patch('ops_agent.agent_models.enabled',return_value=True))
            stack.enter_context(patch('ops_agent.agent_models.write_allowed',return_value=True))
            jc=module.ClubDesk(settings,store,None)
            with db:
                jc.create('rating','owner',p,123)
            report=core.rating_report('owner',134)
            args=dict(version=report['version'],mode='reassign_identity',moved=self.ref,anchor='7'+self.right)
            with self.assertRaises(CoreRejected):
                core.rating_action('foreign','rating-reassign-0001',134,'correct',args)
            with self.assertRaises(CoreRejected):
                core.rating_action('owner','rating-reassign-0001',134,'correct',dict(args,version='stale'))
            receipt=core.rating_action('owner','rating-reassign-0001',134,'correct',args)
            self.assertEqual(receipt['state'],'calculating')
            self.assertEqual(core.rating_action('owner','rating-reassign-0001',134,'correct',args),receipt)
            with self.assertRaises(CoreRejected):
                core.rating_action('owner','rating-reassign-0001',134,'correct',dict(args,anchor='7'+self.other))
            self.assertEqual([x[0] for x in db.execute('SELECT kind FROM jc_rating_work')],['prepare'])
            reader.post.assert_not_called()
