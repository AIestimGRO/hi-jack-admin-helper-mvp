"""Standalone Telegram poller for a *dedicated* Hi, Jack operations bot.

Nothing is sent unless HJOPS_SENDING_ENABLED=true. No webhook or existing bot
credentials are reused. The default executable mode is an offline demo.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen, HTTPRedirectHandler, build_opener
from urllib.parse import quote
import re

from .ai import OpenAIAnalyzer, RuleAnalyzer
from .core import OperationsAgent, Settings, Store
from .staff_v14 import authorize_outgoing
from .jackclub.desk import outgoing_allowed as jc_outgoing_allowed, document_attachment
from .owner_control import outgoing_allowed as cross_outgoing_allowed
from .foundation_health import pulse,notify_systemd
from . import agent_delivery
from .filedesk import attachment as file_attachment, leaders as file_leaders, MAX_FILE


class TelegramError(RuntimeError):
    def __init__(self, message, *, code=None, retry_after=0, category="transport"):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        self.category = category


def telegram_failure(data, code=None):
    # Store only bounded classification, never provider text or request URLs.
    data = data if isinstance(data, dict) else {}
    code = data.get("error_code", code)
    description = str(data.get("description", "")).lower()
    params = data.get("parameters") or {}
    params = params if isinstance(params, dict) else {}
    category = "api"
    for phrase, label in (
        ("message to be replied not found", "missing_reply"),
        ("message is not modified", "not_modified"),
        ("message to edit not found", "missing_edit"),
        ("query is too old", "expired_callback"),
        ("bot was blocked", "blocked"),
        ("chat not found", "missing_chat"),
        ("can't parse entities", "invalid_markup"),
        ("message is too long", "too_long"),
    ):
        if phrase in description:
            category = label
            break
    if params.get("migrate_to_chat_id"):
        category = "chat_migrated"
    retry = params.get("retry_after", 0)
    retry = retry if type(retry) is int and retry > 0 else 0
    return TelegramError(f"Telegram HTTP {code}: {category}",
                         code=code, retry_after=retry, category=category)


def delivery_schema(store):
    store.conn.execute("""CREATE TABLE IF NOT EXISTS delivery_failures(
        outgoing_id INTEGER PRIMARY KEY, attempts INTEGER NOT NULL,
        category TEXT NOT NULL, http_code INTEGER, next_at INTEGER NOT NULL,
        terminal INTEGER NOT NULL, updated_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    store.conn.execute("""CREATE TABLE IF NOT EXISTS delivery_cooldown(
        id INTEGER PRIMARY KEY CHECK(id=1), until_at INTEGER NOT NULL)""")
    if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
        from .foundation_runtime import install
        install(store.conn)
    store.conn.commit()


def record_delivery_failure(store, row, error):
    oid = row["id"]
    now = int(time.time())
    old = store.conn.execute("SELECT attempts FROM delivery_failures WHERE outgoing_id=?",
                             (oid,)).fetchone()
    attempts = (old[0] if old else 0) + (0 if error.category=="circuit_open" else 1)
    terminal = error.code in {400, 403, 404} or attempts >= 5
    if str(row["event_key"]).startswith("owner-cross-send:") and (error.category=="transport" or (type(error.code) is int and error.code>=500)):
        terminal=True  # Ambiguous send: do not automatically duplicate owner-directed message.
    delay = max(error.retry_after, min(300, 10 * 2 ** max(0,attempts - 1)))
    with store.conn:
        store.conn.execute("""INSERT INTO delivery_failures
            (outgoing_id,attempts,category,http_code,next_at,terminal)
            VALUES(?,?,?,?,?,?) ON CONFLICT(outgoing_id) DO UPDATE SET
            attempts=excluded.attempts,category=excluded.category,http_code=excluded.http_code,
            next_at=excluded.next_at,terminal=excluded.terminal,updated_at=CURRENT_TIMESTAMP""",
            (oid, attempts, error.category, error.code, now + delay, int(terminal)))
        if error.code == 429:
            store.conn.execute("""INSERT INTO delivery_cooldown VALUES(1,?)
                ON CONFLICT(id) DO UPDATE SET until_at=MAX(until_at,excluded.until_at)""",
                (now + delay,))
    logging.warning("Delivery id=%s chat=%s category=%s code=%s attempt=%s terminal=%s",
                    oid, row["target_chat_id"], error.category, error.code, attempts, terminal)



class TelegramAPI:
    def __init__(self, token: str) -> None:
        if not token:
            raise ValueError("Set HJOPS_TELEGRAM_BOT_TOKEN for a dedicated ops bot")
        self._base_url = f"https://api.telegram.org/bot{token}/"
        self._file_url = f"https://api.telegram.org/file/bot{token}/"

    def call(self, method: str, payload: dict) -> object:
        from .resilience import guarded
        service="telegram_poll" if method=="getUpdates" else "telegram_media" if method=="getFile" else "telegram_send"
        return guarded(service,lambda:self._call(method,payload),blocked=lambda:TelegramError("Telegram circuit open",retry_after=120,category="circuit_open"))

    def _call(self, method: str, payload: dict) -> object:
        request = Request(
            self._base_url + method,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=40) as response:
                decoded = json.load(response)
        except HTTPError as exc:
            try:
                data = json.loads(exc.read(65536))
            except (ValueError, OSError):
                data = {}
            raise telegram_failure(data, exc.code) from None
        except (URLError, TimeoutError, ValueError, OSError) as exc:
            # Never log the full request URL: it contains the bot token.
            raise TelegramError("Telegram request failed: " + type(exc).__name__) from None
        if not isinstance(decoded, dict) or not decoded.get("ok"):
            raise telegram_failure(decoded)
        return decoded.get("result")


    def send_review_document(self, path, chat_id, caption, markup):
        return self.send_document(path.read_bytes(), 'JACK_CLUB_rating.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', chat_id, caption, markup)

    def send_document(self, data, name, mime, chat_id, caption, markup=None):
        from .resilience import guarded
        return guarded("telegram_send",lambda:self._send_document(data,name,mime,chat_id,caption,markup),blocked=lambda:TelegramError("Telegram circuit open",retry_after=120,category="circuit_open"))

    def _send_document(self, data, name, mime, chat_id, caption, markup=None):
        import uuid
        if not isinstance(data,bytes) or not 0<len(data)<=MAX_FILE or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}\.[A-Za-z0-9]{2,5}',name) or not re.fullmatch(r'[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+',mime): raise ValueError('invalid document')
        boundary="hjclub"+uuid.uuid4().hex
        chunks=[]
        for key,value in {"chat_id":str(chat_id),"caption":caption[:900],"reply_markup":json.dumps(markup or {},ensure_ascii=False)}.items():
            chunks.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n").encode())
        chunks.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{name}\"\r\nContent-Type: {mime}\r\n\r\n").encode()+data+b"\r\n")
        chunks.append((f"--{boundary}--\r\n").encode())
        request=Request(self._base_url+"sendDocument",data=b"".join(chunks),headers={"Content-Type":"multipart/form-data; boundary="+boundary},method="POST")
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self,*args,**kwargs): return None
        try:
            with build_opener(NoRedirect()).open(request,timeout=40) as response:
                decoded=json.load(response)
            if not isinstance(decoded, dict) or not decoded.get("ok"):
                raise telegram_failure(decoded)
            return decoded.get("result")
        except HTTPError as exc:
            try:
                data = json.loads(exc.read(65536))
            except (ValueError, OSError):
                data = {}
            raise telegram_failure(data, exc.code) from None
        except (URLError, OSError, TimeoutError, ValueError, KeyError):
            raise TelegramError("Review document delivery failed") from None

    def download_file(self, file_id: str, max_bytes: int) -> bytes:
        # Never pass a token-bearing Telegram URL to the model. Fixed host,
        # bounded read, no redirects and no arbitrary URL or directory traversal.
        info = self.call("getFile", {"file_id": file_id})
        if not isinstance(info,dict):
            raise TelegramError("Invalid Telegram file")
        path=info.get("file_path")
        size=info.get("file_size")
        if (not isinstance(path,str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,512}",path)
                or any(p in {"",".",".."} for p in path.split("/"))
                or isinstance(size,int) and size>max_bytes):
            raise TelegramError("Invalid or oversized Telegram file")
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                return None
        try:
            with build_opener(NoRedirect()).open(Request(self._file_url+quote(path,safe="/")),timeout=20) as response:
                data=response.read(max_bytes+1)
        except (HTTPError,URLError,TimeoutError,OSError,ValueError):
            raise TelegramError("Telegram file download failed") from None
        if not data or len(data)>max_bytes:
            raise TelegramError("Telegram file exceeds configured limit")
        return data


