"""Verified principal summary, equally available to linked browser and TG users."""
import hashlib
import os
import sqlite3
from pathlib import Path
from contextlib import closing
from fastapi import Request
from pydantic import BaseModel, ConfigDict
from app import miniapp_native_identity as ident
from app.miniapp_member_observations import member_observations, growth_observations


class Query(BaseModel):
    model_config=ConfigDict(extra="forbid")
    principal:ident.Principal


class GrowthQuery(Query):
    team: bool = False


def team_observations(conn, client_id):
    """Internal join keys only. MINI is responsible for current visibility."""
    rows = conn.execute("""
        SELECT invited_client_id, distinct_completed_days
        FROM referral_qualification_progress
        WHERE referrer_client_id=? AND invited_client_id<>?
        ORDER BY invited_client_id LIMIT 2001
    """, (client_id, client_id)).fetchall()
    if len(rows) > 2000:
        raise ident.unavailable()
    return {"direct": [[cid, days] for cid, days in rows]}


def loyalty(conn,client_id):
    """One fact per finished issue. No attempt details, scores or account balance."""
    rows=conn.execute("""SELECT DISTINCT campaign_code FROM quiz_submissions
        WHERE client_id=? AND main_round_completed=1 AND max_correct_count>0
        AND timed_out=0 AND is_duplicate=0 AND length(trim(campaign_code))>0
        ORDER BY campaign_code LIMIT 10001""",(client_id,))
    return {"completed":[hashlib.sha256(
        f"quiz-v1|{client_id}|{code}".encode()).hexdigest() for code, in rows]}


def install(api,app):
    def read(request,query,project):
        p=query.principal
        if os.getenv("HJC_MINIAPP_NATIVE_SUMMARY_ENABLED")!="true" or ident.machine_auth(request)!=p.source_instance:
            raise ident.unavailable()
        with closing(sqlite3.connect(Path(app.state.settings.db_path).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as conn:
            conn.row_factory=sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            ident.member(conn,p)
            return {"schema_version":3,"source_instance":p.source_instance,
                    "identity_id":str(p.identity_id),"client_id":p.client_id,
                    **project(conn,p.client_id)}

    @api.post(ident.PREFIX+"/loyalty")
    def points(request:Request,query:Query):
        return read(request,query,loyalty)

    @api.post(ident.PREFIX+"/member-summary")
    def summary(request:Request,query:Query):
        return read(request,query,member_observations)

    @api.post(ident.PREFIX+"/growth-summary")
    def growth(request:Request,query:GrowthQuery):
        return read(request,query,team_observations if query.team else growth_observations)
