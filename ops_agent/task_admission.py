"""Conservative admission of staff proposals from ordinary group conversation."""
import re

# Explicit action language, not generic future plans, status reports or
# historical discussion. Model classification is necessary but not sufficient.
ACTION = re.compile(
    r"\b(?:проверь(?:те)?|подготовь(?:те)?|сделай(?:те)?|поручи(?:те)?|"
    r"закажи(?:те)?|отправь(?:те)?|организуй(?:те)?|разберись|назначь(?:те)?|"
    r"собери(?:те)?|исправь(?:те)?|возьми(?:те)?|займись|проследи|проконтролируй|"
    r"уточни(?:те)?|свяжись|выясни(?:те)?|позвони(?:те)?|добавь(?:те)?|"
    r"запиши(?:те)?|забери(?:те)?|закинь(?:те)?|переоденься|перешли|найди(?:те)?)\b",
    re.I,
)
INFINITIVE = re.compile(
    r"\b(?:проверить|подготовить|сделать|поручить|заказать|заказывать|отправить|"
    r"организовать|разобраться|назначить|собрать|исправить|поменять|заменить|"
    r"посмотреть|выяснить|уточнить|найти|посчитать|пересчитать|подсчитать|пополнить|обновить|"
    r"запланировать|доставить|починить|передать|купить|закупить|переслать)\b",re.I)
REQUEST = re.compile(r"\b(?:нужно|надо|необходимо|пожалуйста|плиз|прошу|сможешь|можешь|можете|поручаю)\b",re.I)
DISCUSSION = re.compile(r"\b(?:вспомнил|вспомнила|по-моему|по моему|не помнишь|не помните|наверное|как будто|сейчас прикинем|вроде)\b",re.I)
DIRECT_BOT = re.compile(r"^\s*джек\b|(?<!\w)@hjackai_bot\b|[,;:]\s*джек\b",re.I)

def explicit_action(text):
    """Positive evidence in the source; never infer a task from 'решили' alone."""
    if not isinstance(text,str) or not text.strip() or DIRECT_BOT.search(text):
        return False
    # Discussion markers cannot override a standalone clear directive.
    clauses=re.split(r"[.!?;\n]+",text)
    for clause in clauses:
        if DISCUSSION.search(clause):continue
        if ACTION.search(clause):return True
        if INFINITIVE.match(clause.strip()) or REQUEST.search(clause) and INFINITIVE.search(clause):return True
    return False

def admit_group(settings,role,chat,text,finding):
    """Only configured STAFF proposal chats may produce inferred work.
    Explicit task commands, system alerts, and anchored amendments have
    independent paths before this gate.
    """
    if not settings.task_suggestions_enabled or not settings.multichat_enabled:
        return True
    return (role=="operations" and chat in settings.task_suggestion_chat_ids
            and finding is not None and finding.actionable and explicit_action(text))


INCIDENT = re.compile(
    r"\b(?:нет\s+(?:воды|света|интернета|связи|льда|стаканов|напитков|товара)|"
    r"(?:воды|света|интернета|связи|льда|стаканов|напитков|товара)\s+нет|"
    r"законч\w*\s+(?:вода|напит\w*|стакан\w*|товар\w*)|"
    r"не\s+работа\w*|не\s+открыва\w*|не\s+включа\w*|сломал\w*|поломк\w*|"
    r"авари\w*|протеч\w*|сбо\w*|ошибк\w*|проблем\w*|жалоб\w*|"
    r"не\s+(?:приехал\w*|доставил\w*|начислил\w*|засчитал\w*)|"
    r"срочно\s+(?:нуж\w*|требу\w*|помог\w*))\b",re.I)


def incident_signal(text):
    """High-signal operational incidents still merit triage without an imperative."""
    return isinstance(text,str) and bool(INCIDENT.search(text))
