"""Narrow, opt-in JACKSIDE client. Preview receipts contain hashes, never access tokens."""
import hashlib
import http.client
import json
import os
import re
import time

from . import agent_models as models
from .owner_core import CoreRejected, REQUEST_ID
from .owner_pairing import binding as managed_binding

ORIGINS = ("https://quiz.hijackpoker.ru", "https://club.hijackpoker.ru")
MAX_BYTES = 65536
LIFETIME = 600
_TOKEN = re.compile(r"[a-zA-Z0-9_-]{32,160}")


def _require(ok):
    if not ok:
        raise CoreRejected("quiz_denied")


def _encode(data):
    try:
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise CoreRejected("quiz_input_invalid") from None
    _require(len(raw) <= MAX_BYTES)
    return raw


def _object(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _origin():
    origin = os.getenv("HJOPS_OWNER_QUIZ_ORIGIN", "")
    _require(origin in ORIGINS)
    return origin


def _post(action, body):
    token = os.getenv("HJOPS_OWNER_QUIZ_TOKEN", "")
    _require(action in {"preview", "publish","verify"} and _TOKEN.fullmatch(token))
    client = http.client.HTTPSConnection(_origin()[8:], timeout=6)
    try:
        client.request("POST", "/api/integrations/v1/quiz/" + action, _encode(body),
                       {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                        "Accept": "application/json", "Accept-Encoding": "identity"})
        response = client.getresponse()
        _require(response.status in (200, 201) and response.headers.get_content_type() == "application/json")
        raw = response.read(MAX_BYTES + 1)
        _require(len(raw) <= MAX_BYTES)
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise CoreRejected("quiz_status_unknown_retry_same_request") from None
    finally:
        client.close()


def effective(core, scope):
    if (os.getenv("HJOPS_OWNER_MCP_WRITES") != "true" or os.getenv("HJOPS_OWNER_QUIZ_ENABLED") != "true"
            or os.getenv("HJOPS_OWNER_QUIZ_ORIGIN") not in ORIGINS or not models.enabled()
            or not _TOKEN.fullmatch(os.getenv("HJOPS_OWNER_QUIZ_TOKEN", ""))):
        return False
    return scope == "quiz:preview" or (scope == "quiz:publish" and
            os.getenv("HJOPS_OWNER_QUIZ_PUBLISH") == "true" and models.writes_enabled() and core.s.sending_enabled)


def _authorize(core, credential, publishing=False):
    _require(effective(core, "quiz:publish" if publishing else "quiz:preview"))
    identity = core._identity(credential)
    _require(identity[0].channel == "chatgpt")
    row = core._binding(identity, "quiz:preview")
    if publishing:
        core._binding(identity, "quiz:publish")
    # Out-of-band legacy bindings cannot opt into this action.
    saved = managed_binding(core.db, core.s.owner_user_id)
    _require(saved and saved["active"] and saved["id"] == row["id"])
    return core.s.owner_user_id, row["id"], row["version"], _origin()


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS owner_quiz_previews(
        owner_id INTEGER NOT NULL, preview_id TEXT NOT NULL, binding_id INTEGER NOT NULL,
        binding_version INTEGER NOT NULL, origin TEXT NOT NULL, payload_hash TEXT NOT NULL,
        approval TEXT NOT NULL, expires INTEGER NOT NULL, request_id TEXT, response TEXT,
        PRIMARY KEY(owner_id,preview_id), UNIQUE(owner_id,request_id))""")


def _load(db, who, preview_id, digest):
    row = db.execute("SELECT * FROM owner_quiz_previews WHERE owner_id=? AND preview_id=?",
                     (who[0],preview_id)).fetchone()
    if row:
        _require(tuple(row[k] for k in ("owner_id","binding_id","binding_version","origin")) == who
                 and row["payload_hash"] == digest)
    return row


def _digest(payload):
    _require(type(payload) is dict and set(payload) == {"title","starts_at","main","final"}
             and isinstance(payload["title"],str) and isinstance(payload["starts_at"],str)
             and isinstance(payload["main"],list) and len(payload["main"]) == 4)
    for question in payload["main"] + [payload["final"]]:
        _require(type(question) is dict and set(question) <= {"text","options","correct","image_path","cards","image_png"}
                 and isinstance(question.get("text"),str) and isinstance(question.get("options"),list)
                 and all(isinstance(item,str) for item in question["options"])
                 and type(question.get("correct")) is int and 0 <= question["correct"] < len(question["options"])
                 and isinstance(question.get("image_path",""),str))
    return hashlib.sha256(_encode(payload)).hexdigest()


def preview(core, credential, request_id, payload):
    who = _authorize(core, credential)
    _require(isinstance(request_id,str) and REQUEST_ID.fullmatch(request_id))
    digest = _digest(payload)
    res = _post("preview", {"payload":payload})
    _require(isinstance(res,dict) and set(res)=={"schema_version","payload","sha256","terms"}
             and isinstance(res["terms"],dict)
             and type(res["schema_version"]) is int and res["schema_version"] == 1
             and _digest(res["payload"]) == digest and isinstance(res["sha256"],str)
             and re.fullmatch("[a-f0-9]{64}",res["sha256"]))
    db = core.db
    with db:
        db.execute("BEGIN IMMEDIATE")
        _require(_authorize(core, credential) == who)
        _schema(db)
        row = _load(db, who, request_id, digest)
        if row:
            _require(row["approval"] == res["sha256"] and row["request_id"] is None
                     and row["expires"] > time.time())
            expires = row["expires"]
        else:
            expires = int(time.time()) + LIFETIME
            db.execute("""INSERT INTO owner_quiz_previews(owner_id,preview_id,binding_id,
                binding_version,origin,payload_hash,approval,expires) VALUES(?,?,?,?,?,?,?,?)""",
                       (who[0],request_id,*who[1:],digest,res["sha256"],expires))
        return {**res,"preview_id":request_id,"expires":expires}


def publish(core, credential, request_id, preview_id, payload, approval):
    who = _authorize(core, credential, True)
    _require(all(isinstance(x,str) and REQUEST_ID.fullmatch(x) for x in (request_id,preview_id))
             and request_id != preview_id and isinstance(approval,str) and re.fullmatch("[a-f0-9]{64}", approval))
    digest = _digest(payload)
    db = core.db
    with db:
        db.execute("BEGIN IMMEDIATE")
        _require(_authorize(core, credential, True) == who)
        _schema(db)
        row = _load(db, who, preview_id, digest)
        _require(row and row["approval"] == approval and row["request_id"] in (None,request_id))
        verify = bool(row["response"])
        _require(row["expires"] > time.time() and not db.execute("""SELECT 1 FROM owner_quiz_previews
            WHERE owner_id=? AND request_id=? AND preview_id<>?""",(who[0],request_id,preview_id)).fetchone())
        db.execute("UPDATE owner_quiz_previews SET request_id=? WHERE owner_id=? AND preview_id=?",
                   (request_id,who[0],preview_id))
    # No SQLite lock is held during HTTPS. Exact retries are idempotent on JACKSIDE.
    _require(_authorize(core, credential, True) == who and row["expires"] > time.time())
    res = _post("verify" if verify else "publish", {"payload":payload,"approval":approval})
    _require(isinstance(res,dict) and set(res)=={"schema_version","sha256","issue_id","campaign",
             "status","created","starts_at"} and type(res["schema_version"]) is int and res["schema_version"] == 1
             and res["sha256"] == approval and type(res["issue_id"]) is int and res["issue_id"] > 0
             and type(res["created"]) is bool and isinstance(res["campaign"],str)
             and re.fullmatch(r"[A-Za-z0-9_-]{1,128}",res["campaign"])
             and res["status"]=="scheduled" and res["starts_at"]==payload["starts_at"])
    with db:
        db.execute("BEGIN IMMEDIATE")
        _require(_authorize(core, credential, True) == who)
        row = _load(db, who, preview_id, digest)
        _require(row and row["request_id"] == request_id and row["approval"] == approval)
        if row["response"]:
            stored = json.loads(row["response"])
            _require(stored["issue_id"] == res["issue_id"] and stored["campaign"] == res["campaign"])
            _require(not verify or not res["created"])
            return {**stored,"created":False}
        db.execute("UPDATE owner_quiz_previews SET response=? WHERE owner_id=? AND preview_id=?",
                   (json.dumps(res),who[0],preview_id))
    return res
