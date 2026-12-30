"""Telegram send/close retries on temporary SQLite databases."""
import asyncio
import logging
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from telegram.error import BadRequest, NetworkError, RetryAfter

from handlers.spy import admin, callbacks, jobs, publication
from spy_game import database
from spy_game.service import SpyGameService
from test_spy_game import CHAT_ID, NOW, FixedRandom, initialized_service


@pytest.mark.asyncio
async def test_card_migration_preserves_pending_sends_and_closures(tmp_path, monkeypatch):
    folder = tmp_path / "migrations"
    folder.mkdir()
    for path in Path(database.__file__).with_name("migrations").glob("*.sql"):
        if int(path.name[:3]) <= 32:
            (folder / path.name).write_bytes(path.read_bytes())
    with monkeypatch.context() as legacy:
        legacy.setattr(database, "__file__", str(tmp_path / "database.py"))
        game = await initialized_service(tmp_path)
    try:
        event = (await game.manual_spawn(CHAT_ID, now=NOW)).event
        assert await game.attach_message(event.event_id, 77, now=NOW)
        await game.tick(now=event.expires_at)
        await game.manual_spawn(CHAT_ID, now=event.expires_at)

        def queue(c):
            return [tuple(r) for r in c.execute("SELECT * FROM event_delivery ORDER BY kind")]

        before = await game.database.read(queue)
        assert [r[1] for r in before] == ["close", "publish"]
        await game.database.initialize()
        await game.database.initialize()
        assert await game.database.read(queue) == before
        assert not await game.database.read(lambda c: c.execute("PRAGMA foreign_key_check").fetchall())
    finally:
        await game.close()


@pytest_asyncio.fixture
async def delivery(tmp_path, monkeypatch):
    clock = [NOW]
    monkeypatch.setattr("spy_game.service.moscow_now", lambda: clock[0])
    monkeypatch.setattr("spy_game.use_cases.events.moscow_now", lambda: clock[0])
    monkeypatch.setattr("spy_game.use_cases.html5.moscow_now", lambda: clock[0])
    game = await initialized_service(tmp_path, lifetime=180, html5_mole=True)
    bot = SimpleNamespace(
        edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock(), send_message=AsyncMock()
    )
    context = SimpleNamespace(bot=bot, bot_data={"spy_game": game, "master": 1})
    try:
        yield game, context, clock
    finally:
        await context.bot_data["spy_game"].close()


async def restart(context, now):
    old = context.bot_data["spy_game"]
    await old.close()
    game = SpyGameService(old.settings, rng=FixedRandom())
    context.bot_data["spy_game"] = game
    await game.initialize(now=now)
    return game


async def peak(game):
    for user in range(6):
        await game.record_activity(CHAT_ID, user, now=NOW)


async def last_event(game):
    return await game.database.read(
        lambda c: c.execute("SELECT last_event_at FROM chat_state").fetchone()[0]
    )


def click(data, uid=1):
    return SimpleNamespace(
        callback_query=SimpleNamespace(
            id=f"press-{uid}", data=data, answer=AsyncMock(),
            message=SimpleNamespace(message_id=77, reply_markup=True),
            edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock(),
        ),
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=uid, username=f"agent{uid}", full_name="Private Name"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("error,seconds", [(NetworkError("offline"), 3), (RetryAfter(35), 35)])
async def test_mole_lost_alert_and_result_retry_once_after_restart(delivery, error, seconds):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type="find_mole")).event
    assert await game.attach_message(event.event_id, 77)
    solution = event.mole_case.solution_candidates[0].id
    update = click(f"spy:mole_{solution}:{event.event_id}")
    update.callback_query.answer.side_effect = NetworkError("offline")
    edit = context.bot.edit_message_text
    edit.side_effect = [error, BadRequest("Message is not modified")]
    await callbacks.spy_callback(update, context)
    edit.assert_awaited_once()
    text = edit.await_args.kwargs["text"]
    assert "КРОТ РАСКРЫТ" in text and "@agent1" in text and "Осведомитель ×3" in text
    assert "Private Name" not in text
    assert edit.await_args.kwargs["reply_markup"] is None
    game = await restart(context, NOW)
    clock[0] += timedelta(seconds=seconds - 1)
    await callbacks.spy_callback(update, context)
    await jobs.retry_card_edits(context)
    edit.assert_awaited_once()
    update.callback_query.edit_message_reply_markup.assert_not_awaited()
    clock[0] += timedelta(seconds=1)
    await asyncio.gather(jobs.retry_card_edits(context), jobs.retry_card_edits(context))
    await jobs.retry_card_edits(context)
    assert edit.await_count == 2 and edit.await_args_list[0] == edit.await_args_list[1]
    context.bot.send_message.assert_not_awaited()
    assert (await game.get_agents(1))[0].amount == 3
    assert not await game.pending_card_edits()
    # An old button must only remove the matching keyboard and preserve the result.
    update.callback_query.message.message_id = 88
    await callbacks.spy_callback(update, context)
    update.callback_query.edit_message_reply_markup.assert_not_awaited()
    update.callback_query.message.message_id = 77
    await callbacks.spy_callback(update, context)
    update.callback_query.edit_message_reply_markup.assert_awaited_once_with(reply_markup=None)
    assert edit.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [
    "find_mole", "dead_drop", "intercept", "handler", "npc",
    "recruitment", "cooperative_operation", "death_operation",
])
async def test_resolution_survives_exit_before_callback(delivery, kind):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type=kind)).event
    assert await game.attach_message(event.event_id, 77)
    await game.database.transaction(
        lambda c: c.execute(
            "UPDATE game_events SET status='resolved',resolved_at=created_at WHERE id=?",
            (event.event_id,),
        ), immediate=True,
    )
    assert not await game.pending_card_edits()
    clock[0] += timedelta(seconds=10)
    await restart(context, clock[0])
    await jobs.retry_card_edits(context)
    await jobs.retry_card_edits(context)
    edit = context.bot.edit_message_text
    edit.assert_awaited_once()
    assert edit.await_args.kwargs["message_id"] == 77
    assert edit.await_args.kwargs["reply_markup"] is None
    assert "истекло" not in edit.await_args.kwargs["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,action", [("chase", "chase"), ("recruitment", "claim")])
