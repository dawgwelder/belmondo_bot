"""Spy Clicker Telegram jobs."""
from __future__ import annotations

import asyncio

from telegram import Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import ContextTypes
from config import logger
from .context import _event_lock, _service
from .publication import publish_and_attach, retry_delay
from .event_views import _recruitment_message_text
from .season import publish_week


async def track_spy_activity(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> None:
    user = update.effective_user
    chat = update.effective_chat
    if (
        user is None
        or user.is_bot
        or chat is None
        or chat.type not in {"group", "supergroup"}
        or context.bot_data.get("paused", False)
    ):
        return
    await _service(context).record_activity(chat.id, user.id, title=chat.title)


async def spy_game_tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    service = _service(context)
    try:
        result = await service.tick()
    except Exception:
        logger.exception("spy_game: scheduler tick failed")
        return
    for event in result.spawned:
        try:
            await publish_and_attach(context, service, event)
        except Exception:
            logger.exception(
                "spy_game: event publication failed event_id=%s", event.event_id
            )
    for expired in result.expired:
        if expired.result_managed:
            continue
        try:
            if await service.claim_event_delivery(expired.event_id, "close"):
                await _close_event(context, service, expired)
        except Exception:
            logger.exception("spy_game: closure failed event_id=%s", expired.event_id)
    try:
        await publish_week(context)
    except Exception:
        logger.exception("spy_game: weekly publication failed")


async def _close_event(context, service, expired):
    async with _event_lock(context, expired.event_id):
        title = {
            "recruitment": "Набор",
            "dead_drop": "Тайник",
            "intercept": "Перехват",
            "find_mole": "Расследование",
            "cooperative_operation": "Совместная операция",
            "chase": "Погоня",
            "handler": "Встреча с куратором",
            "npc": "Специальная сделка",
            "death_operation": "Смертельная операция",
        }.get(expired.event_type, "Событие")
        text = (
            f"🚫 {title}: событие отменено."
            if expired.cancelled
            else f"⌛ {title}: время истекло."
        )
        if expired.event_type == "recruitment" and not expired.cancelled:
            progress = await service.get_recruitment_progress(expired.event_id)
            if progress is not None:
                text = _recruitment_message_text("", progress)
        try:
            await asyncio.wait_for(
                _edit_expired(context.bot, expired, text), timeout=15
            )
        except Forbidden:
            logger.warning(
                "spy_game: cannot edit inaccessible chat event_id=%s", expired.event_id
            )
        except Exception as error:
            logger.warning(
                "spy_game: retrying event closure event_id=%s error=%s",
                expired.event_id,
                type(error).__name__,
            )
            await service.defer_event_delivery(
                expired.event_id, "close", retry_delay(error)
            )
            return
        await service.mark_event_closed(expired.event_id)


async def _edit_expired(bot, expired, text):
    target = dict(
        chat_id=expired.chat_id, message_id=expired.message_id, reply_markup=None
    )
    try:
        await bot.edit_message_text(text=text, **target)
    except BadRequest as error:
        reason = str(error).lower()
        if "message is not modified" in reason or "message to edit not found" in reason:
            return
        # Some message types allow only a keyboard edit.
        try:
            await bot.edit_message_reply_markup(**target)
        except BadRequest as markup_error:
            reason = str(markup_error).lower()
            if (
                "message is not modified" not in reason
                and "message to edit not found" not in reason
            ):
                raise
