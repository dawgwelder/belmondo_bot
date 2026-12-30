"""Content commands and trigger delivery with temporary synthetic media."""

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import const
import handlers.content as content
import media_assets
import triggers
from processors import media, process_special_commands, squad
from time_utils import MOSCOW


@pytest.fixture
def chat(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    message = SimpleNamespace(message_id=7, chat_id=1, reply_to_message=None)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=1),
        message=message,
        effective_message=message,
        effective_user=SimpleNamespace(username="first", full_name="Первый"),
    )
    return update, SimpleNamespace(bot=AsyncMock(), chat_data={}, bot_data={})


def write_asset(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"synthetic")


@pytest.mark.asyncio
async def test_zavod_calendar_day_boundaries_and_repeat(chat, monkeypatch):
    update, context = chat
    write_asset(media_assets.ZAVOD_PHOTOS[1])

    async def request(day, hour, minute=0):
        now = datetime(2026, 12, day, hour, minute, tzinfo=MOSCOW)
        monkeypatch.setattr(content, "moscow_now", lambda: now)
        await content.send_morning(update, context)

    await request(10, 3, 59)
    assert "04:00" in context.bot.send_message.call_args.kwargs["text"]
    assert context.chat_data["zavod_winner"] is None
    await request(10, 11, 59)
    assert "@first" in context.bot.send_photo.call_args.kwargs["caption"]
    update.effective_user = SimpleNamespace(
        username=None, full_name="Участник без ника"
    )
    await request(11, 3, 59)
    assert "04:00" in context.bot.send_message.call_args.kwargs["text"]
    await request(11, 4)
    assert "Участник без ника" in context.bot.send_photo.call_args.kwargs["caption"]
    assert "@None" not in context.bot.send_photo.call_args.kwargs["caption"]
    update.effective_user.username = "other"
    for hour in (8, 11, 12, 23):
        await request(11, hour)
        assert "Участник без ника" in context.bot.send_message.call_args.kwargs["text"]
    await request(12, 12)
    assert "04:00" in context.bot.send_message.call_args.kwargs["text"]
    assert context.bot.send_photo.await_count == 2


@pytest.mark.asyncio
async def test_zavod_overlapping_requests_share_one_winner(chat, monkeypatch):
    update, context = chat
    write_asset(media_assets.ZAVOD_PHOTOS[0])
    monkeypatch.setattr(
        content, "moscow_now", lambda: datetime(2026, 12, 10, 4, tzinfo=MOSCOW)
    )
    await asyncio.gather(
        content.send_morning(update, context), content.send_morning(update, context)
    )
    context.bot.send_photo.assert_awaited_once()
    assert "@first" in context.bot.send_message.call_args.kwargs["text"]


@pytest.mark.asyncio
async def test_zavod_records_only_delivered_winner_and_can_fall_back_to_text(
    chat, monkeypatch
):
    update, context = chat
    now = datetime(2026, 12, 10, 8, tzinfo=MOSCOW)
    monkeypatch.setattr(content, "moscow_now", lambda: now)
    write_asset(media_assets.ZAVOD_PHOTOS[0])
    context.bot.send_photo.side_effect = RuntimeError("offline")
    with pytest.raises(RuntimeError, match="offline"):
        await content.send_morning(update, context)
    assert context.chat_data["zavod_winner"] is None
    monkeypatch.setattr(content, "ZAVOD_PHOTOS", ("missing.jpeg",))
    await content.send_morning(update, context)
    assert "@first" in context.bot.send_message.call_args.kwargs["text"]
    assert context.chat_data["zavod_winner"] == (now.date(), "@first")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "methods"),
    [
        ("img:a.jpg", ["send_photo"]),
        ("sticker:s.webp", ["send_sticker"]),
        (
            "img:a.jpg | привет | sticker:s.webp",
            ["send_photo", "send_message", "send_sticker"],
        ),
        (
            "привет | sticker:s.webp | img:a.jpg",
            ["send_message", "send_sticker", "send_photo"],
        ),
        (
            "sticker:s.webp || img:a.jpg | привет",
            ["send_sticker", "send_photo", "send_message"],
        ),
    ],
)
async def test_trigger_media_order_and_prefixes(chat, answer, methods):
    update, context = chat
    write_asset("a.jpg")
    write_asset("s.webp")
    kind = triggers.get_trigger_type(answer)
    assert (kind == "mixed") == ("|" in answer)
    await triggers.process_trigger_response(update, context, answer, kind)
    calls = context.bot.mock_calls
    assert [entry[0] for entry in calls] == methods
    for entry in calls:
        if entry[0] == "send_message":
            assert entry.kwargs["text"] == "привет"
        else:
            assert entry.kwargs[entry[0].removeprefix("send_")] == b"synthetic"


@pytest.mark.asyncio
async def test_missing_resources_warn_at_start_and_do_not_stop_mixed_response(
    chat,
    monkeypatch,
    caplog,
):
    update, context = chat
    answer = "img:missing.jpg | следом | sticker:s.webp"
    monkeypatch.setattr(triggers, "speaking", {"test": {"answers": [answer]}})
    write_asset("s.webp")
    write_asset("img/goblin/a.jpeg")
    media_assets.check_media_resources(triggers.trigger_media_paths())
    for name in (
        *media_assets.DAY_STICKERS,
        "missing.jpg",
        media_assets.YANDEX,
        "img/goblin/*.mp4",
    ):
        assert name in caplog.text
    assert "s.webp" not in caplog.text
    assert "img/goblin/*.jpeg" not in caplog.text
    await triggers.process_trigger_response(update, context, answer)
    assert [
        entry.kwargs["text"] for entry in context.bot.send_message.await_args_list
    ] == [
        "Не удалось загрузить медиафайл.",
        "следом",
    ]
    context.bot.send_sticker.assert_awaited_once()


