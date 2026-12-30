from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import guards
from state import RECENT_USER_LIMIT, ensure_chat_state, recent_trigger_input, remember_chat_user
from time_utils import moscow_now


def test_recent_users_bounded_and_trigger_window_expires():
    ctx = SimpleNamespace(chat_data={})
    now = moscow_now()
    data = ensure_chat_state(ctx)
    for n in range(10_000):
        remember_chat_user(ctx, SimpleNamespace(id=n, username=f"User{n}"))
        assert not recent_trigger_input(data, n, now)
    assert len(data["spam_stopper"]) == len(data["known_chat_users"]) == RECENT_USER_LIMIT
    assert "user0" not in data["known_chat_users"]
    assert data["known_chat_users"]["user9999"].id == 9999
    assert recent_trigger_input(data, 9999, now + timedelta(seconds=2))
    assert not recent_trigger_input(data, 9999, now + timedelta(seconds=5))
    assert list(data["spam_stopper"]) == [9999]


@pytest.mark.asyncio
async def test_membership_cache_per_bot_master_and_chat(monkeypatch):
    clock = 0
    monkeypatch.setattr(guards, "time", SimpleNamespace(monotonic=lambda: clock))
    member = AsyncMock(return_value=SimpleNamespace(status="member"))
    ctx = SimpleNamespace(bot_data={}, bot=SimpleNamespace(get_chat_member=member))
    assert await guards._is_master_in_chat(1, 2, ctx)
    assert await guards._is_master_in_chat(1, 2, ctx)
    member.assert_awaited_once()
    member.return_value = SimpleNamespace(status="left")
    assert not await guards._is_master_in_chat(1, 3, ctx)
    for i in range(10, guards._MASTER_CACHE_LIMIT + 20):
        assert not await guards._is_master_in_chat(i, 2, ctx)
    assert len(ctx.bot_data["master_membership"]) == guards._MASTER_CACHE_LIMIT
    clock = 60
    assert not await guards._is_master_in_chat(1, 2, ctx)
    assert len(ctx.bot_data["master_membership"]) == 1


@pytest.mark.asyncio
async def test_membership_lookup_failure_is_not_cached(monkeypatch):
    monkeypatch.setattr(guards, "time", SimpleNamespace(monotonic=lambda: 0))
    member = AsyncMock(
        side_effect=[RuntimeError("network"), SimpleNamespace(status="member")]
    )
    ctx = SimpleNamespace(bot_data={}, bot=SimpleNamespace(get_chat_member=member))
    assert not await guards._is_master_in_chat(1, 2, ctx)
    assert ctx.bot_data["master_membership"] == {}
    assert await guards._is_master_in_chat(1, 2, ctx)
    assert member.await_count == 2