def verify_bot_identity(api: TelegramAPI, expected_username: str) -> str:
    """Fail closed if a production product bot token was supplied by mistake."""
    expected = expected_username.lstrip("@").strip()
    if not expected:
        raise ValueError("Set HJOPS_EXPECTED_BOT_USERNAME before connecting to Telegram")
    result = api.call("getMe", {})
    if not isinstance(result, dict) or not isinstance(result.get("username"), str):
        raise TelegramError("Telegram getMe did not return a bot username")
    actual = result["username"]
    if actual.casefold() != expected.casefold():
        raise RuntimeError("Wrong bot identity: refusing to use a different Telegram token")
    return actual


def deliver_pending(api: TelegramAPI, settings: Settings, store: Store) -> int:
    if not settings.sending_enabled:
        return 0
    count = 0
    delivery_schema(store)
    now = int(time.time())
    cooldown = store.conn.execute("SELECT until_at FROM delivery_cooldown WHERE id=1").fetchone()
    if cooldown and cooldown[0] > now:
        return 0
    rows = store.conn.execute("""SELECT o.* FROM outgoing o
        LEFT JOIN delivery_failures f ON f.outgoing_id=o.id
        WHERE o.sent_at IS NULL AND (f.outgoing_id IS NULL OR
        (f.terminal=0 AND f.next_at<=?)) ORDER BY o.id LIMIT 20""", (now,)).fetchall()
    for row in rows:
        target = int(row["target_chat_id"])
        # Retire pending legacy reminders whose destination is no longer
        # operational. A stale test-chat reminder must not leak on upgrade.
        from .manager import routine_targets
        key=str(row["event_key"])
        if key.startswith(("iiko-deletion:", "iiko-deletion-error:", "files:doc:iiko-deletion:")):
            if target != settings.owner_user_id or os.getenv("HJOPS_IIKO_ENABLED","").lower()!="true":
                store.sent(row["id"])
                continue
        if key.startswith("owner-consent:"):
            from .owner_telegram_link import outgoing_allowed as consent_allowed
            if not consent_allowed(settings, store, row):
                store.sent(row["id"])
                continue
        if key.startswith("owner-read:"):
            from .owner_telegram_reads import outgoing_allowed
            if not outgoing_allowed(settings, store, row):
                store.sent(row["id"])
                continue
        if key.startswith("routine:"):
            scope=routine_targets(settings,store.conn)
            old_open=re.fullmatch(r"routine:opening-no-report:(-?\d+):\d{4}-\d{2}-\d{2}",key)
            if (target!=settings.owner_user_id and target not in scope) or (old_open and int(old_open[1]) not in scope):
                store.sent(row["id"])
                continue
        if key.startswith("agent-send:"):
            step=agent_delivery.claim(settings,store,row)
            if step is None: continue
            payload={"chat_id":target,"text":row["text"]}
            if row["reply_message_id"] is not None:
                payload["reply_parameters"]={"message_id":row["reply_message_id"],"allow_sending_without_reply":False}
            try:
                doc=agent_delivery.document(store,step)
                sent=api.send_document(doc["data"],doc["name"],doc["mime"],target,row["text"]) if doc is not None else api.call("sendMessage",payload)
                mid=sent.get("message_id") if isinstance(sent,dict) else None
                agent_delivery.finish(store,row,step,mid)
                if type(mid) is int and mid>0: count+=1
            except TelegramError as error:
                agent_delivery.finish(store,row,step,definite_failure=type(error.code) is int and 400<=error.code<500)
                if error.code==429: break
            except Exception:
                agent_delivery.finish(store,row,step)
            continue
        if str(row["event_key"]).startswith("files:doc:"):
            try:
                x=file_attachment(settings,store,row)
                sent=api.send_document(x["data"],x["name"],x["mime"],target,row["text"])
                msg=sent.get("message_id") if isinstance(sent,dict) else None
                if type(msg) is not int: raise TelegramError("Invalid document receipt")
                store.sent(row["id"],msg)
                count+=1
                if x["roundtrip"]:
                    import hashlib
                    try:
                        actual=api.download_file(sent["document"]["file_id"],MAX_FILE)
                        status="OK — SHA256 совпал" if hashlib.sha256(actual).hexdigest()==x["sha"] else "FAIL — содержимое изменилось"
                    except Exception as exc: status="FAIL — "+type(exc).__name__
                    store.queue("owner-files-roundtrip:"+str(row["id"]),target,x["name"]+": "+status)
                with store.conn:
                    store.conn.execute("DELETE FROM file_outbox WHERE outgoing_id=?",(row["id"],))
            except TelegramError as error:
                record_delivery_failure(store,row,error)
                if error.code==429: break
            except (ValueError,OSError):
                record_delivery_failure(store,row,TelegramError("File attachment unavailable",code=400,category="invalid_attachment"))
            continue
        if str(row["event_key"]).startswith("jc:"):
            if not jc_outgoing_allowed(settings,store,row):
                store.sent(row["id"])
                continue
            try:
                markup=json.loads(row["reply_markup_json"]) if row["reply_markup_json"] else None
                if str(row["event_key"]).startswith("jc:doc:"):
                    path=document_attachment(settings,store,row)
                    sent=api.send_review_document(path,target,row["text"],markup)
                else:
                    payload={"chat_id":target,"text":row["text"]}
                    if markup: payload["reply_markup"]=markup
                    if row["reply_message_id"] is not None: payload["reply_parameters"]={"message_id":row["reply_message_id"],"allow_sending_without_reply":False}
                    sent=api.call("sendMessage",payload)
                msg=sent.get("message_id") if isinstance(sent,dict) else None
                store.sent(row["id"],msg if type(msg) is int else None)
                count+=1
            except TelegramError as error:
                record_delivery_failure(store, row, error)
                if error.code == 429:
                    break
            except (ValueError, OSError):
                record_delivery_failure(store, row, TelegramError(
                    "Review attachment unavailable", code=400, category="invalid_attachment"))
            continue
        if str(row["event_key"]).startswith("r14:"):
            if not authorize_outgoing(settings, store, row):
                logging.warning("R1.4 blocked outgoing id=%s", row["id"])
                store.sent(row["id"])
                continue
            key = str(row["event_key"])
            payload = {"chat_id": target, "parse_mode": "HTML"}
            method = "sendMessage"
            if key.startswith("r14:proof:"):
                proof = store.conn.execute("SELECT file_id FROM r14_photo_outbox WHERE outgoing_id=?",(row["id"],)).fetchone()
                if not proof:
                    store.sent(row["id"])
                    continue
                method = "sendPhoto"
                payload.update(photo=proof[0], caption=row["text"][:900])
            elif key.startswith("r14:edit:"):
                anchor = store.conn.execute(
                    "SELECT 1 FROM outgoing WHERE target_chat_id=? AND sent_message_id=? "
                    "AND (event_key LIKE 'r14:card:%' OR event_key LIKE 'r14:board:%' OR event_key LIKE 'task-proposal:%' OR event_key LIKE 'r14:attendance:clarify:%')",
                    (target,row["reply_message_id"])).fetchone()
                if not anchor:
                    store.sent(row["id"])
                    continue
                method = "editMessageText"
                payload.update(message_id=row["reply_message_id"], text=row["text"],
                               reply_markup={"inline_keyboard":[]})
            else:
                payload["text"] = row["text"]
                if row["reply_message_id"] is not None:
                    payload["reply_parameters"] = {"message_id":row["reply_message_id"],
                                                   "allow_sending_without_reply":False}
            if row["reply_markup_json"]:
                payload["reply_markup"] = json.loads(row["reply_markup_json"])
            try:
                result = api.call(method, payload)
            except TelegramError as error:
                if method == "editMessageText" and error.category == "not_modified":
                    result = {"message_id": row["reply_message_id"]}
                else:
                    record_delivery_failure(store, row, error)
                    if error.code == 429:
                        break
                    continue
            message_id = result.get("message_id") if isinstance(result,dict) else None
            if method == "editMessageText":
                message_id = row["reply_message_id"]
            store.sent(row["id"],message_id if type(message_id) is int else None)
            if key.startswith("r14:board:") and type(message_id) is int:
                try:
                    api.call("pinChatMessage",{"chat_id":target,"message_id":message_id,"disable_notification":True})
                    if key.startswith("r14:board:shift:"):
                        previous=store.conn.execute("SELECT sent_message_id FROM outgoing WHERE target_chat_id=? AND event_key LIKE 'r14:board:shift:%' AND id<? AND sent_message_id IS NOT NULL ORDER BY id DESC LIMIT 1",(target,row["id"])).fetchone()
                        if previous and previous[0]!=message_id:
                            try:
                                api.call("unpinChatMessage",{"chat_id":target,"message_id":previous[0]})
                            except TelegramError:
                                logging.info("Previous shift card could not be unpinned")
                except TelegramError:
                    logging.info("R1.4 board is available but pin permission is missing")
            count += 1
            continue
        owner_cross = str(row["event_key"]).startswith("owner-cross-send:")
        if owner_cross and not cross_outgoing_allowed(settings,store,row):
            store.sent(row["id"])
            continue
        scoped_dialogue = (
            settings.multichat_enabled and settings.dialogue_enabled
            and target in settings.dialogue_chat_ids
            and str(row["event_key"]).startswith("dialogue:")
            and row["reply_message_id"] is not None
        )
        iiko_report = (
            os.getenv("HJOPS_IIKO_ENABLED", "").lower() == "true"
            and target in settings.strategy_chat_ids
            and str(target) == os.getenv("HJOPS_IIKO_REPORT_CHAT_ID", "").strip()
            and str(row["event_key"]).startswith("iiko-report:")
        )
        file_reply = (os.getenv("HJOPS_FILES_ENABLED")=="true" and target in file_leaders(settings) and str(row["event_key"]).startswith(("owner-files:","owner-files-roundtrip:")))
        budget_notice=False
        if str(row["event_key"]).startswith("api-budget-notice:"):
            from .operational_context import local_now
            match=re.fullmatch(r"api-budget-notice:(daily|monthly):(-?\d+):(\d{4}-\d{2}-\d{2})",row["event_key"])
            budget_notice=bool(match and int(match[2])==target and match[3]==local_now().date().isoformat()
                               and settings.source_role(target,"supergroup") in ("operations","staff","strategy","dealer"))
            if not budget_notice:
                store.sent(row["id"])
                continue
        if (target != settings.owner_user_id and target not in settings.operations_chat_ids
                and not scoped_dialogue and not iiko_report and not file_reply and not owner_cross and not budget_notice):
            # Only a source-threaded, opt-in dialogue may leave for strategy/staff/dealer.
            raise RuntimeError(f"Blocked outgoing message id={row['id']} outside allowlist")
        payload: dict = {"chat_id": target, "text": row["text"]}
        if key.startswith(("owner-read:", "owner-consent:")):
            payload.update(protect_content=True, link_preview_options={"is_disabled":True})
        if row["reply_markup_json"]:
            payload["reply_markup"] = json.loads(row["reply_markup_json"])
        if row["reply_message_id"] is not None:
            source_anchored = str(row["event_key"]).startswith(
                ("dialogue:", "task-proposal:", "task-decision:", "owner-cross-send:")
            )
            payload["reply_parameters"] = {
                "message_id": int(row["reply_message_id"]),
                "allow_sending_without_reply": not source_anchored,
            }
        try:
            sent_result = api.call("sendMessage", payload)
        except TelegramError as error:
            record_delivery_failure(store, row, error)
            if error.code == 429:
                break
            continue
        message_id = (
            sent_result.get("message_id") if isinstance(sent_result, dict) else None
        )
        store.sent(int(row["id"]), message_id if type(message_id) is int else None)
        count += 1
    return count


