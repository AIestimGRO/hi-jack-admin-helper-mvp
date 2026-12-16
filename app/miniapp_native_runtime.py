"""Bounded internal delegation to the actual daily JACKSIDE engine.

No source cookie, token hash, attempt token, answer key or raw member ID is
returned. All actions use the existing attempts, final table and JC ledger.
"""
import inspect
import json
from contextlib import closing
from datetime import datetime, timezone
from typing import Literal
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request as InternalRequest
from app.db import connect, transaction
from app import miniapp_native_identity as ident, miniapp_native_media as media
from app.jackside_multi_runtime import current_featured_issue_runtime,public_daily_questions_flexible,_final_prize_settlement_pending
from app.jackside_final_outcome_only import _issue_jackcoin_breakdown,_final_answer_result,_issued_superprize
from app.services.quiz import public_questions
from app.jackside_anticheat import apply_visibility_skip

ACTION=Literal["lobby","history","state","start","answer","finish","visibility_skip","final_status","final_answer"]


class Play(BaseModel):
    model_config=ConfigDict(extra="forbid")
    principal:ident.Principal
    action:ACTION
    campaign:str|None=Field(default=None,min_length=1,max_length=100,pattern=r"^[A-Za-z0-9_-]+$")
    version:int|None=Field(default=None,strict=True,gt=0,le=2**31-1)
    attempt_id:int|None=Field(default=None,strict=True,gt=0,le=2**63-1)
    question_id:str|None=Field(default=None,min_length=1,max_length=100)
    question_index:int|None=Field(default=None,strict=True,ge=0,le=999)
    answer:str|list[str]|None=None
    hidden_ms:int|None=Field(default=None,strict=True,ge=0,le=86400000)
    offset:int|None=Field(default=None,strict=True,ge=0,le=100000)

    def validate_action(self):
        required={
            "lobby":set(),"history":{"offset"},"state":{"campaign","version"},"start":{"campaign","version"},
            "answer":{"campaign","version","attempt_id","question_id","answer"},
            "finish":{"campaign","version","attempt_id"},"visibility_skip":{"campaign","version","attempt_id","question_id","hidden_ms"},
            "final_status":{"campaign","version"},"final_answer":{"campaign","version","question_index","answer"},
        }[self.action]
        provided={k for k in ("campaign","version","attempt_id","question_id","question_index","answer","hidden_ms","offset") if getattr(self,k) is not None}
        if provided!=required:
            raise HTTPException(400,"invalid_action")
        if isinstance(self.answer,list):
            if len(self.answer)>30 or any(len(x)>300 for x in self.answer):
                raise HTTPException(400,"invalid_answer")
        elif isinstance(self.answer,str) and len(self.answer)>500:
            raise HTTPException(400,"invalid_answer")


def _endpoint(app,path,method):
    matches=[r.endpoint for r in app.routes if isinstance(r,APIRoute) and r.path==path and method in (r.methods or set())]
    if len(matches)!=1:
        raise RuntimeError("native_runtime_route_unavailable:"+path)
    return matches[0]


async def _call(app, outer, d, path, method, payload=None, **kwargs):
    endpoint=_endpoint(app,path,method)
    body=json.dumps(payload or {},ensure_ascii=False).encode("utf-8")
    scope={"type":"http","http_version":"1.1","method":method,"scheme":"https","path":path,
           "raw_path":path.encode("ascii"),"query_string":b"","root_path":"",
           "headers":[(b"content-type",b"application/json"),(b"content-length",str(len(body)).encode("ascii"))],
           "server":("native.internal",443),"client":("127.0.0.1",0),"session":{},"app":app}
    ident.install_scope(scope,d)
    async def receive():
        return {"type":"http.request","body":body,"more_body":False}
    result=endpoint(InternalRequest(scope,receive),**kwargs)
    if inspect.isawaitable(result):
        result=await result
    if isinstance(result,JSONResponse):
        if result.status_code!=200:
            raise HTTPException(result.status_code,"engine_rejected")
        result=json.loads(result.body)
    if not isinstance(result,dict):
        raise HTTPException(503,"engine_unavailable")
    return result


