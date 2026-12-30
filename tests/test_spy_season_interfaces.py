"""End-to-end adapters with a real service, local SQLite and fake Telegram."""
import asyncio
import json
import re
from datetime import datetime, timedelta
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiohttp import web
from telegram.error import BadRequest, Forbidden, RetryAfter, TimedOut

from handlers.spy import season as telegram_season
from handlers.spy.callbacks import spy_callback
from handlers.spy.constants import SPY_CALLBACK_PATTERN
from spy_game import season_admin, seasons
from spy_game.service import SpyGameService
from spy_game.webapp import SpyWebAppServer
from test_spy_webapp import (
    BOT_TOKEN,
    CHAT_ID,
    USER_ID,
    game_settings,
    web_settings,
    request,
    join,
    make_init_data,
)
from time_utils import MOSCOW

START = datetime(2026, 12, 21, tzinfo=MOSCOW)
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def context(tmp_path, monkeypatch):
    clock = SimpleNamespace(now=START)
    monkeypatch.setattr(season_admin, "moscow_now", lambda: clock.now)
    monkeypatch.setattr("spy_game.service.moscow_now", lambda: clock.now)
    monkeypatch.setattr("spy_game.use_cases.seasons.moscow_now", lambda: clock.now)
    game = SpyGameService(game_settings(tmp_path))
    await game.initialize()
    await game.enable_chat(CHAT_ID)
    await join(game, title="Сеть")
    await game.get_profile(user_id=USER_ID, username="bond", display_name="Private name")
    before = START - timedelta(minutes=2)
    await game.database.transaction(lambda c: seasons.prepare(c, START, before))
    await game.database.transaction(lambda c: seasons.freeze(c, before))
    ids = count(122)
    bot = SimpleNamespace(
        username="spy_test_bot",
        token=BOT_TOKEN,
        send_message=AsyncMock(side_effect=lambda *a, **kw: SimpleNamespace(message_id=next(ids))),
        edit_message_text=AsyncMock(),
    )
    data = {"spy_game": game, "spy_webapp": SpyWebAppServer(game, BOT_TOKEN, web_settings())}
    try:
        yield SimpleNamespace(bot=bot, args=["spycase"], clock=clock, bot_data=data)
    finally:
        await data["spy_game"].close()


async def restart(context):
    game = context.bot_data["spy_game"]
    await game.close()
    restarted = SpyGameService(game.settings)
    context.bot_data["spy_game"] = restarted
    context.bot_data["spy_webapp"] = SpyWebAppServer(restarted, BOT_TOKEN, web_settings())
    await restarted.initialize()


def admin(context, *args):
    db = context.bot_data["spy_game"].settings.database_path
    return season_admin.main(["--db", str(db), *args])


async def post_state(context, week=1):
    row = await context.bot_data["spy_game"].database.read(
        lambda c: c.execute(
            """SELECT announcement_id, message_id, sending FROM season_posts
               WHERE chat_id=? AND week=?""",
            (CHAT_ID, week),
        ).fetchone()
    )
    return tuple(row) if row else None


def update(data=None, *, uid=USER_ID, group=True):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(
            id=CHAT_ID if group else uid, title="Сеть", type="group" if group else "private"
        ),
        effective_user=SimpleNamespace(
            id=uid, username="bond", full_name="Private name", is_bot=False
        ),
        callback_query=SimpleNamespace(
            data=data, answer=AsyncMock(), edit_message_text=AsyncMock()
        ),
    )


def buttons(call):
    buttons = [button for row in call.kwargs["reply_markup"].inline_keyboard for button in row]
    for b in buttons:
        if b.callback_data:
            assert re.fullmatch(SPY_CALLBACK_PATTERN, b.callback_data)
            assert len(b.callback_data.encode()) <= 64
    return buttons


async def press(context, *args, **kwargs):
    query = update(*args, **kwargs)
    await spy_callback(query, context)
    query.callback_query.answer.assert_awaited_once()
    return query.callback_query


