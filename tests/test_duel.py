from unittest.mock import AsyncMock

import pytest

import const
from handlers.duel import (
    _duel_ai_messages,
    _extract_json,
    _narrate_wagered_duel,
    _naturalize_judgement_text,
)


def _duel_data():
    return {
        "id": "test",
        "status": "choosing",
        "players": {
            "challenger": {"id": 1, "name": "Challenger"},
            "opponent": {"id": 2, "name": "Opponent"},
        },
        "scenario": {
            "title": "Test",
            "setting": "Test setting",
            "condition": "Test condition",
        },
        "actions": {},
    }


def test_extract_json_from_fenced_response():
    assert _extract_json('```json\n{"winner": "challenger"}\n```') == {
        "winner": "challenger"
    }


def test_duel_ai_messages_always_start_with_belmondo_system_prompt():
    messages = _duel_ai_messages("test prompt")

    assert messages[0] == {"role": "system", "content": const.professional_prompt}
    assert messages[1] == {"role": "user", "content": "test prompt"}


@pytest.mark.asyncio
async def test_failed_narration_uses_server_winner(monkeypatch):
    duel = _duel_data()
    duel["actions"] = {"1": "defend", "2": "defend"}
    monkeypatch.setattr("handlers.duel._request_duel_json", AsyncMock(side_effect=RuntimeError))
    judgement = await _narrate_wagered_duel(duel, "opponent")
    assert "Opponent" in judgement["narration"]
    assert "Challenger" not in judgement["narration"]


def test_judgement_text_replaces_internal_roles_with_player_names():
    duel = _duel_data()
    duel["players"]["challenger"]["name"] = "@dawgwelder"
    duel["players"]["opponent"]["name"] = "@NorthernPenguin"

    text = "Challenger обманул opponent, но OPPONENT попытался ответить."

    assert _naturalize_judgement_text(text, duel) == (
        "@dawgwelder обманул @NorthernPenguin, "
        "но @NorthernPenguin попытался ответить."
    )