def _projection(conn,d):
    ident.verify(conn,d)
    row=conn.execute("""SELECT * FROM quiz_attempts WHERE client_id=? AND campaign_code=? AND campaign_version=?
        ORDER BY id DESC LIMIT 1""",(d.principal.client_id,d.campaign,d.version)).fetchone()
    now=datetime.now(timezone.utc)
    base={"server_now":now.isoformat(),"campaign":d.campaign,"version":d.version}
    if not row:
        return {**base,"state":"not_started"}
    if row["status"]=="submitted":
        sub=conn.execute("""SELECT correct_count,max_correct_count,main_round_completed,timed_out,jackcoin_awarded,
            main_prize_eligible,completion_time_ms FROM quiz_submissions WHERE attempt_id=? AND client_id=?""",
            (row["id"],d.principal.client_id)).fetchone()
        if not sub:
            raise HTTPException(503,"result_unavailable")
        return {**base,"state":"submitted","attempt_id":row["id"],"result":{
            "correct_count":int(sub["correct_count"] or 0),"max_correct_count":int(sub["max_correct_count"] or 0),
            "main_round_completed":bool(sub["main_round_completed"]),"timed_out":bool(sub["timed_out"]),
            "jackcoin_awarded":int(sub["jackcoin_awarded"] or 0),"main_prize_eligible":bool(sub["main_prize_eligible"]),
            "completion_time_ms":sub["completion_time_ms"]}}
    if row["status"]!="in_progress":
        return {**base,"state":"closed","attempt_id":row["id"]}
    questions=json.loads(row["questions_snapshot_json"] or "[]")
    answers=json.loads(row["answers_json"] or "{}")
    public=public_daily_questions_flexible(public_questions(questions))
    if not public or len(public)!=len(questions):
        raise HTTPException(503,"snapshot_unavailable")
    index=int(row["current_index"] or 0)
    deadline=row["attempt_deadline_at"]
    expired=bool(deadline and now>=datetime.fromisoformat(deadline))
    finished=all(q["id"] in answers for q in questions)
    base={**base,"attempt_id":row["id"],"deadline_at":deadline,"total":len(public),
          "answered_count":sum(q["id"] in answers for q in questions),"current_index":min(index,len(public)-1)}
    if expired or finished or index>=len(public):
        return {**base,"state":"finish_required"}
    question=public[index]
    # Only current question; the caller attaches validated raster media.
    return {**base,"state":"in_progress","question":question}


def _lobby(conn,principal):
    ident.member(conn,principal)
    now=datetime.now(timezone.utc)
    issue=current_featured_issue_runtime(conn,now=now,read_only_modern=True)
    item=None
    if issue:
        campaign=conn.execute("SELECT current_version FROM quiz_campaigns WHERE code=?",(issue["campaign_code"],)).fetchone()
        d=ident.Delegation(principal,issue["campaign_code"],int(campaign["current_version"] or 1))
        state=_projection(conn,d)
        item={"id":int(issue["id"]),"title":str(issue["title"])[:160],"campaign":d.campaign,"version":d.version,
              "status":issue["status"],"starts_at":issue["starts_at"],"ends_at":issue["ends_at"],
              "main_question_count":int(issue["main_question_count"]),"participation":state["state"]}
    balance=conn.execute("SELECT COALESCE(SUM(amount),0) FROM jackcoin_ledger WHERE client_id=?",(principal.client_id,)).fetchone()[0]
    counts=conn.execute("""SELECT COUNT(*),COALESCE(SUM(CASE WHEN correct_count=max_correct_count THEN 1 ELSE 0 END),0)
        FROM quiz_submissions WHERE client_id=? AND main_round_completed=1 AND max_correct_count>0
        AND is_duplicate=0 AND timed_out=0""",(principal.client_id,)).fetchone()
    return {"server_now":now.isoformat(),"issue":item,"jc_balance":int(balance),
        "recorded_completed_submissions":int(counts[0]),"recorded_perfect_submissions":int(counts[1])}


def _final_projection(result):
    allowed={"ok","campaign","campaign_version","server_now","starts_at","entry_window_seconds","question_seconds","table_size",
        "state","message","candidate","provisional_place","correct_count","max_correct_count","completion_time_ms",
        "jackcoin_awarded","standings","final_question_count","elimination_rule","candidate_count","min_finalists","online_count",
        "completed_count","outcome","seed","active_count","winner_count","prize_resolution","reward_title","reward_jackcoin",
        "reward_jackcoin_total","eliminated_question","heads_up","question_index","question_number","question_total",
        "question_started_at","question_deadline_at","answered","question"}
    return {k:v for k,v in result.items() if k in allowed}


