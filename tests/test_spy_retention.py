"""Transient Spy state and poll cost must not grow with closed games."""
import asyncio
import gc
from datetime import timedelta
from types import SimpleNamespace

import pytest

from handlers.spy.context import _event_lock
from spy_game.activity import ActivityTracker
from test_spy_game import CHAT_ID, NOW, grant_agents, initialized_service
from time_utils import moscow_iso


@pytest.mark.asyncio
async def test_event_lock_lives_through_waiters_but_not_completed_events():
    context = SimpleNamespace(bot_data={})
    entered = []

    async def edit(index):
        async with _event_lock(context, "same"):
            entered.append(index)
            await asyncio.sleep(0)
            assert entered[-1] == index

    async with _event_lock(context, "same"):
        waiters = [asyncio.create_task(edit(i)) for i in range(5)]
        await asyncio.sleep(0)
        assert not entered
        assert _event_lock(context, "same").locked()
        for n in range(10_000):
            async with _event_lock(context, str(n)):
                pass
        gc.collect()
        locks = context.bot_data["spy_event_edit_locks"]
        assert list(locks) == ["same"]
    await asyncio.gather(*waiters)
    gc.collect()
    assert entered == list(range(5))
    assert not locks


@pytest.mark.asyncio
async def test_activity_drain_prunes_only_expired_debounce_timestamps():
    tracker = ActivityTracker(user_debounce_seconds=20)
    for user in range(10_000):
        assert await tracker.record(CHAT_ID, user, NOW)
    recent = NOW + timedelta(seconds=19)
    assert await tracker.record(CHAT_ID - 1, 1, recent)
    boundary = NOW + timedelta(seconds=20)
    assert await tracker.drain(now=boundary) == {CHAT_ID: 10_000, CHAT_ID - 1: 1}
    assert len(tracker._last_user_activity) == 1
    assert len(await tracker.drain_touches()) == 10_001
    assert not await tracker.record(CHAT_ID - 1, 1, boundary)
    assert await tracker.record(CHAT_ID, 1, boundary)
    assert await tracker.drain(now=boundary + timedelta(seconds=20)) == {CHAT_ID: 1}
    assert not tracker._last_user_activity
    immediate = ActivityTracker(user_debounce_seconds=0)
    assert await immediate.record(CHAT_ID, 1, NOW)
    assert await immediate.record(CHAT_ID, 1, NOW)
    assert not immediate._last_user_activity


@pytest.mark.asyncio
async def test_chase_poll_skips_history_and_future_retries_before_analyze(tmp_path):
    game = await initialized_service(tmp_path)

    def poll(connection):
        calls = 0

        def progress():
            nonlocal calls
            calls += 1
            return 0

        connection.set_progress_handler(progress, 10)
        try:
            result = game.repository.chase.settle_due(connection, NOW)
        finally:
            connection.set_progress_handler(None, 0)
        return [r.event_id for r in result], calls

    def populate(connection):
        now = moscow_iso(NOW)
        later = moscow_iso(NOW + timedelta(minutes=5))
        connection.executemany(
            """INSERT INTO game_events(
                id, chat_id, event_type, status, message_id,
                created_at, expires_at, payload_json, resolved_at
            ) VALUES(?, ?, ?, 'resolved', ?, ?, ?, '{}', ?)""",
            (
                (
                    str(i),
                    CHAT_ID,
                    "recruitment" if i < 10_000 else "chase",
                    i + 1,
                    now,
                    later,
                    now,
                )
                for i in range(13_002)
            ),
        )
        connection.executemany(
            """INSERT INTO chase_rounds(
                event_id, leader_user_id, turn, deadline, rewards_json,
                notified_at, next_attempt_at
            ) VALUES(?, 1, 1, ?, '[]', ?, ?)""",
            (
                (
                    str(i),
                    now,
                    now if i < 11_000 else None,
                    later if i < 13_000 else now if i == 13_000 else None,
                )
                for i in range(10_000, 13_002)
            ),
        )

    try:
        await grant_agents(game, 1, {"informant": 1})
        await game.database.transaction(populate, immediate=True)
        events, calls = await game.database.transaction(poll, immediate=True)
        assert events == ["13001", "13000"]
        # A scan of 2,000 deferred retries alone would exceed this budget.
        assert calls < 200
    finally:
        await game.close()
