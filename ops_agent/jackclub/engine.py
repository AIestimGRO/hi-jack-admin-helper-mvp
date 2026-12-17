"""Pure, read-only JACK CLUB rating and schedule rules. No network or DB writes."""
from dataclasses import dataclass, asdict, replace
from datetime import datetime
from decimal import Decimal as D, ROUND_CEILING
from collections import defaultdict, Counter
from hashlib import sha256
import json
import re
from zoneinfo import ZoneInfo

MSK = ZoneInfo('Europe/Moscow')
GRID = {2: tuple(map(D, ('30','20','15','8','7','6','5','4','3','2'))),
        3: tuple(map(D, ('25','16','12','9','8','7','6','5.25','4.25','2','1.5','1.75','1','1.25','0')))}
ENTRY = ('энтри','фриэнтри','реэнтри','фриреэнтри','адон','фриадон')
COLORS = ('грин','блю','ред','голд')
VALUES = tuple(map(D, (25,50,100,50)))
FINISH = 'финишгейм'
PHONE = re.compile(r'(?<!\d)(?:\+?[78][\s().-]*)?\d{3}[\s().-]*\d{3}[\s().-]*\d{2}[\s().-]*\d{2}(?!\d)')

def card(value):
    s = str(value or '').strip()
    if not re.fullmatch(r'\+?[\d\s().-]+',s): return None
    n = re.sub(r'\D','',s)
    if len(n)==11 and n[0] in '78': n=n[1:]
    return n if len(n)==10 else None

def norm(value): return ' '.join(str(value).casefold().replace('ё','е').replace(',','.').split())
def ceil(n): return int(n.to_integral_value(rounding=ROUND_CEILING))
def stamp(dt):
    if not isinstance(dt,datetime) or dt.tzinfo is None or dt.utcoffset() is None: raise ValueError('timezone-aware timestamp required')
    return dt.astimezone(MSK)
