import asyncio
import json
import re
from pathlib import Path

from babel.dates import format_date

from daily_horoscope import save_forecast
from time_utils import moscow_now
from telethon_utils import managed_client


horo_list = [
    "ОВЕН",
    "ТЕЛЕЦ",
    "БЛИЗНЕЦЫ",
    "РАК",
    "ЛЕВ",
    "ДЕВА",
    "ВЕСЫ",
    "СКОРПИОН",
    "СТРЕЛЕЦ",
    "КОЗЕРОГ",
    "ВОДОЛЕЙ",
    "РЫБЫ",
]


class GodnoscopTracker:
    def __init__(self, config):
        self.config = config
        self.path = Path(config["paths"]["gonoscopes_path"])
        self._lock = asyncio.Lock()
        self.godnoscopes = self.load_data()
        self.not_updated_text = "Они еще не проапдейтили гороскопы!"

    @staticmethod
    def get_last_date():
        return moscow_now().date()

    def parse_post(self, post, day=None):
        if not post:
            return None
        sign = post.split(".", 1)[0].strip()
        if sign not in horo_list:
            return None
        day = day or self.get_last_date()
        month = format_date(day, locale="ru", format="d MMMM").split(" ", 1)[1]
        match = re.search(
            rf"(?<!\d)0?{day.day}\s+{month}\b(?:\s+(\d{{4}})\b)?", post, re.IGNORECASE
        )
        if not match or (match[1] and int(match[1]) != day.year):
            return None
        return sign, post

    async def update_godnoscopes(self):
        async with managed_client(self.config) as client:
            day = self.get_last_date()
            posts = {}
            async for message in client.iter_messages("godnoscopp", limit=20):
                parsed = self.parse_post(message.text, day)
                if parsed:
                    # Telethon yields newest first.
                    posts.setdefault(*parsed)
            if self.godnoscopes.get("last_date") == str(day):
                posts = {**self.godnoscopes["data"], **posts}
            self.godnoscopes = {"last_date": str(day), "data": posts}
            self.dump_data()
        return self.godnoscopes

    def load_data(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("data"), dict):
                return data
        except (ValueError, OSError):
            pass
        return {}

    def dump_data(self):
        save_forecast(self.path, self.godnoscopes)

    async def get_horoscope(self, sign):
        async with self._lock:
            if (
                self.godnoscopes.get("last_date") != str(self.get_last_date())
                or sign not in self.godnoscopes["data"]
            ):
                await self.update_godnoscopes()
            return self.godnoscopes["data"].get(sign, f"{sign}: {self.not_updated_text}")
