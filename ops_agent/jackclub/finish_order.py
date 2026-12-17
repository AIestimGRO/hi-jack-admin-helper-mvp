"""Owner-confirmed relative elimination order, not invented iiko event times.

Use the existing chronological Finishgame slots as a permutation in the local
rating overlay. Original OLAP events and all non-Finishgame quantities remain
untouched. No external writes occur here.
"""
import re
from dataclasses import asdict
from decimal import Decimal
from .engine import card, classify, FINISH, stamp, digest, calculate, Issue, norm
from .corrections import _session_events, apply_corrections
from .resolution import snapshot_events


class FinishOrderError(ValueError):
    """Safe explanation for a private owner-facing validation failure."""
    choice=None


def parse_request(text):
    """Exact command or explicit natural-language reply; never infer authority."""
    text=text.strip()
    m=re.fullmatch(r"/jc_finish_order(?:@\w+)?\s+([1-9]\d{0,8})\s+([^|\n]{1,100})\|([^|\n]{1,100})",text,re.I)
    if m:
        return int(m[1]),m[2].strip(),m[3].strip()
    m=re.fullmatch(r"(?:джек[,!:]\s*)?порядок вылета:\s*([^|\n]{1,100})\|([^|\n]{1,100})",text,re.I)
    if m:
        return None,m[1].strip(),m[2].strip()
    m=re.fullmatch(r"(?:джек[,!:]\s*)?(?:при внесении Finishgame допущена ошибка\.\s*)?«?([^«»\n]{1,100}?)»?\s+вылетел(?:а)?\s+сразу после\s+«?([^«»\n.!?]{1,100}?)»?[.!]?(?:\s*Исправь порядок вылета и пересчитай рейтинг(?:, сохранив остальные игровые позиции)?[.!]?)?",text,re.I)
    if m:
        return None,m[1].strip(),m[2].strip()
    return None


# The leaderboard runs in reverse chronological Finishgame order. Never
# silently reinterpret "after in the rating" as "eliminated after".
_ORDER_SELECTOR=r'[^|«»"\n.!?;:]{1,100}?'
_ORDER_VERB=r"(?:поменя(?:й|ть)|перестав(?:ь|ить)|замен(?:и|ить)|смен(?:и|ить)|постав(?:ь|ить)|исправ(?:ь|ить)|скорректиру(?:й|вать)|поправ(?:ь|ить)|сдвин(?:ь|уть))"
_ORDER_WORDS=r"(?:долж(?:ен|на)(?:\s+(?:быть|стоять|идти|находиться))?|(?:надо|нужно)\s+(?:поставить|переставить)|(?:постав(?:ь|ить)|ид[её]т|стоит|следует|будет|находится|расположить|расположен(?:а)?))"
_ORDER_SCOPE=r"(?:в\s+(?:расч[её]те\s+рейтинга|рейтинге|итоговой\s+таблице|таблице\s+рейтинга|результатах(?:\s+турнира)?))"
_ORDER_HYPOTHETICAL=re.compile(r"\b(?:если|допустим|предположим|может|возможно|наверное|кажется|не\s+(?:надо|нужно|должен|должна|меняй|поменяй|ставь))\b",re.I)


