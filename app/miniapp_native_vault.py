"""Native projection of the existing Vault; no new balance or rewards engine."""
import base64
import io
import os
import uuid
from datetime import datetime,timezone
from typing import Literal
from urllib.parse import urlencode
import qrcode
from fastapi import HTTPException,Request
from pydantic import BaseModel,ConfigDict,Field
from app import miniapp_native_identity as ident
from app.db import transaction
from app.services import vault
from app.vault_activation_policy import activate_reward,expire_activations


class Query(BaseModel):
    model_config=ConfigDict(extra="forbid")
    principal:ident.Principal
    action:Literal["catalog","cards","purchase","activate","operation","cancel","card","income","spent"]
    offset:int|None=Field(default=None,strict=True,ge=0,le=2**53-1)
    operation_id:uuid.UUID|None=None
    catalog_reward_id:int|None=Field(default=None,strict=True,gt=0,le=2**53-1)
    expected_price_jc:int|None=Field(default=None,strict=True,ge=0,le=2**53-1)
    card_id:int|None=Field(default=None,strict=True,gt=0,le=2**53-1)

    def validate_action(self):
        required={"income":{"offset"},"spent":{"offset"},"catalog":{"offset"},"cards":{"offset"},"purchase":{"operation_id","catalog_reward_id","expected_price_jc"},
            "activate":{"operation_id","card_id"},"operation":{"operation_id"},"cancel":{"operation_id"},"card":{"card_id"}}[self.action]
        provided={k for k in ("offset","operation_id","catalog_reward_id","expected_price_jc","card_id") if getattr(self,k) is not None}
        if self.action in {"catalog","cards"} and self.offset is not None and self.offset>100000:
            raise HTTPException(400,"invalid_action")
        if provided!=required or (self.operation_id is not None and self.operation_id.version!=4):
            raise HTTPException(400,"invalid_action")


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS miniapp_native_vault_operations(
        id TEXT PRIMARY KEY,client_id INTEGER NOT NULL,account_id INTEGER NOT NULL,
        kind TEXT NOT NULL,target_id INTEGER NOT NULL,price_jc INTEGER,
        card_id INTEGER NOT NULL,created_at TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS miniapp_native_vault_cancelled(
        id TEXT PRIMARY KEY,client_id INTEGER NOT NULL,account_id INTEGER NOT NULL,created_at TEXT NOT NULL
    )""")


def _own_card(conn,client_id,card_id):
    row=conn.execute("""SELECT vmr.*,vcr.title,vcr.description,vcr.category,vcr.redeem_instructions
        FROM vault_member_rewards vmr JOIN vault_catalog_rewards vcr ON vcr.id=vmr.catalog_reward_id
        WHERE vmr.id=? AND vmr.client_id=?""",(card_id,client_id)).fetchone()
    if not row:
        raise HTTPException(404,"card_unavailable")
    return row


def _dt(value):
    return datetime.fromisoformat(str(value)) if value else None


def _card(row,now):
    active=row["status"]=="active"
    started=_dt(row["valid_from"])
    until=_dt(row["valid_until"])
    expires=_dt(row["activation_expires_at"])
    valid=active and (started is None or started<=now) and (until is None or now<=until)
    opened=bool(valid and row["activation_code"] and row["activated_at"] and expires and now<expires)
    return {"id":int(row["id"]),"title":row["title"],"description":row["description"],
        "category":row["category"],"instructions":row["redeem_instructions"],"status":row["status"],
        "valid_from":row["valid_from"],"valid_until":row["valid_until"],"price_paid_jc":int(row["price_paid_jc"]),
        "can_activate":bool(valid and not opened and not row["activated_at"]),
        "activation_expires_at":row["activation_expires_at"] if opened else None}


def _receipt(row,balance):
    return {"status":"recorded","operation_id":row["id"],"kind":row["kind"],
        "target_id":row["target_id"],"price_jc":row["price_jc"],"card_id":row["card_id"],"jc_balance":balance}


def statement(conn, member, view, offset):
    """Current account only. The cursor is an exclusive ledger id, never a row index."""
    if view not in ("income","spent") or type(offset) is not int or not 0<=offset<=2**53-1:
        raise HTTPException(400,"invalid_action")
    inc,spent=conn.execute("""SELECT COALESCE(SUM(MAX(amount,0)),0),COALESCE(SUM(MAX(-amount,0)),0)
        FROM jackcoin_ledger WHERE client_id=?""",(member,)).fetchone()
    rows=conn.execute("""
        SELECT j.id,j.amount,j.operation_type,j.source_type,j.created_at,
          CASE WHEN j.source_type='vault_reward' THEN (
            SELECT v.title FROM vault_member_rewards r JOIN vault_catalog_rewards v ON v.id=r.catalog_reward_id
            WHERE r.id=j.source_id AND r.client_id=j.client_id LIMIT 1)
          WHEN j.source_type='daily_414' THEN (
            SELECT c.title FROM quiz_submissions q JOIN quiz_campaigns c ON c.code=q.campaign_code
            WHERE q.id=j.source_id AND q.client_id=j.client_id LIMIT 1) END AS detail
        FROM jackcoin_ledger j
        WHERE j.client_id=? AND (?=0 OR j.id<?)
          AND ((?='income' AND j.amount>0) OR (?='spent' AND j.amount<0))
        ORDER BY j.id DESC LIMIT 51""",(member,offset,offset,view,view)).fetchall()
    labels={"daily_414":"Квиз · основной раунд","jackside_final_correct":"Финал · верный ответ",
            "jackside_final_win":"Финал · победа","final_prize":"Финал · приз"}
    items=[]
    for row in rows[:50]:
        title=labels.get(row["source_type"])
        if row["source_type"]=="vault_reward":
            title={"vault_purchase":"Обмен в магазине","vault_refund":"Возврат за карту"}.get(row["operation_type"])
        moment=datetime.fromisoformat(row["created_at"])
        if moment.tzinfo is None:
            moment=moment.replace(tzinfo=timezone.utc)
        items.append({"title":title or ("Начисление JC" if view=="income" else "Списание JC"),
                      "detail":str(row["detail"] or "")[:160] if title else "",
                      "amount":row["amount"],"at":moment.isoformat()})
    return {"balance":inc-spent,"income":inc,"spent":spent,"items":items,
            "next_offset":rows[49]["id"] if len(rows)>50 else None}


def run(settings,q):
    q.validate_action()
    if os.getenv("HJC_MINIAPP_NATIVE_VAULT_ENABLED")!="true" or not settings.member_portal_enabled:
        raise HTTPException(404,"not_found")
    with transaction(settings.db_path) as conn:
        member=ident.member(conn,q.principal)
        client_id=int(member["client_id"])
        account_id=int(member["id"])
        now=datetime.now(timezone.utc)
        if q.action in ("income","spent"):
            return statement(conn,client_id,q.action,q.offset)
        # Match existing Vault expiry and irreversible activation policy.
        vault.expire_rewards(conn,client_id=client_id,now=now)
        expire_activations(conn,client_id=client_id,now=now)
        balance=vault.jackcoin_balance(conn,client_id)
        if q.action=="catalog":
            rows=conn.execute("""SELECT vcr.*,COUNT(vmr.id) allocated_count FROM vault_catalog_rewards vcr
                LEFT JOIN vault_member_rewards vmr ON vmr.catalog_reward_id=vcr.id AND vmr.status<>'cancelled'
                WHERE vcr.is_active=1 GROUP BY vcr.id ORDER BY vcr.position,vcr.id LIMIT 51 OFFSET ?""",(q.offset,)).fetchall()
            items=[]
            for row in rows[:50]:
                sold_out=row["inventory_total"] is not None and row["allocated_count"]>=row["inventory_total"]
                items.append({"id":row["id"],"title":row["title"],"description":row["description"],"category":row["category"],
                    "instructions":row["redeem_instructions"],"price_jc":row["price_jc"],"validity_days":row["validity_days"],
                    "sold_out":bool(sold_out),"affordable":not sold_out and balance>=row["price_jc"]})
            return {"status":"ok","jc_balance":balance,"items":items,"next_offset":q.offset+50 if len(rows)>50 else None}
        if q.action=="cards":
            rows=conn.execute("""SELECT vmr.*,vcr.title,vcr.description,vcr.category,vcr.redeem_instructions
                FROM vault_member_rewards vmr JOIN vault_catalog_rewards vcr ON vcr.id=vmr.catalog_reward_id
                WHERE vmr.client_id=? ORDER BY CASE vmr.status WHEN 'active' THEN 0 ELSE 1 END,vmr.created_at DESC,vmr.id DESC
                LIMIT 51 OFFSET ?""",(client_id,q.offset)).fetchall()
            return {"status":"ok","jc_balance":balance,"items":[_card(row,now) for row in rows[:50]],
                "next_offset":q.offset+50 if len(rows)>50 else None}
        if q.action=="card":
            row=_own_card(conn,client_id,q.card_id)
            card=_card(row,now)
            if not card["activation_expires_at"]:
                raise HTTPException(409,"card_not_activated")
            # Identical staff redemption URL/QR as the source account UI.
            url=settings.public_base_url.rstrip("/")+"/admin/vault?"+urlencode({"code":row["code"]})
            image=qrcode.make(url)
            buffer=io.BytesIO()
            image.save(buffer,format="PNG")
            return {"status":"ok","card_id":row["id"],"activation_code":row["activation_code"],
                "activation_expires_at":row["activation_expires_at"],"image":{"mime":"image/png",
                "data":base64.b64encode(buffer.getvalue()).decode("ascii")}}
        _schema(conn)
        operation_id=str(q.operation_id)
        op=conn.execute("SELECT * FROM miniapp_native_vault_operations WHERE id=?",(operation_id,)).fetchone()
        if op and (op["client_id"]!=client_id or op["account_id"]!=account_id):
            raise HTTPException(404,"operation_unavailable")
        cancelled=conn.execute("SELECT * FROM miniapp_native_vault_cancelled WHERE id=?",(operation_id,)).fetchone()
        if cancelled and (cancelled["client_id"]!=client_id or cancelled["account_id"]!=account_id):
            raise HTTPException(404,"operation_unavailable")
        if q.action in {"operation","cancel"}:
            if op:
                return _receipt(op,balance)
            if q.action=="cancel" and not cancelled:
                conn.execute("INSERT INTO miniapp_native_vault_cancelled(id,client_id,account_id,created_at) VALUES(?,?,?,?)",
                    (operation_id,client_id,account_id,now.isoformat()))
                cancelled=True
            return {"status":"cancelled" if cancelled else "not_recorded","operation_id":operation_id}
        if cancelled:
            raise HTTPException(409,"operation_cancelled")
        target=q.catalog_reward_id if q.action=="purchase" else q.card_id
        price=q.expected_price_jc if q.action=="purchase" else None
        if op:
            if (op["kind"],op["target_id"],op["price_jc"])!=(q.action,target,price):
                raise HTTPException(409,"operation_conflict")
            return _receipt(op,balance)
        try:
            if q.action=="purchase":
                purchase_id=vault.purchase_token(settings.secret_key,account_id=account_id,catalog_reward_id=target,
                    price_jc=price,nonce="native-"+operation_id)
                reward=vault.purchase_reward(conn,client_id=client_id,catalog_reward_id=target,purchase_id=purchase_id,
                    expected_price_jc=price,now=now)
            else:
                _own_card(conn,client_id,target)
                reward=activate_reward(conn,reward_id=target,client_id=client_id,now=now)
        except ValueError:
            raise HTTPException(409,"vault_rejected") from None
        conn.execute("""INSERT INTO miniapp_native_vault_operations(id,client_id,account_id,kind,target_id,price_jc,card_id,created_at)
            VALUES(?,?,?,?,?,?,?,?)""",(operation_id,client_id,account_id,q.action,target,price,int(reward["id"]),now.isoformat()))
        op=conn.execute("SELECT * FROM miniapp_native_vault_operations WHERE id=?",(operation_id,)).fetchone()
        return _receipt(op,vault.jackcoin_balance(conn,client_id))


def install(api,app):
    @api.post(ident.VAULT)
    def native_vault(request:Request,query:Query):
        if ident.machine_auth(request)!=query.principal.source_instance:
            raise ident.unavailable()
        return run(app.state.settings,query)
