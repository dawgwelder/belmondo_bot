"""End-to-end adapters with a real service, local SQLite and fake Telegram."""
import asyncio
import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiohttp import web
from telegram.error import BadRequest

from handlers.spy import season as telegram_season
from handlers.spy.callbacks import spy_callback
from handlers.spy.constants import SPY_CALLBACK_PATTERN
from spy_game import seasons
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
    bot = SimpleNamespace(
        username="spy_test_bot",
        token=BOT_TOKEN,
        send_message=AsyncMock(return_value=SimpleNamespace(message_id=123)),
        edit_message_text=AsyncMock(),
    )
    try:
        yield SimpleNamespace(
            bot=bot,
            args=["spycase"],
            clock=clock,
            bot_data={
                "spy_game": game,
                "spy_webapp": SpyWebAppServer(game, BOT_TOKEN, web_settings()),
            },
        )
    finally:
        await game.close()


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


async def test_public_broadcast_private_answer_and_same_message_on_restart(context):
    await asyncio.gather(
        telegram_season.publish_week(context), telegram_season.publish_week(context)
    )
    context.bot.send_message.assert_awaited_once()
    post = context.bot.send_message.await_args
    assert "Итоги S1" in post.kwargs["text"] and "Private name" not in post.kwargs["text"]
    assert any("startapp=s2_w1" in (b.url or "") for b in buttons(post))
    assert any("start=spycase" in (b.url or "") for b in buttons(post))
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
    assert context.bot.send_message.await_count == 2
    assert context.bot.edit_message_text.await_count == 2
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
    context.bot.send_message.assert_awaited_once()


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


@pytest.mark.parametrize("found", [True, False])
async def test_uncertain_publication_never_automatically_repeats_a_send(
    context, monkeypatch, found
):
    from spy_game import season_admin

    monkeypatch.setattr(season_admin, "moscow_now", lambda: context.clock.now)
    context.bot.send_message.side_effect = TimeoutError()
    await telegram_season.publish_week(context)
    db = context.bot_data["spy_game"].settings.database_path
    args = ["--db", str(db), "recover-post", "--chat", str(CHAT_ID), "--week", "1"]
    args += ["--message-id", "888"] if found else ["--absent"]
    assert season_admin.main(args) == 1
    context.clock.now += timedelta(minutes=5)
    context.bot.send_message.side_effect = None
    await telegram_season.publish_week(context)
    context.bot.send_message.assert_awaited_once()
    assert season_admin.main(args) == 0
    assert season_admin.main(args) == 1
    await telegram_season.publish_week(context)
    if found:
        assert context.bot.edit_message_text.await_args.kwargs["message_id"] == 888
        context.bot.send_message.assert_awaited_once()
    else:
        assert context.bot.send_message.await_count == 2


async def test_rejected_button_style_falls_back_to_plain_markup(context):
    context.bot.send_message.side_effect = [
        BadRequest("invalid style"),
        SimpleNamespace(message_id=7),
    ]
    await telegram_season.publish_week(context)
    assert context.bot.send_message.await_count == 2
    assert all("style" not in b.to_dict() for b in buttons(context.bot.send_message.await_args))
