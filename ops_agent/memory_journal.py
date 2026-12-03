"""Versioned approved business memory; observed episodes and decisions stay distinct.

Existing owner-only approval remains the authority. Never grant permissions
from memory. No autonomous code edits or policy changes.
"""
import re
from .multichat import observation_text

def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_memory_versions(
       id INTEGER PRIMARY KEY, key TEXT NOT NULL,value TEXT NOT NULL,actor INTEGER NOT NULL,
       source TEXT NOT NULL, evidence_id INTEGER, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("""CREATE TABLE IF NOT EXISTS foundation_memory_feedback(
       id INTEGER PRIMARY KEY,version_id INTEGER NOT NULL, actor INTEGER NOT NULL,
       outcome TEXT NOT NULL,note TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
    db.execute("""INSERT INTO foundation_memory_versions(key,value,actor,source)
       SELECT k.key,k.value,k.approved_by,'baseline' FROM knowledge k
       WHERE NOT EXISTS(SELECT 1 FROM foundation_memory_versions v WHERE v.key=k.key)""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS foundation_memory_insert AFTER INSERT ON knowledge BEGIN
       INSERT INTO foundation_memory_versions(key,value,actor,source) VALUES(NEW.key,NEW.value,NEW.approved_by,'approved'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS foundation_memory_update AFTER UPDATE ON knowledge
       WHEN OLD.value IS NOT NEW.value BEGIN
       INSERT INTO foundation_memory_versions(key,value,actor,source) VALUES(NEW.key,NEW.value,NEW.approved_by,'approved'); END""")
    # Explicit deletion clears retained version text and feedback; no resurrection.
    db.execute("""CREATE TRIGGER IF NOT EXISTS foundation_memory_delete AFTER DELETE ON knowledge BEGIN
       DELETE FROM foundation_memory_feedback WHERE version_id IN (SELECT id FROM foundation_memory_versions WHERE key=OLD.key);
       DELETE FROM foundation_memory_versions WHERE key=OLD.key; END""")

def evidence(db,key,value,candidate):
    db.execute("""UPDATE foundation_memory_versions SET source='candidate',evidence_id=?
       WHERE id=(SELECT MAX(id) FROM foundation_memory_versions WHERE key=? AND value=?)""",(candidate,key,value))

def command(settings,store,text):
    parts=text.strip().split(maxsplit=3)
    if not parts or parts[0] not in {"/memory_versions","/memory_restore","/lesson_feedback","/memory_health"}: return None
    db=store.conn
    install(db)
    cmd=parts[0]
    if cmd=="/memory_health":
        versions=db.execute("SELECT COUNT(*) FROM foundation_memory_versions").fetchone()[0]
        feedback=db.execute("SELECT outcome,COUNT(*) FROM foundation_memory_feedback GROUP BY outcome").fetchall()
        return f"Версий утверждённой памяти: {versions}. Результаты обучения: "+(", ".join(f"{x[0]}={x[1]}" for x in feedback) or "пока нет")
    if cmd=="/memory_versions":
        if len(parts)!=2:return "Формат: /memory_versions КЛЮЧ"
        rows=db.execute("SELECT id,value,source,evidence_id,created FROM foundation_memory_versions WHERE key=? ORDER BY id DESC LIMIT 10",(parts[1],)).fetchall()
        return ("\n".join(f"#{r[0]} {r[4]} [{r[2]}{':'+str(r[3]) if r[3] else ''}]: {r[1][:250]}" for r in rows) or "Версий нет.")[:3600]
    if len(parts)<2 or not parts[1].isdigit(): return "Укажи ID версии памяти."
    v=db.execute("SELECT key,value FROM foundation_memory_versions WHERE id=?",(int(parts[1]),)).fetchone()
    if not v: return "Версия не найдена."
    if cmd=="/memory_restore":
        if len(parts)!=2:return "Формат: /memory_restore ID"
        if observation_text(v[1])!=v[1]:return "Версия содержит данные, которые нельзя восстановить автоматически."
        db.execute("UPDATE knowledge SET value=?,approved_by=?,updated_at=CURRENT_TIMESTAMP WHERE key=?",(v[1],settings.owner_user_id,v[0]))
        db.execute("UPDATE foundation_memory_versions SET source='restore' WHERE id=(SELECT MAX(id) FROM foundation_memory_versions WHERE key=?)",(v[0],))
        return f"Восстановлена версия #{parts[1]} правила {v[0]}. Полномочия агента не меняются."
    if len(parts)!=4 or parts[2] not in {"helpful","wrong","uncertain"}: return "Формат: /lesson_feedback ID helpful|wrong|uncertain комментарий"
    note=observation_text(parts[3])[:500]
    db.execute("INSERT INTO foundation_memory_feedback(version_id,actor,outcome,note) VALUES(?,?,?,?)",(int(parts[1]),settings.owner_user_id,parts[2],note))
    return "Оценка сохранена. Правило не изменено без отдельного решения владельца."