@pytest.mark.asyncio
async def test_day_uses_moscow_weekday(chat, monkeypatch):
    update, context = chat
    for day in range(7):
        now = datetime(2026, 12, 7 + day, 0, 1, tzinfo=MOSCOW)
        monkeypatch.setattr(content, "moscow_now", lambda: now)
        path = Path(f"img/eva/{day}.webp")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bytes([day]))
        await content.show_day(update, context)
        assert context.bot.send_sticker.call_args.kwargs["sticker"] == bytes([day])


@pytest.mark.asyncio
async def test_day_and_keyword_fallback_when_assets_are_missing(chat, monkeypatch):
    update, context = chat
    await content.show_day(update, context)
    assert "Стикер дня" in context.bot.send_message.call_args.kwargs["text"]
    await media.process_sticker_responses(update, context, "хуяндекс")
    assert "медиафайл" in context.bot.send_message.call_args.kwargs["text"]
    await media.process_sticker_responses(update, context, "спокойной ночи")
    assert context.bot.send_message.await_count == 3
    context.bot.send_sticker.assert_not_awaited()
    write_asset(media_assets.NZ_PHOTOS[1])
    await media.process_media_responses(update, context, "нацист")
    context.bot.send_photo.assert_awaited_once()
    write_asset("img/goblin/a.mp4")
    monkeypatch.setattr(content.random, "choice", lambda choices: choices[0])
    await content.send_goblin(update, context)
    context.bot.send_animation.assert_awaited_once()


@pytest.mark.asyncio
async def test_special_dice_does_not_convert_negative_or_decimal_by_removing_punctuation(
    chat,
):
    update, context = chat
    for raw, clean in (("кубик -6", "кубик 6"), ("кубик 2.5", "кубик 25")):
        update.message.text = raw
        await process_special_commands(update, context, clean)
    context.bot.send_message.assert_not_awaited()
    context.bot.send_dice.assert_not_awaited()
    update.message.text = "Кубик 6!"
    await process_special_commands(update, context, "кубик 6")
    context.bot.send_dice.assert_awaited_once()


@pytest.mark.asyncio
async def test_oxxxy_link_is_sent_without_markdown(chat, monkeypatch):
    update, context = chat
    url = "https://example.com/a_b"
    monkeypatch.setattr(content.random, "choice", lambda choices: url)
    await content.send_oxxxy(update, context)
    kwargs = context.bot.send_message.await_args.kwargs
    assert kwargs.get("parse_mode") is None
    assert kwargs["text"] == url


@pytest.mark.asyncio
async def test_goblin_youtube_link_is_sent_without_markdown(chat, monkeypatch):
    update, context = chat
    url = "https://youtu.be/a_b_c"
    picks = iter(["youtube", url])
    monkeypatch.setattr(content.random, "choice", lambda choices: next(picks))
    await content.send_goblin(update, context)
    kwargs = context.bot.send_message.await_args.kwargs
    assert kwargs["parse_mode"] is None
    assert kwargs["text"] == f"СМОТРЕТЬ ВСЕМ\n{url}"


@pytest.mark.asyncio
async def test_goblin_pasta_keeps_markdown(chat, monkeypatch):
    update, context = chat
    pasta = "Это *жирный* текст"
    picks = iter(["text", pasta])
    monkeypatch.setattr(content.random, "choice", lambda choices: next(picks))
    await content.send_goblin(update, context)
    kwargs = context.bot.send_message.await_args.kwargs
    assert kwargs["parse_mode"] == "markdown"
    assert kwargs["text"] == pasta


def squad_cast(chat, monkeypatch, text):
    update, context = chat
    monkeypatch.setattr(const, "men_squad", [42])
    update.message.from_user = SimpleNamespace(id=42)
    update.message.text = text
    context.application = SimpleNamespace(create_task=Mock())
    send_chant = Mock()
    monkeypatch.setattr(squad, "_send_chant", send_chant)
    return update, context, send_chant


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "count"), [("нахуй баб 25", 10), ("нахуй баб 3", 3)]
)
async def test_squad_chant_reads_the_whole_number(chat, monkeypatch, text, count):
    update, context, send_chant = squad_cast(chat, monkeypatch, text)
    await squad.process_men_squad_message(update, context)
    send_chant.assert_called_once_with(context.bot, 1, count)
    context.application.create_task.assert_called_once_with(
        send_chant.return_value, update=update
    )
    context.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_squad_chant_without_number_reports_bad_cast(chat, monkeypatch):
    update, context, send_chant = squad_cast(chat, monkeypatch, "нахуй баб")
    await squad.process_men_squad_message(update, context)
    context.bot.send_message.assert_awaited_once()
    assert (
        context.bot.send_message.await_args.kwargs["text"]
        == "Ты неправильно накастовал, дебил"
    )
    send_chant.assert_not_called()
    context.application.create_task.assert_not_called()
