"""Owner entrypoint registry. Authorization stays in each existing domain handler.

A registered command is a reference to the real command, never an arbitrary
shell/API call or a simulated group update. Natural aliases are conservative.
Unknown requests are not converted into writes. New commands register here
and add a private-chat routing test; group permissions remain independent.
"""
from dataclasses import dataclass
import os
import re

@dataclass(frozen=True)
class Capability:
    name: str
    commands: tuple[str, ...]
    note: str = ""

CAPABILITIES = (
    Capability("Отчёты OWNER", ("/jack",), "Личные запросы данных клуба. Нужна активная привязка Telegram. /jack покажет примеры."),
    Capability("Турниры и рейтинг", ("/jc_schedule", "/jc_source", "/jc_tournaments", "/jc_players", "/jc_player", "/jc_jobs", "/jc_rating", "/jc_rating_period", "/jc_rating_month", "/jc_excel", "/jc_excel_artem", "/jc_finish_order", "/jc_rank_order", "/jc_rank_swap", "/jc_repost", "/jc_recheck", "/jc_rules", "/jc_adjust"), "Создание через личку владельца: точная дата и название, отдельная карточка подтверждения и проверка квитанции. Production-запись доступна только при включённом выделенном разрешении и готовом диспетчере."),
    Capability("Задачи и сотрудники", ("/r14_tasks", "/tasks", "/board", "/task_proposals", "/newtask", "/assign", "/due", "/history", "/approve", "/reject", "/done", "/ask", "/team_list", "/team_setup", "/team_add", "/onshift", "/attendance_recover", "/repeat", "/repeats", "/repeat_stop", "/mytasks")),
    Capability("Смены и склад", ("/checklist_template", "/checklist_set", "/checklist_confirm", "/checklist_cancel", "/checklist_status", "/checklist_reopen", "/stock_policy", "/stock_catalog", "/stock_mode", "/stock_confirm", "/stock_cancel", "/inventory", "/inventory_pending", "/inventory_confirm", "/inventory_cancel", "/inventory_recover", "/tournament_day", "/tournament_days", "/perish_status")),
    Capability("iiko", ("/iiko", "/iiko_stock", "/iiko_stock_raw", "/iiko_prices", "/iiko_finance", "/report_profile", "/report_profile_set", "/report_profile_reset", "/report_profile_undo"), "Чтение; изменение параметров отчёта, но не проведение закупок или оплат."),
    Capability("JACKSIDE", ("/jackside", "/jackside_pending", "/jackside_catalog", "/jackside_player", "/jackside_purchases", "/jackside_redeemed"), "Чтение данных; запись не подключена."),
    Capability("Чаты и сообщения", ("/sources", "/signals", "/replydraft", "/postdraft"), "Естественные запросы к чатам проходят существующий Owner Control; ограничения адресатов сохранены."),
    Capability("Память и обучение", ("/people", "/person_set", "/memory_find", "/remember", "/knowledge", "/train", "/knowledge_edit", "/knowledge_delete", "/knowledge_find", "/learn", "/learn_refresh", "/learn_approve", "/learn_reject", "/learn_replace", "/memory_versions", "/memory_restore", "/memory_health", "/lesson_feedback")),
    Capability("Письма, медиа и файлы", ("/style_add", "/style_rule", "/style_list", "/style_forget", "/letter", "/letter_show", "/letter_edit", "/letter_forget", "/media_on", "/media_off", "/media_chat", "/media_status", "/file", "/file_read", "/files_status", "/files_recent", "/files_clear", "/files_test", "/vision", "/voice_apply", "/writing_menu", "/post_draft_menu")),
    Capability("Разработка и диагностика", ("/dev", "/dev_model", "/dev_models", "/dev_publish", "/dev_stop", "/dev_resume", "/dev_rollback", "/dev_status", "/update", "/update_status", "/health", "/events", "/api_budget", "/digest", "/status", "/help", "/menu", "/start"), "Автоматические установки и аварийные ограничения действуют независимо."),
)
COMMANDS = frozenset(command for capability in CAPABILITIES for command in capability.commands)
assert sum(len(c.commands) for c in CAPABILITIES) == len(COMMANDS)

def enabled():
    return os.getenv("HJOPS_OWNER_CONTROL_ENABLED") == "true"

def authenticated(settings, message):
    chat=message.get("chat") or {}
    actor=message.get("from") or {}
    return (enabled() and settings.sending_enabled and settings.owner_user_id>0
            and chat.get("type")=="private" and chat.get("id")==settings.owner_user_id
            and type(actor.get("id")) is int and actor.get("id")==settings.owner_user_id and not actor.get("is_bot")
            and not message.get("sender_chat")
            and not any(message.get(k) for k in ("forward_origin","forward_date","forward_from","forward_from_chat","is_automatic_forward","via_bot")))