async def test_public_broadcast_private_answer_and_same_message_on_restart(context, capsys):
    await context.bot_data["spy_game"].get_profile(
        user_id=USER_ID, username="renamed", display_name="Private name"
    )
    assert admin(context, "announcement") == 0
    expected = capsys.readouterr().out.rstrip("\n")
    assert "🥇 @bond" in expected and "renamed" not in expected and "Private name" not in expected
    await asyncio.gather(
        telegram_season.publish_week(context), telegram_season.publish_week(context)
    )
    announcement, post = context.bot.send_message.await_args_list
    assert announcement.kwargs["chat_id"] == post.kwargs["chat_id"] == CHAT_ID
    assert announcement.kwargs["text"] == expected
    assert "сброшены" not in expected
    assert "Контракт +4 · Новые связи" in post.kwargs["text"]
    assert announcement.kwargs.get("reply_markup") is None
    assert all(value not in post.kwargs["text"] for value in ("Итоги S1", "@bond", "Private name"))
    assert await post_state(context) == (122, 123, 0)
    assert any("startapp=s2_w1" in (b.url or "") for b in buttons(post))
    assert any("start=spycase" in (b.url or "") for b in buttons(post))
    await restart(context)
    await telegram_season.publish_week(context)
    assert context.bot.send_message.await_count == 2
    context.bot.edit_message_text.assert_not_awaited()
    await press(context, "spy:s2:1_signal")
    await press(context, "spy:s2:1_noise", uid=100)
    await telegram_season.publish_week(context)
    refreshed = context.bot.edit_message_text.await_args
    assert refreshed.kwargs["message_id"] == 123
    assert "Обе улики" in refreshed.kwargs["text"]
    await telegram_season.start_case(update(group=False), context)
    dm = context.bot.send_message.await_args
    assert dm.args[0] == USER_ID
    case = (await context.bot_data["spy_game"].season.view(USER_ID, CHAT_ID))["case"]
    assert case["network_clue"] in dm.args[1] and case["clue"] in dm.args[1]
    pick = buttons(dm)[0].callback_data
    assert "_pick_" in pick
    denied = await press(context, pick)
    denied.edit_message_text.assert_not_awaited()
    denied = await press(context, pick, uid=100, group=False)
    denied.edit_message_text.assert_not_awaited()
    draft = await press(context, pick, group=False)
    confirm = buttons(draft.edit_message_text.await_args)[0].callback_data
    assert "_answer_" in confirm
    assert not (await context.bot_data["spy_game"].season.view(USER_ID))["history"]
    result = await press(context, confirm, group=False)
    await press(context, confirm, group=False)
    data = await context.bot_data["spy_game"].season.view(USER_ID, CHAT_ID)
    assert data["case"]["explanation"] in result.edit_message_text.await_args.args[0]
    assert len(data["history"]) == 1
    await telegram_season.publish_week(context)
    public = context.bot.edit_message_text.await_args.kwargs["text"]
    assert "Ответили 1" in public
    for secret in ("network_clue", "clue", "explanation"):
        assert data["case"][secret] not in public
    assert context.bot.send_message.await_count == 3
    assert context.bot.edit_message_text.await_count == 2
    assert all(
        call.kwargs["message_id"] == 123 for call in context.bot.edit_message_text.await_args_list
    )
    await telegram_season.publish_week(context)
    assert context.bot.edit_message_text.await_count == 2
    context.clock.now += timedelta(days=7)
    stale = await press(context, confirm, group=False)
    assert "завершена" in stale.answer.await_args.args[0]
    stale_draft = await press(context, pick, group=False)
    assert "Подтвердить" not in stale_draft.edit_message_text.await_args.args[0]


async def test_weekly_edit_not_modified_is_terminal(context):
    await telegram_season.publish_week(context)
    await press(context, "spy:s2:1_noise")
    context.bot.edit_message_text.side_effect = BadRequest("message is not modified")
    await telegram_season.publish_week(context)
    await telegram_season.publish_week(context)
    context.bot.edit_message_text.assert_awaited_once()
    assert context.bot.send_message.await_count == 2


async def test_weekly_edit_rejection_backs_off_for_an_hour(context):
    await telegram_season.publish_week(context)
    await press(context, "spy:s2:1_noise")
    edit = context.bot.edit_message_text
    edit.side_effect = Forbidden("kicked")
    await telegram_season.publish_week(context)
    assert edit.await_count == 1
    context.clock.now += timedelta(minutes=10)
    await telegram_season.publish_week(context)
    assert edit.await_count == 1
    context.clock.now += timedelta(minutes=51)
    await telegram_season.publish_week(context)
    assert edit.await_count == 2
    assert context.bot.send_message.await_count == 2


async def test_weekly_edit_flood_limit_waits_for_retry_after(context):
    await telegram_season.publish_week(context)
    await press(context, "spy:s2:1_noise")
    edit = context.bot.edit_message_text
    edit.side_effect = RetryAfter(300)
    await telegram_season.publish_week(context)
    assert edit.await_count == 1
    context.clock.now += timedelta(seconds=299)
    await telegram_season.publish_week(context)
    assert edit.await_count == 1
    context.clock.now += timedelta(seconds=1)
    await telegram_season.publish_week(context)
    assert edit.await_count == 2
    assert context.bot.send_message.await_count == 2


