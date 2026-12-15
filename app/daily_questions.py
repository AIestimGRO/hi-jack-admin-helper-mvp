"""Editorial contract. The last question is the existing JACKSIDE final."""
from collections import Counter
from datetime import datetime, timedelta
from itertools import combinations
import json
import re
import unicodedata
from zoneinfo import ZoneInfo


MSK = ZoneInfo("Europe/Moscow")
RANKS = "23456789TJQKA"
SUITS = dict(s="♠", h="♥", d="♦", c="♣")
HANDS = ("Старшая карта", "Пара", "Две пары", "Тройка", "Стрит", "Флеш",
         "Фулл-хаус", "Каре", "Стрит-флеш")


def five(cards):
    """Comparable best-five value, preserving every relevant kicker."""
    ranks = [RANKS.index(c[0]) + 2 for c in cards]
    groups = sorted(((count, rank) for rank, count in Counter(ranks).items()), reverse=True)
    pattern, high = zip(*groups)
    if len(groups) == 5:
        flush = len({c[1] for c in cards}) == 1
        straight = high[0] - high[-1] == 4 or high == (14, 5, 4, 3, 2)
        if straight:
            return (8 if flush else 4, 5 if high[-1] == 2 and high[0] == 14 else high[0])
        return (5 if flush else 0, *high)
    category = {(4, 1): 7, (3, 2): 6, (3, 1, 1): 3, (2, 2, 1): 2, (2, 1, 1, 1): 1}
    return (category[pattern], *high)


def display(card):
    return ("10" if card[0] == "T" else card[0]) + SUITS[card[1]]


def _explain(value):
    kind, *ranks = value
    if value == (8, 14):
        return "Роял-флеш"
    return HANDS[kind] + " (" + " · ".join("10" if x == 10 else RANKS[x - 2] for x in ranks) + ")"


def _showdown(deal):
    if (type(deal) is not list or len(deal) != 9
            or not all(isinstance(c, str) and re.fullmatch(r"[2-9TJQKA][shdc]", c) for c in deal)
            or len(set(deal)) != 9):
        raise ValueError("Укажи девять разных карт, например As, Th или 7d.")
    a, b = [max(five(hand) for hand in combinations(hole + deal[4:], 5))
            for hole in (deal[:2], deal[2:4])]
    rows = [[display(c) for c in group] for group in (deal[:2], deal[2:4], deal[4:])]
    labels = ["Игрок А", "Игрок Б", "Стол"]
    title = "Кто выиграет в холдеме? " + ". ".join(
        name + " — " + " ".join(cards) for name, cards in zip(labels, rows))
    return dict(text=title, choices=["Игрок А", "Игрок Б", "Делёж банка"],
                correct=1 if a > b else 2 if b > a else 3,
                why=f"А — {_explain(a)}. Б — {_explain(b)}.", rows=rows)


def _line(value, limit):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= limit or any(
        unicodedata.category(c) in {"Cf", "Cc", "Cs", "Zl", "Zp"} for c in value
    ):
        raise ValueError(f"Укажи текст от 1 до {limit} знаков без управляющих символов.")
    return " ".join(value.split())


def _key(value):
    return unicodedata.normalize("NFKC", value).casefold().replace("ё", "е").strip(" ?!.…")


def question(raw):
    if isinstance(raw, dict) and set(raw) == {"deal"}:
        return _showdown(raw["deal"])
    if not isinstance(raw, dict) or set(raw) != {"text", "choices", "correct", "why"}:
        raise ValueError("Нужны вопрос, варианты, номер ответа и разбор или поле deal.")
    choices, index = raw["choices"], raw["correct"]
    if (not isinstance(choices, list) or not 2 <= len(choices) <= 6 or
            type(index) is not int or not 1 <= index <= len(choices)):
        raise ValueError("Укажи от 2 до 6 вариантов и номер правильного ответа, начиная с 1.")
    choices = [_line(c, 300) for c in choices]
    keys = {_key(c) for c in choices}
    if "" in keys or len(keys) != len(choices):
        raise ValueError("Варианты ответа должны быть разными.")
    return dict(text=_line(raw["text"], 300), choices=choices, correct=index, why=_line(raw["why"], 1000))


def _no_duplicates(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("В файле повторяется ключ.")
    return dict(pairs)


def parse(payload):
    if len(payload) > 40000:
        raise ValueError("Слишком большой выпуск.")
    try:
        raw = json.loads(payload, object_pairs_hook=_no_duplicates)
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise ValueError("Проверь JSON выпуска и уникальность полей.") from None
    if not isinstance(raw, dict) or set(raw) != {"title", "starts_at", "questions"}:
        raise ValueError("Ожидаются только title, starts_at и questions.")
    stamp = raw["starts_at"]
    try:
        start = datetime.strptime(stamp, "%Y-%m-%dT%H:%M").replace(tzinfo=MSK)
    except (TypeError, ValueError):
        raise ValueError("Укажи дату и время по Москве в формате ГГГГ-ММ-ДДTЧЧ:ММ.") from None
    if stamp != start.strftime("%Y-%m-%dT%H:%M") or start <= datetime.now(MSK):
        raise ValueError("Выбери будущий старт по Москве.")
    if (start + timedelta(seconds=254 + 60 + 30)).date() != start.date():
        raise ValueError("До полуночи должно хватить времени на основную игру и финал.")
    if not isinstance(raw["questions"], list) or not 2 <= len(raw["questions"]) <= 11:
        raise ValueError("Нужно от 1 до 10 основных вопросов и один финальный.")
    questions = []
    for i, item in enumerate(raw["questions"], 1):
        try:
            q = question(item)
            if len(q["text"]) < 2 or not _key(q["text"]):
                raise ValueError("Слишком короткий вопрос.")
            if any(_key(q["text"]) == _key(old["text"]) for old in questions):
                raise ValueError("Такой вопрос уже есть в этом выпуске.")
            questions.append(q)
        except ValueError as exc:
            raise ValueError(f"Вопрос №{i}. {exc}") from exc
    return dict(title=_line(raw["title"], 100), starts_at=stamp, questions=questions)
