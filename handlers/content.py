"""Content commands: /oxxxy, /goblin, /zavod, /day, /holiday."""

import asyncio
import random

from telegram import Update
from telegram.ext import ContextTypes

import const
from config import logger
from guards import pause
from media_assets import (
    DAY_STICKERS,
    GOBLIN_EXTENSIONS,
    ZAVOD_PHOTOS,
    goblin_files,
    send_local_media,
)
from oxxxy_urls import oxxxy_playlist
from site_parser import get_holidays
from state import ensure_chat_state
from time_utils import moscow_now


@pause
async def send_oxxxy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send random Oxxxy mashup URL."""
    url = random.choice(oxxxy_playlist)
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        reply_to_message_id=update.message.message_id,
        text=url,
        parse_mode="markdown",
    )
    logger.info(f"send_oxxxy: oxxy mashup {url} sent")


@pause
async def send_goblin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send random goblin content."""
    mode = random.choice([*GOBLIN_EXTENSIONS, "text", "youtube"])
    if mode in GOBLIN_EXTENSIONS:
        await send_local_media(update, context, goblin_files(mode), mode)
        return
    text = (
        random.choice(const.goblin_pasta)
        if mode == "text"
        else f"СМОТРЕТЬ ВСЕМ\n{random.choice(const.goblin_urls)}"
    )
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        reply_to_message_id=update.message.message_id,
        text=text,
        parse_mode="markdown",
    )


@pause
async def send_morning(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Choose one winner per Moscow morning in this chat."""
    chat_data = ensure_chat_state(context)
    async with chat_data.setdefault("zavod_lock", asyncio.Lock()):
        await _show_zavod_winner(update, context, chat_data)


async def _show_zavod_winner(update, context, chat_data) -> None:
    now = moscow_now()
    today = now.date()
    winner = chat_data.get("zavod_winner")
    if winner and winner[0] == today:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=f"Поздно, другалёчек!\nОфисчанин/Заводчанин дня - {winner[1]}!",
        )
        return
    if not 4 <= now.hour < 12:
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="Заводчанина дня выбираем с 04:00 до 12:00 по Москве.",
        )
        return

    user = update.effective_user
    name = (
        f"@{user.username}"
        if user and user.username
        else getattr(user, "full_name", None)
    )
    name = name or "участник без ника"
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        reply_to_message_id=update.message.message_id,
        text="Русские, в офис / на завод!\n..._loading_...",
        parse_mode="markdown",
    )
    caption = f"Офисчанин/Заводчанин дня - {name}!"
    await send_local_media(
        update,
        context,
        ZAVOD_PHOTOS,
        "photo",
        caption=caption,
        fallback=caption,
    )
    chat_data["zavod_winner"] = (today, name)


@pause
async def show_day(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show day-specific sticker."""
    sticker = DAY_STICKERS[moscow_now().weekday()]
    await send_local_media(
        update,
        context,
        sticker,
        "sticker",
        fallback="Стикер дня пока недоступен.",
    )


@pause
async def show_holidays(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show current holidays."""
    dt = moscow_now()
    text = get_holidays(dt)

    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=text,
        parse_mode="markdown",
    )
    logger.info("show_day: sent holidays list")
