"""AI-powered handlers: process_ai_response, ai_horoscope, tarot, magic_prediction, clear_context."""

import asyncio
import datetime
import json
import random
import re
from collections import deque
from collections.abc import Sequence
from contextlib import asynccontextmanager
from functools import wraps
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

import const
from config import get_client, logger, tz
from daily_horoscope import DailyHoroscope
from time_utils import moscow_now
from guards import ensure_master_in_chat_for_ai, pause
from horoscope import build_ai_horoscope_user_message, generate_tarot_prompt
from state import ensure_chat_state
from telegram_utils import TelegramAPIError, parse_stream, send_long_message, send_rich_message


_WEEKDAYS_RU = (
    "понедельник",
    "вторник",
    "среда",
    "четверг",
    "пятница",
    "суббота",
    "воскресенье",
)


_AI_TIMEOUT_SECONDS = 120


async def _generate_text(messages: list[dict]) -> str:
    stream = await get_client().chat.completions.create(
        model="deepseek-v4-flash",
        reasoning_effort="high",
        extra_body={"thinking": {"type": "enabled"}},
        messages=messages,
        stream=True,
    )
    async with stream:
        return await parse_stream(stream)


def _background_ai(handler):
    """Reserve one AI request per chat without holding up Telegram updates."""
    @wraps(handler)
    async def wrapper(update, context):
        chat_data = ensure_chat_state(context)
        active = chat_data.get("ai_task")
        if active is not None and not active.done():
            if update.callback_query is not None:
                await update.callback_query.answer("Подождите текущий ответ.")
            return

        async def run():
            try:
                await asyncio.wait_for(handler(update, context), _AI_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                logger.warning("%s: AI request timed out", handler.__name__)
                await asyncio.wait_for(
                    context.bot.send_message(
                        chat_id=update.effective_chat.id,
                        text="Ответ занял слишком много времени. Попробуйте ещё раз.",
                    ),
                    timeout=10,
                )
            finally:
                if chat_data.get("ai_task") is asyncio.current_task():
                    chat_data.pop("ai_task", None)

        managed = run()
        try:
            chat_data["ai_task"] = context.application.create_task(
                managed, update=update,
                name=f"ai:{handler.__name__}:{update.effective_chat.id}",
            )
            # PTB may be cancelled before its wrapper starts awaiting our coroutine.
            chat_data["ai_task"].add_done_callback(lambda _: managed.close())
        except Exception:
            managed.close()
            raise

    return wrapper


async def process_ai_response(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Process AI chat responses to bot replies."""
    if not (
        update.message is not None
        and update.message.reply_to_message is not None
        and update.message.from_user is not None
        and update.message.reply_to_message.from_user is not None
        and update.message.reply_to_message.from_user.id
        == context.bot_data["self_id"]
        and update.message.from_user.id not in const.excluded_uids
    ):
        return

    await _process_ai_response(update, context)


@_background_ai
async def _process_ai_response(update, context) -> None:
    if not await ensure_master_in_chat_for_ai(update, context):
        return

    chat_data = ensure_chat_state(context)
    chat_deque = chat_data["chat_deque"]
    current = {"role": "user", "content": update.message.text}
    try:
        text = await _generate_text([
            {"role": "system", "content": const.professional_prompt},
            *list(chat_deque)[-99:],
            current,
        ])
        if not text.strip():
            raise ValueError("Empty model response")
        await send_long_message(
            bot=context.bot,
            chat_id=update.effective_chat.id,
            text=text,
            parse_mode="markdown",
            reply_to_message_id=update.message.message_id,
        )
        chat_deque.extend((current, {"role": "assistant", "content": text}))
        logger.info("AI response sent length=%s", len(text))

    except Exception as error:
        logger.warning(
            "process_ai_response: AI generation failed error=%s", type(error).__name__
        )
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            reply_to_message_id=update.message.message_id,
            text="Извините, произошла ошибка при генерации ответа.",
            parse_mode="markdown",
        )


_PLACEHOLDER_ANIMATION_INTERVAL = 2.8

_AI_HOROSCOPE_PLACEHOLDER = (
    "🔮 Бельмондо разглядывает звёзды… _составляю гороскоп._",
    "🔮 Бельмондо вышел на охоту за Ретроградным Меркурием… _составляю гороскоп._",
    "🔮 Сверяю эфемериды с сигаретой за ухом… _ещё минуту._",
    "🔮 Допрашиваю Марс по поводу вашей удачи… _знаки нервничают._",
    "🔮 Черчу карту неба на салфетке из бистро… _почти готово._",
    "🔮 Перекладываю зодиакальные досье… _составляю гороскоп._",
)
_TAROT_PLACEHOLDER = (
    "🎴 Бельмондо тасует колоду и раскладывает карты… _слушаю шёпот арканов._",
    "🎴 Карты спорят между собой… _навожу порядок в раскладе._",
    "🎴 Переворачиваю арканы лицом вниз… _считаю удачу._",
    "🎴 Сдуваю пыль с колоды… _расклад почти готов._",
)
_ZODIAC_RU = [
    "Овен",
    "Телец",
    "Близнецы",
    "Рак",
    "Лев",
    "Дева",
    "Весы",
    "Скорпион",
    "Стрелец",
    "Козерог",
    "Водолей",
    "Рыбы",
]


async def _send_placeholder(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    text: str,
    *,
    log_prefix: str,
):
    """Send a reply placeholder + typing action; returns the Message or None."""
    placeholder = None
    try:
        placeholder = await context.bot.send_message(
            chat_id=update.effective_chat.id,
            reply_to_message_id=update.message.message_id if update.message else None,
            text=text,
            parse_mode="markdown",
        )
    except Exception:
        logger.warning("%s: failed to send placeholder", log_prefix)

    try:
        await context.bot.send_chat_action(
            chat_id=update.effective_chat.id, action=ChatAction.TYPING
        )
    except asyncio.CancelledError:
        await _delete_placeholder(placeholder, log_prefix)
        raise
    except Exception:
        logger.warning("%s: failed to send chat action", log_prefix)

    return placeholder


async def _cycle_placeholder_text(
    context: ContextTypes.DEFAULT_TYPE,
    placeholder,
    frames: Sequence[str],
    stop: asyncio.Event,
    *,
    interval: float = _PLACEHOLDER_ANIMATION_INTERVAL,
    log_prefix: str = "ai",
    chat_id: int | None = None,
) -> None:
    """Rotate placeholder text until stop is set. Frame 0 is assumed already shown."""
    if placeholder is None or len(frames) < 2:
        await stop.wait()
        return

    idx = 1
    while True:
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            return
        except asyncio.TimeoutError:
            pass

        text = frames[idx % len(frames)]
        idx += 1
        try:
            await placeholder.edit_text(text=text, parse_mode="markdown")
        except Exception:
            logger.debug("%s: placeholder animation edit skipped", log_prefix)

        if chat_id is not None:
            try:
                await context.bot.send_chat_action(
                    chat_id=chat_id, action=ChatAction.TYPING
                )
            except Exception:
                logger.debug("%s: placeholder typing refresh skipped", log_prefix)


@asynccontextmanager
async def _animated_placeholder(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    frames: Sequence[str],
    *,
    log_prefix: str,
    interval: float = _PLACEHOLDER_ANIMATION_INTERVAL,
):
    """Send a placeholder and rotate its text while the caller awaits work."""
    frame_list = [f for f in frames if f]
    if not frame_list:
        yield None
        return

    start = random.randrange(len(frame_list))
    ordered = frame_list[start:] + frame_list[:start]
    placeholder = await _send_placeholder(
        update, context, ordered[0], log_prefix=log_prefix
    )
    stop = asyncio.Event()
    task = asyncio.create_task(
        _cycle_placeholder_text(
            context,
            placeholder,
            ordered,
            stop,
            interval=interval,
            log_prefix=log_prefix,
            chat_id=update.effective_chat.id if update.effective_chat else None,
        )
    )
    try:
        try:
            yield placeholder
        finally:
            stop.set()
            task.cancel()
            result, = await asyncio.gather(task, return_exceptions=True)
            if isinstance(result, Exception):
                logger.warning("%s: placeholder animation failed", log_prefix)
    except asyncio.CancelledError:
        await _delete_placeholder(placeholder, log_prefix)
        raise


async def _delete_placeholder(placeholder, log_prefix):
    if placeholder is not None:
        try:
            await asyncio.wait_for(placeholder.delete(), timeout=5)
        except Exception:
            logger.warning("%s: failed to delete placeholder", log_prefix)


async def _fail_placeholder(
    context: ContextTypes.DEFAULT_TYPE,
    placeholder,
    chat_id: int,
    text: str,
    *,
    log_prefix: str,
) -> None:
    """Edit the placeholder with an error message, or send a new message as fallback."""
    if placeholder is not None:
        try:
            await placeholder.edit_text(text=text, parse_mode="markdown")
            return
        except Exception:
            logger.warning("%s: failed to edit error placeholder", log_prefix)

    await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode="markdown",
    )


_TAROT_SECTION_TITLES = (
    "Прошлое",
    "Настоящее",
    "Будущее",
    "Итог",
    "Совет",
)


def _tarot_section_heading_re() -> re.Pattern[str]:
    titles = "|".join(_TAROT_SECTION_TITLES)
    return re.compile(
        rf"^(?:[-•\s]*)[*_~`\"]*(?:{titles})[*_~`\"]*[.:]?\s*$",
        flags=re.IGNORECASE,
    )


def _normalize_tarot_section_title(line: str) -> str | None:
    cleaned = re.sub(r"^[-•\s]+", "", (line or "").strip())
    cleaned = re.sub(r"^[*_~`\"]+|[*_~`\"]+$", "", cleaned)
    cleaned = cleaned.rstrip(".:").strip()
    for title in _TAROT_SECTION_TITLES:
        if cleaned.lower() == title.lower():
            return title
    return None


def _looks_like_french_footer(text: str) -> bool:
    return bool(re.search(r"[A-Za-zÀ-ÿ][^()\n]*\([^)\n]{3,}\)", (text or "").strip()))


def _parse_tarot_reading(text: str) -> tuple[str, dict[str, str], str]:
    """Split tarot LLM text into intro, named sections, and footer."""
    source = (text or "").strip()
    if not source:
        return "", {}, ""

    heading_re = _tarot_section_heading_re()
    lines = source.splitlines()
    starts: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        title = _normalize_tarot_section_title(line)
        if title is not None and heading_re.match(line.strip()):
            starts.append((idx, title))

    if not starts:
        # No labeled sections — keep body for fallback details; peel French footer.
        if "\n\n" in source:
            head, tail = source.rsplit("\n\n", 1)
            if _looks_like_french_footer(tail):
                return "", {}, tail.strip()
        return "", {}, ""

    intro = "\n".join(lines[: starts[0][0]]).strip()
    sections: dict[str, str] = {}
    for i, (start_idx, title) in enumerate(starts):
        end_idx = starts[i + 1][0] if i + 1 < len(starts) else len(lines)
        body = "\n".join(lines[start_idx + 1 : end_idx]).strip()
        sections[title] = body

    footer = ""
    last_title = starts[-1][1]
    last_body = sections.get(last_title, "")
    if "\n\n" in last_body:
        head, tail = last_body.rsplit("\n\n", 1)
        if _looks_like_french_footer(tail):
            sections[last_title] = head.strip()
            footer = tail.strip()
    return intro, sections, footer


def _tarot_spread_header(spread: list[dict]) -> str:
    lines = ["Расклад:"]
    for card in spread:
        lines.append(
            f"• {card['time'].capitalize()} — {card['card']} ({card['orientation']})"
        )
    return "\n".join(lines)


def build_tarot_blocks(spread: list[dict], text: str) -> list[dict]:
    """Build InputRichMessage blocks for a tarot reading."""
    blocks: list[dict] = [
        {"type": "paragraph", "text": _tarot_spread_header(spread)},
    ]
    intro, sections, footer = _parse_tarot_reading(text)
    if intro:
        blocks.append({"type": "paragraph", "text": intro})

    has_section = False
    for title in _TAROT_SECTION_TITLES:
        body = (sections.get(title) or "").strip()
        if not body:
            continue
        has_section = True
        blocks.append(
            {
                "type": "details",
                "summary": title,
                "blocks": [{"type": "paragraph", "text": body}],
            }
        )

    if not has_section:
        content = (text or "").strip()
        if footer and content.endswith(footer):
            content = content[: -len(footer)].strip()
        if content:
            blocks.append(
                {
                    "type": "details",
                    "summary": "Гадание",
                    "blocks": [{"type": "paragraph", "text": content}],
                }
            )

    if footer:
        blocks.append({"type": "footer", "text": footer})
    return blocks


async def _send_structured(context, chat_id, blocks, plain_text, label):
    if blocks:
        try:
            await send_rich_message(context.bot.token, chat_id, blocks)
            return
        except TelegramAPIError as error:
            logger.warning("%s failed chat_id=%s", error, chat_id)
            rejected = error.rejected
        except Exception as error:
            logger.warning("sendRichMessage failed %s", type(error).__name__)
            rejected = False
        if not rejected:
            # Unknown delivery outcome. Re-sending could publish the answer twice.
            await context.bot.send_message(
                chat_id=chat_id, text=f"Не удалось подтвердить отправку. Проверьте, пришёл ли {label}."
            )
            return
    await send_long_message(context.bot, chat_id, plain_text)


async def _send_tarot_structured(context, chat_id, spread, text):
    await _send_structured(
        context, chat_id, build_tarot_blocks(spread, text),
        _tarot_spread_header(spread) + "\n\n" + text, "расклад",
    )


def _split_horoscope_sections(text: str) -> tuple[str, list[str]]:
    """Split AI horoscope into header and zodiac sections."""
    source = (text or "").strip()
    if not source:
        return "", []

    starts: list[int] = []
    offset = 0
    zodiac_pattern = re.compile(
        rf"^(?:[-•\s]*)[*_~`\"]*(?:{'|'.join(_ZODIAC_RU)})[*_~`\"]*[.:]?(?:\s|$)",
        flags=re.IGNORECASE,
    )

    for line in source.splitlines(keepends=True):
        probe = line.strip()
        if zodiac_pattern.match(probe):
            starts.append(offset)
        offset += len(line)

    if not starts:
        return source, []

    header = source[:starts[0]]
    sections: list[str] = []
    for idx, start in enumerate(starts):
        end = starts[idx + 1] if idx + 1 < len(starts) else len(source)
        section = source[start:end].strip()
        if section:
            sections.append(section)
    return header.strip(), sections


def _split_zodiac_section(section: str) -> tuple[str, str]:
    """Split a zodiac section into sign name and full forecast body.

    Only the sign name is returned as title; the entire forecast — including
    the first sentence — goes into the body.
    """
    source = (section or "").strip()
    if not source:
        return "", ""

    first_line, _, rest = source.partition("\n")
    match = re.match(
        rf"^(?:[-•\s]*)[*_~`\"]*(?P<name>{'|'.join(_ZODIAC_RU)})[*_~`\"]*[.:]?\s*"
        rf"(?P<inline>.*)$",
        first_line.strip(),
        flags=re.IGNORECASE,
    )
    if not match:
        return "", source

    name = _strip_markdown_wrappers(match.group("name").strip())
    parts: list[str] = []
    inline = (match.group("inline") or "").strip()
    if inline:
        parts.append(inline)
    if rest.strip():
        parts.append(rest.strip())
    return name, "\n".join(parts).strip()


def _strip_markdown_wrappers(text: str) -> str:
    """Remove Markdown markers commonly added around zodiac titles."""
    source = text.strip()
    zodiac_name = "|".join(_ZODIAC_RU)
    source = re.sub(
        rf"^[*_~`]+(\s*(?:{zodiac_name})\s*)[*_~`]+",
        r"\1",
        source,
        flags=re.IGNORECASE,
    )
    return re.sub(r"^[*_~`]+|[*_~`]+$", "", source)


def _extract_horoscope_footer(sections: list[str]) -> str:
    """Pull a trailing French phrase+translation from the last zodiac section."""
    if not sections:
        return ""
    last_section = sections[-1]
    if "\n\n" not in last_section:
        return ""
    head, tail = last_section.rsplit("\n\n", 1)
    tail_clean = tail.strip()
    if not _looks_like_french_footer(tail_clean):
        return ""
    sections[-1] = head.strip()
    return tail_clean


def build_ai_horoscope_blocks(text: str) -> list[dict]:
    """Build InputRichMessage blocks for an AI horoscope.

    Skeleton: header paragraph, one collapsed details per sign (summary =
    sign name only), optional footer. Full forecast text lives inside details.
    """
    header, sections = _split_horoscope_sections(text)
    if not sections:
        content = (text or "").strip()
        if not content:
            return []
        return [{"type": "expandable_blockquote", "text": content}]

    footer = _extract_horoscope_footer(sections)
    blocks: list[dict] = []
    if header.strip():
        blocks.append({"type": "paragraph", "text": header.strip()})

    for section in sections:
        title_text, body = _split_zodiac_section(section)
        if not title_text:
            if body:
                blocks.append({"type": "expandable_blockquote", "text": body})
            continue
        if not body:
            blocks.append({"type": "paragraph", "text": title_text})
            continue
        blocks.append(
            {
                "type": "details",
                "summary": title_text,
                "blocks": [{"type": "paragraph", "text": body}],
            }
        )

    if footer:
        blocks.append({"type": "footer", "text": footer})
    return blocks


async def _send_ai_horoscope_structured(context, chat_id, text):
    await _send_structured(
        context, chat_id, build_ai_horoscope_blocks(text), text, "гороскоп"
    )


@pause
@_background_ai
async def ai_horoscope(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Send AI horoscope with a live placeholder message showing progress."""
    if update.effective_user.id in const.excluded_uids:
        return
    if not await ensure_master_in_chat_for_ai(update, context):
        return

    cache = context.bot_data.get("daily_horoscope")
    if cache is None:
        mode = context.bot_data.get("mode", "dev")
        cache = DailyHoroscope(Path("var") / f"ai-horoscope-{mode}.json")
        context.bot_data["daily_horoscope"] = cache

    async with cache.lock:
        today = moscow_now().date()
        if cache.day != today or not cache.text:
            placeholder = None
            try:
                async with _animated_placeholder(
                    update, context, _AI_HOROSCOPE_PLACEHOLDER, log_prefix="ai_horoscope"
                ) as placeholder:
                    prompt = await build_ai_horoscope_user_message(
                        [cache.text] if cache.text else None, day=today
                    )
                    messages = [
                        {"role": "system", "content": const.professional_prompt_ai_horoscope},
                        {"role": "user", "content": prompt},
                    ]
                    cache.save(today, await _generate_text(messages))
            except Exception as error:
                logger.warning(
                    "ai_horoscope: generation failed error=%s", type(error).__name__
                )
                await _fail_placeholder(
                    context, placeholder, update.effective_chat.id,
                    "Не удалось сгенерировать гороскоп. Попробуйте позже.",
                    log_prefix="ai_horoscope",
                )
                return
        else:
            placeholder = None
        text = cache.text

    await _delete_placeholder(placeholder, "ai_horoscope")
    await _send_ai_horoscope_structured(context, update.effective_chat.id, text)


def _build_tarot_spread(deck: list[dict]) -> list[dict]:
    sample = random.sample(deck, k=3)
    result = []
    for card, time in zip(sample, ["прошлое", "настоящее", "будущее"]):
        reversed_flag = random.choice([True, False])
        result.append(
            {
                "card": card["name"],
                "orientation": "перевернутая" if reversed_flag else "прямая",
                "meaning": card["reversed_meaning"]
                if reversed_flag
                else card["upright_meaning"],
                "time": time,
            }
        )
    return result


@pause
@_background_ai
async def tarot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Three-card tarot reading via DeepSeek, with a live status placeholder."""
    if not await ensure_master_in_chat_for_ai(update, context):
        return

    deck = context.bot_data.get("tarot_deck")
    if not deck:
        logger.error("tarot: tarot_deck not initialised in bot_data")
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            reply_to_message_id=update.message.message_id,
            text="Колода таро не загружена. Попробуйте позже.",
            parse_mode="markdown",
        )
        return

    spread = _build_tarot_spread(deck)
    tarot_prompt = generate_tarot_prompt(spread)

    cards_header = "*Расклад:*\n" + "\n".join(
        f"• *{c['time'].capitalize()}* — {c['card']} ({c['orientation']})"
        for c in spread
    )
    tarot_frames = tuple(f"{line}\n\n{cards_header}" for line in _TAROT_PLACEHOLDER)

    request = [
        {"role": "system", "content": const.professional_prompt},
        {"role": "user", "content": tarot_prompt},
    ]

    placeholder = None
    try:
        async with _animated_placeholder(
            update, context, tarot_frames, log_prefix="tarot"
        ) as placeholder:
            text = await _generate_text(request)
    except Exception as error:
        logger.warning("tarot: API error error=%s", type(error).__name__)
        await _fail_placeholder(
            context,
            placeholder,
            update.effective_chat.id,
            "Не удалось сделать расклад. Попробуйте позже.",
            log_prefix="tarot",
        )
        return

    if not (text or "").strip():
        logger.warning("tarot: empty model response")
        await _fail_placeholder(
            context,
            placeholder,
            update.effective_chat.id,
            "Пустой ответ модели. Попробуйте ещё раз.",
            log_prefix="tarot",
        )
        return

    await _delete_placeholder(placeholder, "tarot")
    await _send_tarot_structured(
        context, update.effective_chat.id, spread, text
    )


MAGIC_PREDICTION_CALLBACK = "mp:flip"
_DIVINE_LUCK_ODDS = 9999


def _roll_luck_level() -> int:
    """Roll a luck level in [0, 100] with a 1-in-9999 chance of divine 9999."""
    if random.randint(1, _DIVINE_LUCK_ODDS) == 1:
        return 9999
    return random.randint(0, 100)


def _build_magic_prediction_messages(luck_level: int) -> list[dict]:
    now = datetime.datetime.now(tz)
    weekday_ru = _WEEKDAYS_RU[now.weekday()]
    date_msk = now.strftime("%d.%m.%Y")
    user_content = (
        f"Сегодня по Москве: {weekday_ru}, {date_msk}.\n"
        f"Уровень удачи сегодня — {luck_level}.\n\n"
        "Шкала уровня удачи (`luck_level`):\n"
        "• 0 — ужасный день, всё сыпется из рук;\n"
        "• 50 — обычный серый день, ни плохо ни хорошо;\n"
        "• 100 — великолепный день, всё складывается само;\n"
        "• 9999 — божественная удача, выпадающая раз в 9999 лет, "
        "подчеркни её исключительность.\n\n"
        "Сгенерируй шуточное предсказание на этот день с учётом уровня удачи: "
        "ровно одно или два предложения — намекни, как может пройти день, "
        "чего опасаться или к чему стремиться. Тон и настроение ответа должны "
        "соответствовать уровню удачи. Без списков и без длинных абзацев; "
        "заверши короткой французской фразой с переводом в скобках."
    )
    return [
        {"role": "system", "content": const.professional_prompt},
        {"role": "user", "content": user_content},
    ]


def _magic_prediction_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🪙 Подкинуть монетку", callback_data=MAGIC_PREDICTION_CALLBACK)]]
    )


@pause
async def magic_prediction(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Предложить подкинуть монетку, чтобы получить предсказание."""
    if not await ensure_master_in_chat_for_ai(update, context):
        return

    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        reply_to_message_id=update.message.message_id,
        text="Подкинь монетку, и Бельмондо нашепчет тебе судьбу.",
        reply_markup=_magic_prediction_keyboard(),
    )


@pause
@_background_ai
async def magic_prediction_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Callback for the 'подкинуть монетку' button: roll luck and fetch prediction."""
    query = update.callback_query
    if query is None:
        return
    await query.answer()

    if not await ensure_master_in_chat_for_ai(update, context):
        return

    luck_level = _roll_luck_level()
    logger.info("magic_prediction: luck_level=%s chat=%s", luck_level, update.effective_chat.id)

    try:
        await query.edit_message_text(
            text=f"🪙 Монетка подброшена… уровень удачи: *{luck_level}*.\n_Бельмондо задумался…_",
            parse_mode="markdown",
        )
    except Exception:
        logger.warning("magic_prediction: failed to edit placeholder message")

    try:
        text = await _generate_text(_build_magic_prediction_messages(luck_level))
    except Exception as error:
        logger.warning("magic_prediction: API error error=%s", type(error).__name__)
        try:
            await query.edit_message_text(
                text="Не удалось сгенерировать предсказание. Попробуйте позже.",
                reply_markup=_magic_prediction_keyboard(),
                parse_mode="markdown",
            )
        except Exception:
            logger.warning("magic_prediction: failed to edit error message")
        return

    if not (text or "").strip():
        logger.warning("magic_prediction: empty model response")
        try:
            await query.edit_message_text(
                text="Пустой ответ модели. Попробуйте ещё раз.",
                reply_markup=_magic_prediction_keyboard(),
                parse_mode="markdown",
            )
        except Exception:
            logger.warning("magic_prediction: failed to edit empty-response message")
        return

    header = f"🪙 Уровень удачи: *{luck_level}*\n\n"
    final_text = header + text
    try:
        await query.edit_message_text(text=final_text, parse_mode="markdown")
    except Exception:
        logger.warning(
            "magic_prediction: failed to edit final message, falling back to a new send"
        )
        await send_long_message(
            bot=context.bot,
            chat_id=update.effective_chat.id,
            text=final_text,
            parse_mode="markdown",
        )
    logger.info(
        "magic_prediction: delivered prediction luck_level=%s len=%s",
        luck_level,
        len(text),
    )


@pause
async def clear_context(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Clear AI context."""
    chat_data = ensure_chat_state(context)
    task = chat_data.get("ai_task")
    if task is not None and not task.done():
        task.cancel()
    chat_data["chat_deque"] = deque(maxlen=100)
    await context.bot.send_message(
        chat_id=update.effective_chat.id, text="Контекст очищен"
    )


# kept for a JSON loader used at application startup
def load_tarot_deck(path: str = "tarot_cards.json") -> list[dict]:
    """Load and return the tarot deck once at process start."""
    with open(path) as f:
        return json.load(f)["cards"]