def _terminal_final(conn,d):
    """Read the exact source table/version after canonical settlement."""
    ident.member(conn,d.principal)
    table=conn.execute("""SELECT * FROM daily_414_final_tables
        WHERE campaign_code=? AND campaign_version=?""",(d.campaign,d.version)).fetchone()
    if not table or table["status"]!="completed" or _final_prize_settlement_pending(table):
        return None
    finalist=conn.execute("""SELECT * FROM daily_414_finalists WHERE final_table_id=? AND client_id=?""",
        (table["id"],d.principal.client_id)).fetchone()
    submission=conn.execute("""SELECT s.* FROM quiz_submissions s
        WHERE s.campaign_code=? AND s.campaign_version=? AND s.client_id=? AND s.is_duplicate=0
        ORDER BY CASE WHEN s.id=? THEN 0 ELSE 1 END,s.id DESC LIMIT 1""",
        (d.campaign,d.version,d.principal.client_id,finalist["submission_id"] if finalist else None)).fetchone()
    if not submission:
        return None
    if finalist and submission["id"]!=finalist["submission_id"]:
        raise HTTPException(409,"Final submission is inconsistent")
    jc=_issue_jackcoin_breakdown(conn,table_id=table["id"],submission=submission,client_id=d.principal.client_id)
    outcome=str(table["outcome"] or "")
    result={"ok":True,"campaign":d.campaign,"campaign_version":d.version,
        "server_now":datetime.now(timezone.utc).isoformat(),"starts_at":table["starts_at"],
        "issue_jackcoin_total":jc["total"],"issue_jackcoin_breakdown":jc}
    if outcome=="cancelled":
        state,message="cancelled","Финальный стол не состоялся. Результат основной части сохранён."
    elif not finalist:
        state,message="not_qualified","В этот раз вы не вошли в финальный стол."
    elif outcome=="no_winner":
        state,message="no_winner","На последнем вопросе правильного ответа не было. Победителя нет."
    elif finalist["status"]=="winner":
        state,message="winner","Вы победили! Итог JACKCOIN за выпуск — %s JC." % jc["total"]
        reward=_issued_superprize(conn,table=table,client_id=d.principal.client_id)
        if reward:
            result["reward_title"]=reward["title"]
    else:
        correct,_=_final_answer_result(conn,table_id=table["id"],finalist=finalist)
        state="correct_not_first" if correct is True else "eliminated"
        message="Ответ верный, но победитель ответил раньше." if correct is True else "Финальный стол для вас завершён."
    return {**result,"state":state,"message":message}


