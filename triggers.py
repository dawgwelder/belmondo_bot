"""Select and send configured text, photo and sticker responses."""

import json
import random
from collections.abc import Iterator

from telegram import Update
from telegram.ext import ContextTypes

import utils
from media_assets import send_local_media

with open("speaking/triggers.json", encoding="utf-8") as f:
    speaking = json.load(f)


def _should_reply(rule: dict, msg: str, user_id: int, spam_mode: str) -> bool:
    # Historical JSON name: these users bypass the probability check.
    always_reply_uids = rule["exclude_uids"]
    if any(word in msg for word in rule["exclude_words"]):
        return False
    if user_id in always_reply_uids:
        return True
    if rule["prob"] == -1:
        return utils.answer_probability(spam_mode)
    return bool(rule["prob"])


def ifs(msg: str = "", _id: int = 0, spam_mode: str = "medium") -> tuple[str, bool]:
    selected = ("", False)
    for rule in speaking.values():
        if not utils.check_is_in(msg, rule["triggers"], exact=rule["exact"]):
            continue
        answer = random.choice(rule["answers"])
        if answer:
            candidate = (answer, _should_reply(rule, msg, _id, spam_mode))
            selected = (
                random.choice([selected, candidate]) if selected[0] else candidate
            )
    return selected


def get_trigger_type(answer: str) -> str:
    """Classify a response or a single part, independently of its extension."""
    if "|" in answer:
        return "mixed"
    if answer.lstrip().startswith("img:"):
        return "image"
    if answer.lstrip().startswith("sticker:"):
        return "sticker"
    return "text"


def _parts(answer: str, trigger_type: str = "text") -> Iterator[tuple[str, str]]:
    for part in answer.split("|"):
        part = part.strip()
        if not part:
            continue
        kind = get_trigger_type(part)
        if kind in ("image", "sticker"):
            part = part.split(":", 1)[1].strip()
        elif trigger_type in ("image", "sticker") and "|" not in answer:
            kind = trigger_type
        yield kind, part


def trigger_media_paths() -> Iterator[str]:
    for rule in speaking.values():
        for answer in rule["answers"]:
            for kind, path in _parts(answer):
                if kind != "text":
                    yield path


async def process_trigger_response(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    trigger_text: str,
    trigger_type: str = "text",
) -> None:
    for kind, part in _parts(trigger_text, trigger_type):
        if kind == "text":
            await context.bot.send_message(
                chat_id=update.effective_chat.id,
                reply_to_message_id=update.message.message_id,
                text=part,
                parse_mode="markdown",
            )
        else:
            await send_local_media(
                update,
                context,
                part,
                "photo" if kind == "image" else "sticker",
            )
