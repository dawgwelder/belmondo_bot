"""Compact Telegram messages after an event closes."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from functools import partial

from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError

from config import logger


async def answer_callback(query, *args, **kwargs) -> bool:
    """A lost popup must not interrupt an already committed action."""
    try:
        await asyncio.wait_for(query.answer(*args, **kwargs), timeout=3)
        return True
    except Exception as error:
        logger.warning(
            "spy_game: callback answer failed message_id=%s error=%s",
            getattr(getattr(query, "message", None), "message_id", None),
            type(error).__name__,
        )
        return False


def edit_retry_delay(error: Exception) -> timedelta:
    if isinstance(error, RetryAfter):
        delay = error.retry_after
        return delay if isinstance(delay, timedelta) else timedelta(seconds=delay)
    return timedelta(seconds=3)


async def retry_edit(edit, *args, **kwargs):
    """Retry only an idempotent Telegram edit, never the game action."""
    for attempt in range(2):
        try:
            return await asyncio.wait_for(edit(*args, **kwargs), timeout=6)
        except BadRequest as error:
            if "message is not modified" in str(error).lower():
                return
            raise
        except (NetworkError, OSError, asyncio.TimeoutError):
            if attempt:
                raise
            await asyncio.sleep(0.3)


async def clear_stale_keyboard(service, update, event_id):
    """Old cards may predate the delivery queue. Preserve any existing result."""
    query = update.callback_query
    if not getattr(getattr(query, "message", None), "reply_markup", None):
        return
    if await service.is_closed_card(event_id, update.effective_chat.id, query.message.message_id):
        try:
            await retry_edit(query.edit_message_reply_markup, reply_markup=None)
        except (TelegramError, OSError, asyncio.TimeoutError) as error:
            logger.warning(
                "spy_game: stale keyboard event_id=%s error=%s", event_id, type(error).__name__
            )


async def _edit_closed_message(edit_text, edit_markup, text: str) -> bool:
    try:
        await edit_text(text=text, reply_markup=None)
        return True
    except BadRequest as error:
        if "message is not modified" in str(error).lower():
            return True
        if "message to edit not found" in str(error).lower():
            return False
    logger.warning("spy_game: could not compact closed event message")
    try:
        await edit_markup(reply_markup=None)
    except BadRequest:
        logger.warning("spy_game: cannot remove closed event keyboard")
    return False


async def compact_event_message(
    bot, chat_id: int, message_id: int | None, text: str
) -> bool:
    if message_id is None:
        return False
    return await _edit_closed_message(
        partial(bot.edit_message_text, chat_id=chat_id, message_id=message_id),
        partial(bot.edit_message_reply_markup, chat_id=chat_id, message_id=message_id),
        text,
    )


async def compact_event_query(query, text: str) -> bool:
    try:
        return await _edit_closed_message(
            partial(retry_edit, query.edit_message_text),
            partial(retry_edit, query.edit_message_reply_markup),
            text,
        )
    except (TelegramError, asyncio.TimeoutError, OSError) as error:
        logger.warning("spy_game: callback edit failed error=%s", type(error).__name__)
        return False


async def publish_event_result(
    bot, chat_id: int, message_id: int | None, text: str
) -> None:
    if not await compact_event_message(bot, chat_id, message_id, text):
        await bot.send_message(chat_id=chat_id, text=text)


async def deliver_result(service, bot, event_id: str, text: str | None = None):
    """Only the delivery lease holder edits the stored event message."""
    card = await service.claim_event_result(event_id, text)
    if card is None:
        return
    try:
        text = card["text"]
        if not text:
            # A restart between settlement and formatting left no public copy.
            if card["event_type"] == "recruitment":
                progress = await service.get_recruitment_progress(event_id)
                text = "✅ Набор завершён."
                if progress.usernames:
                    text += "\nПодтверждены: " + ", ".join(progress.usernames)
            else:
                text = "Событие завершено."
                if card["username"] and card["event_type"] != "cooperative_operation":
                    text += " Агент: @" + card["username"].lstrip("@")
        await asyncio.wait_for(
            publish_event_result(bot, card["chat_id"], card["message_id"], text),
            timeout=15,
        )
    except (Forbidden, BadRequest) as error:
        logger.warning(
            "spy_game: result unavailable event_id=%s error=%s", event_id, type(error).__name__
        )
        await service.complete_event_delivery(event_id, "result")
        return
    except Exception as error:
        delay = edit_retry_delay(error)
        logger.warning(
            "spy_game: result retry event_id=%s error=%s delay=%s",
            event_id, type(error).__name__, delay.total_seconds(),
        )
        await service.defer_event_delivery(event_id, "result", delay)
        return
    await service.complete_event_delivery(event_id, "result")
    logger.info("spy_game: result delivered event_id=%s", event_id)
