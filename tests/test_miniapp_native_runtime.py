from datetime import datetime,timedelta,timezone
import json
import secrets
import uuid
import pytest
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.db import connect,transaction
from app import miniapp_native_identity as ident, miniapp_browser_link as proof
from app.services.member_accounts import issue_session,MEMBER_COOKIE_NAME
from app.services.jackside_issues import create_issue,ensure_issue_campaign

INSTANCE="synthetic-source-v1"
AUTH={"Authorization":"Bearer "+"n"*40}
URL="/api/miniapp-bridge/v3/play"


@pytest.fixture
def native(tmp_path,monkeypatch):
    cfg={"HJC_MINIAPP_BRIDGE_ENABLED":"true","HJC_MINIAPP_BRIDGE_TOKEN":"r"*40,
        "HJC_MINIAPP_BRIDGE_INSTANCE":INSTANCE,"HJC_MINIAPP_BRIDGE_HOSTS":"testserver",
        "HJC_MINIAPP_LINK_ENABLED":"true","HJC_MINIAPP_LINK_TOKEN":"l"*40,
        "HJC_MINIAPP_LINK_MEMBER_ORIGIN":"https://testserver","HJC_MINIAPP_BROWSER_LINK_ENABLED":"true",
        "HJC_MINIAPP_BROWSER_LINK_TOKEN":"v"*40,"HJC_MINIAPP_NATIVE_ENABLED":"true",
        "HJC_MINIAPP_NATIVE_TOKEN":"n"*40,"HJC_MINIAPP_NATIVE_BROWSER_BINDING_ENABLED":"true"}
    for k,v in cfg.items():monkeypatch.setenv(k,v)
    settings=Settings(db_path=tmp_path/"native.sqlite",secret_key="synthetic-native-secret-key-long-enough",
        admin_pin="2468",secure_cookie=True,member_portal_enabled=True,timezone_name="Europe/Moscow")
    app=create_app(settings)
    client=TestClient(app,base_url="https://testserver")
    with transaction(settings.db_path) as conn:
        def seed(tg,i):
            cid=conn.execute("INSERT INTO clients(first_name,telegram_user_id,source) VALUES(?,?,'test')",(f"Test {i}",tg)).lastrowid
            aid=conn.execute("""INSERT INTO member_accounts(client_id,email,email_normalized,password_hash,email_verified_at)
                VALUES(?,?,?,?,CURRENT_TIMESTAMP)""",(cid,f"{i}@example.invalid",f"{i}@example.invalid","test-hash")).lastrowid
            for doc in conn.execute("SELECT id,code,version FROM legal_documents WHERE is_active=1").fetchall():
                conn.execute("""INSERT INTO member_consents(account_id,document_id,document_code,document_version,ip_hash,user_agent)
                    VALUES(?,?,?,?,'test','test')""",(aid,doc["id"],doc["code"],doc["version"]))
            token=issue_session(conn,secret_key=settings.secret_key,account_id=aid,session_version=1,days=1,ip_hash="test",user_agent="test")
            return cid,aid,token
        a=seed("123456",1)
        b=seed(None,2)
        now=datetime.now(timezone.utc)
        issue=create_issue(conn,issue_date_value=now.astimezone(__import__("zoneinfo").ZoneInfo("Europe/Moscow")).date(),
                           starts_at=now-timedelta(seconds=5),title="Synthetic native main")
        camp=ensure_issue_campaign(conn,issue=issue)
        code=camp["code"]
        conn.execute("UPDATE quiz_campaigns SET is_active=1 WHERE code=?",(code,))
        conn.execute("UPDATE jackside_issues SET status='scheduled',published_at=CURRENT_TIMESTAMP WHERE id=?",(issue["id"],))
        for i in range(10):
            conn.execute("""INSERT INTO quiz_questions(campaign_code,code,type,title,accepted_text_answers_json,game_round,
                required,points,position,is_active) VALUES(?,?,'text',?,'["yes"]','main',1,1,?,1)""",(code,f"q{i}",f"Question {i}",i))
        conn.execute("""INSERT INTO quiz_questions(campaign_code,code,type,title,accepted_text_answers_json,game_round,
            required,points,position,is_active) VALUES(?,'final','text','Final','["yes"]','final',1,1,11,1)""",(code,))
    p={"identity_id":str(uuid.uuid4()),"source_instance":INSTANCE,"client_id":a[0],"telegram_id":"123456"}
    return settings,client,p,a,b,code