async def test_lost_progress_recovers_latest_turn_and_never_reopens(delivery, kind, action):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type=kind)).event
    assert await game.attach_message(event.event_id, 77)
    for uid in (1, 2):
        update = click(f"spy:{action}:{event.event_id}", uid)
        update.callback_query.answer.side_effect = BadRequest("Query is too old")
        update.callback_query.edit_message_text.side_effect = NetworkError("offline")
        context.bot.edit_message_text.side_effect = NetworkError("offline")
        await callbacks.spy_callback(update, context)
    game = await restart(context, clock[0])
    context.bot.edit_message_text.reset_mock(side_effect=True)
    clock[0] += timedelta(seconds=3)
    await jobs.retry_card_edits(context)
    context.bot.edit_message_text.assert_awaited_once()
    new = context.bot.edit_message_text.await_args.kwargs
    assert new["reply_markup"] and "2/" in new["text"] and "@agent2" in new["text"]
    assert not await game.pending_card_edits()
    if kind == "chase":
        clock[0] += timedelta(seconds=30)
        await game.settle_chases()
        assert not await game.pending_card_edits()
    else:
        await callbacks.spy_callback(click(f"spy:claim:{event.event_id}", 3), context)
        assert context.bot.edit_message_text.await_args.kwargs["reply_markup"] is None
        assert not await game.pending_card_edits()


@pytest.mark.asyncio
async def test_publication_retry_resumes_same_event_and_charges_once(
    delivery, monkeypatch
):
    game, context, clock = delivery
    await peak(game)
    (event,) = (await game.tick()).spawned
    assert (await game.get_chat_status(CHAT_ID)).activity_score == 6
    assert await last_event(game) is None
    # No send attempted before the simulated process exit.
    game = await restart(context, NOW)
    send = AsyncMock(side_effect=[NetworkError("offline"), 123])
    monkeypatch.setattr(publication, "publish_spy_event", send)
    await jobs.spy_game_tick(context)
    assert send.await_args.args[1] == event
    assert await last_event(game) is None
    clock[0] += timedelta(seconds=29)
    await jobs.spy_game_tick(context)
    assert send.await_count == 1
    clock[0] += timedelta(seconds=1)
    await asyncio.gather(jobs.spy_game_tick(context), jobs.spy_game_tick(context))
    assert send.await_count == 2 and send.await_args.args[1] == event
    assert not await game.attach_message(event.event_id, 456)
    assert not await game.cancel_publication(event.event_id)
    assert (await game.get_chat_status(CHAT_ID)).activity_score == pytest.approx(2.7)
    assert await last_event(game) == clock[0].isoformat(timespec="microseconds")
    assert (await game.tick()).spawned == ()


@pytest.mark.asyncio
async def test_bad_snapshot_cannot_redirect_a_publication(delivery):
    game, _, _ = delivery
    event = (await game.manual_spawn(CHAT_ID)).event
    await game.database.transaction(
        lambda c: c.execute(
            "UPDATE event_delivery SET payload_json=replace(payload_json, ?, ?) "
            "WHERE event_id=?",
            (str(CHAT_ID), "-999", event.event_id),
        ),
        immediate=True,
    )
    assert (await game.tick()).spawned == ()
    assert not await game.claim_event_delivery(event.event_id, "publish")
    assert await last_event(game) is None


