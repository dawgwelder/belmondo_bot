from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.roulette import roulette_callback, start_roulette


def _update(user_id, name):
    query = SimpleNamespace(
        data="roulette:test:pull",
        answer=AsyncMock(),
        edit_message_text=AsyncMock(),
    )
    user = SimpleNamespace(id=user_id, username=None, full_name=name)
    return SimpleNamespace(
        callback_query=query,
        effective_user=user,
        effective_chat=SimpleNamespace(id=-100),
    )


@pytest.mark.asyncio
async def test_roulette_tracks_safe_pull_and_losing_pull():
    game = {
        "id": "test",
        "bullet_chamber": 2,
        "pulls_taken": 0,
        "players": {},
        "player_order": [],
        "loser": None,
    }
    context = SimpleNamespace(chat_data={"roulette_games": {"test": game}})

    first_update = _update(1, "Alice")
    await roulette_callback(first_update, context)

    assert context.chat_data["roulette_games"]["test"]["pulls_taken"] == 1
    assert game["players"]["1"]["pulls"] == 1
    first_update.callback_query.answer.assert_awaited_once_with("Щёлк. Пусто.")
    first_text = first_update.callback_query.edit_message_text.await_args.args[0]
    assert "Нажатий на курок осталось: 5 из 6" in first_text

    second_update = _update(2, "Bob")
    await roulette_callback(second_update, context)

    assert context.chat_data["roulette_games"] == {}
    second_update.callback_query.answer.assert_awaited_once_with("Бах.")
    final_text = second_update.callback_query.edit_message_text.await_args.args[0]
    assert "Проиграл: Bob" in final_text
    assert "Alice: 1 раз" in final_text
    assert "Bob: 1 раз" in final_text


@pytest.mark.asyncio
async def test_roulette_can_start_from_callback_message():
    source_message = SimpleNamespace(reply_text=AsyncMock())
    query = SimpleNamespace(message=source_message)
    update = SimpleNamespace(
        message=None,
        callback_query=query,
        effective_chat=SimpleNamespace(id=-100),
    )
    context = SimpleNamespace(chat_data={})

    await start_roulette(update, context)

    assert len(context.chat_data["roulette_games"]) == 1
    args, kwargs = source_message.reply_text.await_args
    assert "Русская рулетка началась." in args[0]
    assert kwargs["reply_markup"].inline_keyboard[0][0].text == "Нажать на курок"


@pytest.mark.asyncio
async def test_failed_roulette_publication_allows_immediate_retry():
    send = AsyncMock(side_effect=[RuntimeError("telegram failed"), SimpleNamespace(message_id=7)])
    update = SimpleNamespace(message=SimpleNamespace(reply_text=send), effective_chat=SimpleNamespace(id=1))
    context = SimpleNamespace(chat_data={})
    with pytest.raises(RuntimeError):
        await start_roulette(update, context)
    assert not context.chat_data["roulette_games"]
    await start_roulette(update, context)
    assert next(iter(context.chat_data["roulette_games"].values()))["message_id"] == 7


@pytest.mark.asyncio
async def test_deleted_roulette_keyboard_expires_and_old_click_cannot_touch_replacement(monkeypatch):
    import handlers.roulette as roulette

    now = 100
    monkeypatch.setattr(roulette, "monotonic", lambda: now)
    send = AsyncMock(side_effect=[SimpleNamespace(message_id=7), SimpleNamespace(message_id=8)])
    update = SimpleNamespace(message=SimpleNamespace(reply_text=send), effective_chat=SimpleNamespace(id=1))
    context = SimpleNamespace(chat_data={})
    await start_roulette(update, context)
    old_id = next(iter(context.chat_data["roulette_games"]))
    now += roulette.ROULETTE_IDLE_SECONDS
    await start_roulette(update, context)
    game = next(iter(context.chat_data["roulette_games"].values()))
    assert game["id"] != old_id and game["message_id"] == 8
    stale = _update(1, "Анна")
    stale.callback_query.data = f"roulette:{old_id}:pull"
    await roulette_callback(stale, context)
    assert game["pulls_taken"] == 0
    stale.callback_query.edit_message_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_valid_pull_extends_idle_deadline(monkeypatch):
    import handlers.roulette as roulette

    now = 10
    monkeypatch.setattr(roulette, "monotonic", lambda: now)
    monkeypatch.setattr(roulette.random, "randint", lambda *_: 6)
    message = SimpleNamespace(message_id=7)
    send = AsyncMock(return_value=message)
    update = SimpleNamespace(message=SimpleNamespace(reply_text=send), effective_chat=SimpleNamespace(id=1))
    context = SimpleNamespace(chat_data={})
    await start_roulette(update, context)
    current = next(iter(context.chat_data["roulette_games"].values()))
    click = _update(1, "Анна")
    click.callback_query.data = f"roulette:{current['id']}:pull"
    click.callback_query.message = message
    now += roulette.ROULETTE_IDLE_SECONDS - 1
    await roulette_callback(click, context)
    assert current["pulls_taken"] == 1
    now += 1
    await start_roulette(update, context)
    assert "уже крутится" in send.await_args.args[0]
