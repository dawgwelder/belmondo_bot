"""Callback routing regressions: game buttons must never request horoscopes."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import CallbackQuery, Chat, Message, Update, User


from time_utils import MOSCOW


@pytest.fixture
def callback_modules():
    import app
    import handlers.godnoscope as godnoscope

    return app, godnoscope


def callback_update(data=None, *, game_short_name=None):
    user = User(id=42, first_name="Agent", is_bot=False)
    message = Message(
        message_id=7,
        date=datetime.now(MOSCOW),
        chat=Chat(id=-100123, type="supergroup"),
    )
    return Update(
        update_id=1,
        callback_query=CallbackQuery(
            id="callback-1",
            from_user=user,
            chat_instance="test-chat",
            message=message,
            data=data,
            game_short_name=game_short_name,
        ),
    )


@pytest.mark.parametrize(
    ("data", "game_short_name", "expected"),
    [
        ("spy:claim:c26bf6209c14", None, "spy_callback"),
        ("spy:menu:profile", None, "spy_callback"),
        ("spy:death:c26bf6209c14", None, "spy_callback"),
        ("spy:deathconfirm:c26bf6209c14." + "a" * 20, None, "spy_callback"),
        ("spy:deathconfirm:c26bf6209c14", None, None),
        ("spy:deathconfirm:c26bf6209c14." + "a" * 19, None, None),
        ("spy:mission:commit", None, None),
        (f"spy:mission:{'a' * 24}.1.do_force:saboteur:extra", None, None),
        (f"spy:mission:{'a' * 24}.1.unknown", None, None),
        (f"spy:mission:{'a' * 24}.-1.commit", None, None),
        (f"spy:mission:{'a' * 24}.1.do_{'x' * 23}", None, None),  # 65 bytes
        ("duel:test:accept", None, "duel_callback"),
        ("game:test:join", None, "game_callback"),
        ("roulette:test:pull", None, "roulette_callback"),
        ("mp:flip", None, "magic_prediction_callback"),
        (None, "dead_drop", "spy_html5_game_launch"),
        ("unknown:action", None, None),
        ("spy:malformed", None, None),
        ("ОВЕН:unexpected", None, None),
        ("ОВЕН\n", None, None),
    ],
)
def test_callbacks_have_only_their_own_handler(
    callback_modules, data, game_short_name, expected
):
    app, _ = callback_modules
    update = callback_update(data, game_short_name=game_short_name)
    matches = [
        handler.callback.__name__
        for handler in app._build_callback_handlers()
        if handler.check_update(update)
    ]
    assert matches == ([expected] if expected else [])


def test_generated_mission_keyboards_reach_only_the_spy_handler(callback_modules):
    from spy_game import death_mission as engine
    from spy_game import death_mission_ui as ui
    from spy_game.death_mission_rewards import bonus_options

    app, _ = callback_modules
    handlers = app._build_callback_handlers()
    rules = engine.rules(engine.DEFAULT_VERSION)
    codes = set()

    def check(status, nav=None, **fields):
        payload = dict(status=status, revision=42, **fields)
        markup = ui.keyboard(payload, "a" * 24, "c26bf6209c14", nav)
        for row in markup.inline_keyboard:
            for button in row:
                data = button.callback_data
                assert len(data.encode()) <= 64
                update = callback_update(data)
                assert [h.callback.__name__ for h in handlers if h.check_update(update)] == ["spy_callback"], data
                codes.add(data.split(".")[-1])

    tactics = [dict(id=k, name=t.name, hp=t.hp, intel=t.intel) for k, t in rules.tactics.items()]
    for nav in (None, "ui_m", "ui_tb", "ui_ts", "ui_ta"):
        check("preview", nav, tactics=tactics, bonuses=bonus_options(rules.version, {"ghost_agent": 30}))
    check("armed")

    state = engine.initial("route", "balanced", specialists=("saboteur", "ghost_agent"))
    state["route"][0] = list(rules.rooms)

    def active(current, nav=None):
        mission = dict(phase=current["phase"], checkpoint=current["checkpoint"], actions=engine.actions(current))
        check("in_run", nav, mission=mission)

    active(state)
    active(state, "askabandon")
    puzzle, _ = engine.advance(state, "archive", "route")
    active(puzzle)
    for room in rules.rooms:
        active(dict(state, phase="action", room=room, intel=6))
    active(dict(state, phase="module", offers=list(rules.modules)))
    for boss in rules.bosses:
        for phase in range(3):
            active(dict(state, phase="boss", node=5, boss=boss, boss_phase=phase, checkpoint=True, intel=6))
    active(dict(state, checkpoint=True), "askextract")
    assert {
        "commit", "back", "extract", "abandon", "mnb", "m3s", "m4a",
        "do_plan:ghost_agent", "do_force:saboteur", "do_skip_puzzle",
    } <= codes


@pytest.mark.asyncio
async def test_every_horoscope_button_still_routes_and_sends_forecast(
    callback_modules, monkeypatch
):
    app, godnoscope = callback_modules
    tracker = SimpleNamespace(get_horoscope=AsyncMock(return_value="Прогноз"))
    monkeypatch.setattr(godnoscope, "GodnoscopTracker", lambda config: tracker)
    from test_ai_background import Tasks

    context = SimpleNamespace(
        bot_data={}, chat_data={}, application=Tasks(),
        bot=SimpleNamespace(send_message=AsyncMock()),
    )
    menu_message = SimpleNamespace(reply_text=AsyncMock())
    await godnoscope.godnoscope(SimpleNamespace(message=menu_message), context)
    keyboard = menu_message.reply_text.await_args.kwargs["reply_markup"]
    signs = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert len(signs) == 12

    for sign in signs:
        matches = [
            handler
            for handler in app._build_callback_handlers()
            if handler.check_update(callback_update(sign))
        ]
        assert len(matches) == 1
        assert matches[0].callback is godnoscope.button_godnoscope
        query = SimpleNamespace(data=sign, answer=AsyncMock())
        update = SimpleNamespace(
            callback_query=query, effective_chat=SimpleNamespace(id=-100123)
        )
        await matches[0].callback(update, context)
        await context.application.tasks[-1]
        query.answer.assert_awaited_once_with()
        tracker.get_horoscope.assert_awaited_with(sign)
        context.bot.send_message.assert_awaited_with(chat_id=-100123, text="Прогноз")

    assert tracker.get_horoscope.await_count == 12


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data", ["spy:claim:c26bf6209c14", "unknown", "ОВЕН\n", "", None, {}]
)
async def test_horoscope_handler_ignores_foreign_data_even_if_called_directly(
    callback_modules, monkeypatch, data
):
    _, godnoscope = callback_modules
    tracker = SimpleNamespace(get_horoscope=AsyncMock())
    monkeypatch.setattr(godnoscope, "GodnoscopTracker", lambda config: tracker)
    query = SimpleNamespace(data=data, answer=AsyncMock())
    context = SimpleNamespace(
        bot_data={}, bot=SimpleNamespace(send_message=AsyncMock())
    )

    await godnoscope.button_godnoscope(SimpleNamespace(callback_query=query), context)

    query.answer.assert_not_awaited()
    tracker.get_horoscope.assert_not_awaited()
    context.bot.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_reported_claim_reaches_spy_service(callback_modules, monkeypatch):
    app, godnoscope = callback_modules
    from spy_game.models import ClaimStatus
    from spy_game.service import SpyGameService

    tracker = SimpleNamespace(get_horoscope=AsyncMock())
    monkeypatch.setattr(godnoscope, "GodnoscopTracker", lambda config: tracker)
    service = AsyncMock(spec=SpyGameService)
    service.claim_event = AsyncMock(
        return_value=SimpleNamespace(status=ClaimStatus.ALREADY_CLAIMED)
    )
    service.touch_member = AsyncMock()
    bot = SimpleNamespace(answer_callback_query=AsyncMock(), send_message=AsyncMock())
    context = SimpleNamespace(bot_data={"spy_game": service}, bot=bot)
    update = callback_update("spy:claim:c26bf6209c14")
    update.callback_query.set_bot(bot)
    handler = next(
        handler
        for handler in app._build_callback_handlers()
        if handler.check_update(update)
    )

    await handler.callback(update, context)

    service.claim_event.assert_awaited_once_with(
        event_id="c26bf6209c14",
        action="claim",
        chat_id=-100123,
        user_id=42,
        username=None,
        display_name="Agent",
    )
    assert (
        bot.answer_callback_query.await_args.kwargs["text"]
        == "Вы уже получили агента в этом наборе."
    )
    tracker.get_horoscope.assert_not_awaited()
    bot.send_message.assert_not_awaited()
