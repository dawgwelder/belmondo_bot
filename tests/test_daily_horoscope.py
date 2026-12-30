import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers import ai
from test_ai_background import request
from time_utils import MOSCOW


@pytest.mark.asyncio
async def test_daily_horoscope_shared_persistent_and_rotates_at_midnight(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    now = datetime(2026, 12, 19, 23, 59, tzinfo=MOSCOW)
    monkeypatch.setattr(ai, "moscow_now", lambda: now)
    monkeypatch.setattr(ai, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    prompt = AsyncMock(return_value="forecast")
    monkeypatch.setattr(ai, "build_ai_horoscope_user_message", prompt)
    monkeypatch.setattr(ai, "_send_placeholder", AsyncMock(return_value=None))
    create = AsyncMock()
    monkeypatch.setattr(ai, "get_client", lambda: SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(ai, "parse_stream", AsyncMock(side_effect=["Today", "Tomorrow"]))
    sent = AsyncMock()
    monkeypatch.setattr(ai, "_send_ai_horoscope_structured", sent)

    async def invoke(chat_id, data):
        update, ctx = request(chat_id)
        ctx.bot_data = data
        await ai.ai_horoscope(update, ctx)
        await ctx.application.tasks[-1]

    data = {}
    await asyncio.gather(invoke(1, data), invoke(2, data))
    await invoke(1, data)
    restarted = {}
    await invoke(2, restarted)
    assert [call.args[2] for call in sent.await_args_list] == ["Today"] * 4
    prompt.assert_awaited_once()
    create.assert_awaited_once()
    now += timedelta(minutes=1)
    await invoke(1, restarted)
    assert sent.await_args.args[2] == "Tomorrow"
    assert create.await_count == 2
    assert prompt.await_args.kwargs["day"] == now.date()


@pytest.mark.asyncio
async def test_no_cache_for_denied_empty_or_failed_request(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    update, ctx = request()
    allowed = AsyncMock(side_effect=[False, True, True, True, True])
    monkeypatch.setattr(ai, "ensure_master_in_chat_for_ai", allowed)
    monkeypatch.setattr(ai, "_send_placeholder", AsyncMock(return_value=None))
    monkeypatch.setattr(ai, "build_ai_horoscope_user_message", AsyncMock(return_value="prompt"))
    create = AsyncMock()
    monkeypatch.setattr(ai, "get_client", lambda: SimpleNamespace(chat=SimpleNamespace(
        completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(ai, "parse_stream", AsyncMock(side_effect=[RuntimeError(), " ", "saved"]))
    sent = AsyncMock(side_effect=[RuntimeError("Telegram unavailable"), None])
    monkeypatch.setattr(ai, "_send_ai_horoscope_structured", sent)
    for i in range(5):
        await ai.ai_horoscope(update, ctx)
        task = ctx.application.tasks[-1]
        if i == 3:
            with pytest.raises(RuntimeError):
                await task
        else:
            await task
        if i < 3:
            assert not (tmp_path / "var" / "ai-horoscope-dev.json").exists()
    assert create.await_count == 3
    assert sent.await_count == 2
    assert sent.await_args.args[2] == "saved"