def call(client,p,action,**kw):
    return client.post(URL,json={"principal":p,"action":action,**kw},headers=AUTH)


def test_native_main_and_legacy_share_attempt_deadline_and_awards(native):
    settings,client,p,a,b,code=native
    lobby=call(client,p,"lobby")
    assert lobby.status_code==200,lobby.text
    assert lobby.json()["issue"]["campaign"]==code
    args={"campaign":code,"version":1}
    start=call(client,p,"start",**args)
    assert start.status_code==200,start.text
    state=start.json()
    assert state["state"]=="in_progress"
    assert "attempt_token" not in state and "questions" not in state
    assert state["question"]["id"]=="q0"
    aid=state["attempt_id"];deadline=state["deadline_at"]
    client.cookies.set(MEMBER_COOKIE_NAME,a[2])
    legacy=client.post("/api/quiz/start",json={"campaign":code})
    assert legacy.status_code==200,legacy.text
    assert legacy.json()["resumed"] is True
    assert legacy.json()["deadline_at"]==deadline
    assert call(client,p,"start",**args).json()["attempt_id"]==aid
    other={**p,"identity_id":str(uuid.uuid4()),"client_id":b[0]}
    assert call(client,other,"answer",**args,attempt_id=aid,question_id="q0",answer="yes").status_code==404
    for i in range(10):
        state=call(client,p,"answer",**args,attempt_id=aid,question_id=f"q{i}",answer="yes")
        assert state.status_code==200,state.text
    assert state.json()["state"]=="finish_required"
    finish=call(client,p,"finish",**args,attempt_id=aid)
    assert finish.status_code==200,finish.text
    assert finish.json()["state"]=="submitted"
    result=finish.json()["result"]
    assert result["correct_count"]==10 and result["main_round_completed"] and result["jackcoin_awarded"]>0
    assert call(client,p,"state",**args).json()["result"]==result
    assert call(client,p,"finish",**args,attempt_id=aid).status_code==409
    final=call(client,p,"final_status",**args)
    assert final.status_code==200,final.text
    assert final.json()["state"] in {"lobby","not_eligible","not_qualified","final_question","unavailable","cancelled","winner"}
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM quiz_attempts WHERE client_id=?",(a[0],)).fetchone()[0]==1
        assert conn.execute("SELECT COUNT(*) FROM quiz_submissions WHERE client_id=?",(a[0],)).fetchone()[0]==1
        assert conn.execute("SELECT SUM(amount) FROM jackcoin_ledger WHERE client_id=?",(a[0],)).fetchone()[0]==result["jackcoin_awarded"]
        assert conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]==2


def test_browser_activation_exact_retry_and_source_revocation(native):
    settings,client,p,a,b,code=native
    target=secrets.token_urlsafe(32)
    c=proof.issue(settings.db_path,settings,b[2],target)
    receipt=proof.redeem(settings.db_path,code=c,target_digest=proof.target_digest(target),source_instance=INSTANCE)
    q={k:receipt[k] for k in ("proof_id","client_id","source_account_id","source_instance","target_digest")}
    q.update(binding_id=str(uuid.uuid4()),identity_id=str(uuid.uuid4()))
    url="/api/miniapp-bridge/v3/activate"
    response=client.post(url,json=q,headers=AUTH)
    assert response.status_code==200,response.text
    assert client.post(url,json=q,headers=AUTH).json()==response.json()
    assert client.post(url,json={**q,"target_digest":"0"*64},headers=AUTH).status_code==404
    assert client.post(url,json={**q,"identity_id":str(uuid.uuid4())},headers=AUTH).status_code==404
    principal={k:q[k] for k in ("binding_id","identity_id","source_instance","client_id","source_account_id")}
    assert call(client,principal,"lobby").status_code==200
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE member_accounts SET session_version=session_version+1 WHERE id=?",(b[1],))
    assert call(client,principal,"lobby").status_code==404
    assert client.post(url,json=q,headers=AUTH).status_code==404


