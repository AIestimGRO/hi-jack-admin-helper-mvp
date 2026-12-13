"""Deterministic owner dialogue for revision-bound rating resolutions.

Factual clarifications update a local draft only. A preview must be accepted
before recalculation; publishing the resulting rating remains a separate step.
"""
import json
import re
from collections import Counter
from . import session_dialogue as legacy
from .resolution import resolution
from ..owner_report_context import receipt,clean,LABELS,archived

ANCHOR=re.compile(r"jc:resolution:([1-9]\d*):([1-9]\d*)")
REPEAT=re.compile(r"(?:это\s+)?(?:(?:это|там)\s+)?(?:был\s+)?(?:реальный\s+|оплаченный\s+)?(?:повторный\s+вход|реэнтри|re-entry)[.! ]*",re.I)
DUPLICATE=re.compile(r"(?:это\s+)?(?:был\s+)?(?:технический\s+|ошибочный\s+)?(?:дубль|дубликат)[.! ]*",re.I)
IGNORE=re.compile(r"\b(?:игнориру\w*|проигнориру\w*|не\s+(?:загружа\w*|импортиру\w*)|исключ\w*\s+из\s+(?:импорта|загрузки))",re.I)
UNLINKED=re.compile(
    r"\b(?:без\s+(?:корректной\s+)?(?:привязки|карты|профиля|номера|телефона)|"
    r"непривязан\w*|незарегистрирован\w*|неизвестн\w+\s+игрок\w*|"
    r"(?:номер|карта|телефон|профиль|игрок\w*)\b.{0,55}\b(?:нет\s+в\s+базе|не\s+найден\w*|отсутств\w*)|"
    r"\b(?:нет|отсутств\w*|не\s+найден\w*)\s+(?:корректн\w+\s+)?(?:карты|телефона|номера|профиля)\b.{0,40}\b(?:базе|mini app|миниапп|комментарии|заказе)?|"
    r"игрок\w*\s+(?:отсутств\w*|нет\s+в)\s+(?:mini app|миниапп|базе))",re.I)
ISSUE_LIST=re.compile(r"\b(?:вопрос(?:ы|а)?|ошибк\w*)\s*(?:№|#)?\s*(\d+(?:\s*(?:и|,|;|&)\s*(?:№|#)?\s*\d+)*)",re.I)
ONLY_NUMBERS=re.compile(r"\s*(?:(?:вопрос(?:ы)?|ошибк\w*)\s*)?(?:№|#)?\s*(\d+(?:\s*(?:и|,|;|&)\s*(?:№|#)?\s*\d+)*)\s*[.! ]*",re.I)
ALL_UNLINKED=re.compile(r"^(?:(?:учти|оставь|считай|зачти|это)\s+)?(?:оба|обоих|обе|все|всех)(?:\s+варианта)?(?:\s+без\s+профиля)?[.! ]*$",re.I)
ORDINAL=re.compile(r"^(?:(?:учти|оставь|это)\s+)?(перв(?:ый|ого|ую)|втор(?:ой|ого|ую))$",re.I)
COUNT=re.compile(r"\bсколько\b",re.I)
APPLY=re.compile(r"(?:да[, ]+)?(?:пересчитай\s+рейтинг|применяй\s+разъяснения|применить\s+разъяснения)[.! ]*",re.I)
HYPOTHETICAL=re.compile(r"\b(?:если|возможно|наверное|кажется|предположим|допустим)\b",re.I)
UNLINKED_DRAFT="Участники без профиля"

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

def _unlinked_issues(result):
    return [(n,issue) for n,issue in enumerate(result.issues,1)
            if issue.blocking and issue.code in ("missing_card","unknown_player")]

def _issue_label(number,issue):
    if issue.code=="missing_card":
        order=clean(str(issue.subject),40).strip()
        return f"в заказе {order}" if order else "в комментарии заказа нет карты/телефона"
    return "игрок из строки Excel отсутствует в Mini App"

def _parse_numbers(text,candidates,*,allow_plain=False):
    match=ISSUE_LIST.search(text)
    raw=match.group(1) if match else None
    if raw is None and allow_plain:
        match=ONLY_NUMBERS.fullmatch(text)
        raw=match.group(1) if match else None
    if raw is not None:
        return list(dict.fromkeys(int(x) for x in re.findall(r"\d+",raw)))
    if ALL_UNLINKED.fullmatch(text.strip()):
        return [n for n,_ in candidates]
    ordinal=ORDINAL.fullmatch(text.strip())
    if ordinal and candidates:
        return [candidates[0 if ordinal.group(1).casefold().startswith("перв") else 1][0]] if len(candidates)>=(2 if ordinal.group(1).casefold().startswith("втор") else 1) else None
    return None

def _selections(numbers):
    return [{"kind":"unlinked_participant","issues":[n]} for n in sorted(set(numbers))]

