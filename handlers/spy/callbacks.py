"""Spy Clicker Telegram callbacks."""
from __future__ import annotations

import re

from telegram import Update
from telegram.ext import ContextTypes
from spy_game.telegram_messages import answer_callback
from .callback_contacts import handle_exchange, handle_npc
from .callback_economy import (
    handle_agency,
    handle_agency_found,
    handle_contact,
    handle_equip,
    handle_prestige,
    handle_unequip,
)
from .callback_investigation import handle_brief, handle_intercept, handle_mole, handle_search
from .callback_menu import handle_menu
from .callback_operations import handle_cooperate, handle_death
from .chase import handle_chase
from .callback_recruitment import handle_claim
from .constants import SPY_CALLBACK_PATTERN
from .context import _service
from .missions import _death_mission_callback
from .achievements import handle_archive
from .season import handle_private, handle_season


def _is_group(chat) -> bool:
    return getattr(chat, "type", None) in {"group", "supergroup"}


async def spy_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    chat = update.effective_chat
    if query is None or user is None or chat is None:
        return
    if not isinstance(query.data, str) or not re.fullmatch(SPY_CALLBACK_PATTERN, query.data):
        await answer_callback(query, "Некорректный сигнал.", show_alert=True)
        return
    _, category, value = query.data.split(":", 2)
    service = _service(context)
    if _is_group(chat) and not getattr(user, "is_bot", False):
        await service.touch_member(
            chat.id, user.id, title=getattr(chat, "title", None)
        )
    handler = EXACT_ACTIONS.get(category)
    if handler is None:
        handler = next(
            (
                candidate
                for prefix, candidate in PREFIX_ACTIONS
                if category.startswith(prefix)
            ),
            None,
        )
    if handler is None:
        await answer_callback(query, "Неизвестное действие.", show_alert=True)
        return
    await handler(update, context, category, value)


EXACT_ACTIONS = {
    "s2": handle_season,
    "sc": handle_private,
    "ach": handle_archive,
    "title": handle_archive,
    "deathmenu": _death_mission_callback,
    "mission": _death_mission_callback,
    "menu": handle_menu,
    "agency": handle_agency,
    "agency_found": handle_agency_found,
    "equip": handle_equip,
    "unequip": handle_unequip,
    "search": handle_search,
    "cooperate": handle_cooperate,
    "pairexit": handle_cooperate,
    "brief_dead_drop": handle_brief,
    "brief_intercept": handle_brief,
    "chase": handle_chase,
    "death": handle_death,
    "deathconfirm": handle_death,
    "prestige": handle_prestige,
    "claim": handle_claim,
}

PREFIX_ACTIONS = (
    ("contact_", handle_contact),
    ("mole_", handle_mole),
    ("intercept_", handle_intercept),
    ("npc_", handle_npc),
    ("exchange_", handle_exchange),
)
