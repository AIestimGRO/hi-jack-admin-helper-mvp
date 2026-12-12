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


def resolve_player(result, users, selector):
    key=norm(selector)
    if not key:
        raise ValueError("Укажи точное имя или никнейм из отчёта.")
    candidates={p.card for p in result.players if card(p.card) and norm(p.name)==key}
    players={p.card for p in result.players if card(p.card)}
    for user in users:
        identity=card(user.get("phone"))
        if identity in players and user.get("is_active") is True and key in {
            norm(user.get("nickname") or ""),norm(user.get("username") or "")
        }:
            candidates.add(identity)
    if len(candidates)!=1:
        raise ValueError("Имя отсутствует или неоднозначно; используй точный никнейм участника.")
    return next(iter(candidates))


def propose(archive,p,users,moved,anchor,actor):
    """Verify immutable report, then move one player immediately after another."""
    artifact=p["artifact"]
    if archive.file_hash(artifact)!=p["file_hash"]:
        raise ValueError("Изменился исходный Excel.")
    old,snapshot=archive.load(artifact)
    if (old.fingerprint()!=artifact or str(old.rules.tournament_id)!=str(p["tid"])
            or snapshot.get("corrections",[])!=p.get("corrections",[])):
        raise ValueError("Изменилась версия расчёта.")
    events=snapshot_events(snapshot)
    if digest([asdict(e) for e in events])!=p.get("source_events_hash"):
        raise ValueError("Изменились исходные события.")
    if not old.ready or any(not card(x.card) or x.finish is None for x in old.players):
        raise ValueError("Сначала нужно разрешить блокирующие вопросы и подтвердить всех участников.")
    if old.rules.bank_base is None or old.rules.prize_places is None:
        raise ValueError("Не подтверждены независимые параметры банка и призовых мест.")
    a=resolve_player(old,users,moved)
    b=resolve_player(old,users,anchor)
    if a==b:
        raise ValueError("Это один и тот же игрок.")
    ordered=sorted(old.players,key=lambda player:stamp(player.finish))
    slots=[stamp(x.finish) for x in ordered]
    if len(slots)!=len(set(slots)):
        raise ValueError("Есть неоднозначные времена вылета; сначала уточни их порядок.")
    before=[x.card for x in ordered]
    after=[x for x in before if x!=a]
    after.insert(after.index(b)+1,a)
    if before==after:
        raise ValueError("В исходном расчёте игрок уже вылетел сразу после указанного участника.")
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
            raise ValueError("Не удалось однозначно привязать Finishgame к исходной строке.")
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
        raise ValueError("Нарушена ожидаемая последовательность или банк.")
    previous={p.card:p for p in old.players}
    for player in new.players:
        base=previous[player.card]
        if (player.quantities,player.bounty,player.ko,player.kills)!=(base.quantities,base.bounty,base.ko,base.kills):
            raise ValueError("Изменились игровые позиции или килы.")


def verify_publication(read,tid,expected):
    """Fail closed if published tournament rows no longer match the reviewed baseline."""
    if not isinstance(expected,list) or not expected:
        raise ValueError("Нет проверенного снимка предыдущей публикации.")
    actual=list(read.pages(f"/tournaments/{tid}/participants/"))
    by_id={x["user_id"]:x for x in actual}
    wanted={x["user_id"]:x for x in expected}
    if len(by_id)!=len(actual) or len(wanted)!=len(expected):
        raise ValueError("Неоднозначные строки опубликованного рейтинга.")
    for uid,row in wanted.items():
        current=by_id.get(uid)
        if (not current or current.get("rankings_calculated") is not True
                or Decimal(str(current["points"]))!=Decimal(str(row["points"]))
                or Decimal(str(current["knockouts"]))!=Decimal(str(row["knockouts"]))
                or ("place" in row and current.get("place")!=row["place"])):
            raise ValueError("Опубликованный рейтинг изменился; сначала нужна сверка.")
    if any(x.get("rankings_calculated") is not False for uid,x in by_id.items() if uid not in wanted):
        raise ValueError("Найдены другие опубликованные или неизвестные результаты.")


def summarize(old,new):
    previous={p.card:p for p in old.players}
    lines=["Порядок вылета исправлен локально. Время в расчёте — слоты порядка, не новое время iiko. Банк и килы сохранены."]
    for p in new.players:
        before=previous[p.card]
        if (before.place,before.rating)==(p.place,p.rating):
            continue
        name=" ".join((p.name or "Участник").split())[:60]
        line=f"{name}: место {before.place} → {p.place}; очки {before.rating} → {p.rating} ({p.rating-before.rating:+d})."
        if sum(len(x)+1 for x in lines)+len(line)>1500:
            lines.append("Остальные изменения — в Excel и предварительном импорте.")
            break
        lines.append(line)
    return "\n".join(lines)