def _read_terminal(db_path,d):
    with closing(connect(db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        return _terminal_final(conn,d)


def _media_gate(conn,d,db_path):
    # Verify uploaded main question media before opening a new attempt.
    import app.services.quiz as quiz
    active=conn.execute("""SELECT questions_snapshot_json FROM quiz_attempts
        WHERE client_id=? AND campaign_code=? AND campaign_version=? AND status='in_progress'
        ORDER BY id DESC LIMIT 1""",(d.principal.client_id,d.campaign,d.version)).fetchone()
    questions=json.loads(active[0]) if active else quiz.load_db_questions(conn,d.campaign)
    for q in questions:
        media.question(db_path,d.campaign,q,include=False)


def _with_media(db_path,d,result):
    if result.get("question"):
        result={**result,"question":media.question(db_path,d.campaign,result["question"])}
    return result


def _history(conn,principal,offset):
    """Own canonical release results only; no question snapshots or contact data.

    Each release/version appears once. Prefer the actual finalist submission
    when one exists, otherwise the most recent nonduplicate submission. Finals
    are read from their exact version and not recomputed in this projection.
    """
    ident.member(conn,principal)
    rows=conn.execute("""WITH ranked AS (
        SELECT s.*,c.title,
            ROW_NUMBER() OVER(PARTITION BY s.campaign_code,s.campaign_version
              ORDER BY CASE WHEN EXISTS(
                SELECT 1 FROM daily_414_finalists f JOIN daily_414_final_tables t ON t.id=f.final_table_id
                WHERE f.submission_id=s.id AND f.client_id=s.client_id AND t.campaign_code=s.campaign_code
                  AND t.campaign_version=s.campaign_version
              ) THEN 0 ELSE 1 END,s.id DESC) AS rn
        FROM quiz_submissions s JOIN quiz_campaigns c ON c.code=s.campaign_code
        WHERE s.client_id=? AND c.campaign_type='daily_414' AND s.is_duplicate=0
    ) SELECT * FROM ranked WHERE rn=1 ORDER BY created_at DESC,id DESC LIMIT 51 OFFSET ?""",
        (principal.client_id,offset)).fetchall()
    result=[]
    for row in rows[:50]:
        at=datetime.fromisoformat(row["created_at"])
        if at.tzinfo is None:
            at=at.replace(tzinfo=timezone.utc) # SQLite CURRENT_TIMESTAMP is UTC
        terminal=_terminal_final(conn,ident.Delegation(principal,row["campaign_code"],row["campaign_version"]))
        result.append({"campaign":row["campaign_code"],"version":row["campaign_version"],
            "title":str(row["title"])[:160],"submitted_at":at.isoformat(),
            "correct_count":int(row["correct_count"]),"max_correct_count":int(row["max_correct_count"]),
            "main_round_completed":bool(row["main_round_completed"]),"timed_out":bool(row["timed_out"]),
            "main_jackcoin_awarded":int(row["jackcoin_awarded"]),
            "final_state":terminal["state"] if terminal else None,
            "issue_jackcoin_total":terminal["issue_jackcoin_total"] if terminal else None})
    return {"items":result,"next_offset":offset+50 if len(rows)>50 else None}


async def play(app,request,q):
    q.validate_action()
    db_path=app.state.settings.db_path
    p=q.principal
    if q.action in {"lobby","history"}:
        with closing(connect(db_path)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            return _lobby(conn,p) if q.action=="lobby" else _history(conn,p,q.offset)
    d=ident.Delegation(p,q.campaign,q.version,q.attempt_id)
    with closing(connect(db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        if q.action=="final_status":
            terminal=_terminal_final(conn,d)
            if terminal is not None:
                return terminal
        ident.verify(conn,d)
        if q.action in {"state","start"}:
            current=_projection(conn,d)
            if q.action=="state":
                return _with_media(db_path,d,current)
            if current["state"]!="not_started":
                # Resume without rotating the web attempt token or changing
                # deadline/attempt number. Submitted results are read back.
                if current["state"]=="in_progress":
                    _media_gate(conn,d,db_path)
                return _with_media(db_path,d,current)
            feature=current_featured_issue_runtime(conn,now=datetime.now(timezone.utc),read_only_modern=True)
            if not feature or feature["campaign_code"]!=d.campaign or feature["status"]!="main_live":
                raise HTTPException(409,"release_not_live")
            _media_gate(conn,d,db_path)
        if q.action in {"answer","finish","visibility_skip"}:
            ident.attempt(conn,d)

    if q.action=="start":
        await _call(app,request,d,"/api/quiz/start","POST",{"campaign":d.campaign,"source":"miniapp_native"})
    elif q.action=="answer":
        await _call(app,request,d,"/api/quiz/answer","POST",{"question_id":q.question_id,"answer":q.answer})
    elif q.action=="finish":
        await _call(app,request,d,"/api/quiz/finish","POST",{})
    elif q.action=="visibility_skip":
        with transaction(db_path) as conn:
            row=ident.attempt(conn,d)
            # Same skip service as the existing website.
            try:
                result=apply_visibility_skip(conn,token_hash=row["token_hash"],question_id=q.question_id,hidden_ms=q.hidden_ms)
            except ValueError:
                raise HTTPException(409,"engine_rejected") from None
        if result.get("finish_required"):
            await _call(app,request,d,"/api/quiz/finish","POST",{})
    elif q.action=="final_status":
        result=await _call(app,request,d,"/api/quiz/final-table/status","GET",campaign=d.campaign)
        return _read_terminal(db_path,d) or _with_media(db_path,d,_final_projection(result))
    elif q.action=="final_answer":
        prior=await _call(app,request,d,"/api/quiz/final-table/status","GET",campaign=d.campaign)
        if prior.get("state")!="final_question" or prior.get("question_index")!=q.question_index:
            raise HTTPException(409,"question_changed")
        media.question(db_path,d.campaign,prior["question"],include=False)
        await _call(app,request,d,"/api/quiz/final-table/answer","POST",{"campaign":d.campaign,"question_index":q.question_index,"answer":q.answer})
        result=await _call(app,request,d,"/api/quiz/final-table/status","GET",campaign=d.campaign)
        return _read_terminal(db_path,d) or _with_media(db_path,d,_final_projection(result))
    with closing(connect(db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        return _with_media(db_path,d,_projection(conn,d))


def install_routes(api,app):
    from app.miniapp_self_link import install as install_self_link
    install_self_link(api,app)

    @api.post(ident.ACTIVATE)
    def activation(request:Request,query:ident.Activation):
        if ident.machine_auth(request)!=query.source_instance:
            raise ident.unavailable()
        return ident.activate(app.state.settings.db_path,query)

    @api.post(ident.REVOKE)
    def revocation(request:Request,query:ident.Activation):
        if ident.machine_auth(request)!=query.source_instance:
            raise ident.unavailable()
        return ident.revoke(app.state.settings.db_path,query)

    from app.miniapp_native_vault import install as install_vault
    install_vault(api,app)
    from app.miniapp_rank_evidence import install as install_rank_evidence
    install_rank_evidence(api,app)
    from app.miniapp_native_summary import install as install_summary
    install_summary(api,app)
    from app.miniapp_league import install as install_league
    install_league(api,app)

    @api.post(ident.PLAY)
    async def native_play(request:Request,query:Play):
        if ident.machine_auth(request)!=query.principal.source_instance:
            raise ident.unavailable()
        return await play(app,request,query)
