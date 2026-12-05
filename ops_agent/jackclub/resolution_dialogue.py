"""Deterministic owner dialogue for a versioned rating resolution.

A factual answer updates a draft, not an external result. The exact preview
must be accepted before the local worker may run; publication is separate.
"""
import json
import re
from . import session_dialogue as legacy
from .resolution import resolution
from ..owner_report_context import receipt,clean,player_evidence

ANCHOR=re.compile(r"jc:resolution:([1-9]\d*):([1-9]\d*)")
REPEAT=re.compile(r"(?:это\s+)?(?:(?:это|там)\s+)?(?:был\s+)?(?:реальный\s+|оплаченный\s+)?(?:повторный\s+вход|реэнтри|re-entry)[.! ]*",re.I)
DUPLICATE=re.compile(r"(?:это\s+)?(?:был\s+)?(?:технический\s+|ошибочный\s+)?(?:дубль|дубликат)[.! ]*",re.I)
IGNORE=re.compile(r"\b(?:игнориру\w*|проигнориру\w*|не\s+(?:загружа\w*|импортиру\w*)|исключ\w*\s+из\s+(?:импорта|загрузки))",re.I)
UNLINKED=re.compile(r"\b(?:без\s+(?:корректной\s+)?(?:привязки|карты|профиля)|непривязан\w*|незарегистрирован\w*|неизвестн\w+\s+игрок\w*)",re.I)
COUNT=re.compile(r"\bсколько\b",re.I)
APPLY=re.compile(r"(?:да[, ]+)?(?:пересчитай\s+рейтинг|применяй\s+разъяснения|применить\s+разъяснения)[.! ]*",re.I)
HYPOTHETICAL=re.compile(r"\b(?:если|возможно|наверное|кажется|предположим|допустим)\b",re.I)

