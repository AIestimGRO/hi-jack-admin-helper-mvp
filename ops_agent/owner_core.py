"""Internal owner adapter service for the existing OPS database.

Not an HTTP/MCP endpoint. The adapter MUST verify signature, issuer, audience,
expiry and authenticated subject before supplying VerifiedIdentity. Only signed
owner confirmation in CONTROL may complete a pairing. Never auto-enrol from
a chat or request. No Telegram update, fake delivery or external write is made.
"""
from dataclasses import dataclass
import json
import re
import time
from .agent_runtime import MissionDesk, hash_value, BUTTON, confirmation, NO
from .agent_tools import DomainTools, REGISTRY, ToolBlocked, safe_text
from . import agent_models as models, owner_capabilities as cap, agent_workflows as workflows

# Explicit allowlist of already-reviewed read handlers. No dynamic exposure of
# writes, chat histories, attachments, player identities or future registry tools.
DOMAIN_READS={
    "tasks": "tasks:read", "task_snapshot": "tasks:read",
    "tournaments": "club:read", "tournament_details": "club:read",
    "rating_jobs": "club:read", "rating_publication": "club:read",
    "rating_period": "club:read", "rating_issues": "club:read",
    "rating_identity_lookup": "club:read", "rating_resolution_preview": "club:read",
    "jackside_summary": "finance:read", "iiko_report": "finance:read",
    "iiko_summary": "supply:read", "supply_plan": "supply:read",
    "sales_period": "finance:read", "knowledge": "knowledge:read",
}
SCOPES=frozenset({"quiz:preview","quiz:publish","rating:prepare","rating:publish","supply:refresh","mission:read","mission:create","mission:clarify","mission:decide",
                  "mission:approve","knowledge:read",*DOMAIN_READS.values()})
CHANNELS=frozenset({"telegram","chatgpt","control"})
REQUEST_ID=re.compile(r"[A-Za-z0-9_-]{16,128}")
MISSION_ID=re.compile(r"[1-9][0-9]{0,18}")

class CoreRejected(ValueError):
    """Sanitized, stable rejection; no credentials or user content."""

@dataclass(frozen=True)
class VerifiedIdentity:
    issuer: str
    subject: str
    channel: str
    client: str = ""
    resource: str = ""
    issued: int = 0
    expires: int = 0
    scopes: frozenset[str] = frozenset()

def identity_hash(identity):
    if (not isinstance(identity,VerifiedIdentity) or identity.channel not in CHANNELS
            or not isinstance(identity.issuer,str) or not 1<=len(identity.issuer)<=500
            or not isinstance(identity.subject,str) or not 1<=len(identity.subject)<=500):
        raise CoreRejected("identity_invalid")
    return hash_value({"issuer":identity.issuer,"subject":identity.subject,"channel":identity.channel})

def schema(db):
    # Same SQLite database; only identity mapping and adapter request receipts
    # are new. No duplicate missions, task state, approval store or knowledge.
    db.execute("""CREATE TABLE IF NOT EXISTS owner_adapter_bindings(
        id INTEGER PRIMARY KEY,identity_hash TEXT NOT NULL UNIQUE,
        channel TEXT NOT NULL,owner_id INTEGER NOT NULL,
        scopes TEXT NOT NULL,active INTEGER NOT NULL CHECK(active IN (0,1)),
        version INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS owner_adapter_requests(
        owner_id INTEGER NOT NULL,request_id TEXT NOT NULL,
        binding_id INTEGER NOT NULL,binding_version INTEGER NOT NULL,
        action TEXT NOT NULL,payload_hash TEXT NOT NULL,
        mission_id INTEGER NOT NULL,revision INTEGER NOT NULL,
        created REAL NOT NULL,PRIMARY KEY(owner_id,request_id),
        FOREIGN KEY(mission_id) REFERENCES agent_missions(id))""")

    db.execute("""CREATE TABLE IF NOT EXISTS owner_rating_requests(
        owner_id INTEGER NOT NULL,request_id TEXT NOT NULL,binding_id INTEGER NOT NULL,
        binding_version INTEGER NOT NULL,action TEXT NOT NULL,payload_hash TEXT NOT NULL,
        response TEXT NOT NULL,created REAL NOT NULL,PRIMARY KEY(owner_id,request_id))""")
    from .owner_pairing import schema as pairing_schema
    pairing_schema(db)

def mission_id(value):
    if not isinstance(value,str) or not MISSION_ID.fullmatch(value) or int(value)>=2**63:
        raise CoreRejected("mission_id_invalid")
    return int(value)

def version(row):
    # Include context and every persisted mission field, even when the legacy
    # UI revision counts only prompts. Changes from either adapter stale a token.
    return hash_value(dict(row))