def catalog(*, legacy_development=True, legacy_updates=True):
    hidden=set()
    if not legacy_development: hidden.update({"/dev","/dev_model","/dev_models","/dev_publish","/dev_resume","/dev_rollback"})
    if not legacy_updates: hidden.add("/update")
    lines=[]
    for c in CAPABILITIES:
        commands=[cmd for cmd in c.commands if cmd not in hidden]
        note=c.note
        if c.name=="Разработка и диагностика" and (not legacy_development or not legacy_updates):
            note="Технические изменения — через ChatGPT; /health — диагностика. /dev_stop касается только старого контура."
        lines.append(c.name+": "+", ".join(commands)+("\n"+note if note else ""))
    return "OWNER CONTROL — доступ из личного чата\n" + "\n".join(lines)+"\n/owner КОМАНДА — единый вход. Действуют проверки и подтверждения соответствующего модуля."

# Exact, anchored aliases avoid accidentally interpreting a quoted instruction or
# an ambiguous conversational request as a mutation.
ALIASES = (
    (r"(?:покажи|выведи) (?:все |список )?турниры", "/jc_tournaments"),
    (r"(?:покажи|выведи) список турниров", "/jc_tournaments"),
    (r"(?:сколько|покажи количество) (?:у нас )?(?:игроков|пользователей)", "/jc_players"),
    (r"(?:покажи|выведи) (?:горячую серию|рейтинг) за (\d{4}-\d{2})", "/jc_rating_month {}"),
    (r"(?:покажи|выведи) (?:игрока|пользователя) (.+)", "/jc_player {}"),
    (r"(?:покажи|выведи) (?:все |список )?сотрудников", "/team_list"),
    (r"(?:покажи|выведи) (?:список )?задач[и]?", "/r14_tasks"),
    (r"кто (?:сегодня )?на смене", "/onshift"),
    (r"(?:покажи|выведи) (?:чек-лист|чеклист) смены", "/checklist_status"),
    (r"(?:покажи|выведи) остатки(?: на складе)?", "/iiko_stock"),
    (r"(?:покажи|выведи) (?:финансы|финансовый отч[её]т)", "/iiko_finance"),
    (r"(?:покажи|выведи) закупочные цены", "/iiko_prices"),
    (r"(?:покажи|выведи) покупки за (?:джеккоины|jackcoin)", "/jackside_purchases"),
    (r"(?:покажи|выведи) (?:статус|состояние) (?:агента|джека|системы)", "/health"),
    (r"(?:покажи|выведи) (?:список )?возможност[ие]й", "/capabilities"),
)

def resolve(text):
    """Return canonical command, or None to preserve native conversation routing."""
    raw=text.strip()
    wrapped=re.fullmatch(r"/owner(?:@\w+)?(?:\s+([\s\S]+))?", raw,re.I)
    if wrapped:
        raw=(wrapped[1] or "").strip()
        if not raw: return "/capabilities"
        if raw.startswith("/"):
            cmd=raw.split(maxsplit=1)[0].split("@",1)[0].casefold()
            return cmd+(" "+raw.split(maxsplit=1)[1] if len(raw.split(maxsplit=1))>1 else "") if cmd in COMMANDS or cmd=="/capabilities" else "/owner_unknown"
    if re.fullmatch(r"/capabilities(?:@\w+)?",raw,re.I): return "/capabilities"
    if raw.startswith("/"): return None
    clean=re.sub(r"^джек[, !:]+\s*","",raw,flags=re.I).strip()
    # Creation is a preview, NOT production publication. Keep the actual wording
    # for the schedule parser, which independently validates dates and titles.
    if re.match(r"^(?:создай|подготовь|добавь)\s+(?:новый\s+)?(?:турнир(?:ы)?\b|расписание\b|на\s+)",clean,re.I):
        # Restrict "на ..." to explicitly tournament-related requests or a
        # named-format request with a date. Unclear commands remain conversational.
        if re.search(r"\b(?:турнир\w*|расписание)\b",clean,re.I) or re.match(r"^(?:создай|подготовь|добавь)\s+на\s+\d{1,2}\s+\w+\s+\S",clean,re.I):
            return "/owner_intent "+clean
    for pattern, command in ALIASES:
        m=re.fullmatch(pattern,clean.rstrip("?!."),re.I)
        if m: return command.format(*m.groups())
    return "/owner_intent "+raw if wrapped else None

