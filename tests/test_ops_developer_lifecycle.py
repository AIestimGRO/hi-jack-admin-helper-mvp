"""Lifecycle tests use synthetic GitHub responses and a fake service, no network."""
import importlib.util
from pathlib import Path
from unittest.mock import Mock,patch
import pytest
from ops_agent.core import Settings,Store,OperationsAgent
from ops_agent.developer import atomic,load,job_path
from ops_agent.developer_lifecycle import (BASE,REPO,WORKFLOW_PATH,location,blob_id,
    ci_run,check_files,inspect,approve_install,register,DevError)

BASE_SHA="a"*40
HEAD="b"*40
NEW_BASE="c"*40
MERGED="d"*40
N=123
P=71
FILES={"ops_agent/manager.py":"def f():\n    return 2\n",f"tests/test_ops_jackdev_{N}.py":"def test_f():\n    assert True\n"}
def spool(tmp_path):
    for d in ("requests","results","lifecycle","install_requests","install_results"):
        (tmp_path/d).mkdir()
    return tmp_path
def state(status="checking"):
    return {"id":N,"pr":P,"branch":f"jack-dev/task-{N}-{BASE_SHA[:8]}","base":BASE_SHA,"head":HEAD,"files":FILES,"status":status,"repairs":0,"run":55,"checked_at":0}
def pr(base=BASE_SHA,head=HEAD,merged=False):
    return {"number":P,"state":"closed" if merged else "open","draft":not merged,"merged":merged,"merge_commit_sha":MERGED,"node_id":"PR_node",
        "head":{"ref":state()["branch"],"sha":head,"repo":{"full_name":REPO}},
        "base":{"ref":BASE,"sha":base,"repo":{"full_name":REPO}}}
def run_info(base=BASE_SHA,head=HEAD,conclusion="success"):
    return {"id":55,"path":WORKFLOW_PATH,"event":"pull_request","head_sha":head,"status":"completed","conclusion":conclusion,
        "pull_requests":[{"number":P,"base":{"sha":base},"head":{"sha":head}}]}
def pr_files():
    return [{"filename":p,"sha":blob_id(content),"status":"added" if p.startswith("tests/") else "modified"} for p,content in FILES.items()]

def test_register_legacy_publish_and_wait_for_current_base(tmp_path):
    root=spool(tmp_path)
    atomic(job_path(root,"results",N),{"id":N,"status":"ready","base":BASE_SHA,"files":FILES})
    gh=Mock()
    gh.call.side_effect=[pr(),pr_files(),{"parents":[{"sha":BASE_SHA}]}]
    assert register(root,gh,{"id":777,"kind":"publish","request":str(N)},{"status":"done","message":f"PR: https://github.com/{REPO}/pull/{P}"})
    saved=load(location(root,"lifecycle",N))
    assert saved["head"]==HEAD
    gh.call.side_effect=None
    gh.call.return_value={"workflow_runs":[run_info(base=NEW_BASE),run_info()]}
    assert ci_run(gh,pr())["pull_requests"][0]["base"]["sha"]==BASE_SHA

def test_changed_pr_file_is_rejected():
    gh=Mock()
    rows=pr_files()
    rows[0]["sha"]="0"*40
    gh.call.return_value=rows
    with pytest.raises(DevError,match="Содержимое"):
        check_files(gh,pr(),N,FILES)

def test_ready_requires_exact_green_ci(tmp_path):
    root=spool(tmp_path)
    gh=Mock()
    gh.head.return_value=BASE_SHA
    gh.call.side_effect=[pr(),pr_files(),{"workflow_runs":[run_info(base=NEW_BASE)]}]
    s=state()
    assert inspect(root,gh,s,Mock()) is False
    gh.call.side_effect=[pr(),pr_files(),{"workflow_runs":[run_info()]}]
    assert inspect(root,gh,s,Mock()) is True
    assert load(location(root,"lifecycle",N))["status"]=="ready"

def test_base_refresh_does_not_overwrite_new_work(tmp_path):
    root=spool(tmp_path)
    gh=Mock()
    gh.head.return_value=NEW_BASE
    # Actual PR 71 retained the old base SHA after the base branch advanced.
    gh.call.side_effect=[pr(),pr_files()]
    gh.source.side_effect=["old","changed"]
    assert inspect(root,gh,state(),Mock())
    assert load(location(root,"lifecycle",N))["status"]=="blocked"

