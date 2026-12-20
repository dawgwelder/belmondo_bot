"""Spy Clicker Telegram constants."""
from __future__ import annotations

from spy_game.death_mission_ui import MISSION_CALLBACK_PATTERN

SPY_CALLBACK_PATTERN = (
    r"^(?:spy:(?!(?:mission|deathconfirm|sc):)[a-z0-9_]{1,32}:[a-z0-9_]{1,24}"
    r"|spy:title:[0-9]{1,16}_[a-z0-9_]{1,32}"
    r"|spy:sc:[0-6]_[a-f0-9]{16}_(?:open|pick|answer|role|vote)_[a-z0-9_]{1,24}"
    r"|spy:deathconfirm:[a-z0-9_]{1,24}\.[a-f0-9]{20}"
    rf"|{MISSION_CALLBACK_PATTERN})\Z"
)

SPY_HTML5_GAME_PATTERN = r"^[A-Za-z0-9_]{1,64}$"

RECRUITMENT_PROGRESS_MARKER = "📡 ПРОГРЕСС НАБОРА"

ACTIVITY_PROFILE_LABELS = {
    "calm": "спокойный",
    "balanced": "сбалансированный",
    "aggressive": "агрессивный",
}

ACTIVITY_PROFILE_ALIASES = {
    "calm": "calm",
    "balanced": "balanced",
    "aggressive": "aggressive",
    "редко": "calm",
    "норма": "balanced",
    "часто": "aggressive",
}
