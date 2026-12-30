"""Career event rules on both sides of the S1/S2 boundary."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from telegram.error import BadRequest, NetworkError

from handlers.spy import callbacks, jobs, publication, transport
from handlers.spy.event_views import _html5_game_keyboard
from spy_game import seasons
from spy_game.intercept_puzzles import signal_scenario
from spy_game.models import CooperativeStatus as Coop, InterceptGameStatus, InterceptStatus
from spy_game.service import SpyGameService
from test_spy_game import CHAT_ID, FixedRandom, grant_agents, grant_items, initialized_service
from time_utils import MOSCOW


START = datetime(2026, 12, 21, tzinfo=MOSCOW)
NOW = START + timedelta(hours=12)


@pytest_asyncio.fixture
async def service(tmp_path):
    game = await initialized_service(tmp_path)

    def start(c):
        prior = START - timedelta(minutes=1)
        seasons.prepare(c, START, prior)
        seasons.freeze(c, prior)

    await game.database.transaction(start, immediate=True)
    try:
        yield game
    finally:
        await game.close()


async def spawn(service, kind, now=NOW, *, attach=True, manual=False, message=100):
    event = await service.database.transaction(
        lambda c: service.repository.scheduling._insert_event(
            c, CHAT_ID, now, event_type=kind, manual=manual
        ),
        immediate=True,
    )
    assert event and event.season_id == 2
    if attach:
        assert await service.attach_message(event.event_id, message, now=now)
    return event


def player(uid, now=NOW):
    return dict(chat_id=CHAT_ID, user_id=uid, username=None, display_name=None, now=now)


async def group(service, event, uid, when=NOW, vote=False):
    return await service.contribute_cooperative(
        event_id=event.event_id, pair_exit=vote, **player(uid, when)
    )


async def rows(service, query):
    return await service.database.read(lambda c: [tuple(r) for r in c.execute(query)])


@pytest.mark.asyncio
async def test_pair_exit_window_durable_vote_and_no_radio_or_season_credit(service):
    await grant_items(service, 1, {"radio": 1})
    await service.equip_item(chat_id=CHAT_ID, user_id=1, item_type="radio")
    before = await service.get_inventory(1)
    await service.database.transaction(
        lambda c: c.execute("UPDATE chat_state SET story_arc='mole_hunt', story_stage=1")
    )
    event = await spawn(service, "cooperative_operation")
    assert (await group(service, event, 1)).contributions == 1
    second = await group(service, event, 2)
    opening = event.expires_at - timedelta(seconds=45)
    assert second.exit_opens_at == opening
    assert (
        await group(service, event, 2, opening - timedelta(microseconds=1), True)
    ).status is Coop.EXIT_EARLY
    assert (await group(service, event, 3, opening, True)).status is Coop.EXIT_UNAVAILABLE
    assert (await group(service, event, 1, opening, True)).status is Coop.EXIT_VOTED
    await service.close()
    restarted = SpyGameService(service.settings, rng=FixedRandom())
    try:
        await restarted.initialize(now=opening)
        assert (await restarted.events.cooperative_progress(event.event_id)).exit_votes == 1
        assert (await group(restarted, event, 1, opening, True)).status is Coop.ALREADY_VOTED
        assert (await group(restarted, event, 2, opening, True)).status is Coop.PAIR_EXIT
        assert (await group(restarted, event, 3, opening)).status is Coop.ALREADY_RESOLVED
        assert await restarted.get_inventory(1) == before
        assert await rows(restarted, "SELECT story_stage FROM chat_state") == [(2,)]
        assert await rows(
            restarted, "SELECT user_id, amount FROM user_agents ORDER BY user_id"
        ) == [(1, 1), (2, 1)]
        assert await rows(
            restarted,
            "SELECT user_id FROM event_history WHERE outcome='pair_exit' ORDER BY user_id",
        ) == [(1,), (2,)]
        assert not await rows(restarted, "SELECT * FROM season_scores")
        assert not await rows(restarted, "SELECT * FROM achievement_metrics WHERE metric='coop'")
    finally:
        await restarted.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("vote_first", [False, True])
async def test_final_vote_races_third_join_exactly_one_payout(service, vote_first):
    event = await spawn(service, "cooperative_operation")
    late = event.expires_at - timedelta(seconds=1)
    for uid in (1, 2):
        await group(service, event, uid)
    await group(service, event, 1, late, True)
    actions = [group(service, event, 3, late), group(service, event, 2, late, True)]
    first, second = await asyncio.gather(*(actions[::-1] if vote_first else actions))
    assert first.status is (Coop.PAIR_EXIT if vote_first else Coop.COMPLETED)
    assert second.status is Coop.ALREADY_RESOLVED
    assert await rows(service, "SELECT amount FROM user_agents") == (
        [(1,)] * 2 if vote_first else [(2,)] * 3
    )
    assert await rows(service, "SELECT points FROM season_scores") == (
        [] if vote_first else [(2,)] * 3
    )


@pytest.mark.asyncio
async def test_deadline_and_old_group_never_allow_exit(service, tmp_path):
    event = await spawn(service, "cooperative_operation")
    for uid in (1, 2):
        await group(service, event, uid)
    await group(service, event, 1, NOW + timedelta(seconds=30), True)
    assert (await group(service, event, 2, event.expires_at, True)).status is Coop.EXPIRED
    assert not await rows(service, "SELECT * FROM user_agents")
    old = await initialized_service(tmp_path / "old")
    try:
        event = (await old.manual_spawn(CHAT_ID, event_type="cooperative_operation", now=NOW)).event
        for uid in (1, 2):
            await group(old, event, uid)
        assert (
            await group(old, event, 2, NOW + timedelta(seconds=30), True)
        ).status is Coop.EXIT_UNAVAILABLE
        assert (await group(old, event, 3)).status is Coop.COMPLETED
    finally:
        await old.close()


def context(service):
    message = SimpleNamespace(message_id=100)
    bot = SimpleNamespace(
        token="test",
        send_game=AsyncMock(return_value=message),
        send_message=AsyncMock(return_value=message),
        edit_message_text=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
    )
    app = SimpleNamespace(game_enabled=True, settings=SimpleNamespace(game_short_name="test"))
    return SimpleNamespace(bot=bot, bot_data={"spy_game": service, "spy_webapp": app})


async def press(ctx, uid, callback):
    query = SimpleNamespace(
        id="button",
        data=callback,
        message=SimpleNamespace(message_id=100),
        edit_message_text=AsyncMock(),
        answer=AsyncMock(),
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=uid, username=None, full_name=None),
    )
    await callbacks.spy_callback(update, ctx)
    query.answer.assert_awaited_once()
    return query


@pytest.mark.asyncio
async def test_cooperative_retry_loads_latest_progress_and_cannot_replace_result(service, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr("spy_game.service.moscow_now", lambda: clock[0])
    ctx = context(service)
    event = await spawn(service, "cooperative_operation")
    await group(service, event, 1)
    await group(service, event, 2)
    clock[0] += timedelta(seconds=5)
    ctx.bot.edit_message_text.side_effect = [NetworkError("offline"), None]
    await jobs.retry_card_edits(ctx)
    edit = ctx.bot.edit_message_text
    assert "2/3" in edit.await_args.kwargs["text"]
    assert len(edit.await_args.kwargs["reply_markup"].inline_keyboard) == 2
    monkeypatch.setattr("spy_game.use_cases.events.moscow_now", lambda: clock[0])
    await press(ctx, 3, f"spy:cooperate:{event.event_id}")
    clock[0] += timedelta(seconds=30)
    await jobs.retry_card_edits(ctx)
    assert edit.await_count == 2 and edit.await_args.kwargs["reply_markup"] is None
    assert "ОПЕРАЦИЯ ЗАВЕРШЕНА" in edit.await_args.kwargs["text"]


@pytest.mark.asyncio
async def test_coop_telegram_progress_and_single_terminal_edit(service, monkeypatch):
    monkeypatch.setattr("spy_game.use_cases.events.moscow_now", lambda: NOW + timedelta(seconds=30))
    ctx = context(service)
    event = await spawn(service, "cooperative_operation", attach=False)
    ctx.bot.send_message.side_effect = [
        BadRequest("Unsupported button style"),
        SimpleNamespace(message_id=100),
    ]
    assert await publication.publish_spy_event(ctx, event) == 100
    styled, plain = [x.kwargs for x in ctx.bot.send_message.await_args_list]
    assert (
        styled["text"] == plain["text"] and "0/3" in styled["text"] and "2 очка" in styled["text"]
    )
    assert styled["reply_markup"].inline_keyboard[0][0].to_dict()["style"] == "primary"
    assert "style" not in plain["reply_markup"].inline_keyboard[0][0].to_dict()
    assert await service.attach_message(event.event_id, 100, now=NOW)
    for uid in (1, 2):
        q = await press(ctx, uid, f"spy:cooperate:{event.event_id}")
        card = q.edit_message_text.await_args.kwargs
        assert f"{uid}/3" in card["text"]
        assert len(card["reply_markup"].inline_keyboard) == uid
    withdraw = card["reply_markup"].inline_keyboard[1][0].callback_data
    q = await press(ctx, 1, withdraw)
    assert "1/2" in q.edit_message_text.await_args.kwargs["text"]
    await press(ctx, 2, withdraw)
    await press(ctx, 2, withdraw)
    ctx.bot.edit_message_text.assert_awaited_once()
    edit = ctx.bot.edit_message_text.await_args.kwargs
    assert "ПАКЕТ ПЕРЕДАН" in edit["text"] and edit["reply_markup"] is None


def test_intercept_shift_boundaries_and_button_order():
    for index in range(1080):
        case = signal_scenario(f"signal_v2_{index}")
        shifts, question = case.prompt.split("\n\n")
        clock = question.rstrip("?")[-5:]
        matching = [
            line.split(" · ")[0]
            for line in shifts.splitlines()
            if line[-11:-6] <= clock <= line[-5:]
        ]
        assert matching == [
            option.display_name for option in case.options if option.id == case.correct_option_id
        ]
    assert len({signal_scenario(f"signal_v2_{i}").options for i in range(6)}) == 6
    assert signal_scenario("signal_v2_1080") is None


@pytest.mark.asyncio
async def test_failed_html5_publication_pins_real_text_puzzle_and_personal_errors(
    service, monkeypatch
):
    monkeypatch.setattr("spy_game.use_cases.events.moscow_now", lambda: NOW)
    ctx = context(service)
    ctx.bot.send_game.side_effect = RuntimeError("unavailable")
    monkeypatch.setattr(
        transport, "send_rich_message", AsyncMock(side_effect=RuntimeError("unavailable"))
    )
    event = await spawn(service, "intercept", attach=False)
    scenario = service.settings.intercept_scenario(event.config_id)
    assert await publication.publish_spy_event(ctx, event) == 100
    assert scenario.prompt in ctx.bot.send_message.await_args.kwargs["text"]
    assert await service.attach_message(event.event_id, 100, now=NOW)
    assert not await service.events.set_intercept_mode(event.event_id, "html5")
    wrong = next(o.id for o in scenario.options if o.id != scenario.correct_option_id)
    for uid in (1, 2):
        q = await press(ctx, uid, f"spy:intercept_{wrong}:{event.event_id}")
        assert "Другие игроки" in q.answer.await_args.args[0]
        q.edit_message_text.assert_not_awaited()
        ctx.bot.edit_message_text.assert_not_awaited()
    correct = dict(event_id=event.event_id, choice_id=scenario.correct_option_id)
    assert (
        await service.answer_intercept(**correct, **player(1))
    ).status is InterceptStatus.ALREADY_PLAYED
    assert (
        await service.start_intercept_game(message_id=100, **player(2))
    ).status is InterceptGameStatus.ALREADY_PLAYED
    assert (
        await service.start_intercept_game(message_id=100, **player(3))
    ).status is InterceptGameStatus.NOT_FOUND
    assert (
        await service.answer_intercept(**correct, **player(3))
    ).status is InterceptStatus.CORRECT
    assert await rows(service, "SELECT user_id,points FROM season_scores") == [(3, 1)]
    assert await rows(
        service, "SELECT outcome FROM event_history WHERE user_id IS NOT NULL ORDER BY id"
    ) == [
        ("incorrect",),
        ("incorrect",),
        ("correct",),
    ]


@pytest.mark.asyncio
async def test_html5_only_accepts_game_attempts_and_keeps_first_button(service):
    ctx = context(service)
    event = await spawn(service, "intercept", attach=False)
    await publication.publish_spy_event(ctx, event)
    buttons = ctx.bot.send_game.await_args.kwargs["reply_markup"].inline_keyboard
    assert buttons[0][0].callback_game is not None and "5 сигналов · до 45 с" in buttons[0][0].text
    assert "Предмет" in buttons[1][0].text and "12:01:00" in buttons[1][0].text
    await press(ctx, 1, buttons[1][0].callback_data)
    assert await service.attach_message(event.event_id, 100, now=NOW)
    correct = service.settings.intercept_scenario(event.config_id).correct_option_id
    assert (
        await service.answer_intercept(event_id=event.event_id, choice_id=correct, **player(1))
    ).status is InterceptStatus.INVALID_CHOICE
    run = await service.start_intercept_game(message_id=100, **player(1))
    assert run.status is InterceptGameStatus.READY and "Альфа" not in run.prompt
    assert (
        await service.answer_intercept(event_id=event.event_id, choice_id=correct, **player(1))
    ).status is InterceptStatus.ALREADY_PLAYED
    assert (
        await service.finish_intercept_game(run.launch_token, run.targets, now=NOW)
    ).status is InterceptGameStatus.WON
    assert await rows(service, "SELECT user_id,points FROM season_scores") == [(1, 1)]
    for kind, label in (
        ("dead_drop", "3 цифры · до 5 мин"),
        ("death_operation", "Оценить риск · без списания"),
    ):
        markup = _html5_game_keyboard(kind, event.event_id, event=event, settings=service.settings)
        assert label in markup.inline_keyboard[0][0].text
        assert markup.inline_keyboard[0][0].callback_game is not None


@pytest.mark.asyncio
async def test_launch_note_receipt_precedes_ordinary_automatic_buttons(service):
    async def due():
        return (
            await service.database.transaction(
                lambda c: service.repository.scheduling.prepare_tick(
                    c, {CHAT_ID: 3}, frozenset({CHAT_ID}), NOW
                ),
                immediate=True,
            )
        ).due

    assert not await due()
    assert await service.season.claim_post(CHAT_ID, 1, None, now=NOW)
    assert not await due()
    await service.season.save_announcement(CHAT_ID, 51)
    assert (await due())[0].chat_id == CHAT_ID


@pytest.mark.asyncio
async def test_death_cap_uses_attachment_time_before_director_and_excludes_manual(service):
    assert await service.season.claim_post(CHAT_ID, 1, None, now=NOW)
    await service.season.save_announcement(CHAT_ID, 51)

    async def choices(now):
        prepared = await service.database.transaction(
            lambda c: service.repository.scheduling.prepare_tick(c, {CHAT_ID: 3}, frozenset({CHAT_ID}), now),
            immediate=True,
        )
        return prepared.due[0].allowed_events

    first = await spawn(service, "death_operation", attach=False)
    assert await service.cancel_publication(first.event_id, now=NOW)
    assert "death_operation" in await choices(NOW + timedelta(minutes=2))
    published = NOW + timedelta(minutes=3, seconds=12)
    death = await spawn(service, "death_operation", now=NOW + timedelta(minutes=3), attach=False)
    await service.attach_message(death.event_id, 101, now=published)
    boundary = published + timedelta(hours=24)
    assert "death_operation" not in await choices(boundary - timedelta(seconds=1))
    assert "death_operation" in await choices(boundary)
    await spawn(service, "death_operation", now=boundary, manual=True, message=102)
    assert "death_operation" in await choices(boundary + timedelta(minutes=2))


@pytest.mark.asyncio
async def test_death_text_screen_records_preview_without_reserving_and_warns_about_all_in(
    service, monkeypatch
):
    service.repository.settings = replace(service.settings, death_mission_enabled=True)
    monkeypatch.setattr("spy_game.use_cases.missions.moscow_now", lambda: NOW)
    monkeypatch.setattr("spy_game.service.moscow_now", lambda: NOW)
    await grant_agents(service, 1, {"informant": 47})
    ctx = context(service)
    ctx.bot_data["spy_webapp"].game_enabled = False
    event = await spawn(service, "death_operation", attach=False)
    await publication.publish_spy_event(ctx, event)
    button = ctx.bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.text == "Оценить риск · без списания"
    assert await service.attach_message(event.event_id, 100, now=NOW)
    preview = (await press(ctx, 1, button.callback_data)).edit_message_text.await_args.kwargs
    assert "47" in preview["text"] and "При гибели вернётся 0" in preview["text"]
    assert await rows(service, "SELECT status,preview_seen FROM death_mission_runs") == [
        ("preview", 1)
    ]
    arm = preview["reply_markup"].inline_keyboard[0][0].callback_data
    confirmation = (await press(ctx, 1, arm)).edit_message_text.await_args.kwargs
    assert "Эвакуация недоступна" in confirmation["text"]
    assert not await rows(service, "SELECT * FROM death_mission_ledger")
    assert (await service.get_agents(1))[0].amount == 47