def parse_intent(text):
    """Return a fully scoped deterministic intent, or None.

    Legacy slash command and explicit elimination language retain their
    historical semantics. The new ranking command moves the FIRST player in
    leaderboard order; it is not implemented by exchanging the arguments.
    """
    raw=text.strip()
    if not raw or len(raw)>600 or _ORDER_HYPOTHETICAL.search(raw) or "?" in raw:
        return None
    explicit=parse_request(raw)
    if explicit:
        return (*explicit,"finish_after")
    m=re.fullmatch(r"/jc_rank_(order|swap)(?:@\w+)?\s+([1-9]\d{0,8})\s+([^|\n]{1,100})\|([^|\n]{1,100})",raw,re.I)
    if m:
        return int(m[2]),m[3].strip(),m[4].strip(),("rank_swap" if m[1].casefold()=="swap" else "rank_after")
    raw=re.sub(r"^джек[,!: ]+\s*","",raw,flags=re.I)
    raw=raw.rstrip(".!").strip()
    # Both the missing Finish Game and the owner's explicit placement are required.
    prefix=r"(?:(?:в\s+(?:рейтинге\s+турнира|турнире)|турнир)\s*(?:№|#)?\s*([1-9]\d{0,8})\s*[,.:—-]?\s+)?"
    player=r"[«\"]?([^,«»\"?!#\n]{1,60}?)[»\"]?"
    game=r"(?:финиш(?:\s*гейм)?|finish\s*game)"
    first=r"(?:первое|1(?:-?е)?)\s+место"
    for phrase in (rf"у\s+{player}\s+(?:не пробили|пропущен|не внесли)\s+{game}[,. ]+(?:(?:он|она)\s+)?(?:занял[а]?\s+{first}|победил[а]?|выиграл[а]?)",
                   rf"поставь\s+{player}\s+на\s+{first}[,. ]+(?:пропущен|не пробили|не внесли)\s+{game}"):
        winner=re.fullmatch(prefix+phrase,raw,re.I)
        if winner and winner[2].strip():
            return int(winner[1]) if winner[1] else None,winner[2].strip(),"","missing_winner"
    # Optional explicit tournament and one conventional trailing instruction.
    tid=None
    scoped=re.fullmatch(r"(в\s+итоговом\s+рейтинге|в\s+рейтинге|в\s+расч[её]те\s+рейтинга)\s+турнира\s*(?:№|#)?\s*([1-9]\d{0,8})\s*[,.:—–-]?\s*(.+)",raw,re.I)
    if scoped:
        tid=int(scoped[2])
        raw="в рейтинге "+scoped[3]
    raw=re.sub(r"[.!]\s*исправь\s+порядок\s+(?:мест|вылета)\s+и\s+пересчитай\s+рейтинг$","",raw,flags=re.I)
    raw=re.sub(r"^в\s+итоговом\s+рейтинге\s+","в рейтинге ",raw,flags=re.I)
    m=re.fullmatch(r"(?:порядок\s+(?:в\s+рейтинге|мест)):\s*([^|\n]{1,100})\|([^|\n]{1,100})",raw,re.I)
    if m:
        return tid,m[1].strip(),m[2].strip(),"rank_after"
    # Explicit swap-like requests commonly contain "поменять игроков
    # местами в расчете рейтинга", followed by the desired relative order.
    # Only the verified adjacent swap is allowed for this wording.
    prefix=rf"(?:(?:надо|нужно|необходимо)\s+)?{_ORDER_VERB}(?:\s+(?:двух\s+)?(?:игроков|участников|их|позиции|места))?\s+местами\s+{_ORDER_SCOPE}\s*[,.:—–-]?\s*"
    m=re.fullmatch(prefix+rf'[«"]?({_ORDER_SELECTOR})[»"]?\s+(?:{_ORDER_WORDS}\s+)?(?:сразу\s+)?после\s+[«"]?({_ORDER_SELECTOR})[»"]?',raw,re.I)
    if m:
        return tid,m[1].strip(),m[2].strip(),"rank_swap"
    # Scope can precede or follow the actual order statement.
    body=rf'[«"]?({_ORDER_SELECTOR})[»"]?\s+{_ORDER_WORDS}\s+(?:сразу\s+)?после\s+[«"]?({_ORDER_SELECTOR})[»"]?'
    for pattern in (rf"(?:{_ORDER_VERB}\s+(?:порядок\s+)?)?{_ORDER_SCOPE}\s*[,.:—–-]?\s*"+body,
                    body+rf"\s+{_ORDER_SCOPE}",
                    rf"{_ORDER_VERB}\s+[«\"]?({_ORDER_SELECTOR})[»\"]?\s+(?:сразу\s+)?после\s+[«\"]?({_ORDER_SELECTOR})[»\"]?\s+{_ORDER_SCOPE}"):
        m=re.fullmatch(pattern,raw,re.I)
        if m:
            return tid,m[1].strip(),m[2].strip(),"rank_after"
    # Bare relational wording is directionally ambiguous, so intercept it
    # locally and request the one missing semantic distinction.
    m=re.fullmatch(body,raw,re.I)
    if m:
        return None,m[1].strip(),m[2].strip(),"ambiguous"
    return None


def looks_like_order(text):
    """Catch clear correction attempts outside the grammar, not read questions."""
    raw=text.strip()
    if not raw or len(raw)>1000 or "?" in raw or _ORDER_HYPOTHETICAL.search(raw):
        return False
    if re.match(r"^/jc_(?:finish_order|rank_order|rank_swap)(?:@\w+)?(?:\s|$)",raw,re.I):
        return True
    return bool(re.search(r"\b(?:finishgame|финишгейм|вылета|рейтинга|рейтинге|местами)\b",raw,re.I)
                and re.search(r"\b(?:после|перед|выше|ниже|местами)\b",raw,re.I)
                and re.search(rf"\b(?:{_ORDER_VERB}|{_ORDER_WORDS}|вылетел(?:а)?)\b",raw,re.I))


def recent_order_report(db,owner):
    """Use a unique CURRENT report delivered privately within 24 hours.

    Do not choose the most recent report from multiple tournaments; don't
    interpret an old report as the current version of a calculation.
    """
    from ..owner_report_context import latest_job, report_doc
    matches={}
    rows=db.execute("""SELECT * FROM outgoing WHERE target_chat_id=?
        AND sent_message_id IS NOT NULL AND sent_at IS NOT NULL
        AND datetime(sent_at)>=datetime('now','-1 day') AND datetime(sent_at)<=datetime('now')
        AND event_key LIKE 'jc:doc:%' ORDER BY id DESC""",(owner,)).fetchall()
    for row in rows:
        bound=report_doc(db,owner,row)
        if not bound:
            continue
        _,job,p,doc,revision=bound
        if p.get("revision")!=revision or p.get("artifact")!=doc["artifact"] or p.get("file_hash")!=doc["file_hash"]:
            continue
        latest=latest_job(db,p["tid"])
        if not latest or latest[0]["id"]!=job["id"]:
            continue
        matches[job["id"]]=(job,p)
    return next(iter(matches.values())) if len(matches)==1 else None


