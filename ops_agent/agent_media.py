"""Voice admission: only the real owner confirms the exact delivered transcript.
No transcribed service command, forged Telegram update, or automatic mutation.
"""
import json
import re
import time
from . import agent_models,owner_capabilities
from .agent_tools import safe_text

def remember_anchor(db,owner,source,message):
    reply=(message.get("reply_to_message") or {}).get("message_id")
    if type(reply) is not int:return False
    r=db.execute("""SELECT m.id,m.revision FROM agent_missions m JOIN outgoing o ON o.id=m.prompt_id
        WHERE m.actor=? AND m.status IN ('wait_question','wait_approval','wait_model')
        AND o.target_chat_id=? AND o.sent_message_id=?""",(owner,owner,reply)).fetchone()
    if not r:return False
    db.execute("INSERT OR IGNORE INTO agent_voice_context VALUES(?,?,?,?)",(source,r["id"],r["revision"],time.time()))
    return True

def apply_voice(desk,media,update,source,message,*,card_id=None):
    if not agent_models.enabled() or not owner_capabilities.authenticated(desk.s,message):
        return False
    db=desk.db
    with db:
        if not desk.store.record_update(update):return True
        def reject(reason):
            desk.notify(update,"voice-rejected",reason)
            return True
        if not media.enabled(desk.s.owner_user_id):return reject("Медиа в личке выключено.")
        if type(source) is not int or not 0<source<2**63:return reject("Некорректный ID расшифровки.")
        row=db.execute("""SELECT * FROM rmedia_log WHERE update_id=? AND chat_id=? AND sender_id=?
            AND kind='voice' AND status='ok' AND created_at>=datetime('now','-1 day')""",
            (source,desk.s.owner_user_id,desk.s.owner_user_id)).fetchone()
        if not row:return reject("Расшифровка устарела, отсутствует или уже использована.")
        text=row["summary"].strip()
        if text.startswith("/") or not safe_text(text,2400):return reject("Расшифровка содержит служебную команду, секрет или превышает лимит. Пришли обычное поручение.")
        sent=db.execute("SELECT text,sent_message_id,reply_markup_json FROM outgoing WHERE event_key=? AND target_chat_id=?",
            ("owner-media:"+str(source),desk.s.owner_user_id)).fetchone()
        prefix="🎙 Расшифровка (проверь точность):\n"
        if not sent or type(sent["sent_message_id"]) is not int or not sent["text"].startswith(prefix+text+"\n\n"):
            return reject("Нет доставленной карточки с точной расшифровкой.")
        if card_id is not None:
            try: buttons=json.loads(sent["reply_markup_json"])["inline_keyboard"]
            except (TypeError,KeyError,ValueError):return reject("Карточка устарела.")
            if card_id!=sent["sent_message_id"] or not any(b.get("callback_data")==f"agvoice:{source}" for line in buttons for b in line):
                return reject("Подтверди актуальную карточку.")
        # A reply to a live mission card stays in that mission. The transcript
        # itself never approves a write: a new precise decision is required.
        anchor=db.execute("SELECT * FROM agent_voice_context WHERE source_id=?",(source,)).fetchone()
        if anchor:
            m=desk.row(anchor["mission_id"])
            if not m or m["actor"]!=desk.s.owner_user_id or m["revision"]!=anchor["revision"] or m["status"] not in ("wait_question","wait_approval","wait_model") or not desk.delivered(m):
                return reject("Исходная карточка поручения уже изменилась. Никаких действий не выполнено.")
            context=json.loads(m["context"])
            if len(context)>=8:return reject("Достигнут лимит уточнений.")
            context.append({"prompt":desk.delivered(m)["text"][:1500],"owner_answer":text,"source":"confirmed_voice"})
            if m["active_step"]:db.execute("UPDATE agent_steps SET state='superseded',updated=? WHERE id=? AND state='proposed'",(time.time(),m["active_step"]))
            desk.set(m["id"],"plan" if m["tier"] else "route",context=json.dumps(context,ensure_ascii=False),active_step=None,prompt_id=None,prompt_hash=None)
            db.execute("UPDATE rmedia_log SET status='applied' WHERE update_id=? AND status='ok'",(source,))
            desk.notify(m["id"],f"voice:{update}","Голосовое уточнение добавлено к поручению. Изменения будут подтверждены отдельно.")
            return True
        # Admission, transcript consumption and processed update are atomic.
        desk.admit(update,text)
        if desk.row(update):
            db.execute("UPDATE rmedia_log SET status='applied' WHERE update_id=? AND status='ok'",(source,))
        return True

def text_apply(desk,media,update,text,message):
    m=re.fullmatch(r"/voice_apply(?:@[A-Za-z0-9_]+)?\s+([0-9]{1,19})",text.strip(),re.I)
    return bool(m and apply_voice(desk,media,update,int(m[1]),message))

def callback(desk,media,update,cb):
    m=re.fullmatch(r"agvoice:([0-9]{1,19})",str(cb.get("data","")))
    if not m:return
    msg=cb.get("message") or {}
    apply_voice(desk,media,update,int(m[1]),{"chat":msg.get("chat") or {},"from":cb.get("from") or {}},card_id=msg.get("message_id",0))
