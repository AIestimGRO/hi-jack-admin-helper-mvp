"""Conservative contextual intent classification; no remote model or writes.

Match bounded semantic cues, not arbitrary substring instructions. An ambiguous
match only offers choices. Unknown/compound goals stay with the ordinary planner.
"""
import re
from datetime import datetime,timedelta
from .jackclub.engine import MSK

LABELS={"rating":"Рейтинг и результаты","finance":"Финансовый срез","both":"Рейтинг и финансы"}
ACTIONS={f"intent_{k}":k for k in LABELS}

def normalize(text):
    return " ".join(re.sub(r"[,.!?]+"," ",text.casefold().replace("ё","е")).split())

# Families of inflected words allow everyday phrasing; the full utterance
# must also have a recognized purpose and temporal reference.
YESTERDAY=re.compile(r"\b(?:вчера|вчерашн\w*)\b")
EVENT=re.compile(r"\b(?:турнир\w*|вечер\w*|игр[аыуеой]|отыграл\w*)\b")
RATING=re.compile(r"\b(?:рейтинг\w*|результат\w*|итогов\w*|места|победител\w*)\b")
FINANCE=re.compile(r"\b(?:выручк\w*|себестоимост\w*|прибыл\w*|финанс\w*|деньг\w*|заработал\w*|марж\w*)\b")
REVIEW=re.compile(r"\b(?:заверш\w*|получил\w*|принес\w*|посмотр\w*|покаж\w*|подвед\w*|разбер\w*|провер\w*|рассчита\w*|посчита\w*|законч\w*|прош[еёл]\w*|отыграл\w*|сыграл\w*|итог\w*|результат\w*|отчет\w*|сколько|что|как)\b")
BLOCK=re.compile(r"\b(?:не|кроме|без|если|вместо|или|сравни\w*|исправ\w*|удал\w*|отмен\w*|пересчита\w*|загрузи\w*|опубликуй\w*|создай\w*|напиши\w*|почему|объясни\w*|позавчера|сегодня|завтра|недел\w*|месяц\w*|закуп\w*|склад\w*|задач\w*|сотрудник\w*|поставщик\w*|дилер\w*)\b")
# Unrecognized words can convey additional requirements; avoid dropping them.
ALLOWED=re.compile(r"(?:джек|ну|давай|давайте|пожалуйста|а|и|по|о|об|за|на|у|нас|мы|нам|мне|в|с|к|чем|чего|что|как|какие|какой|какая|каковы|сколько|все|всё|полный|полностью|оба|обе|вчера|вчерашн\w*|турнир\w*|вечер\w*|игр\w*|отыграл\w*|сыграл\w*|рейтинг\w*|результат\w*|итог\w*|места|победител\w*|выручк\w*|себестоимост\w*|прибыл\w*|финанс\w*|деньг\w*|заработал\w*|марж\w*|заверш\w*|принес\w*|посмотр\w*|покаж\w*|подвед\w*|разбер\w*|провер\w*|рассчита\w*|посчита\w*|законч\w*|прош\w*|отчет\w*|было|был|составил\w*|получил\w*|вышло|вышел|дела|обстановк\w*)")

def classify(text,now=None):
    if not isinstance(text,str) or not 1<=len(text)<=280 or any(c in text for c in ('\n',';','"','«','»',':','/')):return None
    x=normalize(text)
    if BLOCK.search(x) or not YESTERDAY.search(x) or not REVIEW.search(x):return None
    if not ("?" in text or re.search(r"\b(?:давай|давайте|посмотрим|посмотри|покажи|подведи|разберись|разберемся|проверь|рассчитай|посчитай|что|как|сколько|чем|какие)\b",x)):return None
    if not all(ALLOWED.fullmatch(w) for w in x.split()):return None
    r,f=bool(RATING.search(x)),bool(FINANCE.search(x))
    if not (EVENT.search(x) or r or f):return None
    both=bool(re.search(r"\b(?:полный отчет|оба)\b",x))
    mode="both" if (r and f) or both else "rating" if r else "finance" if f else "ask"
    # "покажи" means inspect; only explicit calculation verbs or selection
    # of the rating option may lead to a separate proposal to start rating.
    calc=bool(re.search(r"\b(?:посчита\w*|рассчита\w*)\b",x) and r)
    return {"day":((now or datetime.now(MSK)).astimezone(MSK).date()-timedelta(days=1)).isoformat(),
            "mode":mode,"allow_prepare":calc,"intent":"yesterday_tournament_review"}

def choice(text):
    x=re.sub(r"^а\s+","",normalize(text))
    if re.fullmatch(r"(?:давай |только )?(?:рейтинг(?: и результаты)?|результаты(?: и рейтинг)?)",x):return "rating"
    if re.fullmatch(r"(?:давай |только )?(?:финансы|финансовый срез|выручка|по деньгам|экономика)",x):return "finance"
    if re.fullmatch(r"(?:давай )?(?:оба|оба варианта|все|и то и то|полный отчет|рейтинг и финансы|финансы и рейтинг)",x):return "both"
    return None

def continuation(text,prior):
    if not isinstance(prior,dict) or prior.get("kind")!="review":return None
    mode=choice(text)
    if not mode:return None
    # Reference only a pinned date; never inherit write authorization.
    return {"kind":"review","version":prior["version"],"day":prior["day"],"mode":mode,
            "allow_prepare":False,"intent":"reply_to_tournament_review"}

def short_arrival(text):
    return bool(re.fullmatch(r"(?:я\s+)?(?:уже\s+)?(?:тут|здесь|на месте)[.!✅ ]*",text.strip(),re.I))