@pytest.mark.asyncio
async def test_cancelled_publication_allows_next_window_without_spending(delivery):
    game, _, clock = delivery
    await peak(game)
    (event,) = (await game.tick()).spawned
    assert await game.cancel_publication(event.event_id)
    assert await last_event(game) is None
    assert (await game.get_chat_status(CHAT_ID)).activity_score == 6
    clock[0] += timedelta(seconds=1)
    await peak(game)
    assert (await game.tick()).spawned == ()
    clock[0] += timedelta(seconds=29)
    await peak(game)
    (following,) = (await game.tick()).spawned
    assert following.event_id != event.event_id
    assert not await game.attach_message(event.event_id, 42)


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_disable_while_sending_removes_stale_keyboard_and_never_logs_success(
    delivery, monkeypatch, caplog, manual
):
    game, context, _ = delivery

    async def disable_before_attach(ctx, event):
        await game.disable_chat(CHAT_ID)
        return 42

    monkeypatch.setattr(publication, "publish_spy_event", disable_before_attach)
    caplog.set_level(logging.INFO)
    if manual:
        context.args = ["spawn"]
        reply = AsyncMock()
        await admin.spy_admin(
            SimpleNamespace(
                effective_user=SimpleNamespace(id=1),
                effective_chat=SimpleNamespace(id=CHAT_ID, type="group"),
                effective_message=SimpleNamespace(reply_text=reply),
            ),
            context,
        )
        assert "не подтверждена" in reply.await_args.args[0]
    else:
        await peak(game)
        await jobs.spy_game_tick(context)
    context.bot.edit_message_reply_markup.assert_awaited_once_with(
        chat_id=CHAT_ID, message_id=42, reply_markup=None
    )
    assert "spy_event_created" not in caplog.text
    assert await last_event(game) is None
    assert (await game.tick()).spawned == ()


@pytest.mark.asyncio
async def test_publication_lease_expires_and_mole_case_survives_restart(delivery):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type="find_mole")).event
    assert await game.claim_event_delivery(event.event_id, "publish")
    game = await restart(context, NOW)
    assert (await game.tick()).spawned == ()
    clock[0] += timedelta(seconds=60)
    assert (await game.tick()).spawned == (event,)
    clock[0] = event.expires_at
    assert not await game.attach_message(event.event_id, 77)
    assert (await game.tick()).spawned == ()
    assert await last_event(game) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("event_type", ["intercept", "dead_drop", "find_mole"])
async def test_shared_expiry_before_tick_is_retried_across_restart(
    delivery, event_type
):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type=event_type)).event
    assert await game.attach_message(event.event_id, 77)
    clock[0] = event.expires_at + timedelta(seconds=1)
    run = await getattr(game, f"start_{event_type}_game")(
        chat_id=CHAT_ID,
        message_id=77,
        user_id=1,
        username=None,
        display_name=None,
        now=clock[0],
    )
    assert run.status.value == "expired"
    edit = context.bot.edit_message_text
    edit.side_effect = [RetryAfter(90), BadRequest("Message to edit not found")]
    await jobs.spy_game_tick(context)
    assert edit.await_count == 1
    assert edit.await_args.kwargs["message_id"] == 77
    assert edit.await_args.kwargs["reply_markup"] is None
    clock[0] += timedelta(seconds=89)
    game = await restart(context, clock[0])
    await jobs.spy_game_tick(context)
    assert edit.await_count == 1
    clock[0] += timedelta(seconds=1)
    await jobs.spy_game_tick(context)
    assert edit.await_count == 2
    assert (
        await game.database.read(
            lambda c: c.execute("SELECT COUNT(*) FROM event_delivery").fetchone()[0]
        )
        == 0
    )


@pytest.mark.asyncio
async def test_rejected_closure_is_terminal(delivery):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type="intercept")).event
    assert await game.attach_message(event.event_id, 77)
    clock[0] = event.expires_at + timedelta(seconds=1)
    edit = context.bot.edit_message_text
    markup = context.bot.edit_message_reply_markup
    edit.side_effect = BadRequest("Message can't be edited")
    markup.side_effect = BadRequest("Message can't be edited")

    await jobs.spy_game_tick(context)

    assert edit.await_count == 1
    assert markup.await_count == 1
    assert (
        await game.database.read(
            lambda c: c.execute("SELECT COUNT(*) FROM event_delivery").fetchone()[0]
        )
        == 0
    )
    clock[0] += timedelta(seconds=10)
    await jobs.retry_card_edits(context)
    assert edit.await_count == 1
    assert markup.await_count == 1


@pytest.mark.asyncio
async def test_personal_timeout_keeps_shared_keyboard(delivery):
    game, context, clock = delivery
    event = (await game.manual_spawn(CHAT_ID, event_type="intercept")).event
    assert await game.attach_message(event.event_id, 77)
    player = dict(
        chat_id=CHAT_ID, message_id=77, user_id=1, username=None, display_name=None
    )
    await game.start_intercept_game(**player, now=NOW)
    clock[0] += timedelta(seconds=game.settings.intercept_game_run_seconds + 1)
    run = await game.start_intercept_game(**player, now=clock[0])
    assert run.status.value == "expired"
    await jobs.spy_game_tick(context)
    context.bot.edit_message_text.assert_not_awaited()
    context.bot.edit_message_reply_markup.assert_not_awaited()
    assert (await game.get_chat_status(CHAT_ID)).active_event_id == event.event_id
