"""Both Spy entry points should parse the same environment values."""
import os
from pathlib import Path

import pytest

from spy_game.settings import SpySettings
from spy_game.webapp_settings import SpyWebAppSettings


@pytest.mark.parametrize("mode", ["dev", "prod"])
def test_spy_profiles_keep_defaults(monkeypatch, mode):
    monkeypatch.setattr(os, "environ", {})
    assert SpySettings.from_env(mode) == SpySettings(
        mode=mode,
        enabled=False,
        database_path=Path(
            "var/spy-game-dev.sqlite3" if mode == "dev" else "var/spy-game.sqlite3"
        ),
        allowed_chat_ids=frozenset(),
        allow_manual_spawn=mode == "dev",
    )
    assert SpyWebAppSettings.from_env() == SpyWebAppSettings()


@pytest.mark.parametrize(
    "value, expected",
    [
        ("1", True),
        (" Yes ", True),
        ("ON", True),
        ("0", False),
        (" no ", False),
        ("Off", False),
    ],
)
def test_spy_game_and_webapp_parse_overrides(monkeypatch, value, expected):
    monkeypatch.setattr(
        os,
        "environ",
        {
            "SPY_GAME_ENABLED": value,
            "SPY_GAME_ALLOWED_CHAT_IDS": "-10, -20",
            "SPY_GAME_TICK_SECONDS": " 42 ",
            "SPY_GAME_WEBAPP_ENABLED": value,
            "SPY_GAME_HTML5_URL": "https://example.test/g",
            "SPY_GAME_WEBAPP_PORT": " 9000 ",
        },
    )
    game, web = SpySettings.from_env("prod"), SpyWebAppSettings.from_env()
    assert game.enabled is web.enabled is expected
    assert game.allowed_chat_ids == {-10, -20}
    assert game.tick_seconds == 42 and web.port == 9000


@pytest.mark.parametrize(
    "name, reason",
    [
        ("SPY_GAME_ENABLED", "a boolean"),
        ("SPY_GAME_TICK_SECONDS", "an integer"),
        ("SPY_GAME_WEBAPP_ENABLED", "a boolean"),
        ("SPY_GAME_WEBAPP_PORT", "an integer"),
    ],
)
def test_invalid_spy_values_name_the_setting(monkeypatch, name, reason):
    monkeypatch.setattr(os, "environ", {name: "bad"})
    with pytest.raises(ValueError, match=f"^{name} must be {reason}$"):
        SpySettings.from_env("dev")
        SpyWebAppSettings.from_env()