def _genitive_alias(value):
    """One deterministic Russian first-name inflection, full suffix retained.

    The alias is only used for natural language, not slash commands. Collisions
    across exact and inflected forms are rejected, never guessed.
    """
    words=norm(value).split()
    if not words or not re.fullmatch(r"[а-я]{2,40}",words[0]):
        return None
    first=words[0]
    if first.endswith("й") or first.endswith("ь"):
        gen=first[:-1]+"я"
    elif first.endswith("а"):
        gen=first[:-1]+("и" if first[-2] in "гкхжчшщ" else "ы")
    elif first.endswith("я"):
        gen=first[:-1]+"и"
    elif first[-1] in "бвгджзклмнпрстфхцчшщ":
        gen=first+"а"
    else:
        return None
    return " ".join([gen,*words[1:]])


def _participant_profiles(result,users):
    players={p.card:p for p in result.players if card(p.card)}
    profiles={}
    for user in users:
        identity=card(user.get("phone"))
        if identity in players and user.get("is_active") is True:
            if identity in profiles:
                raise FinishOrderError("Неоднозначная привязка профиля участника.")
            profiles[identity]=user
    ids=[u["id"] for u in profiles.values() if type(u.get("id")) is int and u["id"]>0]
    if len(ids)!=len(set(ids)):
        raise FinishOrderError("Неоднозначный идентификатор профиля.")
    return players,profiles


def _exact_players(result,users,selector,inflection=False):
    key=norm(selector)
    if not key:
        raise FinishOrderError("Укажи точное имя или никнейм из отчёта.")
    players,profiles=_participant_profiles(result,users)
    id_match=re.fullmatch(r"id:([1-9]\d{0,12})",key)
    if id_match:
        return {k for k,u in profiles.items() if u.get("id")==int(id_match[1])}
    def matches(value):
        return norm(value)==key or (inflection and _genitive_alias(value)==key)
    candidates={k for k,p in players.items() if matches(p.name)}
    for identity,user in profiles.items():
        if any(matches(v) for v in (user.get("nickname") or "",user.get("username") or "")):
            candidates.add(identity)
    return candidates


def resolve_player(result, users, selector, *, inflection=False):
    candidates=_exact_players(result,users,selector,inflection)
    if len(candidates)!=1:
        raise FinishOrderError("Имя отсутствует или неоднозначно; используй точный никнейм участника.")
    return next(iter(candidates))


def _distance(a,b):
    if max(len(a),len(b))>100:
        return 101
    row=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        nxt=[i]
        for j,y in enumerate(b,1):
            nxt.append(min(nxt[-1]+1,row[j]+1,row[j-1]+(x!=y)))
        row=nxt
    return row[-1]


def _suggest_players(result,users,selector,exact):
    """Suggestions only: a typo/token overlap never authorizes a correction."""
    players,profiles=_participant_profiles(result,users)
    key=norm(selector)
    tokens=re.findall(r"\w+",key)
    if not tokens or (key.startswith("id:") and not exact):
        return []
    found=[]
    for identity,player in players.items():
        u=profiles.get(identity,{})
        uid=u.get("id")
        if type(uid) is not int or uid<=0:
            continue
        vals=[player.name,*[u.get(k) or "" for k in ("nickname","username","first_name")]]
        score=0
        if identity in exact:
            score=100
        elif exact:
            continue
        else:
            for v in vals:
                n=norm(v)
                if not n:
                    continue
                if n==key or _genitive_alias(v)==key:
                    score=max(score,90)
                elif _distance(key,n)<=1 and min(len(key),len(n))>=4:
                    score=max(score,80)
                else:
                    parts=re.findall(r"\w+",n)
                    if any(a==b and len(a)>=3 for a in tokens for b in parts):
                        score=max(score,60)
                    if any(_distance(a,b)<=1 for a in tokens for b in parts if min(len(a),len(b))>=4):
                        score=max(score,50)
        if score:
            found.append((score,identity))
    found.sort(key=lambda x:(-x[0],players[x[1]].place or 100000,x[1]))
    return [identity for _,identity in found[:5]]


