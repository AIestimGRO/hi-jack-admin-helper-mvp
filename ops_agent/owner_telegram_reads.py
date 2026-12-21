"""Private Telegram entry to OwnerCore. Consent is separate from all read operations."""

import json
import re
import time
from datetime import datetime, timedelta

from . import agent_models, owner_capabilities
from .jackclub.engine import MSK
from .owner_core import CoreRejected, OwnerCore
from . import owner_telegram_link as consent
from .owner_operations import authorize

TTL = 600
PREFIX = "owner-read:"
CLUB = ("club:read",)
ORDERS = ("club:read", "finance:read")
PERMISSIONS = {
    "player": CLUB,
    "find": CLUB,
    "roster": CLUB,
    "attendance": CLUB,
    "referrals": CLUB,
    "calendar": CLUB,
    "qualify": CLUB,
    "orders": ORDERS,
    "reconcile": ORDERS,
    "digest": (*ORDERS, "tasks:read"),
    "compare": ("finance:read",),
    "prices": ("supply:read",),
    "health": ("mission:read",),
    "releases": ("mission:read",),
}
HELP = """Запросы владельца в личном чате
Покажи участников турнира №12
Найди игрока Ник
История игрока 5
Посещаемость вчера
Календарь с 2026-01-01 по 2026-01-31
Отбор топ 3 турниры 12,13
Заказ 72 турнир 12 с 2026-01-03T16:00 до 2026-01-04T04:00
Сверь заказ 72 турнир 12 с 2026-01-03T16:00 до 2026-01-04T04:00
Фильтры iiko — заказ, карта, позиция или без карты.
Другие отчёты за период — сводка владельца, сравнение продаж, цены закупок, рефералы.
Состояние служб
История обновлений
Подключение по личному подтверждению — /jack подключить. Отзыв — /jack отозвать.
Все даты по Москве. «По» включает день, «до» исключает границу."""
PERIODS = {
    "сводка владельца": "digest",
    "сравнение продаж": "compare",
    "цены закупок": "prices",
    "посещаемость": "attendance",
    "календарь": "calendar",
    "рефералы": "referrals",
}
STAMP = r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"


def parse(text):
    if not text or len(text) > 360 or "\n" in text:
        return None
    text = re.sub(r"^/owner\s+(?=/jack(?:\s|$))", "", text.strip(), flags=re.I)
    explicit = bool(re.match(r"^/jack(?:\s|$)", text, re.I))
    text = re.sub(
        r"^(?:/jack(?:\s+|$)|джек[, !]+)?(?:(?:покажи|выведи) )?",
        "",
        text.strip(),
        flags=re.I,
    ).rstrip(".?!")
    simple = {"состояние служб": "health", "история обновлений": "releases"}
    if text.casefold() in simple:
        return simple[text.casefold()], []
    if m := re.fullmatch(
        r"(участники|участников|ведомость) турнира №?\s*([1-9][0-9]{0,8})", text, re.I
    ):
        return "roster", [int(m[2])]
    if m := re.fullmatch(r"истори[яю] игрока №?\s*([1-9][0-9]{0,8})", text, re.I):
        return "player", [int(m[1])]
    if m := re.fullmatch(r"найди игрока ([^\r\n]{1,100})", text, re.I):
        return "find", [m[1]]
    if m := re.fullmatch(
        r"отбор топ[ -]([1-9][0-9]?) турниры ([1-9][0-9]*(?:, *[1-9][0-9]*)*)",
        text,
        re.I,
    ):
        return "qualify", [[int(x) for x in m[2].split(",")], int(m[1])]
    if m := re.fullmatch(
        rf"(сверь )?(?:(заказ|карта|позиция) (.{{1,120}})|без карты) турнир №?([1-9][0-9]{{0,8}}) с ({STAMP}) до ({STAMP})",
        text,
        re.I,
    ):
        field = {
            "заказ": "order_number",
            "карта": "card",
            "позиция": "dish",
            "": "unlinked",
        }[(m[2] or "").casefold()]
        return "reconcile" if m[1] else "orders", [
            int(m[4]),
            field,
            m[3] or "",
            m[5] + "+03:00",
            m[6] + "+03:00",
        ]
    for title, kind in PERIODS.items():
        name = text.casefold().replace("сводку владельца", "сводка владельца")
        if not name.startswith(title + " "):
            continue
        period = name[len(title) + 1 :].removeprefix("за ")
        if period == "вчера":
            end = datetime.now(MSK).date()
            start = end - timedelta(days=1)
        elif m := re.fullmatch(r"с (\d{4}-\d{2}-\d{2}) по (\d{4}-\d{2}-\d{2})", period):
            try:
                start = datetime.fromisoformat(m[1]).date()
                end = datetime.fromisoformat(m[2]).date() + timedelta(days=1)
            except (ValueError, OverflowError):
                return "help", []
        else:
            continue
        suffix = "" if kind in {"digest", "compare", "prices"} else "T00:00:00+03:00"
        return kind, [start.isoformat() + suffix, end.isoformat() + suffix]
    return ("help", []) if explicit else None


