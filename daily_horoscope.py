"""One completed horoscope per Moscow day for all chats of one bot."""

import asyncio
import json
from contextlib import suppress
from datetime import date
from pathlib import Path
from tempfile import NamedTemporaryFile

from config import logger


class DailyHoroscope:
    def __init__(self, path: Path):
        self.path = path
        self.lock = asyncio.Lock()
        self.day = None
        self.text = ""
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(record, dict) and isinstance(record.get("text"), str):
                self.day = date.fromisoformat(record["date"])
                self.text = record["text"].strip()
        except FileNotFoundError:
            pass
        except (OSError, KeyError, TypeError, ValueError):
            logger.warning("Cannot restore daily horoscope")

    def save(self, day: date, text: str) -> None:
        if not text.strip():
            raise ValueError("Empty horoscope")
        # A failed Telegram delivery must not cause another paid generation.
        self.day, self.text = day, text.strip()
        try:
            save_forecast(self.path, {"date": day.isoformat(), "text": self.text})
        except OSError:
            logger.warning("Daily horoscope saved in memory only")


def save_forecast(path: Path, record: dict) -> None:
    """Replace a complete forecast without leaving a truncated state file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, prefix=path.name, mode="w", encoding="utf-8", delete=False
        ) as output:
            temporary = Path(output.name)
            json.dump(record, output, ensure_ascii=False)
        temporary.replace(path)
    finally:
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)