def _unlinked_text(desk,p,candidates,numbers,selections):
    if not numbers:
        lines=[f"Вопрос №{n} — {_issue_label(n,issue)}." for n,issue in candidates]
        return (f"Турнир #{p['tid']}, версия {p['revision']}. Нашёл несколько участников без привязки:\n"
                +"\n".join(lines)
                +"\nУкажи номер вопроса (например, «1») или «оба». Выбранный участник останется в банке и местах, "
                 "но его строка не будет загружена в Mini App. Профиль создавать не нужно. Рейтинг пока не изменён.")
    preview,_=resolution(desk.archive(),p,selections,desk.s.owner_user_id)
    remaining=Counter(x.get("code","unknown") for x in preview["remaining_issues"])
    hard=Counter(x.get("code","unknown") for x in preview["publication_blockers"])
    left=", ".join(f"{LABELS.get(code,code)} — {count}" for code,count in sorted(remaining.items())) or "нет"
    hard_left=", ".join(f"{LABELS.get(code,code)} — {count}" for code,count in sorted(hard.items())) or "нет"
    chosen=", ".join(f"№{n}" for n in sorted(numbers))
    if preview["publication_ready"]:
        status=f"Остались замечания, не блокирующие частичную загрузку: {len(preview['remaining_issues'])} ({left})."
        next_step=("После локального пересчёта можно будет утвердить частичную загрузку: участники с активными профилями получат рейтинг, "
                   "остальные останутся в банке и местах. Публикация потребует отдельного подтверждения владельца.")
    else:
        status=f"Осталось блокирующих вопросов: {len(preview['publication_blockers'])} ({hard_left})."
        next_step="После устранения блокирующих вопросов потребуется новый локальный пересчёт; публикация потребует отдельного подтверждения владельца."
    return (f"Турнир #{p['tid']}, версия {p['revision']}. Предварительный вариант:\n"
            f"Без профиля учтены вопросы {chosen}. Эти участники останутся в банке и местах, "
            "но не попадут в импорт Mini App.\n"
            f"Всего участников: {preview['players']}; импортируемых: {preview['importable_players']}; "
            f"банк: {preview['bank']}.\n"
            f"{status}\n"
            "Если всё верно, ответь «Пересчитай рейтинг». Это запустит только локальный пересчёт. "
            f"{next_step} Создание профилей не выполняется.")

