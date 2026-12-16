"""Only public descriptions from the authenticated member's own JC entries."""
import sqlite3
import pytest
from app.miniapp_native_vault import Query
from app import miniapp_native_vault as module

def test_account_statement_is_scoped_and_cursor_is_stable():
    db=sqlite3.connect(':memory:')
    db.row_factory=sqlite3.Row
    db.executescript("""
      CREATE TABLE jackcoin_ledger(id INTEGER PRIMARY KEY, client_id INTEGER, amount INTEGER,
          operation_type TEXT,source_type TEXT,source_id INTEGER,created_at TEXT,private_note TEXT);
      CREATE TABLE vault_member_rewards(id INTEGER,client_id INTEGER,catalog_reward_id INTEGER);
      CREATE TABLE vault_catalog_rewards(id INTEGER,title TEXT);
      CREATE TABLE quiz_submissions(id INTEGER,client_id INTEGER,campaign_code TEXT);
      CREATE TABLE quiz_campaigns(code TEXT,title TEXT);
      INSERT INTO vault_catalog_rewards VALUES (3,'My reward'),(4,'Foreign reward');
      INSERT INTO vault_member_rewards VALUES (4,1,3),(5,2,4);
      INSERT INTO quiz_campaigns VALUES ('my','My quiz'),('other','Foreign quiz');
      INSERT INTO quiz_submissions VALUES (7,1,'my'),(8,2,'other');
    """)
    def add(person,amount,op,source,key):
        db.execute("""INSERT INTO jackcoin_ledger VALUES(NULL,?,?,?,?,?,'2026-01-01T10:00:00','private')""",
            (person,amount,op,source,key))
    for _ in range(52):
        add(1,2,'win','daily_414',7)
    add(1,1,'win','daily_414',8)
    add(1,-5,'vault_purchase','vault_reward',4)
    add(1,-1,'vault_purchase','vault_reward',5)
    add(2,999,'win','daily_414',8)
    before=db.total_changes
    first=module.statement(db,1,'income',0)
    out=module.statement(db,1,'spent',0)
    assert db.total_changes==before
    assert (first['income'],first['spent'],first['balance'])==(105,6,99)
    assert len(first['items'])==50 and len(out['items'])==2
    assert first['items'][1]['detail']=='My quiz' and out['items'][1]['detail']=='My reward'
    assert 'Foreign' not in str([first,out]) and 'private' not in str([first,out])
    add(1,9,'win','daily_414',7)
    tail=module.statement(db,1,'income',first['next_offset'])
    assert len(tail['items'])==3 and tail['next_offset'] is None
    assert tail['balance']==108
    db.close()

def test_statement_query_requires_explicit_cursor_and_principal():
    p={'identity_id':'00000000-0000-4000-8000-000000000075','source_instance':'fixture-instance-v1',
       'client_id':1,'telegram_id':'17'}
    for action in ('income','spent'):
        Query(principal=p,action=action,offset=0).validate_action()
        for bad in (-1,True,'0'):
            with pytest.raises(ValueError):
                Query(principal=p,action=action,offset=bad)
        with pytest.raises(ValueError):
            Query(principal=p,action=action,offset=0,client_id=2)
