"""Media (photo/sticker) responses to specific keywords in text messages."""

import random
import re

from telegram import Update
from telegram.ext import ContextTypes

import const
import media_assets as media
from media_assets import send_local_media


def _should_send_cola(msg: str) -> bool:
    return "колокол" not in msg.split() and "колокольн" not in msg and "колокол" in msg


def _should_send_elephant(msg: str) -> bool:
    return (
        msg.startswith("слон") and not msg.startswith("слонн") and random.random() < 0.5
    )


async def process_media_responses(
    update: Update, context: ContextTypes.DEFAULT_TYPE, msg: str
) -> None:
    """Process media responses based on message content."""
    if _should_send_cola(msg):
        reply_to = update.message.reply_to_message or update.message
        await send_local_media(
            update,
            context,
            media.COLA,
            "photo",
            reply_to=reply_to.message_id,
            caption=const.colocola,
            parse_mode="markdown",
        )
    if _should_send_elephant(msg):
        reply_to = update.message.reply_to_message or update.message
        await send_local_media(
            update,
            context,
            media.ELEPHANT,
            "photo",
            reply_to=reply_to.message_id,
        )
    if "нацист" in msg:
        await send_local_media(update, context, media.NZ_PHOTOS, "photo")


async def process_sticker_responses(
    update: Update, context: ContextTypes.DEFAULT_TYPE, msg: str
) -> None:
    """Process sticker responses based on message content."""
    if "любителям синтетики" in msg:
        await send_local_media(update, context, media.GM, "sticker")
    if msg == "вот так вот":
        await send_local_media(update, context, media.NEVSKY, "photo")
    if msg == "доброе утро":
        await send_local_media(update, context, media.GM_SHUE, "sticker")
    if "хуяндекс" in msg:
        await send_local_media(update, context, media.YANDEX, "sticker")
    if re.search(
        r"\b(?:спокойной?|доброй?|сладкой?|ой)\s+(?:ночи|ночки|ночью)\b",
        msg,
        re.IGNORECASE,
    ):
        await send_local_media(update, context, media.GN, "sticker", fallback="")
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            reply_to_message_id=update.message.message_id,
            text=random.choice(
                ["Good night!", "Спокойной ночи", "Сладких снов", "Покасики!"]
            ),
            parse_mode="markdown",
        )


async def process_zalupa_stickers(
    update: Update, context: ContextTypes.DEFAULT_TYPE, msg: str
) -> None:
    if "залуп" in msg:
        await send_local_media(update, context, media.ZALUPA_STICKERS, "sticker")


async def process_jackpot(
    update: Update, context: ContextTypes.DEFAULT_TYPE, msg: str
) -> None:
    if "джекпот" not in msg:
        return
    await send_local_media(update, context, media.JACKPOT, "sticker", fallback="")
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        reply_to_message_id=update.message.message_id,
        text=random.choice(["*ДЖЕКПОТ!*", "Джекпот! Хуй те в рот!"]),
        parse_mode="markdown",
    )
