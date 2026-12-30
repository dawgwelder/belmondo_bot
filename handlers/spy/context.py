"""Spy Clicker Telegram context."""
from __future__ import annotations

import asyncio
from weakref import WeakValueDictionary

from telegram.ext import ContextTypes
from spy_game.narrator import Narrator, TemplateNarrator
from spy_game.service import SpyGameService


def _event_lock(context, event_id: str) -> asyncio.Lock:
    """Keep edits ordered while any owner or waiter still holds the lock."""
    data = context.bot_data
    if "spy_event_edit_locks" not in data:
        data["spy_event_edit_locks"] = WeakValueDictionary()
    return data["spy_event_edit_locks"].setdefault(event_id, asyncio.Lock())


def _service(context: ContextTypes.DEFAULT_TYPE) -> SpyGameService:
    service = context.bot_data.get("spy_game")
    if not isinstance(service, SpyGameService):
        raise RuntimeError("Spy Game service is unavailable")
    return service


def _narrator(context: ContextTypes.DEFAULT_TYPE) -> Narrator:
    narrator = context.bot_data.get("spy_narrator")
    return narrator if narrator is not None else TemplateNarrator()