def identity_choices(result,users,moved,anchor,mode,*,natural=False):
    """Private owner-only explanation and copyable explicit profile references.

    Exact match is required to calculate. A unique approximate suggestion still
    requires a new explicit owner command; never put the suggestion into an
    executable patch. No phones, comments, or order identifiers in the message.
    """
    from ..owner_report_context import clean
    users=list(users)
    players,profiles=_participant_profiles(result,users)
    a=_exact_players(result,users,moved)
    b=_exact_players(result,users,anchor,natural)
    if len(a)==len(b)==1:
        return next(iter(a)),next(iter(b))
    groups=[_suggest_players(result,users,moved,a),_suggest_players(result,users,anchor,b)]
    lines=["Не удалось однозначно определить игроков по написанию. Ничего не пересчитано. Проверь предложенные профили:"]
    for n,identities in enumerate(groups,1):
        lines.append(("Кого переставить:" if n==1 else "Относительно кого:"))
        if not identities:
            lines.append("Нет подходящего участника в этом отчёте; укажи точный ник.")
        for identity in identities:
            u=profiles[identity]
            label=clean(u.get("nickname") or players[identity].name or u.get("first_name") or "Участник",60)
            lines.append(f"{label} · место {players[identity].place} · id:{u['id']}")
    choice=None
    if len(groups[0])==len(groups[1])==1 and groups[0][0]!=groups[1][0]:
        x,y=groups[0][0],groups[1][0]
        cmd={"finish_after":"jc_finish_order","rank_after":"jc_rank_order","rank_swap":"jc_rank_swap"}[mode]
        if mode=="rank_swap" and abs(players[x].place-players[y].place)!=1:
            lines.append("Эти места не соседние. Если нужно переместить первого игрока сразу ниже второго с пересчётом промежуточных мест, подтверди именно это:")
            cmd="jc_rank_order"
        else:
            lines.append("Если это именно нужные игроки, отправь команду:")
        lines.append(f"/{cmd} {result.rules.tournament_id} id:{profiles[x]['id']} | id:{profiles[y]['id']}")
        mode_for_card={"jc_finish_order":"finish_after","jc_rank_order":"rank_after","jc_rank_swap":"rank_swap"}[cmd]
        order=[p.card for p in sorted(result.players,key=lambda p:p.place)]
        reordered=list(order)
        if mode_for_card=="rank_swap":
            if order.index(x)<order.index(y):
                ia,ib=order.index(x),order.index(y)
                reordered[ia],reordered[ib]=reordered[ib],reordered[ia]
        else:
            reordered.remove(x)
            reordered.insert(reordered.index(y)+(1 if mode_for_card=="rank_after" else 0),x)
        if reordered!=order:
            labels=lambda identity:clean(profiles[identity].get("nickname") or players[identity].name or "Участник",60)
            changes=[f"{labels(k)}: {players[k].place} → {reordered.index(k)+1}" for k in order if k in profiles and order.index(k)!=reordered.index(k)]
            choice={"moved":f"id:{profiles[x]['id']}","anchor":f"id:{profiles[y]['id']}","mode":mode_for_card,
                    "description":"Найдены кандидаты. Предлагаемые места:\n"+"\n".join(changes[:19])}
    else:
        lines.append("Выбери точные профили из отчёта и укажи их в команде.")
    error=FinishOrderError("\n".join(lines))
    error.choice=choice
    raise error


def assert_same_identity_transfer(old,new,source,target):
    """All gameplay and placements must be identical except one verified identity."""
    from dataclasses import replace
    if (not new.ready or old.bank!=new.bank or len(old.players)!=len(new.players)
            or len(old.importable_players)!=len(new.importable_players)):
        raise FinishOrderError("Изменился банк, состав или готовность расчёта.")
    for before,after in zip(old.players,new.players):
        expected=replace(before,card=target) if before.card==source else before
        if after!=expected:
            raise FinishOrderError("Изменились игровые данные при исправлении личности.")


def propose_identity_transfer(old,snapshot,p,events,users,moved,anchor,actor):
    from copy import deepcopy
    ref=re.fullmatch(r"P([1-9]\d{0,5})",moved) if isinstance(moved,str) else None
    target=card(anchor)
    if (not old.ready or old.omitted_players or not ref or int(ref[1])>len(old.players)
            or not target or type(actor) is not int or actor<=0):
        raise FinishOrderError("Нужен готовый полный расчёт, точная строка и телефон получателя.")
    source=old.players[int(ref[1])-1].card
    if not card(source) or target in {x.card for x in old.players}:
        raise FinishOrderError("Получатель уже учтён или исходная карта не подтверждена.")
    profiles=[u for u in users if u.get("is_active") is True and card(u.get("phone")) in {source,target}]
    if (len(profiles)!=2 or {card(u.get("phone")) for u in profiles}!={source,target}
            or any(type(u.get("id")) is not int or u["id"]<=0 for u in profiles)
            or len({u["id"] for u in profiles})!=2 or target not in {card(c) for c in snapshot["roster"]}):
        raise FinishOrderError("Оба профиля должны быть уникальными и подтверждёнными.")
    selected=_session_events(events,source,old.start,old.end)
    orders={e.order for e in selected if classify(e.dish)[0]}
    patch={"kind":"reassign_identity","target":source,"actor":actor,
           "reason":"Владелец подтвердил ошибочную карту игрока.",
           "fields":{"card":target,"name":old.players[int(ref[1])-1].name,
                     "source_ids":[e.source_id for e in selected if e.order in orders]}}
    adjusted,notes=apply_corrections(events,[patch],old.start,old.end)
    prior=deepcopy(p.get("corrections",[]))
    logical=None
    if prior and prior[-1]["kind"]=="missing_finishgame":
        logical=prior.pop()
        # Preserve its reviewed source IDs and relative slot, but bind the new
        # corrected event view and remap the relevant identity if needed.
        if logical["target"]==source: logical["target"]=target
        if logical["fields"]["anchor"]==source: logical["fields"]["anchor"]=target
        logical["fields"]["events_hash"]=digest([asdict(e) for e in adjusted])
        _,logical_notes=apply_corrections(adjusted,[logical],old.start,old.end)
        notes.extend(logical_notes)
    patches=[*prior,patch]+([logical] if logical else [])
    source_issues=[Issue(**x) for x in snapshot.get("source_issues",[]) if x.get("code")!="manual_missing_finishgame"]
    candidate=calculate(adjusted,old.rules,old.start,old.end,snapshot["roster"],source_issues=source_issues+notes,corrections=patches)
    assert_same_identity_transfer(old,candidate,source,target)
    return old,candidate,patches