def poll_once(api: TelegramAPI, settings: Settings, store: Store, agent: OperationsAgent) -> int:
    pulse(store.conn,"poller","getUpdates")
    result = api.call(
        "getUpdates",
        {
            "offset": store.polling_offset(),
            "timeout": 25,
            "limit": 50,
            "allowed_updates": ["message", "edited_message", "channel_post",
                                "edited_channel_post", "callback_query"],
        },
    )
    if not isinstance(result, list):
        raise TelegramError("Unexpected Telegram updates structure")
    for update in result:
        if not isinstance(update, dict) or type(update.get("update_id")) is not int:
            continue
        pulse(store.conn,"poller","process_update")
        agent.process(update)
        callback = update.get("callback_query")
        if isinstance(callback, dict) and isinstance(callback.get("id"), str):
            try:
                api.call("answerCallbackQuery", {"callback_query_id": callback["id"]})
            except TelegramError as error:
                logging.warning("Callback acknowledgement failed: %s", error.category)
        store.advance_offset(update["update_id"] + 1)
    pulse(store.conn,"poller","staff_ticks")
    if getattr(agent, "staff_v14", None) is not None:
        agent.staff_v14.tick()
    if getattr(agent, "stock_v22", None) is not None:
        agent.stock_v22.tick()
    if getattr(agent, "shift_checklist", None) is not None:
        agent.shift_checklist.tick()
    if getattr(agent, "jackclub", None) is not None:
        pulse(store.conn,"poller","jackclub_tick")
        agent.jackclub.tick()
    if getattr(agent, "media_v1", None) is not None:
        agent.media_v1.tick()
    if getattr(agent,"developer",None) is not None:
        from .agent_dev_bridge import tick as agent_dev_tick
        agent_dev_tick(agent)
        agent.developer.tick()
    agent.manager.tick()
    agent.multichat.daily_tick(analyzer=agent.analyzer)
    if getattr(agent, 'iiko', None) is not None:
        pulse(store.conn,"poller","iiko_tick")
        agent.iiko.tick(agent.manager)
    if getattr(agent, 'jackside', None) is not None:
        pulse(store.conn,"poller","jackside_tick")
        agent.jackside.tick()
    if os.getenv("HJOPS_FOUNDATION_ENABLED")=="true":
        from .foundation_runtime import tick as foundation_tick
        foundation_tick(agent)
    pulse(store.conn,"poller","deliver")
    deliver_pending(api, settings, store)
    pulse(store.conn,"poller","idle")
    if os.getenv("HJOPS_DEVELOPER_ENABLED")=="true":
        from .developer import atomic
        try: atomic(settings.database_path.parent/"developer-health.json",{"pid":os.getpid(),"at":time.time()})
        except OSError: logging.warning("Developer deployment health marker unavailable")
    return len(result)