def test_native_machine_credential_and_scope_fail_closed(native,monkeypatch):
    settings,client,p,a,b,code=native
    assert client.post(URL,json={"principal":p,"action":"lobby"}).status_code==401
    assert client.post(URL,json={"principal":p,"action":"lobby"},headers={"Authorization":"Bearer "+"r"*40}).status_code==401
    assert call(client,p,"state",campaign=code,version=2).status_code==409
    assert call(client,p,"start",campaign=code,version=1,attempt_id=1).status_code==400
    assert client.post("/api/quiz/start",json={"campaign":code},headers={"X-HJ-Native-Principal":json.dumps(p)}).status_code==401
    monkeypatch.setenv("HJC_MINIAPP_NATIVE_ENABLED","false")
    assert call(client,p,"lobby").status_code==404

def test_native_current_visual_question_is_scoped_raster_not_url(native):
    import base64
    from app.miniapp_native_media import raster
    settings,client,p,a,b,code=native
    png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2kAAAAASUVORK5CYII=")
    path=f"/quiz-media/{code}/"+"a"*32+".png"
    directory=settings.db_path.parent/"quiz-media"/code
    directory.mkdir(parents=True,exist_ok=True)
    (directory/("a"*32+".png")).write_bytes(png)
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE quiz_questions SET visual_type='photo',image_path=? WHERE campaign_code=? AND code='q0'",(path,code))
    args={"campaign":code,"version":1}
    response=call(client,p,"start",**args)
    assert response.status_code==200,response.text
    question=response.json()["question"]
    assert question["image"]=={"mime":"image/png","data":base64.b64encode(png).decode()}
    assert "image_path" not in question and "background_image" not in question["section"]
    assert path not in response.text
    for invalid in ("https://example.invalid/x.png","/quiz-media/../secret.png",f"/quiz-media/other/{'a'*32}.png"):
        with pytest.raises(Exception):raster(settings.db_path,code,invalid)


def test_missing_image_prevents_new_attempt(native):
    settings,client,p,a,b,code=native
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE quiz_questions SET visual_type='photo',image_path=? WHERE campaign_code=? AND code='q0'",
                     (f"/quiz-media/{code}/{'b'*32}.png",code))
    assert call(client,p,"start",campaign=code,version=1).status_code==409
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM quiz_attempts").fetchone()[0]==0