def propose_knockout_count(old,snapshot,p,events,users,moved,anchor,actor):
    from dataclasses import replace
    from copy import deepcopy
    ref=re.fullmatch(r"P([1-9]\d{0,5})",moved) if isinstance(moved,str) else None
    target=(old.players[int(ref[1])-1].card if ref and int(ref[1])<=len(old.players) else card(moved))
    count=re.fullmatch(r"(0|[1-9]\d{0,4}):(0|[1-9]\d{0,4})",anchor) if isinstance(anchor,str) else None
    base=[x for x in old.players if x.card==target]
    profiles=[u for u in users if u.get("is_active") is True and card(u.get("phone"))==target]
    if (not old.ready or old.omitted_players or old.rules.knockout_mode!="ko" or not count or len(base)!=1
            or len(profiles)!=1 or type(profiles[0].get("id")) is not int or profiles[0]["id"]<=0
            or target not in {card(c) for c in snapshot["roster"]}
            or type(actor) is not int or actor<=0 or int(count[1])!=base[0].kills or count[1]==count[2]
            or any(x.get("kind")=="set_knockouts" and x.get("target")==target for x in p.get("corrections",[]))):
        raise FinishOrderError("Нужен готовый KO-расчёт, однозначный профиль и подтверждённое исходное/новое количество KO.")
    rows=[e for e in _session_events(events,target,old.start,old.end) if classify(e.dish)[0]]
    patch={"kind":"set_knockouts","target":target,"actor":actor,
           "reason":"Владелец подтвердил исправление количества KO.",
           "fields":{"source_ids":[e.source_id for e in rows],"raw_ko":int(count[1]),"knockouts":int(count[2])}}
    adjusted,notes=apply_corrections(events,[patch],old.start,old.end)
    prior=deepcopy(p.get("corrections",[]))
    logical=prior.pop() if prior and prior[-1]["kind"]=="missing_finishgame" else None
    patches=[*prior,patch]+([logical] if logical else [])
    source_issues=[Issue(**x) for x in snapshot.get("source_issues",[]) if x.get("code")!="manual_missing_finishgame"]
    if logical:
        _,logical_notes=apply_corrections(adjusted,[logical],old.start,old.end)
        notes.extend(logical_notes)
    candidate=calculate(adjusted,old.rules,old.start,old.end,snapshot["roster"],source_issues=source_issues+notes,corrections=patches)
    expected=tuple(replace(x,ko=Decimal(count[2]),kills_raw=Decimal(count[2]),kills=int(count[2])) if x.card==target else x for x in old.players)
    if not candidate.ready or candidate.bank!=old.bank or candidate.players!=expected or candidate.source_hash!=old.source_hash:
        raise FinishOrderError("KO-исправление затронуло другие игровые данные.")
    return old,candidate,patches