def digest(obj):
    return sha256(json.dumps(obj,default=str,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def classify(dish):
    n=norm(dish)
    if n in ENTRY or n==FINISH: return n,D(1)
    if n in ('ко','ko'): return 'ко',D(1)
    m=re.fullmatch(r'баунти\s*(грин|блю|ред|голд)\s*(1|0\.5)',n)
    return (m[1],D(m[2])) if m else (None,D(0))

@dataclass(frozen=True)
class Rules:
    tournament_id: str
    title: str
    description: str
    version: str
    evidence: str  # approved message / rules reference
    tables: int  # 2 = at most two, 3 = more than two; NOT player count
    tables_confirmed_by: int
    knockout_mode: str # bounty or ko, explicitly selected from approved description
    bounty_multiplier: int=1
    rating_multiplier: D=D('1')
    bank_base: int|None=None
    prize_places: int|None=None
    def __post_init__(self):
        if not all((self.tournament_id,self.title,self.description,self.version,self.evidence)): raise ValueError('approved rules required')
        if self.tables not in (2,3) or type(self.tables_confirmed_by) is not int or self.tables_confirmed_by<=0: raise ValueError('table class must be confirmed')
        if (self.bank_base is None)!=(self.prize_places is None) or (self.bank_base is not None and (type(self.bank_base) is not int or self.bank_base not in (5000,10000) or type(self.prize_places) is not int or self.prize_places not in (10,15))): raise ValueError('explicit independent bank and prize grid required')
        if (self.knockout_mode not in ('bounty','ko') or type(self.bounty_multiplier) is not int
                or self.bounty_multiplier not in ((0,1,2) if self.knockout_mode=='ko' else (1,2))
                or self.rating_multiplier not in (D(1),D('1.2'))): raise ValueError('unsupported mechanic; clarify with owner')

@dataclass(frozen=True)
class Event:
    order: str # stable order ID or composite source key, not reused check number alone
    dish: str
    time: datetime
    quantity: D
    card: str=''
    name: str=''
    comment: str=''
    source_id: str='' # unique row identity if supplied

@dataclass(frozen=True)
class Issue:
    code: str
    subject: str
    detail: str
    blocking: bool=True

@dataclass(frozen=True)
class Player:
    card: str
    name: str
    finish: datetime|None
    place: int|None
    quantities: tuple
    bounty: tuple
    ko: D
    share: D
    place_points: D
    total: D
    rating: int
    kills_raw: D
    kills: int

@dataclass(frozen=True)
class Result:
    rules: Rules
    start: datetime
    end: datetime
    source_hash: str
    bank: int
    players: tuple
    issues: tuple
    point_changes: tuple = ()
    def fingerprint(self):
        value=asdict(self)
        if not self.point_changes:
            value.pop("point_changes")
        # Historical archive hashes must remain reproducible after upgrading.
        if self.rules.bank_base is None:
            value["rules"].pop("bank_base")
            value["rules"].pop("prize_places")
        return digest(value)
    @property
    def ready(self):
        """True only when every blocking source/identity issue has been resolved."""
        return any(card(p.card) for p in self.players) and not any(i.blocking for i in self.issues)

    @property
    def importable_players(self):
        """Registered participants only; unknown profiles remain in the calculation, never in the write."""
        absent={i.subject for i in self.issues if i.blocking and i.code=="unknown_player"}
        return tuple(p for p in self.players if card(p.card) and p.card not in absent)

    @property
    def publication_blockers(self):
        # Identity gaps are safe to omit from the API payload because their
        # events still participate in the bank and places. All other blocking
        # issues remain a hard stop, even after the owner asks to publish.
        tolerated={"unknown_player"}
        return tuple(i for i in self.issues if i.blocking and i.code not in tolerated)

    @property
    def publication_ready(self):
        """Allow an explicitly owner-approved partial upload for identity-only gaps."""
        return bool(self.importable_players) and not self.publication_blockers

    @property
    def omitted_players(self):
        imported={p.card for p in self.importable_players}
        return tuple(p for p in self.players if p.card not in imported)


def calculate(events, rules, start, end, registered_cards=None, *, source_issues=(), corrections=()):
    """Produce a provisional calculation; unknown Mini App profiles may be omitted from an owner-approved partial upload.
    registered_cards: authoritative normalized Mini App card list; None blocks publish.
    All event rows must already be scoped to the correct club and tournament.
    """
    start,end=stamp(start),stamp(end)
    if end<=start: raise ValueError('invalid tournament interval')
    issues=list(source_issues); groups=defaultdict(list); excluded=Counter(); seen=set(); raw=list(events)
    def issue(code,subject,detail,blocking=True): issues.append(Issue(code,str(subject),detail,blocking))
    for e in raw:
        t=stamp(e.time)
        if not start<=t<end:
            if classify(e.dish)[0]:
                excluded[(e.order or 'unknown', t.date().isoformat(), 'before' if t<start else 'after')]+=1
            continue
        if e.source_id:
            if e.source_id in seen: issue('duplicate_source',e.order,'Duplicate source row'); continue
            seen.add(e.source_id)
        if not e.order: issue('missing_order','source','Missing order identity'); continue
        groups[e.order].append(replace(e,time=t))
    for (order,day,direction),count in sorted(excluded.items()):
        if direction=='before':
            issue('prior_period_excluded',order,f'Excluded {count} gaming rows dated {day}, before tournament interval; possible late account closure',False)
            if order in groups and any(classify(e.dish)[0] for e in groups[order]):
                issue('mixed_period_order',order,'Order key appears in earlier and current gaming events; verify stable order identity and current rows')
        else:
            issue('after_period_excluded',order,f'{count} gaming rows dated {day} after interval; verify end boundary')
    by_card=defaultdict(list); names={}; recognized=0
    approved_unlinked={i.subject for i in issues if i.code=='unlinked_participant' and not i.blocking}
    known={card(c) for c in registered_cards} if registered_cards is not None else set()
    observed_identities=defaultdict(set)
    unlinked_identities={}
    for order,rows in sorted(groups.items()):
        game=[e for e in rows if classify(e.dish)[0]]
        if not game:
            if any(norm(e.dish).startswith(('баунти','фриэнтри','фриреэнтри','фриадон','финишгейм')) for e in rows): issue('unknown_game_position',order,'Unrecognized gaming position')
            continue
        recognized+=len(game)
        if any(norm(e.dish).startswith(('баунти','фриэнтри','фриреэнтри','фриадон','финишгейм')) and classify(e.dish)[0] is None for e in rows): issue('unknown_game_position',order,'Unrecognized gaming position')
        explicit={card(e.card) for e in rows if str(e.card or '').strip()}
        comments={card(m.group()) for e in rows for m in PHONE.finditer(e.comment or '')}
        comments.discard(None)
        if None in explicit or len(explicit)>1 or len(comments)>1 or (explicit and comments and explicit!=comments):
            issue('identity_conflict',order,'Conflicting or invalid card / comment'); continue
        identity=next(iter(explicit or comments),None)
        if identity:
            observed_identities[identity].add(order)
        if order in approved_unlinked:
            if identity in known:
                issue('unlinked_now_registered',order,'Player is now registered; recalculate with verified identity'); continue
            if identity:
                unlinked_identities[order]=identity
            identity='unlinked:'+order
            name='Игрок без профиля'
        elif identity is None:
            issue('missing_card',order,'No valid card or phone in order comments'); continue
        elif not explicit:
            extracted=[PHONE.sub('',e.comment or '').strip(' ,;:-') for e in rows if PHONE.search(e.comment or '')]
            name=next((x for x in extracted if re.search(r'[A-Za-zА-Яа-яЁё]',x)), '')
            issue('restored_card',identity,'Card restored from order '+order,False)
            if not name: issue('missing_name',identity,'No name in recovery comment',False)
        else: name=next((e.name for e in rows if e.name),'')
        if name: names.setdefault(identity,name)
        for e in game:
            kind,factor=classify(e.dish)
            try: q=D(str(e.quantity))
            except ArithmeticError: issue('invalid_quantity',identity,'Invalid quantity'); continue
            if not q.is_finite() or q<=0 or q>100000 or q!=q.to_integral_value(): issue('invalid_quantity',identity,'Non-positive or non-integer quantity'); continue
            by_card[identity].append((kind,q*factor,e.time))
    for order,identity in unlinked_identities.items():
        if len(observed_identities[identity])!=1:
            issue('unlinked_multiple_orders',order,'Unlinked player appears in multiple orders; resolve the single session first')
    if not {'unlinked:'+o for o in approved_unlinked}<=set(by_card): issue('unlinked_source_changed','source','Approved unlinked game order absent or invalid')
    if not recognized: issue('empty_report','source','No gaming events in interval')
    if registered_cards is None: issue('unverified_roster','source','Mini App roster not verified')
    else:
        for c in sorted(by_card):
            if not c.startswith('unlinked:') and c not in known: issue('unknown_player',c,'Player absent in Mini App')
    manual_ko={}
    for patch in corrections:
        if patch.get("kind")!="set_knockouts":
            continue
        from .corrections import validated_knockouts
        target=patch["target"]
        if (rules.knockout_mode!="ko" or target not in known or target not in by_card or target in manual_ko
                or not any(i.code=="manual_knockouts" and i.subject==target and not i.blocking
                           and i.detail.endswith(digest(patch)) for i in issues)):
            raise ValueError("unverified KO correction")
        manual_ko[target]=D(validated_knockouts(raw,patch,start,end))
    finish={}; quantities={}; bounties={}; kos={}
    for c,rows in by_card.items():
        counts=defaultdict(lambda:D(0))
        for kind,q,t in rows: counts[kind]+=q
        quantities[c]=tuple(counts[k] for k in ENTRY); bounties[c]=tuple(counts[k] for k in COLORS); kos[c]=manual_ko.get(c,counts['ко'])
        times=[t for k,q,t in rows if k==FINISH]
        if counts['энтри']+counts['фриэнтри']!=1: issue('entry_count',c,'Expected one primary Entry / Free Entry')
        if counts[FINISH]!=1: issue('finish_count',c,'Expected one Finishgame')
        if times: finish[c]=max(times)
        if rules.knockout_mode=='ko' and not kos[c] and sum(bounties[c][:3])>0: issue('missing_ko',c,'Bounty present but KO absent; verify')
        if rules.knockout_mode=='bounty' and counts['ко']: issue('unexpected_ko',c,'KO in bounty-count format; verify')
    if rules.knockout_mode=='ko' and not any(kos.values()): issue('no_ko','tournament','No KO events; verify format or accounting')
    ties=Counter(finish.values())
    for c,t in finish.items():
        if ties[t]>1: issue('finish_tie',c,'Equal finish time; confirm order')
    ranking=sorted(finish,key=lambda c:(finish[c],c),reverse=True)
    if not ranking: issue('no_finish','tournament','No ranked players')
    # Logical placement is intentionally independent of real finish timestamps.
    # Preserve the absent Player.finish and the original source hash.
    if any(p.get("kind")=="missing_finishgame" for p in corrections):
        from .corrections import missing_finish_slot
        target,anchor,mode=missing_finish_slot(raw,corrections,start,end)
        blockers=[i for i in issues if i.blocking]
        patch=next(p for p in corrections if p.get("kind")=="missing_finishgame")
        if (len(blockers)!=1 or blockers[0].code!="finish_count" or blockers[0].subject!=target
                or target not in known or anchor not in known or target in finish or anchor not in finish
                or not any(i.code=="manual_missing_finishgame" and i.subject==target
                    and not i.blocking and i.detail.endswith(digest(patch)) for i in issues)):
            raise ValueError("missing Finishgame overlay cannot resolve other blockers")
        issues.remove(blockers[0])
        ranking.insert(ranking.index(anchor)+(mode=="rank_after"),target)
    # Match the VBA bank basis (players with Finishgame); excluded cases block release.
    base=rules.bank_base if rules.bank_base is not None else (5000 if rules.tables==2 else 10000)
    prize_places=rules.prize_places if rules.prize_places is not None else (10 if rules.tables==2 else 15)
    bank=base+100*int(sum(sum(quantities[c]) for c in ranking))
    players=[]; grid=GRID[2 if prize_places==10 else 3]
    for ix,c in enumerate(ranking+sorted(set(by_card)-set(ranking))):
        place=ix+1 if c in ranking else None
        share=grid[place-1] if place and place<=len(grid) else D(0)
        pp=D(50) if prize_places==15 and place==15 else D(bank)*share/100
        bounty=sum(q*v for q,v in zip(bounties[c],VALUES))*rules.bounty_multiplier
        total=(pp+bounty)*rules.rating_multiplier
        kills=kos[c] if rules.knockout_mode=='ko' else sum(bounties[c][:3])
        players.append(Player(c,names.get(c,''),finish.get(c),place,quantities[c],bounties[c],kos[c],share,pp,total,ceil(total),kills,ceil(kills)))
    return Result(rules,start,end,digest([asdict(e) for e in raw]),bank,tuple(players),tuple(issues))


def import_rows(result):
    if not result.publication_ready: raise ValueError('publication blockers or no registered participants')
    # Points and kills are calculated against ALL participants, including those
    # without a Mini App profile. Only registered participants are written.
    partial=bool(result.omitted_players)
    rows=[]
    for p in result.importable_players:
        row={'ИГР Рейт':p.rating,'ИГР Кил':p.kills,'Phone':'7'+p.card}
        if partial:
            row['Место']=p.place
        rows.append(row)
    return tuple(rows)

@dataclass(frozen=True)
class Approval:
    artifact_hash: str
    reviewer: int
    stage: str


def authorized_payload(result, approvals, artem_id, owner_id):
    """Pure approval gate; caller must authenticate Telegram IDs and persist records."""
    if type(artem_id) is not int or type(owner_id) is not int or min(artem_id,owner_id)<=0 or artem_id==owner_id: raise ValueError('distinct authorized reviewers required')
    h=result.fingerprint()
    if tuple(approvals)!=(Approval(h,artem_id,'artem'),Approval(h,owner_id,'owner')): raise ValueError('sequential approvals of exact calculation required')
    return {'tournament_id':result.rules.tournament_id,'idempotency_key':h,'rows':import_rows(result)}
