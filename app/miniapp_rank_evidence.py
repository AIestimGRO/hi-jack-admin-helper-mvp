"""Read-only evidence for draft rank rules, scoped to an existing verified member.

No awards, account creation, answers, contacts, ledger or inferred identity.
Modern published issue IDs are canonical across campaign versions. Historical
coverage is deliberately incomplete, and catalog completeness is not asserted.
"""
import json
import os
from collections import defaultdict
from contextlib import closing
from datetime import datetime,timezone
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,StrictBool
from app import miniapp_native_identity as ident
from app.db import connect
from app.services.quiz import score_answers

PATH=ident.PREFIX+"/rank-evidence"
LIMIT=2000


class Query(BaseModel):
    model_config=ConfigDict(extra="forbid")
    principal:ident.Principal
    milestones:StrictBool=False


def timestamp(value):
    dt=datetime.fromisoformat(value)
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).isoformat()


def closed_issues(conn):
    latest=conn.execute("""SELECT j.id FROM jackside_issues j JOIN quiz_campaigns q ON q.code=j.campaign_code
        WHERE j.status IN ('scheduled','published','closed','completed') AND q.campaign_type='daily_414'
        AND julianday(j.published_at)<julianday(j.ends_at) AND julianday(j.ends_at)<=julianday('now')
        ORDER BY julianday(j.ends_at) DESC,j.id DESC LIMIT 5""")
    return [r[0] for r in latest][::-1]


def first_answers(rows,verified,questions):
    """First recorded attempt per immutable question. Invalid earlier attempts block retries."""
    seen=set()
    total=0
    for row in rows:
        try:
            for q in json.loads(row["a_questions"]):
                pk=q.get("db_id")
                if type(pk) is not int or pk<=0 or pk in seen:
                    continue
                seen.add(pk)
                if (row["aid"] not in verified or questions.get(pk)!=(row["campaign_code"],q["id"])):
                    continue
                answers=json.loads(row["s_answers"])
                if q["id"] in answers and score_answers([q],answers)["correct_count"]==1:
                    total+=1
        except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
            return None
    return total