def install(db):
    db.execute("""CREATE TABLE IF NOT EXISTS owner_read_jobs(
       id INTEGER PRIMARY KEY, actor INTEGER NOT NULL, kind TEXT NOT NULL, arguments TEXT,
       proof TEXT NOT NULL, created REAL NOT NULL, state TEXT NOT NULL)""")


def session(settings, store, actor):
    # The poller has checked the original private message. Worker and sender
    # consume only its private job, scoped to the current configured owner.
    def verify(value):
        if (
            type(actor) is not int
            or actor <= 0
            or value != actor
            or actor != settings.owner_user_id
            or not settings.sending_enabled
            or not owner_capabilities.enabled()
        ):
            raise CoreRejected("unauthenticated")
        return consent.principal(actor)

    return OwnerCore(settings, store, verify)


def proof(core, actor, kind):
    return json.dumps(authorize(core, actor, *PERMISSIONS[kind]))


def accept(agent, update, message):
    settings, store = agent.settings, agent.store
    if not consent.verified_request(settings, message):
        return False
    if any(
        message.get(k)
        for k in (
            "reply_to_message",
            "photo",
            "document",
            "voice",
            "video",
            "audio",
            "animation",
            "sticker",
            "external_reply",
            "business_connection_id",
        )
    ):
        return False
    text = message.get("text")
    if not isinstance(text, str):
        return False
    if consent.request(settings, store, update, message):
        return True
    query = parse(text)
    if query is None:
        return False
    kind, args = query
    actor = settings.owner_user_id
    db = store.conn
    service = session(settings, store, actor)
    with db:
        if not store.record_update(update):
            return True
        install(db)
        notice = HELP
        if kind != "help":
            try:
                binding = proof(service, actor, kind)
            except CoreRejected as error:
                if str(error) == "scope_denied":
                    notice = (
                        "Для запроса в Telegram нужны права "
                        + " и ".join(PERMISSIONS[kind])
                        + "."
                    )
                else:
                    notice = "Нет активной привязки Telegram к OWNER для этого запроса. Права не менялись. Запросить первое подключение можно через /jack подключить."
            else:
                live = (
                    db.execute(
                        "SELECT updated FROM foundation_health WHERE component='agent_runtime'"
                    ).fetchone()
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='foundation_health'"
                    ).fetchone()
                    else None
                )
                if (
                    not agent_models.enabled()
                    or not live
                    or time.time() - live[0] > 120
                ):
                    notice = "Обработчик запросов JACK недоступен. Запрос не поставлен в очередь."
                else:
                    db.execute(
                        "INSERT INTO owner_read_jobs VALUES(?,?,?,?,?,?,'pending')",
                        (update, actor, kind, json.dumps(args), binding, time.time()),
                    )
                    return True
        store.queue(f"{PREFIX}{update}:notice", actor, notice)
    return True


def execute(service, actor, kind, args):
    if kind == "find":
        return service.owner_lookup(actor, "player", args[0], 0)
    if kind == "digest":
        return service.owner_digest(actor, *args)
    if kind == "prices":
        return service.owner_price_changes(actor, *args, "")
    if kind == "compare":
        return service.owner_compare_sales(actor, *args)
    if kind in ("health", "releases"):
        return service.owner_diagnostics(actor, kind)
    return service.owner_workspace(actor, kind, *args)


def valid(core, row):
    return (
        row["kind"] in PERMISSIONS
        and 0 <= time.time() - row["created"] <= TTL
        and proof(core, row["actor"], row["kind"]) == row["proof"]
    )


