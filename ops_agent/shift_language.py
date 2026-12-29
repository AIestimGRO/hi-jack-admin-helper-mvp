"""Small, bounded grammar for shift evidence. No identities or writes inferred."""
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Report:
    personal: bool
    others: tuple[str, ...]
    state: str
    prep: str = ""
    clock: str = ""

    @property
    def when(self):
        return f"{self.prep} {self.clock}".strip()


CLOCK = re.compile(r"(?<!\S)(?:(в|с|к|около|примерно в)\s+)?(\d{1,2})[:.;](\d{2})(?=\s|$)")
QUALIFIERS = re.compile(r"\b(?:я|уже|сегодня)\b")
STATE = r"(?:на месте|в клубе|на смене|на работе)"
DEST = r"(?:в клуб|на работу|на смену)"
SELF = re.compile(rf"(?:{STATE}|(?:(?:пришел|пришла|приехала?|прибыла?|добрался|добралась)(?: {DEST})?|{DEST} (?:пришел|пришла|приехала?))|(?:вышел|вышла) на смену)")
PEERS = re.compile(rf"(.+?) (?:уже )?({STATE}|(?:пришли|пришел|пришла|приехал[аи]?|вышли)(?: {DEST})?|в пути|опаздывает|опаздывают)")
BLOCK = re.compile(r"[?«»“”\"/]|(?:\b(?:если|нет|не|вчера|завтра|будет|были|будем|буду|он|она|они|ты|вы|кто|кажется|вроде|сказал[аи]?|писал[аи]?|может|еще|пока|или)\b)")
# Only opening work as a trailing clause. Never discard arbitrary suffixes.
OPENING = re.compile(r",\s*(?:открываю(?: клуб)?|открываем(?: клуб)?|буду готовить зал)$")


def normalize(value):
    return " ".join(value.casefold().replace("ё", "е").split())


def parse(text, team=()):
    if not text or len(text) > 250:
        return None
    t = normalize(text).strip(" .!✅")
    t = OPENING.sub("", t)
    if BLOCK.search(t):
        return None
    t = re.sub(r"^(?:(?:всем )?привет|добрый день|джек)[, !:]+", "", t)
    t = re.sub(r"\s*[,:\-–—]\s+(?=(?:в |к |с )?\d)", " ", t)
    times = list(CLOCK.finditer(t))
    if len(times) > 1:
        return None
    prep = clock = ""
    if times:
        m = times[0]
        prep = m[1] or ""
        clock = f"{int(m[2]):02}:{m[3]}"
        t = (t[:m.start()] + t[m.end():]).strip(" ,–—-")
    t = " ".join(t.split())
    if t.split().count("я") <= 1 and SELF.fullmatch(" ".join(QUALIFIERS.sub(" ", t).split())):
        return Report(True, (), "present", prep, clock)
    m = PEERS.fullmatch(t)
    if not m:
        return None
    names, verb = m.groups()
    together = names.startswith("мы с ")
    if together:
        names = names[5:]
    tokens = re.split(r"(?:\s+и\s+|[, ]+)", names)
    if not 1 <= len(tokens) <= 5 or not all(re.fullmatch(r"[а-я]{2,24}", w) for w in tokens):
        return None
    known = {normalize(name):name for name in team}
    if together:
        # Keep unfamiliar inflected names as written instead of guessing an ID.
        for key, name in list(known.items()):
            known.setdefault(key+"ом", name)
    if not together and not any(w in known for w in tokens):
        # Singular, unknown people are unverified mentions only.
        if len(tokens) != 1 or verb != "в пути" or tokens[0] in {"уже","сейчас","еще","сегодня","пока"}:
            return None
    if together and (verb not in {"пришли","приехали","вышли на смену"} and not re.fullmatch(STATE, verb)):
        return None
    state = "late" if verb.startswith(("в пути","опаздыва")) else "present"
    return Report(together, tuple(dict.fromkeys(known.get(w,w.title()) for w in tokens)), state, prep, clock)


def late_statement(text):
    """First-person travel to work only. Excludes attribution and unrelated trips."""
    value = normalize(text)
    if re.fullmatch(r"(?:джек(?: и все кто в группе)?[, ]+)?я (?:после [а-я]+[, ]+)?"
                    r"(?:немного )?(?:опоздаю|задержусь|опаздываю|задерживаюсь)[, ]+"
                    r"(?:до|к|в) \d{1,2}[:.;]\d{2} буду (?:на работе|в клубе|на смене)",value):
        return True
    return bool(re.fullmatch(
        r"(?:джек[, ]+)?(?:я )?(?:уже )?(?:опоздаю|опаздываю|задержусь|задерживаюсь|в пути|еду|приеду|подъеду|буду)"
        r"(?: (?:в клуб|на работу|на месте|на смене|на смену))?"
        r"(?:[, ]+(?:я )?(?:буду |приеду |подъеду )?(?:(?:до|к|в) ?\d{1,2}[:.;]\d{2}|(?:через|на) \d{1,3} ?(?:мин(?:ут[уы]?)?|час(?:а|ов)?)))?[.! ]*",
        normalize(text)))


def trusted(message):
    return not ((message.get("from") or {}).get("is_bot") or any(message.get(k) for k in (
        "forward_origin","forward_date","forward_from","forward_from_chat",
        "is_automatic_forward","via_bot","sender_chat","quote","external_reply")))


def maybe_arrival(text):
    """Limit model requests to short first-person opening signals."""
    t = normalize(text)
    return (5 <= len(t) <= 220 and not BLOCK.search(t)
            and not re.search(r"\b(?:домой|дома|завтра|позже|в пути|опозд\w*|опазд\w*|еду|заеду|приеду|приду|гость|гостях)\b", t)
            and bool(re.search(r"\b(?:я|добрал\w*|открыл[аи]?|прибыл[аи]?|дош[её]л|доехал[а]?|заступил[а]?|на месте)\b",t))
            and bool(re.search(r"\b(?:клуб\w*|работ\w*|стойк\w*|бар\w*|смен\w*|вход\w*|точк\w*|откры\w*|месте|тут|здесь|двер\w*)\b", t)))
