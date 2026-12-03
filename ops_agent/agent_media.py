"""Voice admission: only the real owner confirms the exact delivered transcript.
No transcribed service command, forged Telegram update, or automatic mutation.
"""
import json
import re
from . import agent_models,owner_capabilities
from .agent_tools import safe_text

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
