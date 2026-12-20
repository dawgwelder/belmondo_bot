"""Local media shared by commands, message processors and JSON triggers."""

import os
import random
from collections.abc import Iterable
from pathlib import Path

import aiofiles

from config import logger

DAY_STICKERS = tuple(f"img/eva/{day}.webp" for day in range(7))
ZAVOD_PHOTOS = ("img/zavodchanin.jpeg", "img/zombie_zavod.jpeg", "img/flower.jpeg")
GOBLIN_EXTENSIONS = {"animation": "mp4", "photo": "jpeg", "sticker": "webp"}
COLA = "img/colocola.jpg"
ELEPHANT = "img/slon.jpg"
NZ_PHOTOS = ("img/nz.jpg", "img/nz_1.jpg")
GM = "img/GM.webp"
NEVSKY = "img/nevsky.jpeg"
GM_SHUE = "img/GM_SHUE.webp"
YANDEX = "img/yandex.webp"
GN = "img/GN.webp"
ZALUPA_STICKERS = ("img/zalupa.webp", "img/zalupa_1.webp")
JACKPOT = "img/jackpot.webp"


def _available(path: str | Path) -> bool:
    try:
        return (
            os.path.isfile(path)
            and os.access(path, os.R_OK)
            and os.path.getsize(path) > 0
        )
    except OSError:
        return False


def goblin_files(kind: str) -> tuple[str, ...]:
    pattern = f"*.{GOBLIN_EXTENSIONS[kind]}"
    return tuple(str(p) for p in Path("img/goblin").glob(pattern) if _available(p))


def check_media_resources(trigger_paths: Iterable[str]) -> None:
    """Warn about optional resources without blocking unrelated commands."""
    paths = (
        *DAY_STICKERS,
        *ZAVOD_PHOTOS,
        COLA,
        ELEPHANT,
        *NZ_PHOTOS,
        GM,
        NEVSKY,
        GM_SHUE,
        YANDEX,
        GN,
        *ZALUPA_STICKERS,
        JACKPOT,
        *trigger_paths,
    )
    missing = {path for path in paths if not _available(path)}
    for kind, extension in GOBLIN_EXTENSIONS.items():
        if not goblin_files(kind):
            missing.add(f"img/goblin/*.{extension}")
    if missing:
        logger.warning("Unavailable local media: %s", ", ".join(sorted(missing)))


async def send_local_media(
    update,
    context,
    source: str | tuple[str, ...],
    kind: str,
    *,
    reply_to: int | None = None,
    caption: str | None = None,
    parse_mode: str | None = None,
    fallback: str = "Не удалось загрузить медиафайл.",
) -> None:
    """Read locally before sending. Telegram delivery errors must reach the caller."""
    chat_id = update.effective_chat.id
    reply_to = reply_to or update.message.message_id
    if isinstance(source, str):
        path = source
    else:
        available = [path for path in source if _available(path)]
        path = random.choice(available) if available else None
    data = None
    if path:
        try:
            async with aiofiles.open(path, "rb") as file:
                data = await file.read()
        except OSError as exc:
            logger.warning("Cannot read media %s (%s)", path, type(exc).__name__)
    if not data:
        if fallback:
            await context.bot.send_message(
                chat_id=chat_id,
                reply_to_message_id=reply_to,
                text=fallback,
            )
        return

    if kind == "sticker":
        await context.bot.send_sticker(chat_id=chat_id, sticker=data)
    elif kind == "animation":
        await context.bot.send_animation(
            chat_id=chat_id,
            reply_to_message_id=reply_to,
            animation=data,
            read_timeout=20,
        )
    else:
        await context.bot.send_photo(
            chat_id=chat_id,
            reply_to_message_id=reply_to,
            photo=data,
            caption=caption,
            parse_mode=parse_mode,
        )