def _start_unlinked(desk,update,message,chat,sender,text):
    try:
        reports,_=legacy.candidate_reports(desk,sender,message)
    except (ValueError,TypeError,KeyError,OSError,RuntimeError):
        if desk.store.record_update(update):
            desk.queue(f"resolution-unlinked-source-error:{update}",chat,
                       "Не удалось проверить актуальный Excel. Рейтинг не изменён. Ответь на последнее сообщение с отчётом и повтори уточнение.")
        return True
    tid=re.search(r"(?:турнир\s*)?(?:№|#)\s*(\d{1,8})\b",text,re.I)
    if tid:
        reports=[item for item in reports if str(item[2].get("tid"))==tid.group(1)]
    if not reports:
        if desk.store.record_update(update):
            desk.queue(f"resolution-unlinked-no-report:{update}",chat,
                       "Не нашёл актуальный заблокированный расчёт. Ответь на Excel с рейтингом или укажи № турнира. Ничего не изменено.")
        return True
    if len(reports)!=1 or not legacy.current(reports[0]):
        if desk.store.record_update(update):
            desk.queue(f"resolution-unlinked-ambiguous:{update}",chat,
                       "Нашёл несколько отчётов или устаревшую версию. Ответь именно на нужный Excel с рейтингом. Ничего не изменено.")
        return True
    if not desk.store.record_update(update):
        return True
    _,job,p,doc,revision=reports[0]
    try:
        result,_=archived(desk.archive(),doc["artifact"],doc["file_hash"],p["tid"])
        candidates=_unlinked_issues(result)
        if not candidates:
            desk.queue(f"resolution-unlinked-none:{update}",chat,
                       "В актуальном отчёте нет блокировок по отсутствующей карте или профилю. Остальные вопросы перечислены в Excel. Рейтинг не изменён.")
            return True
        numbers=_parse_numbers(text,candidates)
        if numbers is None and len(candidates)==1:
            numbers=[candidates[0][0]]
        allowed={n for n,_ in candidates}
        if numbers is not None and (not numbers or not set(numbers)<=allowed):
            desk.queue(f"resolution-unlinked-invalid:{update}",chat,
                       "Можно выбрать только вопросы об отсутствующей карте или профиле: "+", ".join(f"№{n}" for n in sorted(allowed))+". Рейтинг не изменён.")
            return True
        ensure_schema(desk.db)
        selections=_selections(numbers or [])
        thread=desk.db.execute("""INSERT INTO jc_resolution_dialogue(actor,job_id,revision,artifact,file_hash,pair,name,selections,last_update)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (sender,job["id"],revision,doc["artifact"],doc["file_hash"],json.dumps(numbers or []),
             UNLINKED_DRAFT,json.dumps(selections),update)).lastrowid
        response=_unlinked_text(desk,p,candidates,numbers or [],selections)
        desk.queue(f"resolution:{thread}:{update}",chat,response)
    except (ValueError,TypeError,KeyError,OSError,RuntimeError):
        desk.queue(f"resolution-unlinked-refused:{update}",chat,
                   "Не удалось безопасно связать участника с одним игровым заказом или проверить исходные строки. Рейтинг не изменён; ничего не исключено из банка. Нужна сверка Excel и исходного заказа.")
    return True

def handle(desk,update,message,chat,sender,text):
    if not legacy.authorized(desk,message,chat,sender) or sender!=desk.s.owner_user_id:
        return False
    text=text.strip()
    if not text or len(text)>1200 or text.startswith("/"):
        return False
    repeat=bool(REPEAT.fullmatch(text))
    duplicate=bool(DUPLICATE.fullmatch(text))
    unlinked_request=bool(UNLINKED.search(text) and not HYPOTHETICAL.search(text))
    ignore=bool(IGNORE.search(text) and unlinked_request)
    apply=bool(APPLY.fullmatch(text))
    count=bool(COUNT.search(text))
    cancel=bool(legacy.NO.fullmatch(text))
    begin=bool(legacy.RESUME.search(text) and not legacy.NEGATED.search(text) and not HYPOTHETICAL.search(text))
    numbers_request=bool(ISSUE_LIST.search(text) or ONLY_NUMBERS.fullmatch(text) or ALL_UNLINKED.fullmatch(text.strip()) or ORDINAL.fullmatch(text.strip()))
    if not any((repeat,duplicate,ignore,unlinked_request,apply,count,cancel,begin,numbers_request)):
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
        if row["name"]!=UNLINKED_DRAFT and numbers_request and not any((repeat,duplicate,ignore,apply,count,cancel)):
            return False
        if row["name"]!=UNLINKED_DRAFT and unlinked_request and not ignore:
            return False
        if not (repeat or duplicate or ignore or unlinked_request or apply or count or cancel or numbers_request):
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
            elif row["name"]==UNLINKED_DRAFT:
                result,_=archived(desk.archive(),p["artifact"],p["file_hash"],p["tid"])
                candidates=_unlinked_issues(result)
                allowed={n for n,_ in candidates}
                if apply:
                    if not selections:
                        response=_unlinked_text(desk,p,candidates,[],[])
                    else:
                        preview,_=resolution(desk.archive(),p,selections,sender)
                        state=desk.accept_report_resolution(row["job_id"],row["revision"],selections,preview["resolution_hash"],sender)
                        desk.db.execute("UPDATE jc_resolution_dialogue SET status='accepted' WHERE id=?",(row["id"],))
                        response=("Разъяснения приняты. Выбери независимые параметры банка и призовых мест." if state=="tables"
                                  else "Разъяснения приняты. Локальный пересчёт поставлен в очередь.")+" Рейтинг не опубликован."
                elif repeat or duplicate:
                    response="Этот черновик касается только участников без привязки. Для Entry/Finishgame начни отдельное разъяснение. Рейтинг не изменён."
                else:
                    selected=_parse_numbers(text,candidates,allow_plain=True)
                    if selected is None and unlinked_request and len(candidates)==1:
                        selected=[candidates[0][0]]
                    if selected is None:
                        response=_unlinked_text(desk,p,candidates,sorted({n for s in selections for n in s["issues"]}),selections)
                    elif not selected or not set(selected)<=allowed:
                        response="Выбери только вопросы об отсутствующей карте или профиле: "+", ".join(f"№{n}" for n in sorted(allowed))+". Рейтинг не изменён."
                    else:
                        selections=_selections(selected)
                        pair=sorted(selected)
                        response=_unlinked_text(desk,p,candidates,pair,selections)
                    desk.db.execute("UPDATE jc_resolution_dialogue SET pair=?,selections=?,last_update=? WHERE id=?",
                                    (json.dumps(pair),json.dumps(selections),update,row["id"]))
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
                    selected=_parse_numbers(text,[(n,result.issues[n-1]) for n in candidates],allow_plain=True)
                    if selected is None and len(candidates)==1:
                        selected=candidates
                    if selected is None or not set(selected)<=set(candidates):
                        raise ValueError("ambiguous unlinked issue")
                    for n in selected:
                        if not any(s["kind"]=="unlinked_participant" and s["issues"]==[n] for s in selections):
                            selections.append({"kind":"unlinked_participant","issues":[n]})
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
    if unlinked_request:
        return _start_unlinked(desk,update,message,chat,sender,text)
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
