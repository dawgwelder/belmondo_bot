"""Last-resort handler for exceptions raised by update handlers and jobs."""

import asyncio

from config import logger

_CALLBACK_TEXT = "Что-то пошло не так. Попробуйте ещё раз."


async def on_error(update, context) -> None:
    error = context.error
    logger.error(
        "unhandled error type=%s update_id=%s",
        type(error).__name__,
        getattr(update, "update_id", None),
        exc_info=(type(error), error, error.__traceback__),
    )
    query = getattr(update, "callback_query", None)
    if query is None:
        return
    try:
        # Stop the button spinner; the action itself is not retried.
        await asyncio.wait_for(query.answer(_CALLBACK_TEXT, show_alert=True), timeout=3)
    except Exception as answer_error:
        logger.warning(
            "unhandled error: callback answer failed error=%s", type(answer_error).__name__
        )