async def test_public_board_my_place_responds_to_the_clicker_only(context):
    mine = await press(context, "spy:s2:my_archive")
    assert "Итоги S1 · место 1" in mine.answer.await_args.args[0]
    assert mine.answer.await_args.kwargs["show_alert"]
    missing = await press(context, "spy:s2:my_archive", uid=100)
    assert "не участвовали" in missing.answer.await_args.args[0]
    context.bot.send_message.assert_not_awaited()


async def test_webapp_requires_bound_chat_and_cannot_override_user_or_award(context):
    server = context.bot_data["spy_webapp"]
    headers = {"X-Telegram-Init-Data": make_init_data(start_param="s2_w1")}
    payload = dict(week=1, action="answer", choice="port", user_id=700, points=1000)
    with pytest.raises(web.HTTPUnauthorized):
        await server.season_action(request(payload=payload))
    with pytest.raises(web.HTTPForbidden):
        await server.season_action(
            request({"X-Telegram-Init-Data": make_init_data(user_id=99)}, payload)
        )
    with pytest.raises(web.HTTPConflict):
        await server.season_action(request({**headers, "X-Spy-Chat": "0" * 16}, payload))
    with pytest.raises(web.HTTPBadRequest):
        await server.season_action(request(headers, {**payload, "week": True}))
    state = json.loads((await server.state(request(headers))).text)
    file = state["season"]["case"]
    assert "solution" not in file and not file["explanation"] and not file["network_clue"]
    assert (
        json.loads((await server.season_action(request(headers, payload))).text)["status"]
        == "locked"
    )
    context.clock.now += timedelta(days=1)
    assert json.loads((await server.season_action(request(headers, payload))).text)["ok"]
    mine = json.loads((await server.state(request(headers))).text)["season"]
    assert mine["case"]["answer"] == "port" and mine["score"] in (0, 5)
    assert not (await context.bot_data["spy_game"].season.view(700))["history"]
    context.clock.now += timedelta(days=6)
    assert (
        json.loads((await server.season_action(request(headers, payload))).text)["status"]
        == "stale"
    )
    fresh = json.loads((await server.state(request(headers))).text)["season"]
    assert fresh["case"]["week"] == 2 and fresh["case"]["explanation"] is None
    assert fresh["previous_cases"][0]["explanation"] == mine["case"]["explanation"]
    assert re.fullmatch(SPY_CALLBACK_PATTERN, "spy:title:1234567890123456_s1silver")
    assert re.fullmatch(SPY_CALLBACK_PATTERN, "spy:title:1234567890123456_s1veteran")


async def test_contract_alert_fits_all_weeks_and_stays_private(context):
    for week in range(1, 7):
        context.clock.now = START + (week - 1) * seasons.WEEK
        query = await press(context, "spy:s2:mine")
        notice = query.answer.await_args.args[0]
        assert query.answer.await_args.kwargs["show_alert"]
        assert len(notice.encode("utf-16-le")) // 2 <= 200
        assert "0/200" in notice and "0/40" in notice and "Контракт 0/4" in notice
        assert seasons.CONTRACTS[week][0] in notice and "Обмен" in notice
    context.bot.send_message.assert_not_awaited()


async def test_one_invocation_waits_for_announcement_before_sending_card(context):
    waiting = asyncio.Event()
    confirmed = asyncio.Event()
    send = context.bot.send_message

    async def delayed(**kwargs):
        if kwargs.get("reply_markup") is None:
            waiting.set()
            await confirmed.wait()
            return SimpleNamespace(message_id=55)
        return SimpleNamespace(message_id=56)

    send.side_effect = delayed
    job = asyncio.create_task(telegram_season.publish_week(context))
    try:
        await asyncio.wait_for(waiting.wait(), timeout=3)
        await asyncio.wait_for(telegram_season.publish_week(context), timeout=3)
        send.assert_awaited_once()
        assert await post_state(context) == (None, None, 1)
    finally:
        confirmed.set()
        await job
    assert send.await_count == 2
    assert buttons(send.await_args)
    assert await post_state(context) == (55, 56, 0)


