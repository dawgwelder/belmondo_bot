"""Configuration is loaded explicitly at startup, never during imports."""

from configparser import ConfigParser, Error
from pathlib import Path

from openai import AsyncOpenAI

from logger import get_logger
from time_utils import MOSCOW

logger = get_logger("Belmondo Logger")
config = ConfigParser(interpolation=None)
tz = MOSCOW
TELEGRAM_MAX_MESSAGE_LENGTH = 4096
_client: AsyncOpenAI | None = None


def load_config(path: str | Path = "auth.conf") -> None:
    try:
        config.clear()
        with open(path, encoding="utf-8") as source:
            config.read_file(source)
    except (OSError, Error, UnicodeError):
        raise ValueError("Cannot load auth.conf") from None
    if not config.get("auth", "openai_api_key", fallback="").strip():
        raise ValueError("Missing auth.openai_api_key")
    keys = ("phone", "api_id", "api_hash")
    if any(config.has_option("auth", key) for key in keys):
        for key in keys:
            if not config.get("auth", key, fallback="").strip():
                raise ValueError(f"Missing auth.{key} for Telethon")
        if not config["auth"]["api_id"].isdecimal():
            raise ValueError("Invalid auth.api_id")
    if not config.has_section("paths"):
        config.add_section("paths")
    if not config.get("paths", "gonoscopes_path", fallback="").strip():
        config["paths"]["gonoscopes_path"] = "godnoscop/curr.json"


def get_client() -> AsyncOpenAI:
    global _client
    if _client is None:
        _client = AsyncOpenAI(
            api_key=config["auth"]["openai_api_key"],
            base_url="https://api.deepseek.com",
        )
    return _client


async def close_client() -> None:
    global _client
    client, _client = _client, None
    if client is not None:
        await client.close()