def test_native_final_answer_and_persisted_result_share_canonical_ledger(native,monkeypatch):
    from app import main_impl
    settings,client,p,a,b,code=native
    now=datetime.now(timezone.utc)
    starts=now-timedelta(minutes=5,seconds=16)
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE jackside_issues SET starts_at=? WHERE campaign_code=?",(starts.isoformat(),code))
        issue=conn.execute("SELECT * FROM jackside_issues WHERE campaign_code=?",(code,)).fetchone()
        ensure_issue_campaign(conn,issue=issue)
        sid=conn.execute("""INSERT INTO quiz_submissions(campaign_code,campaign_version,client_id,
            phone_raw,phone_local,answers_json,correct_count,max_correct_count,completion_time_ms,
            main_prize_eligible,main_round_completed,jackcoin_awarded,ip_hash)
            VALUES(?,1,?,'+79990000001','9990000001','{}',10,10,90000,1,1,140,'test')""",(code,a[0])).lastrowid
        conn.execute("""INSERT INTO jackcoin_ledger(client_id,amount,operation_type,source_type,source_id,idempotency_key,comment)
            VALUES(?,140,'earn','daily_414',?,?,'synthetic main')""",(a[0],str(sid),f"daily_414:submission:{sid}"))
    args={"campaign":code,"version":1}
    status=call(client,p,"final_status",**args)
    assert status.status_code==200,status.text
    assert status.json()["state"]=="final_question",status.text
    answered=call(client,p,"final_answer",**args,question_index=0,answer="yes")
    assert answered.status_code==200,answered.text
    # Advance only the test engine clock; no waits or production clock changes.
    class Future(datetime):
        @classmethod
        def now(cls,tz=None):
            return now+timedelta(seconds=40) if tz else (now+timedelta(seconds=40)).replace(tzinfo=None)
    monkeypatch.setattr(main_impl,"datetime",Future)
    final=call(client,p,"final_status",**args)
    assert final.status_code==200,final.text
    result=final.json()
    assert result["state"]=="winner",result
    assert result["issue_jackcoin_total"]==414,result
    assert result["issue_jackcoin_breakdown"]["main"]==140
    assert call(client,p,"final_status",**args).json()["issue_jackcoin_total"]==414
    client.cookies.set(MEMBER_COOKIE_NAME,a[2])
    web=client.get("/api/jackside/final-outcome",params={"campaign":code})
    assert web.status_code==200,web.text
    assert web.json()["issue_jackcoin_total"]==result["issue_jackcoin_total"]
    # A later submission must not replace the exact finalist submission used by settlement.
    with transaction(settings.db_path) as conn:
        conn.execute("""INSERT INTO quiz_submissions(campaign_code,campaign_version,client_id,
            phone_raw,phone_local,answers_json,correct_count,max_correct_count,main_round_completed,
            jackcoin_awarded,ip_hash) VALUES(?,1,?,'synthetic','synthetic','{}',1,10,1,0,'test')""",(code,a[0]))
    assert call(client,p,"final_status",**args).json()["issue_jackcoin_total"]==414
    history=call(client,p,"history",offset=0)
    assert history.status_code==200,history.text
    assert len(history.json()["items"])==1
    assert history.json()["items"][0]["final_state"]=="winner"
    assert history.json()["items"][0]["issue_jackcoin_total"]==414
    assert "answers_json" not in history.text
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily_414_final_tables WHERE campaign_code=?",(code,)).fetchone()[0]==1
        assert conn.execute("SELECT COUNT(*) FROM daily_414_final_answers").fetchone()[0]==1
        assert conn.execute("SELECT SUM(amount) FROM jackcoin_ledger WHERE client_id=?",(a[0],)).fetchone()[0]==414