def discover_chat_ids(api: TelegramAPI) -> list[tuple[int, str, int]]:
    """List only numeric IDs from pending updates, never message text or tokens."""
    result = api.call("getUpdates", {"offset": 0, "timeout": 0, "limit": 100,
                                    "allowed_updates": ["message"]})
    discovered: set[tuple[int, str, int]] = set()
    if not isinstance(result, list):
        raise TelegramError("Unexpected Telegram updates structure")
    for update in result:
        if not isinstance(update, dict):
            continue
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        try:
            discovered.add((int(chat["id"]), str(chat["type"]), int(sender["id"])))
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(discovered)


def run_demo() -> None:
    with tempfile.TemporaryDirectory(prefix="hjops-demo-") as temp_dir:
        settings = Settings(
            owner_user_id=101,
            operations_chat_ids=frozenset({-100101}),
            strategy_chat_ids=frozenset({-100202}),
            database_path=Path(temp_dir) / "demo.sqlite",
        )
        store = Store(settings.database_path)
        agent = OperationsAgent(settings, store)
        for update_id, chat_id, sender, text in [
            (1, -100101, 202, "Нужно заказать воду — остатки почти закончились"),
            (2, -100202, 303, "Утвердили расписание турниров на следующую неделю"),
        ]:
            agent.process({
                "update_id": update_id,
                "message": {
                    "message_id": update_id,
                    "date": 0,
                    "chat": {"id": chat_id, "type": "supergroup"},
                    "from": {"id": sender, "is_bot": False},
                    "text": text,
                },
            })
        print(store.digest())
        print("\nДемо завершено: никаких сообщений в Telegram не отправлено.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Hi, Jack operations agent pilot")
    parser.add_argument("--demo", action="store_true", help="Offline demonstration without credentials")
    parser.add_argument("--once", action="store_true", help="Fetch one batch of Telegram updates")
    parser.add_argument("--poll", action="store_true", help="Run continuously using long polling")
    parser.add_argument("--discover-ids", action="store_true", help="List chat/user IDs, not message content")
    args = parser.parse_args()
    if args.discover_ids:
        api = TelegramAPI(os.environ.get("HJOPS_TELEGRAM_BOT_TOKEN", ""))
        verify_bot_identity(api, os.environ.get("HJOPS_EXPECTED_BOT_USERNAME", ""))
        ids = discover_chat_ids(api)
        for chat_id, chat_type, sender_id in ids:
            print(f"chat_id={chat_id} type={chat_type} sender_user_id={sender_id}")
        if not ids:
            print("Нет обновлений. Напишите боту в личку или упомяните его в тестовой группе.")
        return
    if args.demo or not (args.once or args.poll):
        run_demo()
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    if settings.dialogue_enabled and not settings.ai_enabled:
        raise RuntimeError("Dialogue requires HJOPS_AI_ENABLED=true and a configured model")
    token = os.environ.get("HJOPS_TELEGRAM_BOT_TOKEN", "")
    api = TelegramAPI(token)
    verify_bot_identity(api, os.environ.get("HJOPS_EXPECTED_BOT_USERNAME", ""))
    store = Store(settings.database_path)
    ai_kwargs = {
        "model": settings.model,
        "base_url": settings.ai_base_url or None,
        "api_key": os.environ.get("HJOPS_AI_API_KEY") or None,
    }
    analyzer = OpenAIAnalyzer(**ai_kwargs) if settings.ai_enabled else RuleAnalyzer()
    strategy_analyzer = (
        OpenAIAnalyzer(**{**ai_kwargs,"model":os.getenv("HJOPS_STRATEGY_MODEL") or settings.model})
        if settings.ai_enabled and settings.strategy_ai_enabled else RuleAnalyzer()
    )
    dialogue_analyzer = (OpenAIAnalyzer(**{**ai_kwargs,"model":os.getenv("HJOPS_DIALOGUE_MODEL") or settings.model})
                         if settings.dialogue_enabled else None)
    agent = OperationsAgent(settings, store, analyzer=analyzer,
                            strategy_analyzer=strategy_analyzer,
                            dialogue_analyzer=dialogue_analyzer)
    # Share only the configured accounting source, not iiko credentials.
    from .jackclub.integrity import publish_source_binding
    publish_source_binding(store.conn, agent.iiko.enabled, agent.iiko.org, agent.iiko.path)
    agent.media_v1.download = api.download_file
    agent.files.download = api.download_file
    agent.jackclub.download = api.download_file
    notify_systemd("READY=1")
    if args.once:
        poll_once(api, settings, store, agent)
    else:
        while True:
            try:
                poll_once(api, settings, store, agent)
            except TelegramError as error:
                delay = max(10, error.retry_after)
                logging.warning("Telegram polling failed: code=%s category=%s; retry in %ss",
                                error.code, error.category, delay)
                time.sleep(delay)


if __name__ == "__main__":
    main()
