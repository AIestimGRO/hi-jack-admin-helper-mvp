import unittest
from datetime import datetime,date,timedelta
from decimal import Decimal as D
from ops_agent.jackclub.engine import MSK, Event, Rules, Issue, calculate, import_rows, Approval, authorized_payload, digest
from ops_agent.jackclub.schedule import COPY_FIELDS, ScheduleItem, prepare, publication_payload

T=datetime(2026,11,28,19,tzinfo=MSK)
C='9990000001'
C2='9990000002'
def ev(dish,minutes=1,qty=1,c=C,order='a',comment='',sid=''):
    return Event(order,dish,T+timedelta(minutes=minutes),D(qty),c,'Player',comment,sid)
def rules(**kw):
    return Rules(**dict(dict(tournament_id='1',title='Classic',description='approved description',version='v1',evidence='message:1',tables=2,tables_confirmed_by=123,knockout_mode='bounty'),**kw))
def calc(rows,r=None,known=(C,C2),**kwargs):
    return calculate(rows,r or rules(),T,T+timedelta(hours=10),known,**kwargs)
class TestEngine(unittest.TestCase):
    def test_bank_and_midnight(self):
        x=calc([ev('Энтри'),ev('ФриАдон'),ev('Финишгейм',450),ev('Энтри',c=C2,order='b'),ev('Финишгейм',430,c=C2,order='b')])
        self.assertEqual(x.bank,5300)
        self.assertEqual(x.players[0].rating,1590)
        self.assertTrue(x.ready)
    def test_late_closed_old_order_same_player(self):
        x=calc([ev('Энтри',-7*1440,order='old'),ev('БаунтиРед 1',-7*1440+30,order='old'),ev('Финишгейм',-7*1440+60,order='old'),ev('Энтри'),ev('Финишгейм',450)])
        self.assertTrue(x.ready)
        self.assertEqual(x.bank,5100)
        self.assertEqual(x.players[0].kills,0)
        self.assertEqual(len(x.players),1)
        self.assertIn('prior_period_excluded',{i.code for i in x.issues})
    def test_mixed_period_order_blocks_ambiguous_identity(self):
        x=calc([ev('Энтри',-1440),ev('Энтри'),ev('Финишгейм',60)])
        self.assertFalse(x.ready)
        self.assertIn('mixed_period_order',{i.code for i in x.issues})
        self.assertEqual(x.bank,5100)
    def test_after_interval_requires_review(self):
        x=calc([ev('Энтри'),ev('Финишгейм',60),ev('ФриАдон',601)])
        self.assertFalse(x.ready)
        self.assertIn('after_period_excluded',{i.code for i in x.issues})
    def test_bounty_half_gold_and_double(self):
        x=calc([ev('Энтри'),ev('БаунтиГрин 0.5'),ev('БаунтиГолд 1'),ev('Финишгейм',60)],rules(bounty_multiplier=2))
        self.assertEqual(x.players[0].rating,1655)
        self.assertEqual(x.players[0].kills,1)
    def test_ko_and_avangard(self):
        x=calc([ev('Энтри'),ev('КО',qty=3),ev('БаунтиРед 0.5'),ev('Финишгейм',60)],rules(knockout_mode='ko',rating_multiplier=D('1.2')))
        self.assertEqual(x.players[0].kills,3)
        self.assertEqual(x.players[0].rating,1896)
    def test_ko_only_zero_bounty_multiplier(self):
        x=calc([ev('Энтри'),ev('КО',qty=3),ev('БаунтиРед 0.5'),ev('Финишгейм',60)],
               rules(knockout_mode='ko',bounty_multiplier=0,rating_multiplier=D('1.2')))
        self.assertEqual(x.players[0].kills,3)
        self.assertEqual(x.players[0].rating,1836)
        self.assertRaises(ValueError,rules,bounty_multiplier=0)

    def test_recover_comment(self):
        x=calc([ev('Энтри',c='',comment='Алексей 8 (999) 000-00-01'),ev('Финишгейм',60,c='')])
        self.assertTrue(x.ready)
        self.assertEqual(x.players[0].name,'Алексей')
        self.assertEqual(x.players[0].card,C)
    def test_conflict_blocks(self):
        x=calc([ev('Энтри',comment='89990000002'),ev('Финишгейм',60)])
        self.assertFalse(x.ready)
        self.assertRaises(ValueError,import_rows,x)
    def test_missing_finish(self): self.assertFalse(calc([ev('Энтри')]).ready)
    def test_unknown_player(self): self.assertFalse(calc([ev('Энтри'),ev('Финишгейм',60)],known=()).ready)
    def test_partial_publication_keeps_owner_confirmed_unlinked_player_in_bank_and_places(self):
        rows=[
            ev('Энтри',1,c='',order='unlinked'),
            ev('Финишгейм',90,c='',order='unlinked'),
            ev('Энтри',2,c=C,order='unknown'),
            ev('Финишгейм',80,c=C,order='unknown'),
            ev('Энтри',3,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ]
        confirmed=Issue('unlinked_participant','unlinked','Owner confirmed this is a separate participant',False)
        x=calc(rows,known=(C2,),source_issues=(confirmed,))
        self.assertFalse(x.ready)
        self.assertTrue(x.publication_ready)
        self.assertEqual(x.bank,5300)
        self.assertEqual((x.players[0].card,x.players[0].place),('unlinked:unlinked',1))
        self.assertEqual((x.players[1].card,x.players[1].place),(C,2))
        self.assertEqual((x.players[2].card,x.players[2].place),(C2,3))
        payload=import_rows(x)
        self.assertEqual(len(payload),1)
        self.assertEqual(payload[0]['Phone'],'7'+C2)
        self.assertEqual(payload[0]['ИГР Рейт'],x.players[2].rating)
        self.assertEqual(payload[0]['Место'],3)

    def test_unresolved_missing_card_remains_a_hard_blocker(self):
        x=calc([
            ev('Энтри',1,c='',order='unlinked'),
            ev('Энтри',2,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ],known=(C2,))
        self.assertFalse(x.publication_ready)
        self.assertIn('missing_card',{i.code for i in x.issues})
        with self.assertRaises(ValueError):
            import_rows(x)

    def test_partial_publication_skips_unregistered_card_but_imports_registered_players(self):
        rows=[
            ev('Энтри',1,c=C,order='unknown'),
            ev('Финишгейм',90,c=C,order='unknown'),
            ev('Энтри',2,c=C2,order='known'),
            ev('Финишгейм',60,c=C2,order='known'),
        ]
        x=calc(rows,known=(C2,))
        self.assertFalse(x.ready)
        self.assertTrue(x.publication_ready)
        self.assertEqual(x.bank,5200)
        self.assertEqual(x.players[0].place,1)
        self.assertEqual(x.players[1].place,2)
        payload=import_rows(x)
        self.assertEqual([row['Phone'] for row in payload],['7'+C2])
        self.assertEqual(payload[0]['Место'],2)

    def test_partial_publication_does_not_bypass_non_identity_blockers(self):
        x=calc([
            ev('Энтри',1,c=C,order='known'),
            ev('Финишгейм',60,c=C,order='known'),
            ev('ФриАдон',700,c=C,order='known'),
        ],known=(C,))
        self.assertFalse(x.ready)
        self.assertFalse(x.publication_ready)
        with self.assertRaises(ValueError):
            import_rows(x)

    def test_partial_publication_requires_at_least_one_registered_participant(self):
        x=calc([ev('Энтри',c=C,order='unknown'),ev('Финишгейм',60,c=C,order='unknown')],known=())
        self.assertFalse(x.ready)
        self.assertFalse(x.publication_ready)
        with self.assertRaises(ValueError):
            import_rows(x)

    def test_unverified_roster(self): self.assertFalse(calc([ev('Энтри'),ev('Финишгейм',60)],known=None).ready)
    def test_no_ko(self): self.assertFalse(calc([ev('Энтри'),ev('Финишгейм',60)],rules(knockout_mode='ko')).ready)
    def test_wrong_approval(self):
        x=calc([ev('Энтри'),ev('Финишгейм',60)])
        h=x.fingerprint()
        a=[Approval(h,1,'artem'),Approval(h,2,'owner')]
        self.assertEqual(authorized_payload(x,a,1,2)['rows'][0]['Phone'],'7'+C)
        self.assertRaises(ValueError,authorized_payload,x,a[::-1],1,2)
    def test_changed_rules_invalidates(self):
        x=calc([ev('Энтри'),ev('Финишгейм',60)])
        h=x.fingerprint()
        y=calc([ev('Энтри'),ev('Финишгейм',60)],rules(tables=3))
        self.assertRaises(ValueError,authorized_payload,y,[Approval(h,1,'artem'),Approval(h,2,'owner')],1,2)
    def test_place_15(self):
        rows=[]
        known=[]
        for i in range(15):
            c=f'999000{i:04d}'
            known.append(c)
            rows.extend([ev('Энтри',c=c,order=c),ev('Финишгейм',60+i,c=c,order=c),ev('БаунтиГолд 1',c=c,order=c)])
        x=calc(rows,rules(tables=3),known)
        self.assertEqual(x.players[14].rating,100)
        self.assertEqual(x.players[14].kills,0)
    def test_duplicate_source(self): self.assertFalse(calc([ev('Энтри',sid='1'),ev('Энтри',sid='1'),ev('Финишгейм',60)]).ready)
    def test_same_finish(self): self.assertFalse(calc([ev('Энтри'),ev('Финишгейм',60),ev('Энтри',c=C2,order='b'),ev('Финишгейм',60,c=C2,order='b')]).ready)
    def test_table_required(self): self.assertRaises(ValueError,rules,tables=0)
    def test_schedule(self):
        h=dict(id=1,status='INACTIVE',title='Classic',location='Club',max_participants=40,max_waitlist=10,icon='x',features=['a'],general_rules='rules',started_at=T)
        d=prepare([ScheduleItem(date(2026,12,4),'classic'),ScheduleItem(date(2026,12,5),'classic')],[h])
        self.assertIn('19:10',d[0]['started_at'])
        self.assertIn('19:00',d[1]['started_at'])
        self.assertEqual(d[0]['source_id'],1)
        self.assertEqual(publication_payload(d,1,2,digest(d),{1,2})['drafts'],d)
    def test_schedule_dev_fields(self):
        h=dict(id=1,status='INACTIVE',title='classic',started_at=datetime(2026,12,1,19,10,tzinfo=MSK),**{k:'x' for k in COPY_FIELDS if k!='title'},buy_in=1000,currency='RUB',registerable=True)
        d=prepare([ScheduleItem(date(2026,12,4),'classic')],[h])[0]
        self.assertEqual((d['fields']['buy_in'],d['fields']['currency'],d['fields']['registerable']),(1000,'RUB',True))
    def test_latest_finished_source_not_future_or_active(self):
        now=datetime.now(MSK)
        base=dict(id=79,status='INACTIVE',title='Classic',location='Club',max_participants=40,max_waitlist=10,icon='old',features=[],general_rules='rules',started_at=now-timedelta(days=5),buy_in=None)
        latest=dict(base,id=80,started_at=now-timedelta(days=2),buy_in=1000,icon='latest')
        active=dict(base,id=81,status='ACTIVE',started_at=now-timedelta(hours=1),buy_in=2000)
        future=dict(base,id=82,status='IN_QUEUE',started_at=now+timedelta(days=1),buy_in=3000)
        draft=prepare([ScheduleItem((now+timedelta(days=5)).date(),'classic')],[base,latest,active,future])[0]
        self.assertEqual(draft['source_id'],80)
        self.assertEqual(draft['fields']['buy_in'],1000)
        self.assertEqual(draft['fields']['icon'],'latest')
        self.assertEqual(prepare([ScheduleItem((now+timedelta(days=5)).date(),'classic')],[future,active])[0]['status'],'needs_information')
    def test_production_schedule_uses_latest_confirmed_future_card(self):
        now=datetime.now(MSK)
        base=dict(id=119,status='INACTIVE',title='FREE ROLL!',location='Club',
                  max_participants=40,max_waitlist=10,icon='old',features=[],
                  general_rules='rules',started_at=now-timedelta(days=14),
                  buy_in=0,currency='RUB',registerable=True)
        queued=dict(base,id=133,status='IN_QUEUE',started_at=now+timedelta(days=7),icon='new')
        target=ScheduleItem((now+timedelta(days=14)).date(),'FREE ROLL!')
        draft=prepare([target],[base,queued],production=True)[0]
        self.assertEqual(draft['source_id'],133)
        self.assertEqual(draft['fields']['icon'],'new')
        self.assertEqual(draft['fields']['buy_in'],0)
        self.assertEqual(prepare([target],[base,queued])[0]['source_id'],119)
        ambiguous=dict(queued,status='ACTIVE')
        self.assertEqual(prepare([target],[base,ambiguous],production=True)[0]['status'],'needs_information')
        duplicate=dict(queued,id=140,started_at=datetime.combine(target.day,datetime.min.time(),MSK)+timedelta(hours=19))
        self.assertEqual(prepare([target],[base,queued,duplicate],production=True)[0]['status'],'already_exists')
    def test_schedule_unknown(self): self.assertEqual(prepare([ScheduleItem(date(2026,12,4),'new')],[])[0]['status'],'needs_information')
if __name__=='__main__':
    unittest.main()