def test_ci_failure_bounded_repair_with_original_scope(tmp_path):
    root=spool(tmp_path)
    gh=Mock()
    gh.head.return_value=BASE_SHA
    atomic(job_path(root,"requests",N),{"id":N,"kind":"proposal","request":"Сократи отчёт","model":"strong-model","effort":"medium"})
    atomic(job_path(root,"results",N),{"id":N,"patch":"old patch"})
    s=state()
    gh.call.side_effect=[pr(),pr_files(),{"workflow_runs":[run_info(conclusion="failure")]}]
    repair=Mock(return_value={"base":BASE_SHA,"files":FILES,"patch":"new patch"})
    with patch("ops_agent.developer_lifecycle.failure_context",return_value=("FAILED test",True)),patch("ops_agent.developer_lifecycle.create_revision",return_value="e"*40):
        assert inspect(root,gh,s,repair)
    req=repair.call_args.args[0]
    assert req["repair_paths"]==["ops_agent/manager.py"]
    assert "FAILED test" in req["repair_context"] and "old patch" in req["repair_context"]
    assert load(location(root,"lifecycle",N))["repairs"]==1

def test_owner_button_bound_to_sent_card_and_exact_revision(tmp_path,monkeypatch):
    root=spool(tmp_path)
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    settings=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(settings.database_path)
    agent=OperationsAgent(settings,st)
    agent.developer.root=root
    st.conn.execute("INSERT INTO dev_requests(id,kind) VALUES(?,'proposal')",(N,))
    s=state("ready")
    s["message"]="ready"
    atomic(location(root,"lifecycle",N),s)
    agent.developer.tick()
    key=f"dev-life:{N}:ready:{HEAD}:{BASE_SHA}:55"
    row=st.conn.execute("SELECT id FROM outgoing WHERE event_key=?",(key,)).fetchone()
    st.sent(row[0],42)
    def click(n,actor=101,chat=101,mid=42,head=HEAD):
        agent.process({"update_id":n,"callback_query":{"id":str(n),"from":{"id":actor},"message":{"chat":{"type":"private" if chat>0 else "group","id":chat},"message_id":mid},"data":f"dev:install:{N}:{head[:12]}:{BASE_SHA[:8]}"}})
    click(201,actor=999,chat=999)
    click(202,chat=-1001)
    click(203,mid=41)
    click(204,head="e"*40)
    assert not list((root/"requests").iterdir())
    click(205)
    click(206)
    assert len(list((root/"requests").iterdir()))==1
    assert load(job_path(root,"requests",205))["head"]==HEAD

def test_merge_pins_sha_and_queues_only_verified_tree(tmp_path):
    root=spool(tmp_path)
    s=state("ready")
    atomic(location(root,"lifecycle",N),s)
    gh=Mock()
    gh.head.side_effect=[BASE_SHA,MERGED]
    gh.call.side_effect=[pr(),pr_files(),{"workflow_runs":[run_info()]},{"merged":True,"sha":MERGED},pr(merged=True),
        {"parents":[{"sha":BASE_SHA},{"sha":HEAD}],"tree":{"sha":"f"*40}},{"tree":{"sha":"f"*40}}]
    job={"id":202,"proposal":N,"head":HEAD,"base":BASE_SHA,"run":55}
    out=approve_install(root,gh,job)
    assert out["status"]=="done"
    gh.ready_for_review.assert_called_once_with("PR_node")
    assert any(c.kwargs.get("method")=="PUT" and c.args[1]["sha"]==HEAD for c in gh.call.call_args_list)
    assert load(location(root,"install_requests",N))["merged"]==MERGED
    assert load(location(root,"lifecycle",N))["status"]=="installing"

def installer_module():
    path=Path(__file__).resolve().parents[1]/"deploy"/"jack-dev-installer.py"
    spec=importlib.util.spec_from_file_location("jack_installer_test",path)
    m=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m
def install_job():
    return {"id":N,"pr":P,"base":BASE_SHA,"head":HEAD,"merged":MERGED,"run":55}
def test_root_diff_guard_rejects_protected_file():
    m=installer_module()
    with patch.object(m,"git",side_effect=[BASE_SHA,HEAD,"f"*40,"f"*40,"M\tops_agent/core.py\nA\ttests/test_ops_jackdev_123.py"]):
        with pytest.raises(m.InstallError,match="защищённого"):
            m.validate_diff(install_job())