def propose(archive,p,users,moved,anchor,actor,*,mode="finish_after",natural=False):
    """Verify immutable report and apply the requested relative order."""
    if mode not in {"finish_after","rank_after","rank_swap","missing_winner","reassign_identity","set_knockouts"}:
        raise FinishOrderError("Не определено направление порядка.")
    artifact=p["artifact"]
    if archive.file_hash(artifact)!=p["file_hash"]:
        raise FinishOrderError("Изменился исходный Excel.")
    old,snapshot=archive.load(artifact)
    if old.point_changes:
        raise FinishOrderError("Есть отдельные правки очков. Перестановка мест требует нового согласования расчёта.")
    if (old.fingerprint()!=artifact or str(old.rules.tournament_id)!=str(p["tid"])
            or snapshot.get("corrections",[])!=p.get("corrections",[])):
        raise FinishOrderError("Изменилась версия расчёта.")
    events=snapshot_events(snapshot)
    if digest([asdict(e) for e in events])!=p.get("source_events_hash"):
        raise FinishOrderError("Изменились исходные события.")
    if mode=="reassign_identity":
        return propose_identity_transfer(old,snapshot,p,events,users,moved,anchor,actor)
    if mode=="set_knockouts":
        return propose_knockout_count(old,snapshot,p,events,users,moved,anchor,actor)
    # A direct named winner is the slot immediately above the previous first.
    # No time is inferred. Reuse the same source-bound order repair as #111.
    if mode=="missing_winner":
        if (anchor or old.ready or p.get("publication_history") or p.get("open_rows")
                or type(p.get("revision")) is not int
                or not re.fullmatch(r"jc:[1-9]\d*:"+str(p["revision"]),old.rules.version)):
            raise FinishOrderError("Нужен актуальный заблокированный расчёт без предыдущей публикации.")
        users=list(users)
        _,profiles=_participant_profiles(old,users)
        first=[x.card for x in old.players if x.place==1]
        if len(first)!=1 or first[0] not in profiles or type(profiles[first[0]].get("id")) is not int:
            raise FinishOrderError("Не подтверждён участник на текущем первом месте.")
        anchor="id:"+str(profiles[first[0]]["id"])
        mode="finish_after"
    if not old.ready:
        blockers=[x for x in old.issues if x.blocking]
        if (len(blockers)==1 and blockers[0].code=="finish_count"
                and old.rules.bank_base is not None and old.rules.prize_places is not None
                and mode in {"finish_after","rank_after"} and not p.get("write_wire")
                and not p.get("write_receipt") and not p.get("correction_baseline")):
            users=list(users)
            a=resolve_player(old,users,moved)
            b=resolve_player(old,users,anchor,inflection=natural)
            players,profiles=_participant_profiles(old,users)
            if (len(players)!=len(old.players) or a!=blockers[0].subject or a==b or a not in profiles or b not in profiles
                    or players[a].finish is not None or players[b].finish is None
                    or set(players)!=set(profiles)
                    or any(type(u.get("id")) is not int or u["id"]<=0 for u in profiles.values())):
                raise FinishOrderError("Нужны однозначные активные профили и один отсутствующий Finishgame.")
            session=[e for e in _session_events(events,a,old.start,old.end) if classify(e.dish)[0]]
            anchors=[e for e in _session_events(events,b,old.start,old.end) if classify(e.dish)[0]==FINISH]
            if len(anchors)!=1:
                raise FinishOrderError("Не удалось однозначно определить опорный Finishgame.")
            patch={"kind":"missing_finishgame","target":a,"actor":actor,
                   "reason":"Владелец подтвердил относительное место при отсутствующем Finishgame.",
                   "fields":{"source_ids":[e.source_id for e in session],"anchor":b,"events_hash":p["source_events_hash"],
                             "anchor_finish_id":anchors[0].source_id,"mode":mode}}
            adjusted,notes=apply_corrections(events,[patch],old.start,old.end)
            candidate=calculate(adjusted,old.rules,old.start,old.end,snapshot["roster"],
                source_issues=[Issue(**x) for x in snapshot.get("source_issues",[])]+notes,
                corrections=[*p.get("corrections",[]),patch])
            order=[x.card for x in old.players if x.place is not None]
            order.insert(order.index(b)+(mode=="rank_after"),a)
            assert_same_outcome(old,candidate,list(reversed(order)))
            return old,candidate,[patch]
    if not old.ready or any(not card(x.card) or x.finish is None for x in old.players):
        raise FinishOrderError("Сначала нужно разрешить блокирующие вопросы и подтвердить всех участников.")
    if old.rules.bank_base is None or old.rules.prize_places is None:
        raise FinishOrderError("Не подтверждены независимые параметры банка и призовых мест.")
    a,b=identity_choices(old,users,moved,anchor,mode,natural=natural)
    if a==b:
        raise FinishOrderError("Это один и тот же игрок.")
    ordered=sorted(old.players,key=lambda player:stamp(player.finish))
    slots=[stamp(x.finish) for x in ordered]
    if len(slots)!=len(set(slots)):
        raise FinishOrderError("Есть неоднозначные времена вылета; сначала уточни их порядок.")
    before=[x.card for x in ordered]
    if mode=="rank_swap":
        if abs(before.index(a)-before.index(b))!=1:
            raise FinishOrderError("Игроки не соседние. Если нужно переместить первого сразу ниже второго с пересчётом промежуточных мест, используй /jc_rank_order вместо /jc_rank_swap.")
        after=list(before)
        ia,ib=before.index(a),before.index(b)
        if ia>ib:
            after[ia],after[ib]=after[ib],after[ia]
    else:
        after=[x for x in before if x!=a]
        after.insert(after.index(b)+(1 if mode=="finish_after" else 0),a)
    if before==after:
        raise FinishOrderError("В исходном расчёте игрок уже занимает указанный порядок.")
    lookup={x.card:x for x in ordered}
    ids=set()
    patches=[]
    for identity,new_time in zip(after,slots):
        player=lookup[identity]
        rows=[e for e in _session_events(events,identity,old.start,old.end) if classify(e.dish)[0]==FINISH]
        if (len(rows)!=1 or Decimal(str(rows[0].quantity))!=1 or not rows[0].source_id
                or stamp(rows[0].time)!=stamp(player.finish)
                or sum(e.source_id==rows[0].source_id for e in events)!=1
                or rows[0].source_id in ids):
            raise FinishOrderError("Не удалось однозначно привязать Finishgame к исходной строке.")
        ids.add(rows[0].source_id)
        if stamp(player.finish)!=new_time:
            patches.append({"kind":"event","target":rows[0].source_id,"fields":{"time":new_time.isoformat()},
                            "actor":actor,"reason":"Владелец подтвердил относительный порядок вылета; использован расчётный слот Finishgame, не фактическое время iiko."})
    adjusted,notes=apply_corrections(events,patches,old.start,old.end)
    candidate=calculate(adjusted,old.rules,old.start,old.end,snapshot["roster"],
                        source_issues=[Issue(**x) for x in snapshot.get("source_issues",[])]+notes)
    assert_same_outcome(old,candidate,after)
    return old,candidate,patches


def verify_non_game_additions(old,snapshot,report,events,cards,issues):
    """Allow a new draft only if the uncorrected game is completely unchanged."""
    from dataclasses import replace
    def indexed(rows):
        by_id={r["source_id"]:r for r in rows}
        if len(by_id)!=len(rows) or not all(isinstance(s,str) and s for s in by_id):
            raise FinishOrderError("Неоднозначные идентификаторы строк iiko.")
        return by_id
    before=indexed(snapshot["source"]["items"])
    current=indexed(report["items"])
    prior=indexed(snapshot["events"])
    fresh=indexed([asdict(e) for e in events])
    extra=current.keys()-before.keys()
    if (not extra or snapshot.get("corrections") or set(prior)!=set(before) or set(fresh)!=set(current)
            or any(current.get(k)!=row for k,row in before.items())
            or any(digest(fresh.get(k))!=digest(row) for k,row in prior.items())
            or any(classify(current[k]["dish"])[0] or classify(fresh[k]["dish"])[0] for k in extra)):
        raise FinishOrderError("Исходные строки или игровые позиции изменились. Нужен новый расчёт.")
    check=calculate(events,old.rules,old.start,old.end,cards,source_issues=issues)
    if replace(check,source_hash=old.source_hash)!=old:
        raise FinishOrderError("Изменились состав, замечания или результат исходного расчёта.")
    return len(extra)