def ensure_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS jc_resolution_dialogue(
        id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, job_id INTEGER NOT NULL,
        revision INTEGER NOT NULL, artifact TEXT NOT NULL, file_hash TEXT NOT NULL,
        pair TEXT NOT NULL, name TEXT NOT NULL, selections TEXT NOT NULL,
        last_update INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'draft')""")

def current_job(desk,row):
    kind,state,p=desk.get(row["job_id"])
    if (kind!="rating" or state!="blocked" or p.get("revision")!=row["revision"]
            or p.get("artifact")!=row["artifact"] or p.get("file_hash")!=row["file_hash"]):
        raise ValueError("stale draft")
    return p

def describe(desk,p,pair,name,selections):
    # Both alternatives are validated from the same immutable source, never guessed.
    options=[]
    other=[s for s in selections if s["issues"]!=pair]
    chosen=next((s for s in selections if s["issues"]==pair),None)
    for kind in ((chosen["kind"],) if chosen else ("duplicate_entry","repeat_entry")):
        data,_=resolution(desk.archive(),p,[*other,{"kind":kind,"issues":pair}],desk.s.owner_user_id)
        player=next(x for x in data["affected_players"] if x["player_ref"]!="unlinked")
        options.append((kind,data,player))
    prefix=f"Турнир #{p['tid']}, версия {p['revision']}. {name}: одна игровая сессия."
    if other:
        prefix+=" Игрок без привязки учитывается в банке и местах, но не загружается в Mini App."
    if not chosen:
        a,b=options
        return (prefix+f"\nВ исходных позициях {a[2]['gaming_quantities']['реэнтри']} Re-entry. "
                f"Если второй Entry — технический дубль, останется {a[2]['gaming_quantities']['реэнтри']}; "
                f"если это реальный повторный вход — {b[2]['gaming_quantities']['реэнтри']}. "
                "Уточни только это: «Был повторный вход» или «Технический дубль». Рейтинг не изменён.")
    _,data,player=options[0]
    q=player["gaming_quantities"]
    finish=player["finish_msk"]
    response=(prefix+f"\nEntry: {q['энтри']}; Re-entry: {q['реэнтри']}; Free Entry: {q['фриэнтри']}; "
              f"Free Re-entry: {q['фриреэнтри']}; Add-on: {q['адон']}; Free Add-on: {q['фриадон']}. "
              f"Последний Finishgame: {finish[11:19] if finish else 'нет'}. "
              "Баунти: "+", ".join(f"{k} {v}" for k,v in player["bounty"].items())+"."
              f"\nПредварительно: {data['players']} участников, {data['importable_players']} с профилем, "
              f"банк {data['bank']}; нерешённых блокировок: {len(data['remaining_issues'])}.")
    if data["legacy_rule_grid"]:
        response+=" Банк и места пока рассчитаны по прежним правилам; при пересчёте выберешь базу банка и сетку независимо."
    return response+"\nРазъяснения сохранены в черновике. Для локального пересчёта ответь «Пересчитай рейтинг». Публикации не было."

def handle(desk,update,message,chat,sender,text):
    if not legacy.authorized(desk,message,chat,sender) or sender!=desk.s.owner_user_id:
        return False
    text=text.strip()
    if not text or len(text)>1200 or text.startswith("/"):
        return False
    repeat=bool(REPEAT.fullmatch(text))
    duplicate=bool(DUPLICATE.fullmatch(text))
    ignore=bool(IGNORE.search(text) and UNLINKED.search(text) and not HYPOTHETICAL.search(text))
    apply=bool(APPLY.fullmatch(text))
    count=bool(COUNT.search(text))
    cancel=bool(legacy.NO.fullmatch(text))
    begin=bool(legacy.RESUME.search(text) and not legacy.NEGATED.search(text) and not HYPOTHETICAL.search(text))
    if not any((repeat,duplicate,ignore,apply,count,cancel,begin)):
        return False
    if desk.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='owner_composer'").fetchone():
        if desk.db.execute("SELECT 1 FROM owner_composer WHERE owner_id=? AND created_at>=datetime('now','-30 minutes')",(sender,)).fetchone():
            return False
    ensure_schema(desk.db)
    anchor=receipt(desk.db,sender,message,implicit=True)
    match=ANCHOR.fullmatch(anchor["event_key"]) if anchor else None
    row=desk.db.execute("SELECT * FROM jc_resolution_dialogue WHERE id=? AND actor=?",(int(match[1]),sender)).fetchone() if match else None
    if row and not begin:
        # Even an explicitly quoted old reply cannot accept a newer draft.
        if not (repeat or duplicate or ignore or apply or count or cancel):
            return False
        if not desk.store.record_update(update):return True
        key=f"resolution:{row['id']}:{update}"
        try:
            if row["status"]!="draft" or row["last_update"]!=int(match[2]):
                raise ValueError("stale reply")
            p=current_job(desk,row)
            pair=json.loads(row["pair"]);selections=json.loads(row["selections"])
            if cancel:
                desk.db.execute("UPDATE jc_resolution_dialogue SET status='cancelled' WHERE id=?",(row["id"],))
                response="Черновик отменён. Рейтинг не изменён."
            elif apply:
                if not any(s["issues"]==pair for s in selections):
                    response=describe(desk,p,pair,row["name"],selections)
                else:
                    preview,_=resolution(desk.archive(),p,selections,sender)
                    state=desk.accept_report_resolution(row["job_id"],row["revision"],selections,preview["resolution_hash"],sender)
                    desk.db.execute("UPDATE jc_resolution_dialogue SET status='accepted' WHERE id=?",(row["id"],))
                    response=("Разъяснения приняты. Выбери независимые параметры банка и призовых мест." if state=="tables"
                              else "Разъяснения приняты. Локальный пересчёт поставлен в очередь.")+" Рейтинг не опубликован."
            else:
                if ignore:
                    result,_=desk.archive().load(p["artifact"])
                    candidates=[n for n,i in enumerate(result.issues,1) if i.blocking and i.code in ("missing_card","unknown_player")]
                    if len(candidates)!=1:
                        raise ValueError("ambiguous unlinked issue")
                    if not any(s["issues"]==candidates for s in selections):
                        selections.append({"kind":"unlinked_participant","issues":candidates})
                if repeat or duplicate:
                    selections=[s for s in selections if s["issues"]!=pair]+[{"kind":"repeat_entry" if repeat else "duplicate_entry","issues":pair}]
                response=describe(desk,p,pair,row["name"],selections)
                desk.db.execute("UPDATE jc_resolution_dialogue SET selections=? WHERE id=?",(json.dumps(selections),row["id"]))
            desk.db.execute("UPDATE jc_resolution_dialogue SET last_update=? WHERE id=?",(update,row["id"]))
        except (ValueError,TypeError,KeyError,OSError,RuntimeError):
            response="Не могу безопасно продолжить: версия, привязка заказа или состояние публикации требуют сверки. Разъяснения не применены к рейтингу. Ответь на актуальный отчёт."
            key=f"resolution-refused:{update}"
        desk.queue(key,chat,response)
        return True
    if not begin:
        return False
    reports,explicit=legacy.candidate_reports(desk,sender,message)
    tid=re.search(r"(?:№|#)\s*(\d{1,8})\b",text)
    options=[]
    for resolved in reports:
        if tid and str(resolved[2].get("tid"))!=tid[1]:continue
        try:options.extend(legacy.eligible(desk,resolved,text,sender,explicit))
        except (ValueError,KeyError,TypeError,OSError):continue
    if not options:
        return False
    if not desk.store.record_update(update):return True
    if len(options)!=1:
        desk.queue(f"resolution-ambiguous:{update}",chat,"Нужно выбрать точный отчёт и игрока. Рейтинг не изменён.")
        return True
    job,p,pair,name=options[0]
    try:
        # Re-open a saved draft for this same report/player after a conversation gap.
        existing=desk.db.execute("""SELECT * FROM jc_resolution_dialogue WHERE actor=? AND job_id=?
            AND revision=? AND artifact=? AND file_hash=? AND pair=? AND status='draft' ORDER BY id DESC LIMIT 1""",
            (sender,job,p["revision"],p["artifact"],p["file_hash"],json.dumps(pair))).fetchone()
        selections=json.loads(existing["selections"]) if existing else []
        response=describe(desk,p,pair,name,selections)
        if existing:
            thread=existing["id"]
            desk.db.execute("UPDATE jc_resolution_dialogue SET last_update=? WHERE id=?",(update,thread))
        else:
            thread=desk.db.execute("""INSERT INTO jc_resolution_dialogue(actor,job_id,revision,artifact,file_hash,pair,name,selections,last_update)
                VALUES(?,?,?,?,?,?,?,?,?)""",(sender,job,p["revision"],p["artifact"],p["file_hash"],json.dumps(pair),name,json.dumps(selections),update)).lastrowid
    except (ValueError,TypeError,KeyError,OSError):
        desk.queue(f"resolution-unsupported:{update}",chat,"Нужно раздельно классифицировать спорные игровые строки. Автоматически ничего не исключаю.")
        return True
    desk.queue(f"resolution:{thread}:{update}",chat,response)
    return True
