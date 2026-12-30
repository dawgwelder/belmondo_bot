"""Fetch recent chat text messages via Telethon for /tldr."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from telethon_utils import managed_client

from tldr.summarize import ChatMessage, filter_text_messages


def sender_display_name(sender: Any) -> str:
    if sender is None:
        return "Кто-то"
    username = (getattr(sender, "username", None) or "").strip()
    if username:
        return username
    title = getattr(sender, "title", None)
    if title:
        return str(title).strip() or "Кто-то"
    return "Кто-то"


def is_bot_sender(sender: Any) -> bool:
    """True when Telethon sender is a User flagged as bot."""
    if sender is None:
        return False
    return bool(getattr(sender, "bot", False))


def message_to_chat_message(message: Any, *, sender: Any = None) -> ChatMessage | None:
    text = getattr(message, "text", None)
    if text is None or not str(text).strip():
        return None
    if sender is None:
        sender = getattr(message, "sender", None)
    return ChatMessage(
        message_id=int(getattr(message, "id")),
        sender_name=sender_display_name(sender),
        text=str(text),
        is_bot=is_bot_sender(sender),
    )


async def fetch_chat_text_messages(
    chat_id: int,
    limit: int,
    *,
    exclude_message_id: int | None = None,
    before_date: datetime | None = None,
    config=None,
) -> list[ChatMessage]:
    """Load up to ``limit`` recent messages and return chronological text-only rows."""
    if config is None:
        from config import config as app_config

        config = app_config

    boundary = {}
    if exclude_message_id is not None:
        boundary["offset_id"] = exclude_message_id
    elif before_date is not None:
        # Basic groups and private chats use account-specific message IDs.
        boundary["offset_date"] = before_date
    async with managed_client(config) as client:
        collected: list[ChatMessage] = []
        async for message in client.iter_messages(chat_id, limit=limit, **boundary):
            if exclude_message_id is not None and message.id >= exclude_message_id:
                continue
            sender = getattr(message, "sender", None)
            if sender is None:
                try:
                    sender = await message.get_sender()
                except Exception:
                    sender = None
            row = message_to_chat_message(message, sender=sender)
            if row is not None:
                collected.append(row)
        collected.reverse()
        return filter_text_messages(
            collected, exclude_message_id=exclude_message_id
        )