def evidence(db_path,principal,*,milestones=False):
    with closing(connect(db_path)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        member=ident.member(conn,principal)
        cid=int(member["client_id"])
        rows=conn.execute("""SELECT a.id AS aid,a.campaign_code,a.campaign_version,a.attempt_number,a.status AS attempt_status,
            a.identity_method,a.questions_snapshot_json AS a_questions,a.answers_json AS a_answers,a.finished_at,
            s.id AS sid,s.client_id AS s_client,s.campaign_code AS s_campaign,s.campaign_version AS s_version,
            s.questions_snapshot_json AS s_questions,s.answers_json AS s_answers,s.correct_count,s.max_correct_count,
            s.is_duplicate,s.main_round_completed,s.timed_out,j.id AS issue_id,j.status AS issue_status,j.published_at
            FROM quiz_attempts a LEFT JOIN quiz_submissions s ON s.attempt_id=a.id
            LEFT JOIN jackside_issues j ON j.campaign_code=a.campaign_code
            JOIN quiz_campaigns q ON q.code=a.campaign_code AND q.campaign_type='daily_414'
            WHERE a.client_id=? ORDER BY a.id LIMIT ?""",(cid,LIMIT+1)).fetchall()
        if len(rows)>LIMIT:
            raise HTTPException(409,"evidence_limit")
        groups=defaultdict(list)
        for row in rows:
            if row["issue_id"] is not None:
                groups[row["issue_id"]].append(row)
        events=[]
        excluded=0
        for row in rows:
            if (not row["issue_id"] or not row["published_at"] or row["issue_status"] in {"draft","cancelled","technical_review"}
                or row["attempt_status"]!="submitted" or row["identity_method"]!="member" or not row["finished_at"]
                or not row["sid"] or row["s_client"]!=cid or row["s_campaign"]!=row["campaign_code"] or row["s_version"]!=row["campaign_version"]
                or row["is_duplicate"] or not row["main_round_completed"] or row["timed_out"]):
                excluded+=1
                continue
            try:
                questions=json.loads(row["a_questions"])
                answers=json.loads(row["s_answers"])
                original=json.loads(row["a_answers"])
                if (not isinstance(questions,list) or not questions or len(questions)>1000
                    or questions!=json.loads(row["s_questions"]) or not isinstance(answers,dict) or not isinstance(original,dict)
                    or len({q["id"] for q in questions})!=len(questions)
                    or any(k not in answers or answers[k]!=v for k,v in original.items())):
                    raise ValueError()
                result=score_answers(questions,answers)
                if (result["max_correct_count"]<=0 or result["correct_count"]!=row["correct_count"]
                    or result["max_correct_count"]!=row["max_correct_count"]):
                    raise ValueError()
                finished=timestamp(row["finished_at"])
            except (ValueError,TypeError,KeyError,AttributeError,OverflowError):
                excluded+=1
                continue
            # A first-perfect candidate is not a global first-ever claim. All
            # attempts in the same recorded issue, including expired and other
            # versions, must agree there was only one attempt at this point.
            earlier=[x for x in groups[row["issue_id"]] if x["aid"]<row["aid"]]
            first=not earlier and row["attempt_number"]==1
            events.append({"attempt_id":row["aid"],"submission_id":row["sid"],"issue_id":row["issue_id"],
                "version":row["campaign_version"],"completed_at":finished,
                "perfect":result["correct_count"]==result["max_correct_count"],"first_recorded_attempt":first})
        # Both incoming and outgoing attribution edges; IDs only, no contacts.
        edges=conn.execute("""SELECT id,referrer_client_id,invited_client_id,created_at
            FROM referral_qualification_progress WHERE referrer_client_id=? OR invited_client_id=?
            ORDER BY id LIMIT ?""",(cid,cid,LIMIT+1)).fetchall()
        if len(edges)>LIMIT:
            raise HTTPException(409,"evidence_limit")
        referrals=[]
        for e in edges:
            if e["referrer_client_id"]==e["invited_client_id"]:
                raise HTTPException(409,"invalid_attribution")
            try:
                at=timestamp(e["created_at"])
            except (ValueError,TypeError):
                raise HTTPException(409,"invalid_attribution") from None
            referrals.append({"event_id":e["id"],"inviter_id":e["referrer_client_id"],"invitee_id":e["invited_client_id"],"recorded_at":at})
        # Earliest recorded completed submission across ALL source campaigns.
        # If it lacks verified modern evidence, the consumer cannot infer that
        # a later modern completion was the invitee's first.
        earliest=conn.execute("""SELECT id,created_at FROM quiz_submissions
            WHERE client_id=? AND main_round_completed=1 AND max_correct_count>0
                AND is_duplicate=0 AND timed_out=0 ORDER BY julianday(created_at),id LIMIT 1""",(cid,)).fetchone()
        first_recorded=None
        if earliest:
            try:
                first_recorded={"submission_id":earliest["id"],"recorded_at":timestamp(earliest["created_at"])}
            except (ValueError,TypeError):
                raise HTTPException(409,"invalid_completion_timestamp") from None
        # Legacy/unlinked submissions are counted only as missing coverage.
        unmatched=conn.execute("""SELECT COUNT(*) FROM quiz_submissions s LEFT JOIN quiz_attempts a ON a.id=s.attempt_id
            WHERE s.client_id=? AND (a.id IS NULL OR a.client_id IS NULL OR a.client_id<>s.client_id)""",(cid,)).fetchone()[0]
        data={"schema_version":1,"source_instance":principal.source_instance,"identity_id":str(principal.identity_id),
            "client_id":cid,"observed_at":datetime.now(timezone.utc).isoformat(),
            "coverage":"modern_member_attempts_partial","attempts":events,"referrals":referrals,
            "excluded_attempts":excluded,"unmatched_submissions":int(unmatched),"first_recorded_completion":first_recorded}
        if milestones:
            refs={r[0]:(r[1],r[2]) for r in conn.execute(
                "SELECT id,campaign_code,code FROM quiz_questions")}
            return {"evidence":data,"closed":closed_issues(conn),
                    "correct_first":first_answers(rows,{e["attempt_id"] for e in events},refs) if not unmatched else None}
        return data


def install(api,app):
    @api.post(PATH)
    def rank_evidence(request:Request,query:Query):
        flag="HJC_MINIAPP_MILESTONES_ENABLED" if query.milestones else "HJC_MINIAPP_RANK_EVIDENCE_ENABLED"
        if os.getenv(flag)!="true" or ident.machine_auth(request)!=query.principal.source_instance:
            raise HTTPException(404,"not_found")
        return evidence(app.state.settings.db_path,query.principal,milestones=query.milestones)