# Each registered domain supplies one private entrypoint. Commands do not pass
# through unrelated handlers, and authorization remains inside the domain.
def route_for(command):
    if command not in COMMANDS: return None
    if command.startswith("/jc_"): return "jackclub"
    if command.startswith("/dev"): return "developer"
    if command.startswith("/report_profile"): return "report_profile"
    if command.startswith("/file"): return "files"
    if command=="/vision": return "media"
    return "core"

def canonical(text):
    parts=text.strip().split(maxsplit=1)
    if not parts or not parts[0].startswith("/"): return None
    command=parts[0].split("@",1)[0].casefold()
    if command not in COMMANDS: return None
    return command+(" "+parts[1] if len(parts)>1 else "")

# Model-assisted plans are deliberately narrower than explicit owner commands.
# Native approvals, emergency controls, attachment-dependent and destructive
# actions keep their independent explicit mechanisms.
PLAN_ARGS = {
    "/jc_tournaments":"", "/jc_players":"", "/jc_player":"точный ник или ID",
    "/jc_jobs":"", "/jc_schedule":"YYYY-MM-DD — точное название турнира",
    "/jc_rating":"ID турнира, либо пусто для вчера", "/jc_rating_month":"YYYY-MM",
    "/jc_rating_period":"YYYY-MM-DD YYYY-MM-DD (конец не включён)",
    "/jc_excel":"ID турнира", "/jc_recheck":"ID турнира",
    "/r14_tasks":"", "/board":"", "/task_proposals":"", "/onshift":"",
    "/team_list":"", "/newtask":"имя сотрудника или смена | текст задачи",
    "/assign":"ID задачи имя сотрудника или смена", "/due":"ID задачи ISO-дата-время с часовым поясом",
    "/history":"ID задачи", "/repeats":"", "/repeat":"daily|weekly ЧЧ:ММ сотрудник | текст",
    "/checklist_status":"", "/checklist_template":"", "/stock_policy":"",
    "/stock_catalog":"название или пусто", "/perish_status":"",
    "/tournament_days":"", "/iiko":"", "/iiko_stock":"название или пусто",
    "/iiko_stock_raw":"название", "/iiko_prices":"название или пусто", "/iiko_finance":"",
    "/report_profile":"", "/jackside":"", "/jackside_pending":"",
    "/jackside_catalog":"", "/jackside_player":"ник", "/jackside_purchases":"",
    "/jackside_redeemed":"", "/sources":"", "/signals":"", "/replydraft":"ID",
    "/postdraft":"текст задания для черновика", "/people":"", "/memory_find":"запрос",
    "/knowledge":"", "/knowledge_find":"запрос", "/memory_health":"",
    "/memory_versions":"ключ", "/train":"правило для подтверждения",
    "/letter":"кому и о чём написать", "/style_list":"", "/media_status":"",
    "/files_status":"", "/files_recent":"", "/dev_status":"", "/dev_models":"",
    "/dev":"описание задачи разработки (только предложение)", "/update_status":"",
    "/health":"", "/events":"", "/api_budget":"", "/digest":"",
}
assert set(PLAN_ARGS) <= COMMANDS

def dispatch(agent, update, message, text):
    """Single execution gateway for typed owner commands and approved plans.

    The caller supplies the real owner Telegram envelope (or the stored original
    request plus the independently authenticated approval callback). No group
    identity is fabricated. Domain-specific approvals are not skipped.
    """
    if not authenticated(agent.settings,message): return False
    normalized=canonical(text)
    if not normalized: return False
    command=normalized.split(maxsplit=1)[0]
    route=route_for(command)
    owner=agent.settings.owner_user_id
    message=dict(message,text=normalized)
    with agent.store.conn:
        if route=="jackclub":
            handled=agent.jackclub.handle(update,message,None,owner,owner,normalized,True)
        elif route=="report_profile":
            handled=agent.iiko.preference(update,message,None,owner,owner,normalized,True)
        elif route=="files":
            handled=agent.files.handle(update,message,None,owner,owner,normalized,True)
        elif route=="media":
            handled=agent.media_v1.handle(update,message,None,owner,owner,normalized,True)
        elif route=="developer":
            handled=True
            if agent.store.record_update(update):
                answer=agent.developer.command(normalized,update,message=message)
                agent.store.queue(f"owner-response:{update}",owner,answer or "Команда разработки недоступна.")
        else:
            handled=True
            if agent.store.record_update(update):
                agent._owner_command(update,normalized,message=message)
        if not handled and agent.store.record_update(update):
            agent.store.queue(f"owner-response:{update}",owner,"Функция отключена, недоступна в текущей конфигурации или нужны дополнительные данные. /capabilities")
    return True