def run_one(settings, store):
    db = store.conn
    if not owner_capabilities.enabled() or not agent_models.enabled():
        return False
    install(db)
    if not db.execute(
        "SELECT 1 FROM owner_read_jobs WHERE state IN ('pending','reading') LIMIT 1"
    ).fetchone():
        return False
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT * FROM owner_read_jobs WHERE state IN ('pending','reading')
            ORDER BY created,id LIMIT 1""").fetchone()
        if not row:
            return False
        # The existing worker holds a process-wide exclusive lock. An
        # interrupted read can be retried, with no side effects on the club.
        db.execute(
            "UPDATE owner_read_jobs SET state='reading' WHERE id=?", (row["id"],)
        )
    actor = row["actor"]
    service = session(settings, store, actor)
    try:
        if not valid(service, row):
            raise CoreRejected("binding_changed")
        args = json.loads(row["arguments"])
        result = execute(service, actor, row["kind"], args)
        parts = render(row["kind"], result, args)
        with db:
            db.execute("BEGIN IMMEDIATE")
            if not valid(service, row):
                raise CoreRejected("binding_changed")
            for n, body in enumerate(parts):
                store.queue(f"{PREFIX}{row['id']}:{n}", actor, body)
            db.execute(
                "UPDATE owner_read_jobs SET state='ready',arguments=NULL WHERE id=?",
                (row["id"],),
            )
    except Exception as error:
        # Never pass network errors, user fields, or raw exception text to logs.
        notice = "Источник не дал проверенный ответ. Проверьте период, идентификатор и состояние подключения."
        if isinstance(error, CoreRejected) and str(error) in {
            "scope_denied",
            "owner_binding_required",
            "binding_changed",
            "unauthenticated",
        }:
            notice = "Изменилась привязка, разрешения или истёк срок запроса. Данные не выданы."
        with db:
            db.execute(
                "UPDATE owner_read_jobs SET state='failed',arguments=NULL WHERE id=?",
                (row["id"],),
            )
            if actor == settings.owner_user_id and settings.sending_enabled:
                store.queue(f"{PREFIX}{row['id']}:notice", actor, notice)
    return True


def outgoing_allowed(settings, store, message):
    if (
        message["target_chat_id"] != settings.owner_user_id
        or not owner_capabilities.enabled()
        or not settings.sending_enabled
    ):
        return False
    match = re.fullmatch(r"owner-read:([0-9]+):([0-9]+|notice)", message["event_key"])
    if not match:
        return False
    if match[2] == "notice":
        return True
    row = store.conn.execute(
        "SELECT * FROM owner_read_jobs WHERE id=? AND actor=? AND state='ready'",
        (int(match[1]), settings.owner_user_id),
    ).fetchone()
    try:
        return bool(row and valid(session(settings, store, row["actor"]), row))
    except CoreRejected:
        return False


MATCH_LABELS = {
    "conflicting_order_numbers": "противоречивые номера заказа",
    "partial_window": "часть строк находится за пределами периода",
    "missing_card": "нет карты",
    "incomplete_or_invalid_card": "карта отсутствует в части строк или имеет неверный формат",
    "conflicting_cards": "разные карты в заказе",
    "no_profile": "совпадений нет",
    "duplicate_phone": "на один номер найдено несколько профилей",
    "inactive_profile": "профиль неактивен",
    "not_registered": "регистрация не подтверждена",
    "phone_and_registration_agree": "совпали телефон и регистрация",
}


def clean(value):
    from .multichat import observation_text

    if value is None or value == "":
        return "—"
    text = observation_text(" ".join(str(value).split()))
    return text if len(text) <= 180 else text[:177] + "…"


def entries(row):
    return ", ".join(f"{clean(k)} {clean(v)}" for k, v in (row or {}).items()) or "—"


def view(kind, r, args):
    if r.get("read_at"):
        yield f"JACK • {r['read_at'][:16].replace('T', ' ')} МСК"
    if "start_inclusive" in r:
        yield f"Окно с {r['start_inclusive']} до {r['end_exclusive']} без правой границы."
    if kind == "find":
        yield f"Совпадений в Mini App — {len(r['matches'])}"
        for p in r["matches"]:
            yield f"№{p['id']} • {clean(p['nickname'])} • {clean(p['phone'])}"
    elif kind == "roster":
        t = r["tournament"]
        yield f"Турнир №{t['id']} • {clean(t['title'])} • {r['started_at']}"
        yield "Регистрации • " + entries(r["statuses"])
        if r["simultaneous_ids"]:
            yield "В то же время стартуют " + clean(r["simultaneous_ids"])
        for x in r["items"]:
            yield f"№{x['user_id']} • {clean(x['nickname'])} • {clean(x['phone'])} • {clean(x['status'])} • стол {clean(x['table_number'])}"
    elif kind == "player":
        p = r["profile"]
        yield f"№{p['id']} • {clean(p['nickname'])} • {clean(p['phone'])}"
        yield f"Регистраций {r['registrations']}, отметок посещения {r['attendance_flags']}, рефералов {r['referred_count']}"
        if r["same_phone_ids"]:
            yield "Другие профили с этим номером • " + clean(r["same_phone_ids"])
        for x in r["latest"]:
            yield f"Турнир №{x['tournament_id']} • {clean(x['title'])} • место {clean(x['place'])} • очки {clean(x['points'])} • KO {clean(x['knockouts'])}"
    elif kind in ("orders", "reconcile"):
        yield f"iiko • снимок {clean(r['fetched_at'])} • заказов {len(r['orders'])}"
        yield "Показаны только позиции за указанный интервал. Полнота чека и принадлежность игроку или турниру не подтверждены."
        yield "Старты в окне • " + clean(r["tournament_ids_in_window"])
        for order in r["orders"]:
            yield f"Заказ {clean(order['order'])} • {MATCH_LABELS.get(order.get('match_status'), 'без сверки')}"
            for line in order["items"]:
                yield f"№{clean(line['order_number'])} • {clean(line['time'])} • {clean(line['dish'])} × {clean(line['quantity'])} • карта {clean(line['card'])}"
            for c in order.get("candidates", []):
                yield f"Кандидат №{c['id']} • {clean(c['nickname'])} • {clean(c['registration'])}"
    elif kind == "attendance":
        yield f"По отметкам Mini App • игроков {r['unique_flagged_players']}, повторных гостей {r['repeat_in_period']}, участий {r['player_events']}"
    elif kind == "referrals":
        yield f"Новых приглашённых {r['new_referred']}, с отметкой посещения за период {r['attended_in_window']}, ошибочных связей {r['invalid_links']}"
    elif kind == "calendar":
        yield f"Календарь • {len(r['items'])} турниров"
        for x in r["items"]:
            yield f"№{x['id']} • {x['started_at']} • {clean(x['title'])} • {clean(x['status'])}"
        yield f"Одновременные старты {clean(r['simultaneous'])}. Возможные дубли {clean(r['potential_duplicates'])}."
    elif kind == "qualify":
        yield f"Предварительный отбор • {r['unique_players']} игроков. Приглашения не отправлялись."
        for p in r["players"]:
            yield f"№{p['user_id']} • {clean(p['nickname'])} • " + ", ".join(
                f"турнир {v['tournament_id']}, место {v['place']}" for v in p["results"]
            )
        for x in r["unresolved"]:
            yield f"Требует сверки • турнир {x['tournament_id']}, место {x['place']}"
    elif kind == "health":
        yield "Состояние локальных процессов JACK"
        for k, v in r["components"].items():
            yield f"{clean(k)} • {clean(v['phase'])} • {v['age_seconds']} с назад"
        for k, v in r["queues"].items():
            yield f"{clean(k)} • {entries(v)}"
    elif kind == "releases":
        yield "Запросы на обновление JACK. Установленная версия не подтверждена."
        if not r["history_available"]:
            yield "История недоступна."
        for x in r["items"]:
            yield f"№{x['id']} • {clean(x['status'])} • {clean(x['candidate_sha'])} • {clean(x['updated_at'])}"
    elif kind == "prices":
        yield f"Закупки iiko с {args[0]} до {args[1]} • дней с данными {r['covered_days']}/{r['expected_days']}"
        yield f"Снимки от {clean(r['oldest_capture'])} до {clean(r['newest_capture'])}."
        for x in r["items"]:
            yield f"{clean(x['product'])} • {clean(x['supplier'] or x['supplier_id'])} • ед. {clean(x['unit_id'])} • тара {clean(x['container_id'])} • {x['previous_day']} {x['previous_price']} → {x['latest_day']} {x['latest_price']}"
    elif kind in ("digest", "compare"):
        for key in ("current", "previous") if kind == "compare" else ("period_sales",):
            s = r.get(key)
            if s:
                yield f"iiko с {s['start']} до {s['end_exclusive']} • дней с данными {s['covered_days']}/{s['expected_days']} • снимки {clean(s['as_of_moscow'])} — {clean(s['latest_capture_moscow'])} • {entries(s['totals'])}"
        if kind == "compare":
            if not r["deltas"]:
                yield "Недостаточно сопоставимых данных для расчёта разницы."
            for k, v in r["deltas"].items():
                yield f"{clean(k)} • изменение {v['change']}, в процентах {clean(v['percent'])}"
        else:
            if r["unavailable"]:
                yield "Недоступны источники • " + clean(r["unavailable"])
            for x in (r["period_events"] or {}).get("items", []):
                yield f"Турнир №{x['id']} • {clean(x['title'])} • {x['started_at']}"
            t = r["current_tasks"]
            if t:
                yield f"Открытых задач в выборке {t['shown']}, просрочены {clean(t['overdue_ids'])}, без подтверждённого срока {clean(t['unconfirmed_deadline_ids'])}"
                if t["truncated"]:
                    yield "Выборка задач неполная."
            for job in r["current_rating_jobs"] or []:
                yield f"Расчёт №{job['job_id']} • {clean(job['state'])}"
    if r.get("truncated"):
        yield "Выборка источника неполная."


def render(kind, result, args):
    # Telegram counts UTF-16 units. Bound the total number of private messages.
    parts = [""]
    for line in view(kind, result, args):
        if len((parts[-1] + line).encode("utf-16-le")) > 6800:
            if len(parts) == 6:
                parts[-1] += "\nОтвет сокращён. Уточните период или фильтр."
                break
            parts.append("")
        parts[-1] += line + "\n"
    return [p.strip() or "Нет строк." for p in parts]