def test_root_installer_rolls_back_on_failed_health():
    m=installer_module()
    current=[BASE_SHA]
    actions=[]
    def git(*args):
        if args[:2]==("remote","get-url"):
            return m.ORIGIN
        if args[0]=="status":
            return ""
        if args==("rev-parse","HEAD"):
            return current[0]
        if args==("rev-parse","FETCH_HEAD"):
            return MERGED
        if args[0]=="merge":
            current[0]=MERGED
        if args[0]=="reset":
            current[0]=BASE_SHA
        return ""
    # The rollback unit test must never read the live VPS emergency-control state.
    with patch.object(m,"control_state",return_value={"epoch":0,"action":"resume"}),patch.object(m,"validate_remote"),patch.object(m,"validate_diff"),patch.object(m,"record_release"),patch.object(m,"ledger_entry",return_value={}),patch.object(m,"service_group",return_value=[m.SERVICE]),patch.object(m,"worker_quiet"),patch.object(m,"backup",return_value="/tmp/test.sqlite"),patch.object(m,"git",side_effect=git),patch.object(m,"system",side_effect=lambda *a:actions.append(a)),patch.object(m,"healthy",side_effect=[False,True]):
        with pytest.raises(m.InstallError,match="Предыдущий код восстановлен"):
            m.install(install_job())
    assert current[0]==BASE_SHA
    assert [a[0] for a in actions]==["stop","start","stop","start"]

def test_refresh_when_github_pr_base_metadata_is_stale(tmp_path):
    root=spool(tmp_path)
    gh=Mock()
    gh.head.return_value=NEW_BASE
    gh.call.side_effect=[pr(),pr_files()]
    gh.source.return_value="unchanged"
    with patch("ops_agent.developer_lifecycle.create_revision",return_value="e"*40) as revision:
        assert inspect(root,gh,state(),Mock())
    assert revision.call_args.args[3]==NEW_BASE
    saved=load(location(root,"lifecycle",N))
    assert saved["base"]==NEW_BASE and saved["head"]=="e"*40
    gh.call.side_effect=None
    gh.call.return_value={"workflow_runs":[run_info(base=BASE_SHA,head="e"*40),run_info(base=NEW_BASE,head="e"*40)]}
    assert ci_run(gh,pr(head="e"*40),NEW_BASE)["pull_requests"][0]["base"]["sha"]==NEW_BASE


def test_emergency_owner_only_and_old_approval_invalid(tmp_path,monkeypatch):
    from ops_agent.developer import control,active_epoch
    root=spool(tmp_path)
    (root/"control").mkdir()
    monkeypatch.setenv("HJOPS_DEVELOPER_ENABLED","true")
    settings=Settings(owner_user_id=101,operations_chat_ids=frozenset({-1001}),database_path=tmp_path/"ops.sqlite",sending_enabled=True)
    st=Store(settings.database_path)
    agent=OperationsAgent(settings,st)
    agent.developer.root=root
    def msg(n,text,actor=101,chat=101):
        agent.process({"update_id":n,"message":{"message_id":n,"from":{"id":actor},"chat":{"id":chat,"type":"private" if chat>0 else "group"},"text":text}})
    msg(1001,"/dev_stop",actor=999,chat=999)
    msg(1002,"/dev_stop",chat=-1001)
    assert control(root)["epoch"]==0
    msg(1003,"Джек, останови разработку")
    assert control(root)["epoch"]==1 and not active_epoch(root,0)
    msg(1004,"/dev изменить текст ежедневного отчёта")
    assert not list((root/"requests").iterdir())
    msg(1005,"/dev_resume")
    assert control(root)["action"]=="stop"
    atomic(root/"install_results"/"control.json",{"epoch":1,"action":"stop","status":"done","message":"stopped"})
    msg(1006,"/dev_resume")
    assert not active_epoch(root,1)
    atomic(root/"install_results"/"control.json",{"epoch":1,"action":"resume","status":"done"})
    assert active_epoch(root,1) and not active_epoch(root,0)
    msg(1007,"/dev изменить текст ежедневного отчёта")
    assert load(job_path(root,"requests",1007))["epoch"]==1

def test_paused_root_installer_does_not_fetch():
    m=installer_module()
    with patch.object(m,"control_state",return_value={"epoch":1,"action":"stop"}),patch.object(m,"validate_remote") as remote:
        with pytest.raises(m.InstallError,match="аварийной"):
            m.install(install_job())
        remote.assert_not_called()