class OwnerCore:
    def __init__(self,settings,store,verify):
        if not callable(verify):
            raise CoreRejected("verifier_required")
        self.s,self.store,self.db,self.verify=settings,store,store.conn,verify
        self.desk=MissionDesk(settings,store)
        schema(self.db)
        self.db.commit()

    def _identity(self,credential):
        try:
            identity=self.verify(credential)
            return identity,identity_hash(identity)
        except Exception:
            raise CoreRejected("unauthenticated") from None

    def _binding(self,verified,scope):
        identity,key=verified
        row=self.db.execute("SELECT * FROM owner_adapter_bindings WHERE identity_hash=?",(key,)).fetchone()
        if (not row or row["active"]!=1 or row["channel"]!=identity.channel
                or row["owner_id"]!=self.s.owner_user_id):
            raise CoreRejected("owner_binding_required")
        try:
            scopes=json.loads(row["scopes"])
            if not isinstance(scopes,list) or any(not isinstance(s,str) for s in scopes) or not set(scopes)<=SCOPES or scope not in scopes:
                raise ValueError
        except (ValueError,TypeError):
            raise CoreRejected("scope_denied") from None
        if identity.channel == "chatgpt":
            from .owner_pairing import check_binding
            check_binding(self.db, row, identity, scope)
        return row

    def _mission(self,i):
        row=self.desk.row(i)
        if not row or row["actor"]!=self.s.owner_user_id:
            raise CoreRejected("mission_unavailable")
        return row

    def _view(self,row):
        value={k:row[k] for k in ("goal","status","revision","updated","final")}
        value.update(id=str(row["id"]),version=version(row))
        prompt=self.desk.prompt_record(row)
        if prompt:
            try:
                markup=json.loads(prompt["reply_markup_json"] or "{}")
                actions=[{"action":b["callback_data"],"label":b["text"]}
                         for line in markup.get("inline_keyboard",[]) for b in line
                         if BUTTON.fullmatch(b["callback_data"])]
            except (TypeError,KeyError,ValueError):
                raise CoreRejected("prompt_invalid") from None
            value["prompt"]={"text":prompt["text"],"binding":row["prompt_hash"],"actions":actions}
        return value

    def effective_access(self, credential, allow_writes):
        from .owner_pairing import READ
        identity = self._identity(credential)
        with self.db:
            self.db.execute("BEGIN")
            row = self._binding(identity, "mission:read")
            approved = set(json.loads(row["scopes"]))
            actual = sorted(scope for scope in approved & identity[0].scopes
                            if scope in READ or (allow_writes and identity[0].expires - identity[0].issued <= 900))
            if any(scope.startswith("quiz:") for scope in actual):
                from .owner_quiz import effective
                actual = [scope for scope in actual if not scope.startswith("quiz:") or effective(self, scope)]
            from .owner_operations import readiness
            return {"version": row["version"], "owner_permissions": sorted(approved),
                    "adapter_checks": readiness(actual),
                    "effective_permissions": actual, "server_writes": bool(allow_writes),
                    "missing_oauth_permissions": sorted(approved - identity[0].scopes),
                    "business_actions_require_confirmation": True}

    def request_operator_access(self, credential):
        from .owner_pairing import challenge
        return challenge(self, credential, operation="operate")

    def request_quiz_access(self, credential):
        from .owner_pairing import challenge
        return challenge(self, credential, operation="quiz")

    def preview_quiz(self, credential, request_id, payload):
        from .owner_quiz import preview
        return preview(self, credential, request_id, payload)

    def publish_quiz(self, credential, request_id, preview_id, payload, approval):
        from .owner_quiz import publish
        return publish(self, credential, request_id, preview_id, payload, approval)

    def owner_diagnostics(self, credential, operation):
        from .owner_workspace import diagnostics
        return diagnostics(self, credential, operation)

    def owner_price_changes(self, credential, start, end, query):
        from .owner_workspace import price_changes
        return price_changes(self, credential, start, end, query)

    def owner_compare_sales(self, credential, start, end):
        from .owner_workspace import compare_sales
        return compare_sales(self, credential, start, end)

    def owner_digest(self, credential, start, end):
        from .owner_workspace import digest
        return digest(self, credential, start, end)

    def owner_workspace(self, credential, kind, *args):
        from .owner_workspace import workspace
        return workspace(self, credential, kind, *args)

    def owner_lookup(self, credential, kind, query, tid):
        from .owner_operations import lookup
        return lookup(self, credential, kind, query, tid)

    def owner_schedule(self, credential, request, confirm="", request_id=""):
        from .owner_operations import schedule
        return schedule(self, credential, request, confirm, request_id)

    def rating_report(self, credential, tournament_id):
        from .owner_ratings import report
        return report(self, credential, tournament_id)

    def preview_rating_points(self, credential, tournament_id, version, changes, rounding):
        from .owner_ratings import preview_points
        return preview_points(self, credential, tournament_id, version, changes, rounding)

    def rating_action(self, credential, request_id, tournament_id, action, args):
        from .owner_ratings import action_request
        return action_request(self, credential, request_id, tournament_id, action, args)

    def refresh_iiko(self, credential, request_id):
        import sqlite3
        from contextlib import closing
        from .iiko_scheduler import request_refresh
        initial = self._binding(self._identity(credential), "supply:refresh")
        if not (isinstance(request_id, str) and REQUEST_ID.fullmatch(request_id) and self.s.sending_enabled):
            raise CoreRejected("request_id_invalid")
        desk = DomainTools(self.s, self.store).domain().iiko
        if not desk.enabled or not desk.path.is_file():
            raise CoreRejected("iiko_unavailable")
        key = "owner-" + hash_value([self.s.owner_user_id, initial["id"], request_id])
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            current = self._binding(self._identity(credential), "supply:refresh")
            if (initial["id"], initial["version"]) != (current["id"], current["version"]):
                raise CoreRejected("binding_changed")
            with closing(sqlite3.connect(desk.path.as_uri()+"?mode=rw", uri=True, timeout=5)) as db:
                request_refresh(db, desk.org, key)
                row = db.execute("""SELECT status,requested_at,finished_at FROM iiko_manual_refresh
                    WHERE organization_id=? AND request_id=?""", (desk.org, key)).fetchone()
            return {"status": row[0] if row else "another_refresh_pending",
                    "requested_at": row[1] if row else None, "finished_at": row[2] if row else None,
                    "coverage": "stock_and_catalog_only"}

    def prepare_tournament(self, credential, request_id, title, day, start_moscow):
        from datetime import date, datetime, timedelta
        from .jackclub.engine import MSK
        try:
            target = date.fromisoformat(day)
        except (ValueError, TypeError):
            raise CoreRejected("tournament_day_invalid") from None
        today = datetime.now(MSK).date()
        if (not today <= target <= today + timedelta(days=60) or day != target.isoformat()
                or not safe_text(title, 64) or not re.fullmatch(r"[\w.,!? +()/'&-]+", title)
                or not isinstance(start_moscow, str)
                or start_moscow and not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", start_moscow)):
            raise CoreRejected("tournament_parameters_invalid")
        at = (" в " + start_moscow + " МСК") if start_moscow else ""
        goal = (f"Создай турнир {title.strip()} на {day}{at}. Проверь дубли в расписании. "
                "Покажи образец и все изменения для моего подтверждения перед созданием.")
        return self.create_mission(credential, request_id, goal)

    def get_mission(self,credential,id):
        verified=self._identity(credential)
        with self.db:
            self.db.execute("BEGIN")
            self._binding(verified,"mission:read")
            return self._view(self._mission(mission_id(id)))

    def list_missions(self,credential):
        verified=self._identity(credential)
        with self.db:
            self.db.execute("BEGIN")
            self._binding(verified,"mission:read")
            rows=self.db.execute("SELECT * FROM agent_missions WHERE actor=? ORDER BY updated DESC LIMIT 50",
                                 (self.s.owner_user_id,)).fetchall()
            return [self._view(row) for row in rows]

    def read_knowledge(self,credential,key):
        verified=self._identity(credential)
        with self.db:
            self.db.execute("BEGIN")
            self._binding(verified,"knowledge:read")
            return DomainTools(self.s,self.store).knowledge_record(key)

    def read_domain(self,credential,name,args):
        scope=DOMAIN_READS.get(name) if isinstance(name,str) else None
        combined = name == "iiko_report"
        if combined:
            if not isinstance(args, dict) or set(args) != {"kind"} or args["kind"] not in ("daily", "finance"):
                raise CoreRejected("tool_unavailable")
            name = "iiko_summary"
        tool=REGISTRY.get(name) if scope else None
        if not tool or tool.effect!="read":
            raise CoreRejected("tool_unavailable")
        # Financial summaries require a distinct scope; stock/price access does
        # not imply permission to read finance or turnover.
        if name=="iiko_summary" and not combined:
            if not isinstance(args,dict) or args.get("kind") not in ("stock","stock_raw","prices"):
                raise CoreRejected("tool_unavailable")
        verified=self._identity(credential)
        with self.db:
            self.db.execute("BEGIN")
            binding=self._binding(verified,scope)
            if combined:
                self._binding(verified, "supply:read")
        try:
            # Do not keep a SQLite transaction open during external API reads.
            # DomainTools uses the existing validation, read client and limits.
            value=DomainTools(self.s,self.store).invoke(name,args,{"actor":self.s.owner_user_id})
        except ToolBlocked:
            raise CoreRejected("domain_read_blocked") from None
        # A revoked or changed binding must not disclose a just-fetched result.
        with self.db:
            self.db.execute("BEGIN")
            refreshed = self._identity(credential)
            current=self._binding(refreshed,scope)
            if combined:
                self._binding(refreshed, "supply:read")
            if (current["id"],current["version"],current["scopes"])!=(binding["id"],binding["version"],binding["scopes"]):
                raise CoreRejected("binding_changed")
        return value

    def _write(self,credential,scope,request_id,action,payload,perform):
        if not isinstance(request_id,str) or not REQUEST_ID.fullmatch(request_id):
            raise CoreRejected("request_id_invalid")
        verified=self._identity(credential)
        payload_hash=hash_value({"action":action,"payload":payload})
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            binding=self._binding(verified,scope)
            prior=self.db.execute("SELECT * FROM owner_adapter_requests WHERE owner_id=? AND request_id=?",
                                  (self.s.owner_user_id,request_id)).fetchone()
            if prior:
                if prior["payload_hash"]!=payload_hash:
                    raise CoreRejected("request_conflict")
                # The receipt refers to the same canonical mission, not a replay.
                return self._view(self._mission(prior["mission_id"]))
            if not (models.enabled() and cap.enabled() and self.s.ai_enabled and self.s.sending_enabled):
                raise CoreRejected("core_disabled")
            i=perform()
            row=self._mission(i)
            self.db.execute("""INSERT INTO owner_adapter_requests
                (owner_id,request_id,binding_id,binding_version,action,payload_hash,mission_id,revision,created)
                VALUES(?,?,?,?,?,?,?,?,?)""",(self.s.owner_user_id,request_id,binding["id"],binding["version"],
                    action,payload_hash,i,row["revision"],time.time()))
            return self._view(row)

    def create_mission(self,credential,request_id,goal):
        if not isinstance(goal,str) or not goal.strip() or not safe_text(goal.strip(),2400):
            raise CoreRejected("goal_invalid")
        goal=goal.strip()
        def perform():
            # Reserved domain ID, not a forged Telegram polling update.
            i=(1<<62)|(int(hash_value({"owner":self.s.owner_user_id,"request":request_id})[:16],16)&((1<<62)-1))
            if self.desk.row(i) or self.db.execute("SELECT 1 FROM processed_updates WHERE update_id=?",(i,)).fetchone():
                raise CoreRejected("id_collision")
            local=workflows.resolve_workflow(goal) if workflows.enabled() else None
            self.desk.admit(i,goal,local=local)
            if not self.desk.row(i):
                raise CoreRejected("mission_not_admitted")
            return i
        return self._write(credential,"mission:create",request_id,"create",{"goal":goal},perform)

    def _bound(self,id,expected_version,binding):
        row=self._mission(mission_id(id))
        if (not isinstance(expected_version,str) or version(row)!=expected_version
                or not isinstance(binding,str) or row["prompt_hash"]!=binding):
            raise CoreRejected("stale_mission")
        prompt=self.desk.prompt_record(row)
        if not prompt:
            raise CoreRejected("prompt_unavailable")
        return row,prompt

    def append_clarification(self,credential,request_id,id,expected_version,binding,text):
        if not isinstance(text,str) or not text.strip() or not safe_text(text.strip(),2400) or text.strip().startswith("/"):
            raise CoreRejected("clarification_invalid")
        text=text.strip()
        def perform():
            row,prompt=self._bound(id,expected_version,binding)
            if row["status"] not in ("wait_question","wait_approval") or self.desk.workflow_definition(row["id"]):
                raise CoreRejected("clarification_unavailable")
            if row["status"]=="wait_approval" and (confirmation(text) or NO.fullmatch(text)):
                raise CoreRejected("explicit_decision_required")
            if not self.desk._append_bound_clarification(row,prompt,text):
                raise CoreRejected("clarification_not_applied")
            return row["id"]
        return self._write(credential,"mission:clarify",request_id,"clarify",
                           {"id":id,"version":expected_version,"binding":binding,"text":text},perform)

    def decide(self,credential,request_id,id,expected_version,binding,action):
        match=BUTTON.fullmatch(action) if isinstance(action,str) else None
        if not match:
            raise CoreRejected("decision_invalid")
        scope="mission:approve" if match[1]=="run" else "mission:decide"
        def perform():
            row,prompt=self._bound(id,expected_version,binding)
            if int(match[2])!=row["id"] or int(match[3])!=row["revision"]:
                raise CoreRejected("stale_decision")
            actions={x["action"] for x in self._view(row).get("prompt",{}).get("actions",[])}
            if action not in actions or not self.desk._decide_bound(row,match[1],surface_binding=binding):
                raise CoreRejected("decision_not_applied")
            return row["id"]
        return self._write(credential,scope,request_id,"decide",
                           {"id":id,"version":expected_version,"binding":binding,"action":action},perform)
