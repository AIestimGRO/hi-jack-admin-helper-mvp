import json
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
from ops_agent.jackclub.rating_worker import ensure_schema, enqueue, run_one, recover, pending

def setup():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    ensure_schema(db)
    p={"tid":125,"title":"Test","revision":2}
    state={"state":"tables","payload":p.copy()}
    desk=SimpleNamespace(db=db,s=SimpleNamespace(owner_user_id=456),reviewers={123,456},staff=-100,
        queue=Mock(),ask_tables=Mock(),compute_rating=Mock(),finish_rating=Mock())
    desk.get=lambda i: ("rating",state["state"],state["payload"].copy())
    def save(i,st,p,actor):
        state.update(state=st,payload=p.copy())
    desk.save=save
    return db,desk,state,p

@patch.dict("os.environ",{"HJOPS_RATING_WORKER_ENABLED":"true"})
def test_prepare_queued_and_worker_executes_once():
    db,desk,state,p=setup()
    with db:
        assert enqueue(desk,1,p,123,"prepare",tables=2)
        assert not enqueue(desk,1,p,123,"prepare",tables=2)
    assert state["state"]=="calculating"
    desk.compute_rating.assert_not_called()
    desk.compute_rating.return_value=(dict(p,revision=3),object())
    desk.finish_rating.side_effect=lambda i,p,a,r:desk.save(i,"artem",p,a)
    assert run_one(desk,Mock())
    assert state["state"]=="artem"
    assert not pending(db,1)
    assert db.execute("SELECT status FROM jc_rating_work").fetchone()[0]=="done"
    assert not run_one(desk,Mock())
    desk.compute_rating.assert_called_once()

@patch.dict("os.environ",{"HJOPS_RATING_WORKER_ENABLED":"true"})
def test_interrupted_calculation_issues_new_revision():
    db,desk,state,p=setup()
    with db:
        enqueue(desk,1,p,123,"prepare",tables=2)
        db.execute("UPDATE jc_rating_work SET status='running'")
    recover(desk)
    assert state["state"]=="tables" and state["payload"]["revision"]==3
    assert db.execute("SELECT status FROM jc_rating_work").fetchone()[0]=="failed"
    desk.ask_tables.assert_called_once()
    desk.compute_rating.assert_not_called()

@patch.dict("os.environ",{"HJOPS_RATING_WORKER_ENABLED":"true"})
def test_interrupted_write_requires_explicit_retry():
    db,desk,state,p=setup()
    state["state"]="approved_pending"
    with db:
        enqueue(desk,1,p,456,"publish")
        db.execute("UPDATE jc_rating_work SET status='running'")
    recover(desk)
    assert state["state"]=="approved_pending"
    assert db.execute("SELECT status FROM jc_rating_work").fetchone()[0]=="uncertain"
    publisher=Mock()
    assert not run_one(desk,publisher)
    publisher.publish_rating.assert_not_called()
    with db:
        assert enqueue(desk,1,p,456,"publish")
    publisher.publish_rating.side_effect=lambda i,p,a:desk.save(i,"verified",p,a)
    assert run_one(desk,publisher)
    assert state["state"]=="verified"

@patch.dict("os.environ",{"HJOPS_RATING_WORKER_ENABLED":"true"})
def test_stale_snapshot_does_not_compute():
    db,desk,state,p=setup()
    with db: enqueue(desk,1,p,123,"prepare",tables=2)
    state["payload"]["revision"]=4
    assert run_one(desk,Mock())
    desk.compute_rating.assert_not_called()
    desk.ask_tables.assert_not_called()