def test_manual_rollback_only_last_recorded_release():
    m=installer_module()
    job=install_job()
    current=[MERGED]
    calls=[]
    def git(*args):
        if args[0]=="status":
            return ""
        if args==("rev-parse","HEAD"):
            return current[0]
        if args[0]=="reset":
            current[0]=args[2]
        return ""
    with patch.object(m,"last_release",return_value={"status":"installed","job":job}),patch.object(m,"ledger_entry",return_value={}),patch.object(m,"git",side_effect=git),patch.object(m,"validate_diff"),patch.object(m,"backup",return_value="/tmp/test.sqlite"),patch.object(m,"service_group",return_value=[m.SERVICE]),patch.object(m,"system",side_effect=lambda *a:calls.append(a)),patch.object(m,"healthy",return_value=True),patch.object(m,"record_release") as record:
        assert "Откат выполнен" in m.manual_rollback()
        assert current[0]==BASE_SHA and calls[0][0]=="stop" and calls[1][0]=="start"
        record.assert_called_once_with(job,"rolled_back",[m.SERVICE])
        with pytest.raises(m.InstallError,match="Текущая версия"):
            m.manual_rollback()

def test_root_stop_waits_for_install_lock_before_ack(tmp_path):
    m=installer_module()
    ctl={"epoch":1,"action":"stop"}
    with patch.object(m,"control_state",return_value=ctl),patch.object(m,"previous_ack",return_value={}),patch.object(m,"stop_worker") as stop,patch.object(m,"ack_control") as ack,patch.object(m,"needs_reconcile",return_value=False),patch("builtins.open",mock_open_for_lock()),patch.object(m.fcntl,"flock",side_effect=BlockingIOError):
        m.control_once()
    stop.assert_called_once()
    ack.assert_not_called()

def mock_open_for_lock():
    from unittest.mock import mock_open
    return mock_open()


def test_closed_pr_missing_association_requires_green_merge_push():
    m=installer_module()
    job=install_job()
    merged_pr={"merged":True,"merge_commit_sha":MERGED,"head":{"sha":HEAD},"base":{"ref":m.BASE}}
    historical={"event":"pull_request","head_sha":HEAD,"status":"completed","conclusion":"success","path":m.WORKFLOW,"pull_requests":[]}
    push={"id":77,"event":"push","head_sha":MERGED,"head_branch":m.BASE,"status":"completed","conclusion":"success","path":m.WORKFLOW}
    with patch.object(m,"api",side_effect=[merged_pr,historical,{"workflow_runs":[push]}]):
        m.validate_remote(job)
    with patch.object(m,"api",side_effect=[merged_pr,historical,{"workflow_runs":[{**push,"head_sha":HEAD}]}]):
        with pytest.raises(m.CIPending):
            m.validate_remote(job)
    with patch.object(m,"api",side_effect=[merged_pr,historical,{"workflow_runs":[{**push,"status":"in_progress"}]}]):
        with pytest.raises(m.CIPending):
            m.validate_remote(job)
    with patch.object(m,"api",side_effect=[merged_pr,historical,{"workflow_runs":[{**push,"conclusion":"failure"}]}]):
        with pytest.raises(m.InstallError,match="не прошёл"):
            m.validate_remote(job)
    with patch.object(m,"api",side_effect=[merged_pr,{**historical,"pull_requests":[{"number":P,"base":{"sha":"0"*40},"head":{"sha":HEAD}}]}]):
        with pytest.raises(m.InstallError,match="другой базе"):
            m.validate_remote(job)


def test_reconcile_rollback_refuses_unrelated_remote_change():
    m=installer_module()
    job=install_job()
    ctl={"epoch":1,"action":"rollback"}
    def git(*args):
        if args[0]=="status":
            return ""
        if args==("rev-parse","HEAD"):
            return BASE_SHA
        if args==("rev-parse",BASE_SHA+"^{tree}"):
            return "f"*40
        raise AssertionError(args)
    with patch.object(m,"control_state",return_value=ctl),patch.object(m,"last_release",return_value={"status":"rolled_back","job":job}),patch.object(m,"ledger_entry",return_value={}),patch.object(m,"git",side_effect=git),patch.object(m,"validate_diff"),patch.object(m,"healthy",return_value=True),patch.object(m,"api",return_value={"object":{"sha":"0"*40}}) as api:
        with pytest.raises(m.InstallError,match="другие коммиты"):
            m.reconcile_rollback(ctl)
        assert all(len(c.args)==1 for c in api.call_args_list)

