"""Spy Clicker Telegram jobs."""
from __future__ import annotations

import asyncio
from functools import partial

from telegram import Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import ContextTypes
from config import logger
from handlers.duel import edit_duel_card
from spy_game.telegram_messages import deliver_result, edit_retry_delay
from .chase import render_chase
from .context import _event_lock, _service
from .publication import edit_progress, edit_recruitment, publish_and_attach, show_cooperative
from .event_views import _recruitment_message_text
from .season import publish_week


async def retry_card_edits(context):
    service = _service(context)
    for expired in await service.pending_closures():
        await _deliver_closure(context, service, expired)
    for card in await service.pending_card_edits():
        event_id = card["event_id"]
        try:
            async with _event_lock(context, event_id):
                if card["kind"] == "result":
                    await deliver_result(service, context.bot, event_id)
                    continue
                if not await service.claim_event_delivery(event_id, "progress"):
                    continue
                write = partial(
                    context.bot.edit_message_text,
                    chat_id=card["chat_id"], message_id=card["message_id"],
                )
                if card["event_type"] == "chase":
                    await render_chase(context, service, await service.get_chase(event_id))
                elif card["event_type"] == "recruitment":
                    await edit_recruitment(context, service, event_id, write)
                elif card["event_type"] == "cooperative_operation":
                    await edit_progress(service, event_id, show_cooperative(write, service, event_id))
        except Exception:
            logger.exception("spy_game: card recovery failed event_id=%s", event_id)
    for duel_id in await service.duels.pending_cards():
        try:
            await edit_duel_card(context, duel_id, due=True)
        except Exception:
            logger.exception("duel: card recovery failed duel=%s", duel_id)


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
    try:
        await publish_week(context)
    except Exception:
        logger.exception("spy_game: weekly publication failed")
    for event in result.spawned:
        try:
            await publish_and_attach(context, service, event)
        except Exception:
            logger.exception(
                "spy_game: event publication failed event_id=%s", event.event_id
            )
    for expired in result.expired:
        await _deliver_closure(context, service, expired)


async def _deliver_closure(context, service, expired):
    if expired.result_managed:
        return
    try:
        if await service.claim_event_delivery(expired.event_id, "close"):
            await _close_event(context, service, expired)
    except Exception:
        logger.exception("spy_game: closure failed event_id=%s", expired.event_id)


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
        except (Forbidden, BadRequest) as error:
            logger.warning(
                "spy_game: closure unavailable event_id=%s error=%s",
                expired.event_id, type(error).__name__,
            )
        except Exception as error:
            logger.warning(
                "spy_game: retrying event closure event_id=%s error=%s",
                expired.event_id,
                type(error).__name__,
            )
            await service.defer_event_delivery(
                expired.event_id, "close", edit_retry_delay(error)
            )
            return
        await service.complete_event_delivery(expired.event_id, "close")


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
