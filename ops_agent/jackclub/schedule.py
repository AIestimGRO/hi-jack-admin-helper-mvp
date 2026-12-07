"""Pure schedule preparation; never writes to the Mini App."""
import re
from dataclasses import dataclass, asdict
from datetime import date, datetime, time, timedelta
from .engine import MSK, norm, digest

COPY_FIELDS=('title','location','max_participants','max_waitlist','icon','features','general_rules')
OPTIONAL_COPY_FIELDS=('buy_in','currency','registerable')
@dataclass(frozen=True)
class ScheduleItem:
    day: date
    title: str


def prepare(items, history, aliases=None, *, production=False):
    """History must be a complete, verified snapshot; no fuzzy auto-match."""
    aliases=aliases or {}; output=[]; seen=set()
    now=datetime.now(MSK)
    # INACTIVE can also mean registration closed under the legacy lifecycle.
    # Never use the current game night merely because that flag is set.
    closed_day=now.date() if now.hour>=6 else now.date()-timedelta(days=1)
    for item in items:
        if not isinstance(item.day,date) or isinstance(item.day,datetime) or not item.title.strip(): raise ValueError('invalid schedule item')
        key=aliases.get(norm(item.title),norm(item.title))
        start=datetime.combine(item.day,time(19,0 if item.day.weekday()>=5 else 10),MSK)
        ident=(key,item.day)
        if ident in seen: raise ValueError('duplicate schedule item')
        seen.add(ident)
        candidates=[h for h in history if aliases.get(norm(h['title']),norm(h['title']))==key]
        if any(h['started_at'].astimezone(MSK).date()==item.day for h in candidates):
            output.append({'title':item.title,'started_at':start.isoformat(),'status':'already_exists'}); continue
        def finished(h):
            return (h.get("status")=="INACTIVE"
                    and h["started_at"].astimezone(MSK)<min(start,now)
                    and (h["started_at"].astimezone(MSK).date()<closed_day or h.get("olap_report_completed") is True))
        if production:
            # The live API rejects an older template if another exact-title
            # tournament already exists before the requested date. A fully
            # scheduled future card is a legitimate template; it is not evidence
            # of completed play. Never silently fall back past an ambiguous card.
            prior=[h for h in candidates if h["started_at"].astimezone(MSK)<start]
        else:
            prior=[h for h in candidates if finished(h)]
        if not prior: output.append({'title':item.title,'started_at':start.isoformat(),'status':'needs_information'}); continue
        latest=max(h['started_at'] for h in prior); matches=[h for h in prior if h['started_at']==latest]
        if len(matches)!=1 or any(k not in matches[0] for k in COPY_FIELDS):
            output.append({'title':item.title,'started_at':start.isoformat(),'status':'needs_information'}); continue
        source=matches[0]
        if production and not (finished(source) or (source.get("status")=="IN_QUEUE" and source["started_at"].astimezone(MSK)>now)):
            output.append({'title':item.title,'started_at':start.isoformat(),'status':'needs_information'}); continue
        output.append({'status':'draft','source_id':source['id'],'started_at':start.isoformat(),'fields':{k:source[k] for k in COPY_FIELDS+OPTIONAL_COPY_FIELDS if k in source}})
    return output


def publication_payload(drafts, permission_by, approval_by, approved_hash, allowed_ids):
    if permission_by not in allowed_ids or approval_by not in allowed_ids or approved_hash!=digest(drafts): raise ValueError('explicit permission and exact draft approval required')
    if not drafts or any(d['status']!='draft' for d in drafts): raise ValueError('unresolved schedule items')
    return {'idempotency_key':approved_hash,'drafts':drafts}


def legacy_buy_in(fields):
    """Only a single explicit RUB organisational fee, never arbitrary numbers.
    The price is a proposed override; the owner still approves the preview."""
    if fields.get("currency")!="RUB":return None
    rules=fields.get("general_rules")
    if not isinstance(rules,str):return None
    # Match the entire fee line; ignore stack, blinds, percentages and prizes.
    lines=[line.strip() for line in rules.splitlines() if re.search(r"\bорганизационный\s+сбор\b",line,re.I)]
    if len(lines)!=1:return None
    match=re.fullmatch(r"организационный\s+сбор\s*[:–—-]\s*(\d{1,3}(?:[. \u00a0\u202f]\d{3})+|\d{1,8})\s*(?:р\.?|руб\.?|рублей|₽)\s*\.?",lines[0],re.I)
    if not match:return None
    n=int(re.sub(r"[. \u00a0\u202f]","",match[1]))
    return n if 0<=n<=10000000 else None
