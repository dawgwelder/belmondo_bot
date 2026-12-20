"""Replay, clock and SQLite snapshot regressions at the WebApp boundary."""
import asyncio
import hashlib
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from aiohttp import web
from telegram.error import BadRequest

from spy_game.service import SpyGameService
from spy_game.webapp import SpyWebAppServer
from spy_game.webapp_auth import chat_handle
from test_spy_webapp import (
    BOT_TOKEN, CHAT_ID, USER_ID, game_settings, join, make_init_data, request, web_settings,
)


@pytest_asyncio.fixture
async def server(tmp_path):
    settings = game_settings(tmp_path, allowed_chat_ids=frozenset({CHAT_ID, CHAT_ID - 1}))
    service = SpyGameService(settings, rng=SimpleNamespace(randint=lambda start, end: start))
    await service.initialize()
    await service.enable_chat(CHAT_ID)
    bot = SimpleNamespace(
        edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock(), send_message=AsyncMock()
    )
    try:
        yield SpyWebAppServer(
            service, BOT_TOKEN, web_settings(game_url="https://spy.example/spy-app/game/"), bot=bot
        )
    finally:
        await service.close()


async def launch(server, game):
    service = server.service
    event = (await service.manual_spawn(CHAT_ID, event_type=game)).event
    assert await service.attach_message(event.event_id, 900)
    return await getattr(service, f"start_{game}_game")(
        chat_id=CHAT_ID, message_id=900, user_id=USER_ID, username="bond", display_name="Private"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("game", ["dead_drop", "intercept"])
@pytest.mark.parametrize("fallback", [False, True])
async def test_two_ready_requests_publish_only_the_first_win(server, game, fallback):
    run = await launch(server, game)
    if fallback:
        server.bot.edit_message_text.side_effect = BadRequest("Message to edit not found")
    headers = {"X-Spy-Game-Token": run.launch_token}
    handler = server.game_guess if game == "dead_drop" else server.game_finish
    payload = {"guess": [0, 0, 0]} if game == "dead_drop" else {"locks": list(run.targets)}
    both_ready = asyncio.Event()
    waiting = 0

    async def body():
        nonlocal waiting
        waiting += 1
        if waiting == 2:
            both_ready.set()
        await asyncio.wait_for(both_ready.wait(), timeout=5)
        return payload

    responses = await asyncio.gather(*(handler(SimpleNamespace(headers=headers, json=body)) for _ in range(2)))
    responses.append(await handler(request(headers, payload)))
    assert [json.loads(response.text)["status"] for response in responses] == ["won"] * 3
    server.bot.edit_message_text.assert_awaited_once()
    assert server.bot.send_message.await_count == int(fallback)
    assert await server.service.database.read(
        lambda c: c.execute("SELECT COUNT(*) FROM event_history WHERE outcome='won'").fetchone()[0]
    ) == 1
    assert sum(item.amount for item in (await server.service.get_inventory(USER_ID)).items) == 1


@pytest.mark.asyncio
async def test_intercept_empty_auto_finish_preserves_attempt_until_server_deadline(server):
    run = await launch(server, "intercept")
    headers = {"X-Spy-Game-Token": run.launch_token}
    payload = json.loads((await server.game_finish(request(headers, {"locks": []}))).text)
    assert payload["status"] == "ready" and payload["score"] is None
    assert 0 < payload["remaining_ms"] <= server.service.settings.intercept_game_run_seconds * 1000
    expired = await server.service.finish_intercept_game(run.launch_token, run.targets, now=run.expires_at)
    assert expired.status.value == "expired"
    assert not await server.service.database.read(lambda c: c.execute("SELECT * FROM event_history").fetchall())
    server.bot.edit_message_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_slot_key_is_opaque_per_account_and_chat_and_stale_chat_cannot_spend(server):
    user_id = 830218956
    await join(server.service, user_id=user_id)
    headers = {"X-Telegram-Init-Data": make_init_data(user_id=user_id)}
    response = await server.state(request(headers))
    assert str(user_id) not in response.text and str(CHAT_ID) not in response.text
    key = json.loads(response.text)["slots"]["storage_key"]
    legacy = f"spy-slots:{user_id}:{CHAT_ID}"
    assert key == "spy-slots:v2:" + hashlib.sha256(legacy.encode()).hexdigest()
    assert key != (await server.service.slot_state(USER_ID, CHAT_ID))["storage_key"]
    assert key != (await server.service.slot_state(user_id, CHAT_ID - 1))["storage_key"]
    headers["X-Spy-Chat"] = chat_handle(BOT_TOKEN, user_id, CHAT_ID - 1)
    with pytest.raises(web.HTTPConflict):
        await server.contact_exchange(request(headers, {"recipe_id": "handler_tier2", "operation_id": "A"}))


@pytest.mark.asyncio
async def test_contact_exchange_replays_only_in_the_original_chat(server):
    service = server.service
    await service.enable_chat(CHAT_ID - 1)
    await join(service)
    await join(service, chat_id=CHAT_ID - 1)
    await service.get_profile(user_id=USER_ID, username="bond", display_name="Private")
    await service.database.transaction(
        lambda c: c.execute("INSERT INTO user_agents VALUES (?, 'informant', 30)", (USER_ID,)),
        immediate=True,
    )

    async def exchange(operation, chat=CHAT_ID):
        headers = {"X-Telegram-Init-Data": make_init_data(), "X-Spy-Chat": chat_handle(BOT_TOKEN, USER_ID, chat)}
        payload = {"recipe_id": "handler_tier2", "operation_id": operation}
        return json.loads((await server.contact_exchange(request(headers, payload))).text)

    first = await exchange("A")
    assert first["ok"] and await exchange("A") == first
    assert (await exchange("A", CHAT_ID - 1))["status"] == "wrong_chat"
    assert next(a.amount for a in await service.get_agents(USER_ID) if a.agent_type == "informant") == 20
    assert (await exchange("B"))["ok"]
    assert next(a.amount for a in await service.get_agents(USER_ID) if a.agent_type == "informant") == 10


@pytest.mark.asyncio
async def test_dashboard_uses_one_snapshot_during_exchange_and_income(server, monkeypatch):
    service = server.service
    await join(service)
    headers = {"X-Telegram-Init-Data": make_init_data()}
    await server.state(request(headers))  # creates the user and drains achievements
    await service.database.transaction(
        lambda c: c.execute("INSERT INTO user_agents VALUES (?, 'informant', 30)", (USER_ID,)),
        immediate=True,
    )
    writer = SpyGameService(service.settings)
    await writer.initialize()
    profile_read = threading.Event()
    resume = threading.Event()
    get_profile = service.repository.economy.get_profile

    def pause_after_profile(connection, user_id):
        profile = get_profile(connection, user_id)
        profile_read.set()
        assert resume.wait(5)
        return profile

    monkeypatch.setattr(service.repository.economy, "get_profile", pause_after_profile)
    pending = asyncio.create_task(server.state(request(headers)))
    try:
        assert await asyncio.to_thread(profile_read.wait, 5)
        result = await writer.exchange_with_contact(
            operation_id="A", recipe_id="handler_tier2", chat_id=CHAT_ID, user_id=USER_ID,
            username="bond", display_name="Private",
        )
        assert result.status.value == "success"
        await writer.database.transaction(
            lambda c: c.execute("UPDATE user_agents SET amount=amount+2 WHERE agent_type='informant'"),
            immediate=True,
        )
    finally:
        resume.set()
        await writer.close()

    for response, total in ((await pending, 30), (await server.state(request(headers)), 23)):
        payload = json.loads(response.text)
        assert payload["profile"]["total_agents"] == total
        assert sum(a["amount"] for a in payload["agents"]) == total
        assert payload["leaderboard"][0]["total_agents"] == total