def assert_same_outcome(old,new,chronological):
    previous={p.card:p for p in old.players}
    missing=[p for p in old.players if p.place is None and p.finish is None]
    logical=bool(missing) and len(missing)==1 and any(
        x.code=="manual_missing_finishgame" and x.subject==missing[0].card and not x.blocking
        for x in new.issues)
    expected_bank=old.bank+100*int(sum(missing[0].quantities)) if logical else old.bank
    if (not new.ready or expected_bank!=new.bank or (logical and old.source_hash!=new.source_hash)
            or set(previous)!={x.card for x in new.players}
            or list(reversed(chronological))!=[x.card for x in new.players]
            or (logical and any(x.finish!=previous[x.card].finish for x in new.players))):
        raise FinishOrderError("Нарушена ожидаемая последовательность, банк или исходное время.")
    for player in new.players:
        base=previous[player.card]
        if (player.quantities,player.bounty,player.ko,player.kills)!=(base.quantities,base.bounty,base.ko,base.kills):
            raise FinishOrderError("Изменились игровые позиции или килы.")


def verify_previous_receipt(archive,p):
    from .engine import import_rows
    old,snapshot=archive.load(p["artifact"])
    wire=p["write_wire"]
    receipt=p["write_receipt"]
    preview=p["preview"]
    if (archive.file_hash(p["artifact"])!=p["file_hash"] or old.fingerprint()!=p["artifact"]
            or str(old.rules.tournament_id)!=str(p["tid"]) or snapshot.get("preview")!=preview
            or wire.get("file_hash")!=p["file_hash"] or wire.get("calculation_hash")!=p["artifact"]
            or wire.get("preview_hash")!=preview.get("preview_hash")
            or wire.get("rows")!=list(import_rows(old)) or not wire.get("idempotency_key")
            or receipt.get("revision")!=wire["idempotency_key"] or receipt.get("staging") is not False
            or receipt.get("tournament_id")!=p["tid"] or receipt.get("rows")!=len(preview["rows"])):
        raise FinishOrderError("Предыдущая квитанция не связана с исходным Excel.")


def verify_preview_result(preview,result,users):
    wanted={x.card:x for x in result.importable_players}
    identity={}
    for user in users:
        key=card(user.get("phone"))
        if user.get("is_active") is True and key in wanted:
            uid=user["id"]
            if key in identity or uid in identity.values():
                raise FinishOrderError("Неоднозначный профиль участника.")
            identity[key]=uid
    rows={x["user_id"]:x for x in preview["rows"]}
    if set(identity)!=set(wanted) or set(rows)!=set(identity.values()) or len(rows)!=len(preview["rows"]):
        raise FinishOrderError("Состав предварительного импорта не совпадает с расчётом.")
    for key,player in wanted.items():
        row=rows[identity[key]]
        if (Decimal(str(row["points"]))!=player.rating
                or Decimal(str(row["knockouts"]))!=player.kills
                or row.get("place")!=player.place):
            raise FinishOrderError("Место, очки или килы предварительного импорта не совпадают с расчётом.")


def verify_publication(read,tid,expected):
    """Fail closed if published tournament rows no longer match the reviewed baseline."""
    if not isinstance(expected,list) or not expected:
        raise FinishOrderError("Нет проверенного снимка предыдущей публикации.")
    actual=list(read.pages(f"/tournaments/{tid}/participants/"))
    by_id={x["user_id"]:x for x in actual}
    wanted={x["user_id"]:x for x in expected}
    if len(by_id)!=len(actual) or len(wanted)!=len(expected):
        raise FinishOrderError("Неоднозначные строки опубликованного рейтинга.")
    for uid,row in wanted.items():
        current=by_id.get(uid)
        if (not current or current.get("rankings_calculated") is not True
                or Decimal(str(current["points"]))!=Decimal(str(row["points"]))
                or Decimal(str(current["knockouts"]))!=Decimal(str(row["knockouts"]))
                or ("place" in row and current.get("place")!=row["place"])):
            raise FinishOrderError("Опубликованный рейтинг изменился; сначала нужна сверка.")
    if any(x.get("rankings_calculated") is not False for uid,x in by_id.items() if uid not in wanted):
        raise FinishOrderError("Найдены другие опубликованные или неизвестные результаты.")