def test_native_vault_purchase_retry_and_irreversible_activation(native,monkeypatch):
    settings,client,p,a,b,code=native
    monkeypatch.setenv("HJC_MINIAPP_NATIVE_VAULT_ENABLED","true")
    with transaction(settings.db_path) as conn:
        conn.execute("""INSERT INTO jackcoin_ledger(client_id,amount,operation_type,source_type,source_id,idempotency_key,comment)
            VALUES(?,100,'earn','test','1','synthetic:credit','synthetic')""",(a[0],))
        rid=conn.execute("""INSERT INTO vault_catalog_rewards(code,title,category,price_jc,validity_days,inventory_total,is_active)
            VALUES('synthetic-card','Synthetic reward','club',30,30,1,1)""").lastrowid
    def v(action,**kw):
        return client.post("/api/miniapp-bridge/v3/vault",json={"principal":p,"action":action,**kw},headers=AUTH)
    catalog=v("catalog",offset=0)
    assert catalog.status_code==200,catalog.text
    assert catalog.json()["jc_balance"]==100
    assert next(i for i in catalog.json()["items"] if i["id"]==rid)["affordable"]
    op=str(uuid.uuid4())
    args={"operation_id":op,"catalog_reward_id":rid,"expected_price_jc":30}
    bought=v("purchase",**args)
    assert bought.status_code==200,bought.text
    receipt=bought.json()
    assert receipt["jc_balance"]==70
    assert v("purchase",**args).json()==receipt
    assert v("operation",operation_id=op).json()==receipt
    assert v("purchase",**{**args,"expected_price_jc":31}).status_code==409
    assert v("cancel",operation_id=op).json()==receipt
    abandoned=str(uuid.uuid4())
    assert v("operation",operation_id=abandoned).json()["status"]=="not_recorded"
    assert v("cancel",operation_id=abandoned).json()["status"]=="cancelled"
    assert v("purchase",**{**args,"operation_id":abandoned}).status_code==409
    assert v("operation",operation_id=abandoned).json()["status"]=="cancelled"
    assert v("purchase",**{**args,"operation_id":str(uuid.uuid4())}).status_code==409
    card=receipt["card_id"]
    assert v("card",card_id=card).status_code==409
    activation=str(uuid.uuid4())
    opened=v("activate",operation_id=activation,card_id=card)
    assert opened.status_code==200,opened.text
    qr=v("card",card_id=card)
    assert qr.status_code==200,qr.text
    assert len(qr.json()["activation_code"])==4
    assert qr.json()["image"]["mime"]=="image/png"
    assert v("activate",operation_id=activation,card_id=card).json()==opened.json()
    assert v("card",card_id=card).json()==qr.json()
    import base64
    client.cookies.set(MEMBER_COOKIE_NAME,a[2])
    legacy_qr=client.get(f"/account/rewards/{card}/qr.png")
    assert legacy_qr.status_code==200,legacy_qr.text
    assert legacy_qr.content==base64.b64decode(qr.json()["image"]["data"])
    other={**p,"identity_id":str(uuid.uuid4()),"client_id":b[0]}
    assert client.post("/api/miniapp-bridge/v3/vault",json={"principal":other,"action":"card","card_id":card},headers=AUTH).status_code==404
    with transaction(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM vault_member_rewards WHERE client_id=?",(a[0],)).fetchone()[0]==1
        assert conn.execute("SELECT COUNT(*) FROM jackcoin_ledger WHERE client_id=? AND source_type='vault_reward'",(a[0],)).fetchone()[0]==1
        conn.execute("UPDATE vault_member_rewards SET activation_expires_at=? WHERE id=?",
            ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(),card))
    cards=v("cards",offset=0)
    assert cards.status_code==200,cards.text
    item=next(i for i in cards.json()["items"] if i["id"]==card)
    assert item["status"]=="redeemed" and not item["can_activate"]
    assert v("card",card_id=card).status_code==409
    assert v("activate",operation_id=str(uuid.uuid4()),card_id=card).status_code==409


def test_native_revocation_tombstone_blocks_late_activation(native):
    settings,client,p,a,b,code=native
    target=secrets.token_urlsafe(32)
    c=proof.issue(settings.db_path,settings,b[2],target)
    receipt=proof.redeem(settings.db_path,code=c,target_digest=proof.target_digest(target),source_instance=INSTANCE)
    q={k:receipt[k] for k in ("proof_id","client_id","source_account_id","source_instance","target_digest")}
    q.update(binding_id=str(uuid.uuid4()),identity_id=str(uuid.uuid4()))
    url="/api/miniapp-bridge/v3/revoke"
    revoked=client.post(url,json=q,headers=AUTH)
    assert revoked.status_code==200,revoked.text
    assert revoked.json()["revoked"] is True
    assert client.post(url,json=q,headers=AUTH).json()==revoked.json()
    assert client.post(url,json={**q,"identity_id":str(uuid.uuid4())},headers=AUTH).status_code==404
    assert client.post("/api/miniapp-bridge/v3/activate",json=q,headers=AUTH).status_code==404
    assert client.post("/api/miniapp-bridge/v3/activate",json={**q,"binding_id":str(uuid.uuid4())},headers=AUTH).status_code==404


