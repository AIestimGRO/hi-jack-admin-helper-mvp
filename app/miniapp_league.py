"""Participant-facing results from the JACKSIDE league. No account IDs or contact data."""
from contextlib import closing
from pathlib import Path
import json
import re
import sqlite3

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from app import miniapp_native_identity as ident
from app.services import jackside_analytics as analytics


class Query(BaseModel):
    model_config=ConfigDict(extra="forbid")
    source_instance: str


def visible(db):
    allowed={}
    for member in db.execute("""SELECT a.id,a.client_id,c.nickname,s.categories_json
            FROM member_accounts a JOIN clients c ON a.client_id=c.id
            JOIN member_public_rating_consent_state s ON s.account_id=a.id
            JOIN legal_reference_documents d ON d.code='public-rating-consent'
                 AND d.version=s.document_version AND d.is_active=1
            WHERE s.granted=1 AND a.is_active=1 AND a.email_verified_at<>''
              AND NOT EXISTS (SELECT 1 FROM member_profile_visibility v WHERE v.account_id=a.id
                  AND v.category IN ('nickname','place','result','game_stats','participation_stats')
                  AND v.is_visible=0)"""):
        try:
            consent=json.loads(member["categories_json"])
        except (ValueError,TypeError):
            continue
        if not isinstance(consent,dict) or not all(consent.get(k) is True for k in
                ("nickname","result","place","participation_stats")):
            continue
        nickname=(member["nickname"] or "").strip()
        if not nickname or len(nickname)>64 or "@" in nickname or len(re.sub(r"\D","",nickname))>=10:
            continue
        allowed[member["client_id"]]=nickname
    return allowed


def project(db,snapshot):
    names=visible(db)
    def rows(period,field):
        result=[]
        for item in snapshot[period]:
            nick=names.get(item["client_id"])
            if not nick:
                continue
            place=item.get("place")
            result.append(dict(nickname=nick,place=place,games=item["completed_count"],
                               correct=item["correct_total"],score=item[field] if place else None))
        return result
    return dict(window=analytics.RATING_WINDOW_DAYS,games=analytics.MIN_RATED_GAMES,
                answers=analytics.MIN_RATED_ANSWERS,month=rows("month","rating_score"),
                all_time=rows("all_time","points"))


def install(api,app):
    @api.post(ident.PREFIX+"/leaderboard")
    def leaderboard(request:Request,query:Query):
        if ident.machine_auth(request)!=query.source_instance:
            raise ident.unavailable()
        path=Path(app.state.settings.db_path).resolve().as_uri()+"?mode=ro"
        with closing(sqlite3.connect(path,uri=True,timeout=3)) as db:
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            snapshot=analytics.load_jackside_analytics_snapshot(db)
            if analytics.snapshot_is_stale(snapshot) or analytics.analytics_sources_changed(db):
                snapshot=analytics.build_jackside_analytics(db)
            return project(db,snapshot)