def verify_initial_preview(preview):
    """First publication: prove the exact full delta and cumulative baseline."""
    if not isinstance(preview,dict) or not preview.get("preview_hash"):
        raise FinishOrderError("Нет проверенного предварительного импорта.")
    try:
        rows,delta,totals=preview["rows"],preview["delta"],preview["prior_user_totals"]
        wanted={x["user_id"]:x for x in rows}
        changes={x["user_id"]:x for x in delta}
        prior={x["user_id"]:x for x in totals}
        if (not wanted or len(wanted)!=len(rows) or len(changes)!=len(delta)
                or len(prior)!=len(totals) or not set(wanted)<=set(changes) or set(changes)!=set(prior)
                or any(type(uid) is not int or uid<=0 for uid in prior)):
            raise ValueError
        for uid,row in wanted.items():
            expected=(Decimal(str(row["points"])),Decimal(str(row["knockouts"])))
            actual=changes.get(uid,{"points_delta":0,"knockouts_delta":0})
            if (Decimal(str(actual["points_delta"])),Decimal(str(actual["knockouts_delta"])))!=expected:
                raise ValueError
        if any(Decimal(str(x["points_delta"])) or Decimal(str(x["knockouts_delta"]))
               for uid,x in changes.items() if uid not in wanted):
            raise ValueError
        for uid in set(wanted)|set(changes):
            x=prior[uid]
            if (not Decimal(str(x["rating"])).is_finite() or not Decimal(str(x["knockouts"])).is_finite()
                    or "rating_initial" not in x or "knockouts_initial" not in x):
                raise ValueError
    except (ValueError,TypeError,KeyError,ArithmeticError):
        raise FinishOrderError("Не подтверждены точные начисления и исходные общие очки.") from None


def verify_initial_totals(read,preview):
    verify_initial_preview(preview)
    prior={x["user_id"]:x for x in preview["prior_user_totals"]}
    changes={x["user_id"]:x for x in preview["delta"]}
    affected={x["user_id"] for x in preview["rows"]}|set(changes)
    for uid in sorted(affected):
        before=prior[uid]
        change=changes.get(uid,{"points_delta":0,"knockouts_delta":0})
        actual=read.get(f"/users/{uid}/")["item"]
        if (actual.get("id")!=uid or Decimal(str(actual["points"]))!=Decimal(str(before["rating"]))+Decimal(str(change["points_delta"]))
                or Decimal(str(actual["knockouts"]))!=Decimal(str(before["knockouts"]))+Decimal(str(change["knockouts_delta"]))
                or actual.get("rating_initial")!=before["rating_initial"]
                or actual.get("knockouts_initial")!=before["knockouts_initial"]):
            raise FinishOrderError("Общий рейтинг после записи не совпал с утверждённым изменением.")


def verify_replacement_preview(preview,baseline):
    """Existing Mini App preview must represent only the expected rating delta.

    No registration creation/removal, no knockout delta and no unrelated point
    changes are authorized by an elimination-order correction.
    """
    if not isinstance(preview,dict) or not preview.get("preview_hash"):
        raise FinishOrderError("Нет проверенного предварительного импорта.")
    old={x["user_id"]:x for x in baseline}
    rows=preview["rows"]
    new={x["user_id"]:x for x in rows}
    if set(old)!=set(new) or len(new)!=len(rows) or len(old)!=len(baseline):
        raise FinishOrderError("Изменился состав импорта.")
    delta=preview["delta"]
    changes={x["user_id"]:x for x in delta}
    if len(changes)!=len(delta):
        raise FinishOrderError("Неоднозначные изменения импорта.")
    for uid,row in new.items():
        before=old[uid]
        expected=Decimal(str(row["points"]))-Decimal(str(before["points"]))
        if Decimal(str(row["knockouts"]))!=Decimal(str(before["knockouts"])):
            raise FinishOrderError("Изменилось количество килов.")
        if expected and uid not in changes:
            raise FinishOrderError("Нет изменения очков в предварительном импорте.")
        change=changes.get(uid)
        if change and (Decimal(str(change["points_delta"]))!=expected or Decimal(str(change["knockouts_delta"]))!=0):
            raise FinishOrderError("Предварительный импорт не совпадает с разницей рейтинга.")
    if any(Decimal(str(x["points_delta"]))!=0 or Decimal(str(x["knockouts_delta"]))!=0
           for uid,x in changes.items() if uid not in old):
        raise FinishOrderError("Есть изменения посторонних участников.")
    totals=preview.get("prior_user_totals")
    if not isinstance(totals,list):
        raise FinishOrderError("Нет снимка общих очков до корректировки.")
    prior={x["user_id"]:x for x in totals}
    if len(prior)!=len(totals) or not set(changes)<=set(prior):
        raise FinishOrderError("Не подтверждены общие очки всех затронутых игроков.")
    for uid in changes:
        x=prior[uid]
        if (not Decimal(str(x["rating"])).is_finite() or not Decimal(str(x["knockouts"])).is_finite()
                or "rating_initial" not in x or "knockouts_initial" not in x):
            raise FinishOrderError("Некорректный снимок общих очков.")


def summarize(old,new):
    from ..owner_report_context import clean
    previous={p.card:p for p in old.players}
    lines=[("Отсутствующий Finishgame: подтверждённое расчётное место, без нового события или времени iiko. "
            f"Банк {old.bank} → {new.bank}; игровые позиции и килы сохранены.")
           if any(x.code=="manual_missing_finishgame" and not x.blocking for x in new.issues)
           else "Порядок вылета исправлен локально. Время в расчёте — слоты порядка, не новое время iiko. Банк и килы сохранены."]
    for p in new.players:
        before=previous[p.card]
        if (before.place,before.rating)==(p.place,p.rating):
            continue
        name=clean(" ".join((p.name or "Участник").split()),60)
        line=f"{name}: место {before.place or '—'} → {p.place}; очки {before.rating} → {p.rating} ({p.rating-before.rating:+d})."
        if sum(len(x)+1 for x in lines)+len(line)>1500:
            lines.append("Остальные изменения — в Excel и предварительном импорте.")
            break
        lines.append(line)
    return "\n".join(lines)