def test_native_history_version_scoped_and_read_only(native):
    settings,client,p,a,b,code=native
    with transaction(settings.db_path) as conn:
        for cid,version,score,duplicate in [(a[0],1,5,0),(a[0],1,8,0),(a[0],1,10,1),(a[0],2,6,0),(b[0],1,10,0)]:
            conn.execute("""INSERT INTO quiz_submissions(campaign_code,campaign_version,client_id,phone_raw,phone_local,
                answers_json,correct_count,max_correct_count,is_duplicate,main_round_completed,jackcoin_awarded,ip_hash)
                VALUES(?,?,?,'synthetic','synthetic','{}',?,10,?,1,?,'test')""",(code,version,cid,score,duplicate,score*10))
        conn.execute("UPDATE quiz_campaigns SET is_active=0,archived_at=CURRENT_TIMESTAMP WHERE code=?",(code,))
    history=call(client,p,"history",offset=0)
    assert history.status_code==200,history.text
    rows=history.json()["items"]
    assert len(rows)==2
    assert {row["version"]:row["correct_count"] for row in rows}=={1:8,2:6}
    assert all(row["issue_jackcoin_total"] is None for row in rows)
    assert call(client,p,"history",offset=50).json()["items"]==[]
    with connect(settings.db_path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM quiz_submissions").fetchone()[0]==5
        assert conn.execute("SELECT COUNT(*) FROM jackcoin_ledger").fetchone()[0]==0


def test_rank_evidence_uses_only_exact_modern_member_submissions(native,monkeypatch):
    settings,client,p,a,b,code=native
    url="/api/miniapp-bridge/v3/rank-evidence"
    body={"principal":p}
    assert client.post(url,json=body,headers=AUTH).status_code==404
    monkeypatch.setenv("HJC_MINIAPP_RANK_EVIDENCE_ENABLED","true")
    assert client.post(url,json=body).status_code==401
    args={"campaign":code,"version":1}
    started=call(client,p,"start",**args).json()
    aid=started["attempt_id"]
    for i in range(10):
        assert call(client,p,"answer",**args,attempt_id=aid,question_id=f"q{i}",answer="yes").status_code==200
    assert call(client,p,"finish",**args,attempt_id=aid).status_code==200
    with transaction(settings.db_path) as conn:
        conn.execute("INSERT INTO referral_qualification_progress(referrer_client_id,invited_client_id) VALUES(?,?)",(a[0],b[0]))
        conn.execute("""INSERT INTO quiz_submissions(campaign_code,client_id,phone_raw,phone_local,answers_json,
            correct_count,max_correct_count,ip_hash) VALUES(?,?,'synthetic','synthetic','{}',10,10,'test')""",(code,a[0]))
    res=client.post(url,json=body,headers=AUTH)
    assert res.status_code==200,res.text
    data=res.json()
    assert data["coverage"]=="modern_member_attempts_partial" and data["unmatched_submissions"]==1
    assert data["first_recorded_completion"]["submission_id"]==data["attempts"][0]["submission_id"]
    assert len(data["attempts"])==1 and data["attempts"][0]["attempt_id"]==aid
    assert data["attempts"][0]["perfect"] is True and data["attempts"][0]["first_recorded_attempt"] is True
    assert data["referrals"][0]["inviter_id"]==a[0] and data["referrals"][0]["invitee_id"]==b[0]
    assert "answers_json" not in res.text and "phone_raw" not in res.text and "token_hash" not in res.text
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE quiz_submissions SET correct_count=9 WHERE attempt_id=?",(aid,))
    res=client.post(url,json=body,headers=AUTH)
    assert res.status_code==200 and res.json()["attempts"]==[] and res.json()["excluded_attempts"]==1
    assert client.post(url,json={"principal":{**p,"client_id":b[0]}},headers=AUTH).status_code==404


def test_rank_evidence_does_not_hide_earlier_legacy_completion(native,monkeypatch):
    settings,client,p,a,b,code=native
    monkeypatch.setenv("HJC_MINIAPP_RANK_EVIDENCE_ENABLED","true")
    with transaction(settings.db_path) as conn:
        old=conn.execute("""INSERT INTO quiz_submissions(campaign_code,client_id,phone_raw,phone_local,answers_json,
            correct_count,max_correct_count,ip_hash,created_at) VALUES('legacy',?,'synthetic','synthetic','{}',1,1,'test','2020-01-01 10:00:00')""",(a[0],)).lastrowid
    data=client.post("/api/miniapp-bridge/v3/rank-evidence",json={"principal":p},headers=AUTH).json()
    assert data["attempts"]==[]
    assert data["first_recorded_completion"]=={"submission_id":old,"recorded_at":"2020-01-01T10:00:00+00:00"}


def test_native_summary_same_observations_and_browser_binding(native,monkeypatch):
    settings,client,p,a,b,code=native
    prefix="/api/miniapp-bridge/v3/"
    assert client.post(prefix+"member-summary",json={"principal":p},headers=AUTH).status_code==404
    monkeypatch.setenv("HJC_MINIAPP_NATIVE_SUMMARY_ENABLED","true")
    assert client.post(prefix+"member-summary",json={"principal":p},headers={"Authorization":"Bearer "+"r"*40}).status_code==401
    for route in ("member-summary","growth-summary"):
        legacy=client.post("/api/miniapp-bridge/v1/"+route,json={
            "source_instance":INSTANCE,"client_id":a[0],"telegram_id":"123456"},
            headers={"Authorization":"Bearer "+"r"*40})
        response=client.post(prefix+route,json={"principal":p},headers=AUTH)
        assert legacy.status_code==response.status_code==200
        assert {k:v for k,v in legacy.json().items() if k not in {"schema_version","telegram_id"}}=={k:v for k,v in response.json().items() if k not in {"schema_version","identity_id"}}
    target=secrets.token_urlsafe(32)
    c=proof.issue(settings.db_path,settings,b[2],target)
    receipt=proof.redeem(settings.db_path,code=c,target_digest=proof.target_digest(target),source_instance=INSTANCE)
    q={k:receipt[k] for k in ("proof_id","client_id","source_account_id","source_instance","target_digest")}
    q.update(binding_id=str(uuid.uuid4()),identity_id=str(uuid.uuid4()))
    assert client.post(prefix+"activate",json=q,headers=AUTH).status_code==200
    principal={k:q[k] for k in ("binding_id","identity_id","source_instance","client_id","source_account_id")}
    with connect(settings.db_path) as conn:
        before={table:conn.execute("SELECT COUNT(*) FROM "+table).fetchone()[0] for table in ("clients","jackcoin_ledger","quiz_attempts","quiz_submissions")}
    for route,field in (("member-summary","jc_balance"),("growth-summary","attributed_direct")):
        result=client.post(prefix+route,json={"principal":principal},headers=AUTH)
        assert result.status_code==200,result.text
        assert result.json()[field]==0
        assert result.json()["identity_id"]==principal["identity_id"]
        wrong=dict(principal,client_id=a[0])
        assert client.post(prefix+route,json={"principal":wrong},headers=AUTH).status_code==404
    with connect(settings.db_path) as conn:
        assert before=={table:conn.execute("SELECT COUNT(*) FROM "+table).fetchone()[0] for table in before}
    with transaction(settings.db_path) as conn:
        conn.execute("UPDATE member_accounts SET session_version=session_version+1 WHERE id=?",(b[1],))
    for route in ("member-summary","growth-summary"):
        assert client.post(prefix+route,json={"principal":principal},headers=AUTH).status_code==404