def test_reconcile_rollback_creates_nonforce_revert_with_identical_tree():
    m=installer_module()
    job=install_job()
    ctl={"epoch":1,"action":"rollback"}
    target="e"*40
    tree="f"*40
    current=[BASE_SHA]
    remote=[MERGED]
    writes=[]
    def git(*args):
        if args[0]=="status":
            return ""
        if args==("rev-parse","HEAD"):
            return current[0]
        if args==("rev-parse","FETCH_HEAD"):
            return target
        if args[0]=="rev-parse" and args[1].endswith("^{tree}"):
            return tree
        if args[0]=="fetch":
            return ""
        if args==("merge","--ff-only",target):
            current[0]=target
            return ""
        raise AssertionError(args)
    def api(path,body=None,*,method=None):
        if body is not None:
            writes.append((path,body,method))
        if path=="/git/commits":
            return {"sha":target}
        if path=="/git/commits/"+target:
            return {"tree":{"sha":tree},"parents":[{"sha":MERGED}]}
        if path=="/git/refs/heads/"+m.BASE:
            assert body=={"sha":target,"force":False} and method=="PATCH"
            remote[0]=target
            return {}
        if path=="/git/ref/heads/"+m.BASE:
            return {"object":{"sha":remote[0]}}
        raise AssertionError(path)
    with patch.object(m,"control_state",return_value=ctl),patch.object(m,"last_release",return_value={"status":"rolled_back","job":job}),patch.object(m,"ledger_entry",return_value={}),patch.object(m,"git",side_effect=git),patch.object(m,"validate_diff"),patch.object(m,"healthy",return_value=True),patch.object(m,"api",side_effect=api),patch.object(m,"safe_dir",return_value=9),patch.object(m,"write_result"),patch.object(m.os,"close"):
        assert target[:12] in m.reconcile_rollback(ctl)
    assert current[0]==target and remote[0]==target
    assert writes[0][1]["parents"]==[MERGED] and writes[0][1]["tree"]==tree

def test_ack_reconciled_preserves_pause():
    m=installer_module()
    ctl={"epoch":1,"action":"rollback"}
    with patch.object(m,"control_state",return_value=ctl),patch.object(m,"previous_ack",return_value={**ctl,"status":"done","resume_blocked":True}),patch.object(m,"needs_reconcile",return_value=False),patch.object(m,"git",return_value=""),patch.object(m,"ack_control") as ack:
        m.acknowledge_reconciled()
        assert ack.call_args.args[0]==ctl


def test_multiservice_update_stops_workers_first_and_restores_exact_group():
    m=installer_module()
    current=[BASE_SHA]
    actions=[]
    names=[m.SERVICE,*m.WORKERS]
    def git(*args):
        if args[:2]==("remote","get-url"):
            return m.ORIGIN
        if args[0]=="status":
            return ""
        if args==("rev-parse","HEAD"):
            return current[0]
        if args==("rev-parse","FETCH_HEAD"):
            return MERGED
        if args[0]=="merge":
            current[0]=MERGED
        if args[0]=="reset":
            current[0]=BASE_SHA
        return ""
    with patch.object(m,"guard"),patch.object(m,"validate_remote"),patch.object(m,"validate_diff"),patch.object(m,"ledger_entry",return_value={}),patch.object(m,"service_group",return_value=names),patch.object(m,"worker_quiet"),patch.object(m,"record_release") as ledger,patch.object(m,"backup",return_value="/tmp/test.sqlite"),patch.object(m,"git",side_effect=git),patch.object(m,"system",side_effect=lambda *a:actions.append(a)),patch.object(m,"group_healthy",side_effect=[False,True]):
        with pytest.raises(m.InstallError,match="Предыдущий код восстановлен"):
            m.install(install_job())
    assert current[0]==BASE_SHA
    sequence=[("stop",n) for n in reversed(names)]+[("start",n) for n in names]
    assert actions==sequence*2
    assert ledger.call_args_list[0].args==(install_job(),"installing",names)
    assert ledger.call_args_list[-1].args==(install_job(),"aborted",names)
