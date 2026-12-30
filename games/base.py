"""Read the current group-game snapshot for scenario prompts and verdicts."""

from __future__ import annotations

from typing import Any


def player_entries(game: dict[str, Any]) -> list[dict[str, Any]]:
    return [game["players"][str(key)] for key in game["player_order"]]


def move_key(round_num: int) -> str:
    return str(round_num)


def has_move(game: dict[str, Any], user_id: int, round_num: int) -> bool:
    return move_key(round_num) in game["moves"].get(str(user_id), {})


def submitted_player_ids(game: dict[str, Any], round_num: int) -> list[int]:
    submitted: list[int] = []
    for user_id in game["player_order"]:
        if has_move(game, user_id, round_num):
            submitted.append(user_id)
    return submitted


def active_player_ids(game: dict[str, Any]) -> list[int]:
    return list(game.get("active_player_ids") or game["player_order"])


def participants_for_judging(game: dict[str, Any], round_num: int) -> list[dict[str, Any]]:
    submitted = {user_id for user_id in submitted_player_ids(game, round_num)}
    return [player for player in player_entries(game) if player["id"] in submitted]
