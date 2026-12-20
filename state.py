"""Mutable, process-wide state container.

Kept separate from `const.py` so constants and prompts stay immutable, and
mutable runtime state has an explicit home.

Two scopes are supported:

* ``vars_dict`` — process-wide settings (owner id, bot mode, pause flag).
  Copied into ``application.bot_data`` on startup.
* ``ensure_chat_state(context)`` — lazily initialises per-chat fields on
  ``context.chat_data`` (conversation history, zavod tracker, rate-limit
  buckets, …) so state no longer leaks across chats.
"""

import asyncio
from collections import deque

from telegram.ext import ContextTypes

from const import SELF_ID, SELF_ID_DEV

RECENT_USER_LIMIT = 2048
TRIGGER_INTERVAL_SECONDS = 3

vars_dict = {
    "spam_mode": "medium",
    "paused": False,
    "self_id_dev": SELF_ID_DEV,
    "self_id": SELF_ID,
    "master": 113300226,
}


def ensure_chat_state(context: ContextTypes.DEFAULT_TYPE) -> dict:
    """Populate ``context.chat_data`` with per-chat default fields lazily.

    Returns the ``chat_data`` mapping itself so callers can use it directly.
    Idempotent — missing keys are added, existing ones are preserved.
    """
    chat_data = context.chat_data
    if chat_data is None:
        return {}

    chat_data.setdefault("chat_deque", deque(maxlen=100))
    chat_data.setdefault("msg_deque", deque(maxlen=100))
    chat_data.setdefault("spam_stopper", {})
    chat_data.setdefault("zavod_winner", None)
    chat_data.setdefault("known_chat_users", {})
    chat_data.setdefault("duels", {})
    chat_data.setdefault("roulette_games", {})
    chat_data.setdefault("llm_games", {})
    chat_data.setdefault("llm_game_sessions", {})
    chat_data.setdefault("llm_game_lock", asyncio.Lock())
    return chat_data


def remember_chat_user(context: ContextTypes.DEFAULT_TYPE, user) -> None:
    """Remember a chat member so future @username commands can resolve to a user id."""
    if user is None:
        return
    if user.username:
        users = ensure_chat_state(context)["known_chat_users"]
        key = user.username.lower()
        users.pop(key, None)
        users[key] = user
        if len(users) > RECENT_USER_LIMIT:
            del users[next(iter(users))]


def recent_trigger_input(chat_data, user_id, timestamp) -> bool:
    """Keep only the most recent sender timestamps in the trigger window."""
    senders = chat_data["spam_stopper"]
    previous = senders.pop(user_id, None)
    while senders:
        first = next(iter(senders))
        if (
            len(senders) < RECENT_USER_LIMIT
            and (timestamp - senders[first]).total_seconds() < TRIGGER_INTERVAL_SECONDS
        ):
            break
        del senders[first]
    senders[user_id] = timestamp
    return (
        previous is not None
        and (timestamp - previous).total_seconds() < TRIGGER_INTERVAL_SECONDS
    )
