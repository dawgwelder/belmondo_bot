"""Telegram-related helpers: streaming OpenAI responses and long-message splitting."""

import asyncio
import logging

import httpx
from telegram.error import BadRequest

from config import TELEGRAM_MAX_MESSAGE_LENGTH, logger

TELEGRAM_API_BASE = "https://api.telegram.org"


class TelegramAPIError(Exception):
    """Transport failure with a safe diagnostic and an explicit retry decision."""

    def __init__(self, reason: str, *, rejected: bool = False):
        self.rejected = rejected
        super().__init__(f"sendRichMessage: {reason}")


def _hide_bot_urls(record: logging.LogRecord) -> bool:
    # HTTPX emits request URLs at INFO before control returns to the caller.
    return "/bot" not in record.getMessage()


logging.getLogger("httpx").addFilter(_hide_bot_urls)


async def _delete_message(context):
    chat_id, message_id = context.job.data
    try:
        await context.bot.delete_message(chat_id, message_id)
    except Exception as error:
        logger.warning("Delayed delete failed: %s", type(error).__name__)


def schedule_delete(context, message, delay: float) -> None:
    """Schedule only immutable identifiers, without retaining the update."""
    if context.job_queue is not None:
        context.job_queue.run_once(
            _delete_message, delay, data=(message.chat_id, message.message_id)
        )


class IncompleteStreamError(RuntimeError):
    """The provider never confirmed a complete answer."""


async def parse_stream(stream):
    """Publish only a complete text response, including when a stream ends early."""
    parts = []
    finished = False
    async for chunk in stream:
        if not chunk.choices:
            continue
        choice = chunk.choices[0]
        if choice.delta.content:
            parts.append(choice.delta.content)
        if choice.finish_reason is not None:
            if choice.finish_reason != "stop":
                raise IncompleteStreamError("Model stopped before completing the response")
            finished = True
    if not finished:
        raise IncompleteStreamError("Stream closed without a stop marker")
    return "".join(parts)


async def send_rich_message(
    token: str,
    chat_id: int,
    blocks: list[dict],
    *,
    reply_markup: dict | None = None,
    base_url: str = TELEGRAM_API_BASE,
    timeout: float = 60.0,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    """Send a Rich Message via Bot API sendRichMessage (httpx, not PTB)."""
    url = f"{base_url}/bot{token}/sendRichMessage"
    payload = {
        "chat_id": chat_id,
        "rich_message": {"blocks": blocks},
    }
    if reply_markup is not None:
        payload["reply_markup"] = reply_markup
    client_kwargs: dict = {"timeout": timeout}
    if transport is not None:
        client_kwargs["transport"] = transport
    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            response = await client.post(url, json=payload)
    except (httpx.HTTPError, httpx.InvalidURL) as error:
        raise TelegramAPIError(type(error).__name__) from None
    if not response.is_success:
        raise TelegramAPIError(
            f"HTTP {response.status_code}", rejected=response.status_code == 400
        )
    try:
        data = response.json()
    except ValueError:
        raise TelegramAPIError("invalid JSON") from None
    if not isinstance(data, dict):
        raise TelegramAPIError("invalid response")
    if not data.get("ok"):
        raise TelegramAPIError(
            "request rejected", rejected=data.get("ok") is False
        )
    return data


async def send_long_message(
    bot,
    chat_id: int,
    text: str,
    parse_mode: str = None,
    reply_to_message_id: int = None,
    max_length: int = TELEGRAM_MAX_MESSAGE_LENGTH,
) -> None:
    """Send a message, splitting it into multiple messages if it exceeds Telegram's limit."""

    async def send_chunk(**kwargs):
        try:
            await bot.send_message(**kwargs)
        except BadRequest as error:
            if not parse_mode or "can't parse entities" not in str(error).lower():
                raise
            logger.warning(
                "send_long_message: invalid %s entities chat_id=%s; retrying as plain text",
                parse_mode,
                chat_id,
            )
            kwargs["parse_mode"] = None
            await bot.send_message(**kwargs)

    if len(text) <= max_length:
        kwargs = {"chat_id": chat_id, "text": text}
        if parse_mode:
            kwargs["parse_mode"] = parse_mode
        if reply_to_message_id:
            kwargs["reply_to_message_id"] = reply_to_message_id
        await send_chunk(**kwargs)
        return

    chunks: list[str] = []
    current_chunk = ""

    for line in text.split("\n"):
        if len(current_chunk) + len(line) + 1 > max_length:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""

            if len(line) > max_length:
                for word in line.split(" "):
                    if len(word) > max_length:
                        if current_chunk:
                            chunks.append(current_chunk)
                            current_chunk = ""
                        for char_idx in range(0, len(word), max_length):
                            chunks.append(word[char_idx : char_idx + max_length])
                    elif len(current_chunk) + len(word) + 1 > max_length:
                        if current_chunk:
                            chunks.append(current_chunk)
                        current_chunk = word
                    else:
                        current_chunk = (
                            current_chunk + " " + word if current_chunk else word
                        )
            else:
                current_chunk = line
        else:
            current_chunk = current_chunk + "\n" + line if current_chunk else line

    if current_chunk:
        chunks.append(current_chunk)

    for i, chunk in enumerate(chunks):
        kwargs = {"chat_id": chat_id, "text": chunk}
        if parse_mode:
            kwargs["parse_mode"] = parse_mode
        if reply_to_message_id and i == 0:
            kwargs["reply_to_message_id"] = reply_to_message_id
        await send_chunk(**kwargs)
        if i < len(chunks) - 1:
            await asyncio.sleep(0.1)
