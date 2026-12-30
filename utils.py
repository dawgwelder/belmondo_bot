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


def td_convert(td):
    def dummy_converter(number, first, interval, others):
        formatted = ""
        if number:
            end = number % 10
            if 5 <= number <= 20:
                formatted = f"{number} {others} "
            elif end == 1:
                formatted = f"{number} {first} "
            elif 1 < end < 5:
                formatted = f"{number} {interval} "
            else:
                formatted = f"{number} {others} "
        return formatted

    def minutes_convert(minutes):
        formatted = ""
        if minutes:
            if 5 <= minutes <= 20:
                formatted = f"{minutes} минут"
            elif minutes % 10 == 1:
                formatted = f"{minutes} минута"
            elif 2 <= minutes % 10 < 5:
                formatted = f"{minutes} минуты"
            else:
                formatted = f"{minutes} минут"

        return formatted

    days = td.days
    hours, minutes, seconds = [
        int(v) for v in str(timedelta(seconds=td.seconds)).split(":")
    ]
    microseconds = td.microseconds

    return f"{dummy_converter(days, 'день', 'дня', 'дней')} {dummy_converter(hours, 'час', 'часа', 'часов')} {minutes_convert(minutes)} {dummy_converter(seconds, 'секунда', 'секунды', 'секунд')} {dummy_converter(microseconds, 'микросекунда', 'микросекунды', 'микросекунд')}".rstrip()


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
