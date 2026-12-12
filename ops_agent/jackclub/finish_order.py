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
    """Safe, static explanation for an owner-facing validation failure."""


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
    m=re.fullmatch(r"/jc_rank_order(?:@\w+)?\s+([1-9]\d{0,8})\s+([^|\n]{1,100})\|([^|\n]{1,100})",raw,re.I)
    if m:
        return int(m[1]),m[2].strip(),m[3].strip(),"rank_after"
    raw=re.sub(r"^джек[,!: ]+\s*","",raw,flags=re.I)
    raw=raw.rstrip(".!").strip()
    m=re.fullmatch(r"(?:порядок\s+(?:в\s+рейтинге|мест)):\s*([^|\n]{1,100})\|([^|\n]{1,100})",raw,re.I)
    if m:
        return None,m[1].strip(),m[2].strip(),"rank_after"
    # Explicit swap-like requests commonly contain "поменять игроков
    # местами в расчете рейтинга", followed by the desired relative order.
    # Only the verified adjacent swap is allowed for this wording.
    prefix=rf"(?:(?:надо|нужно|необходимо)\s+)?{_ORDER_VERB}(?:\s+(?:двух\s+)?(?:игроков|участников|их|позиции|места))?\s+местами\s+{_ORDER_SCOPE}\s*[,.:—–-]?\s*"
    m=re.fullmatch(prefix+rf'[«"]?({_ORDER_SELECTOR})[»"]?\s+(?:{_ORDER_WORDS}\s+)?(?:сразу\s+)?после\s+[«"]?({_ORDER_SELECTOR})[»"]?',raw,re.I)
    if m:
        return None,m[1].strip(),m[2].strip(),"rank_swap"
    # Scope can precede or follow the actual order statement.
    body=rf'[«"]?({_ORDER_SELECTOR})[»"]?\s+{_ORDER_WORDS}\s+(?:сразу\s+)?после\s+[«"]?({_ORDER_SELECTOR})[»"]?'
    for pattern in (rf"(?:{_ORDER_VERB}\s+(?:порядок\s+)?)?{_ORDER_SCOPE}\s*[,.:—–-]?\s*"+body,
                    body+rf"\s+{_ORDER_SCOPE}",
                    rf"{_ORDER_VERB}\s+[«\"]?({_ORDER_SELECTOR})[»\"]?\s+(?:сразу\s+)?после\s+[«\"]?({_ORDER_SELECTOR})[»\"]?\s+{_ORDER_SCOPE}"):
        m=re.fullmatch(pattern,raw,re.I)
        if m:
            return None,m[1].strip(),m[2].strip(),"rank_after"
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
    if re.match(r"^/jc_(?:finish|rank)_order(?:@\w+)?(?:\s|$)",raw,re.I):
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


def resolve_player(result, users, selector, *, inflection=False):
    key=norm(selector)
    if not key:
        raise FinishOrderError("Укажи точное имя или никнейм из отчёта.")
    def matches(value):
        return norm(value)==key or (inflection and _genitive_alias(value)==key)
    candidates={p.card for p in result.players if card(p.card) and matches(p.name)}
    players={p.card for p in result.players if card(p.card)}
    for user in users:
        identity=card(user.get("phone"))
        if identity in players and user.get("is_active") is True and any(
            matches(value) for value in (user.get("nickname") or "",user.get("username") or "")
        ):
            candidates.add(identity)
    if len(candidates)!=1:
        raise FinishOrderError("Имя отсутствует или неоднозначно; используй точный никнейм участника.")
    return next(iter(candidates))


def propose(archive,p,users,moved,anchor,actor,*,mode="finish_after",natural=False):
    """Verify immutable report and apply the requested relative order."""
    if mode not in {"finish_after","rank_after","rank_swap"}:
        raise FinishOrderError("Не определено направление порядка.")
    artifact=p["artifact"]
    if archive.file_hash(artifact)!=p["file_hash"]:
        raise FinishOrderError("Изменился исходный Excel.")
    old,snapshot=archive.load(artifact)
    if (old.fingerprint()!=artifact or str(old.rules.tournament_id)!=str(p["tid"])
            or snapshot.get("corrections",[])!=p.get("corrections",[])):
        raise FinishOrderError("Изменилась версия расчёта.")
    events=snapshot_events(snapshot)
    if digest([asdict(e) for e in events])!=p.get("source_events_hash"):
        raise FinishOrderError("Изменились исходные события.")
    if not old.ready or any(not card(x.card) or x.finish is None for x in old.players):
        raise FinishOrderError("Сначала нужно разрешить блокирующие вопросы и подтвердить всех участников.")
    if old.rules.bank_base is None or old.rules.prize_places is None:
        raise FinishOrderError("Не подтверждены независимые параметры банка и призовых мест.")
    a=resolve_player(old,users,moved)
    b=resolve_player(old,users,anchor,inflection=natural)
    if a==b:
        raise FinishOrderError("Это один и тот же игрок.")
    ordered=sorted(old.players,key=lambda player:stamp(player.finish))
    slots=[stamp(x.finish) for x in ordered]
    if len(slots)!=len(set(slots)):
        raise FinishOrderError("Есть неоднозначные времена вылета; сначала уточни их порядок.")
    before=[x.card for x in ordered]
    if mode=="rank_swap":
        if abs(before.index(a)-before.index(b))!=1:
            raise FinishOrderError("Игроки не соседние: уточни, нужно ли переместить одного игрока с пересчётом промежуточных мест.")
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


def assert_same_outcome(old,new,chronological):
    if not new.ready or old.bank!=new.bank or list(reversed(chronological))!=[x.card for x in new.players]:
        raise FinishOrderError("Нарушена ожидаемая последовательность или банк.")
    previous={p.card:p for p in old.players}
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
    wanted={x.card:x for x in result.players if card(x.card)}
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
        if Decimal(str(row["points"]))!=player.rating or Decimal(str(row["knockouts"]))!=player.kills:
            raise FinishOrderError("Очки предварительного импорта не совпадают с расчётом.")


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
    lines=["Порядок вылета исправлен локально. Время в расчёте — слоты порядка, не новое время iiko. Банк и килы сохранены."]
    for p in new.players:
        before=previous[p.card]
        if (before.place,before.rating)==(p.place,p.rating):
            continue
        name=clean(" ".join((p.name or "Участник").split()),60)
        line=f"{name}: место {before.place} → {p.place}; очки {before.rating} → {p.rating} ({p.rating-before.rating:+d})."
        if sum(len(x)+1 for x in lines)+len(line)>1500:
            lines.append("Остальные изменения — в Excel и предварительном импорте.")
            break
        lines.append(line)
    return "\n".join(lines)
