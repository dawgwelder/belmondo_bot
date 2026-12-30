"""Handlers for the /horoscope, /horoscope_mail commands and the inline-keyboard callback."""

import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from config import config, logger
from godnoscop.godnoscop_tracker import GodnoscopTracker, horo_list
from guards import pause
from handlers.ai import _background_ai
from horoscope import generate_post

GODNOSCOPE_CALLBACK_PATTERN = r"^(?:" + "|".join(map(re.escape, horo_list)) + r")\Z"


@pause
@_background_ai
async def get_horoscope(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send pre-generated horoscope posts to the chat."""
    try:
        first_post, second_post = await generate_post()
    except Exception as error:
        logger.warning(
            "horoscope_mail: failed to load forecasts error=%s", type(error).__name__
        )
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="Не удалось загрузить гороскопы. Попробуйте позже.",
        )
        return
    logger.info("sending horoscopes")
    await context.bot.send_message(
        chat_id=update.effective_chat.id, text=first_post
    )
    await context.bot.send_message(
        chat_id=update.effective_chat.id, text=second_post
    )


@pause
async def godnoscope(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show horoscope sign selection keyboard."""
    keyboard = [
        [
            InlineKeyboardButton("Овен", callback_data="ОВЕН"),
            InlineKeyboardButton("Телец", callback_data="ТЕЛЕЦ"),
            InlineKeyboardButton("Близнецы", callback_data="БЛИЗНЕЦЫ"),
        ],
        [
            InlineKeyboardButton("Рак", callback_data="РАК"),
            InlineKeyboardButton("Лев", callback_data="ЛЕВ"),
            InlineKeyboardButton("Дева", callback_data="ДЕВА"),
        ],
        [
            InlineKeyboardButton("Весы", callback_data="ВЕСЫ"),
            InlineKeyboardButton("Скорпион", callback_data="СКОРПИОН"),
            InlineKeyboardButton("Стрелец", callback_data="СТРЕЛЕЦ"),
        ],
        [
            InlineKeyboardButton("Козерог", callback_data="КОЗЕРОГ"),
            InlineKeyboardButton("Водолей", callback_data="ВОДОЛЕЙ"),
            InlineKeyboardButton("Рыбы", callback_data="РЫБЫ"),
        ],
    ]

    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("Выбирай:", reply_markup=reply_markup)


@pause
async def button_godnoscope(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Handle horoscope sign selection from the inline keyboard."""
    query = update.callback_query
    if (
        query is None
        or not isinstance(query.data, str)
        or query.data not in horo_list
    ):
        return
    await _send_godnoscope(update, context)


@_background_ai
async def _send_godnoscope(update, context) -> None:
    query = update.callback_query
    await query.answer()

    try:
        if "godnoscop" not in context.bot_data:
            context.bot_data["godnoscop"] = GodnoscopTracker(config)
        message = await context.bot_data["godnoscop"].get_horoscope(query.data)
    except Exception as error:
        logger.warning(
            "button_godnoscope: failed to fetch horoscope for sign=%s error=%s",
            query.data,
            type(error).__name__,
        )
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text="Не удалось получить гороскоп. Попробуйте позже.",
        )
        return

    await context.bot.send_message(
        chat_id=update.effective_chat.id, text=message
    )
