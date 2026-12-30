import random
import re
import string
from datetime import timedelta

from quotes import quotes


def quote_choice() -> str:
    return random.choice(quotes)


def clean_string(s: str = "") -> str:
    return s.translate(str.maketrans("", "", string.punctuation))


def check_is_in(msg: str, sentences: list, exact: bool = False) -> bool:
    for word in sentences:
        if not exact:
            if word in msg:
                return True
        else:
            if word == msg:
                return True
    return False


def validate_spam_mode(spam_mode: str) -> None:
    if spam_mode not in ("chaos", "soft", "medium", "rare"):
        raise ValueError("spam_mode must be chaos, soft, medium or rare")


def answer_probability(spam_mode: str) -> bool:
    validate_spam_mode(spam_mode)
    if spam_mode == "chaos":
        return random.random() > 0
    if spam_mode == "soft":
        return random.random() > 0.5
    if spam_mode == "medium":
        return random.random() >= 0.75
    return random.random() >= 0.95


def _plural(number: int, one: str, few: str, many: str) -> str:
    if not number:
        return ""
    if 11 <= number % 100 <= 14:
        form = many
    elif number % 10 == 1:
        form = one
    elif 2 <= number % 10 <= 4:
        form = few
    else:
        form = many
    return f"{number} {form}"


def td_convert(td):
    days = td.days
    hours, minutes, seconds = [
        int(v) for v in str(timedelta(seconds=td.seconds)).split(":")
    ]
    microseconds = td.microseconds

    parts = (
        _plural(days, "день", "дня", "дней"),
        _plural(hours, "час", "часа", "часов"),
        _plural(minutes, "минута", "минуты", "минут"),
        _plural(seconds, "секунда", "секунды", "секунд"),
        _plural(microseconds, "микросекунда", "микросекунды", "микросекунд"),
    )
    return " ".join(part for part in parts if part)


MAX_DICE_SIDES = 1_000_000


def roll_custom_dice(text: str) -> str | None:
    match = re.search(r"\bкубик\s+([0-9]+)\b(?![.,]\d)", text, re.IGNORECASE)
    if not match:
        return None
    digits = match[1].lstrip("0") or "0"
    sides = int(digits) if len(digits) <= len(str(MAX_DICE_SIDES)) else None
    if sides is None or not 2 <= sides <= MAX_DICE_SIDES:
        return f"Укажите число граней от 2 до {MAX_DICE_SIDES}."
    if sides == 6:
        return "default"
    return f"Я кинул {sides}-гранный кубик.\nВыпало {random.randint(1, sides)}"