async def test_restart_after_announcement_receipt_resumes_at_card(context, monkeypatch):
    service = context.bot_data["spy_game"].season
    save = service.save_announcement

    async def stop_after_receipt(chat, message):
        await save(chat, message)
        raise asyncio.CancelledError

    monkeypatch.setattr(service, "save_announcement", stop_after_receipt)
    with pytest.raises(asyncio.CancelledError):
        await telegram_season.publish_week(context)
    context.bot.send_message.assert_awaited_once()
    assert await post_state(context) == (122, None, 0)
    await restart(context)
    await asyncio.gather(
        telegram_season.publish_week(context), telegram_season.publish_week(context)
    )
    assert context.bot.send_message.await_count == 2
    assert buttons(context.bot.send_message.await_args)
    assert await post_state(context) == (122, 123, 0)


@pytest.mark.parametrize("stage", ["announcement", "card"])
@pytest.mark.parametrize("found", [True, False])
async def test_timeout_waits_for_reconciliation_of_the_right_message(context, capsys, stage, found):
    first = stage == "announcement"
    send = context.bot.send_message
    send.side_effect = [TimedOut()] if first else [SimpleNamespace(message_id=122), TimedOut()]
    await telegram_season.publish_week(context)
    assert await post_state(context) == (None if first else 122, None, 1)
    args = ["recover-post", "--chat", str(CHAT_ID), "--week", "1"]
    args += ["--message-id", "888"] if found else ["--absent"]
    assert admin(context, *args) == 1
    context.clock.now += timedelta(minutes=5)
    await restart(context)
    await telegram_season.publish_week(context)
    assert send.await_count == (1 if first else 2)
    context.bot.edit_message_text.assert_not_awaited()
    capsys.readouterr()
    assert admin(context, "status") == 0
    status = capsys.readouterr().out.lower()
    assert str(CHAT_ID) in status
    assert ("патчноут" if first else "карточка") in status
    assert admin(context, *args) == 0
    assert admin(context, *args) == 1
    send.reset_mock()
    card = SimpleNamespace(message_id=123)
    send.side_effect = [SimpleNamespace(message_id=122), card] if first and not found else [card]
    await telegram_season.publish_week(context)
    await telegram_season.publish_week(context)
    if found and not first:
        send.assert_not_awaited()
        context.bot.edit_message_text.assert_awaited_once()
        assert context.bot.edit_message_text.await_args.kwargs["message_id"] == 888
        assert await post_state(context) == (122, 888, 0)
    else:
        context.bot.edit_message_text.assert_not_awaited()
        assert send.await_count == (2 if first and not found else 1)
        if send.await_count == 2:
            assert send.await_args_list[0].kwargs.get("reply_markup") is None
        assert buttons(send.await_args)
        assert await post_state(context) == (888 if found else 122, 123, 0)


@pytest.mark.parametrize("stage", ["announcement", "card"])
async def test_rejected_send_retries_only_the_failed_stage_after_restart(context, stage):
    first = stage == "announcement"
    send = context.bot.send_message
    note = SimpleNamespace(message_id=122)
    error = BadRequest("message rejected") if first else Forbidden("cannot post")
    send.side_effect = [error] if first else [note, error]
    await telegram_season.publish_week(context)
    assert send.await_count == (1 if first else 2)
    assert await post_state(context) == (None if first else 122, None, 0)
    rejected = send.await_args
    await restart(context)
    context.clock.now += timedelta(minutes=5)
    send.reset_mock()
    card = SimpleNamespace(message_id=123)
    send.side_effect = [note, card] if first else [card]
    await telegram_season.publish_week(context)
    assert send.await_count == (2 if first else 1)
    assert send.await_args_list[0] == rejected
    assert buttons(send.await_args)
    assert await post_state(context) == (122, 123, 0)
    context.bot.edit_message_text.assert_not_awaited()


async def test_later_weeks_publish_only_their_own_card(context):
    for week in range(2, 7):
        context.clock.now = START + timedelta(weeks=week - 1)
        await telegram_season.publish_week(context)
        await telegram_season.publish_week(context)
        send = context.bot.send_message
        assert send.await_count == week - 1
        assert any(f"startapp=s2_w{week}" in (b.url or "") for b in buttons(send.await_args))
        assert await post_state(context, week) == (None, 120 + week, 0)
    context.bot.edit_message_text.assert_not_awaited()


async def test_rejected_button_style_falls_back_to_plain_markup(context):
    context.bot.send_message.side_effect = [
        SimpleNamespace(message_id=6),
        BadRequest("invalid style"),
        SimpleNamespace(message_id=7),
    ]
    await telegram_season.publish_week(context)
    note, styled, plain = context.bot.send_message.await_args_list
    assert note.kwargs.get("reply_markup") is None
    assert any("style" in b.to_dict() for b in buttons(styled))
    assert all("style" not in b.to_dict() for b in buttons(plain))
    assert await post_state(context) == (6, 7, 0)
