import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from telegram.error import NetworkError

import handlers.duel as duel_handlers
from handlers.spy.jobs import retry_card_edits
from spy_game.models import DuelWagerStatus
from spy_game.service import SpyGameService
from spy_game.settings import SpySettings


SCENARIO = {"title": "Test", "setting": "Roof", "condition": "Win"}


class TaskApplication:
    def __init__(self):
        self.tasks = []

    def create_task(self, coroutine, **kwargs):
        task = asyncio.create_task(coroutine, name=kwargs.get("name"))
        self.tasks.append(task)
        return task

    async def wait_tasks(self):
        return await asyncio.wait_for(asyncio.gather(*self.tasks, return_exceptions=True), timeout=1)


def user(user_id):
    return SimpleNamespace(id=user_id, username=f"agent{user_id}", full_name=f"Private {user_id}", is_bot=False)


def command(user_id=1):
    return SimpleNamespace(
        effective_user=user(user_id),
        effective_chat=SimpleNamespace(id=-100),
        message=SimpleNamespace(
            reply_to_message=SimpleNamespace(from_user=user(2)),
            entities=(),
            reply_text=AsyncMock(return_value=SimpleNamespace(message_id=900)),
        ),
    )


def callback(duel_id, user_id, action):
    return SimpleNamespace(
        effective_user=user(user_id),
        effective_chat=SimpleNamespace(id=-100),
        callback_query=SimpleNamespace(
            data=f"duel:{duel_id}:{action}",
            answer=AsyncMock(),
            edit_message_text=AsyncMock(),
            message=SimpleNamespace(message_id=900),
        ),
    )


@pytest_asyncio.fixture
async def context(tmp_path, monkeypatch):
    service = SpyGameService(
        SpySettings(
            mode="dev",
            enabled=True,
            database_path=tmp_path / "duels.sqlite3",
            allowed_chat_ids=frozenset({-100}),
        )
    )
    await service.initialize()
    await service.enable_chat(-100)
    for user_id in (1, 2):
        await service.get_profile(user_id=user_id, username=f"agent{user_id}", display_name=f"Private {user_id}")
        await service.database.transaction(
            lambda connection, uid=user_id: connection.execute(
                "INSERT INTO user_agents(user_id, agent_type, amount) VALUES (?, 'informant', 10)",
                (uid,),
            ),
            immediate=True,
        )
    ctx = SimpleNamespace(
        args=[],
        chat_data={},
        bot_data={"spy_game": service, "master": 999},
        bot=SimpleNamespace(delete_message=AsyncMock()),
        job_queue=SimpleNamespace(run_once=Mock(), get_jobs_by_name=lambda _: ()),
        application=TaskApplication(),
    )
    monkeypatch.setattr(duel_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    monkeypatch.setattr(duel_handlers, "_generate_scenario", AsyncMock(return_value=SCENARIO))
    yield ctx
    for task in ctx.application.tasks:
        if not task.done():
            task.cancel()
    await ctx.application.wait_tasks()
    await service.close()


@pytest.mark.asyncio
async def test_preparation_returns_immediately_reserves_chat_and_can_be_cancelled(context, monkeypatch):
    started = asyncio.Event()

    async def slow_scenario(*_args):
        started.set()
        await asyncio.Event().wait()

    generator = AsyncMock(side_effect=slow_scenario)
    monkeypatch.setattr(duel_handlers, "_generate_scenario", generator)
    first = command()
    await asyncio.wait_for(duel_handlers.duel(first, context), timeout=1)
    await asyncio.wait_for(started.wait(), timeout=1)
    assert next(iter(context.chat_data["duels"].values()))["status"] == "preparing"
    first.message.reply_text.assert_not_awaited()

    duplicate = command()
    await duel_handlers.duel(duplicate, context)
    assert "уже идёт" in duplicate.message.reply_text.await_args.args[0]
    generator.assert_awaited_once()

    await duel_handlers.duel_cancel(command(), context)
    results = await context.application.wait_tasks()
    assert isinstance(results[0], asyncio.CancelledError)
    assert context.chat_data["duels"] == {}
    assert (await context.bot_data["spy_game"].get_active_duel_wager(-100)).status is DuelWagerStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_cancel_after_escrow_refunds_before_background_exits(context, monkeypatch):
    service = context.bot_data["spy_game"]
    create = service.create_duel_wager
    debited = asyncio.Event()
    created = []

    async def slow_create(**kwargs):
        result = await create(**kwargs)
        created.append(result.duel_id)
        debited.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(service, "create_duel_wager", slow_create)
    first = command()
    await duel_handlers.duel(first, context)
    await asyncio.wait_for(debited.wait(), timeout=1)
    await duel_handlers.duel_cancel(command(), context)
    await context.application.wait_tasks()

    assert (await service.get_duel_wager(created[0])).status is DuelWagerStatus.REFUNDED
    assert next(agent.amount for agent in await service.get_agents(1) if agent.agent_type == "informant") == 10
    assert context.chat_data["duels"] == {}
    first.message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_late_cancelled_publication_is_deleted_and_refunded(context):
    sending = asyncio.Event()

    async def late_reply(*_args, **_kwargs):
        sending.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return SimpleNamespace(message_id=900)

    first = command()
    first.message.reply_text.side_effect = late_reply
    await duel_handlers.duel(first, context)
    await asyncio.wait_for(sending.wait(), timeout=1)
    duel_id = next(iter(context.chat_data["duels"]))
    await duel_handlers.duel_cancel(command(), context)
    await context.application.wait_tasks()

    assert (await context.bot_data["spy_game"].get_duel_wager(duel_id)).status is DuelWagerStatus.REFUNDED
    context.bot.delete_message.assert_awaited_once_with(chat_id=-100, message_id=900)
    context.job_queue.run_once.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_at", ["message", "timer"])
async def test_failed_publication_refunds_and_releases_chat(context, failure_at):
    update = command()
    failing_call = update.message.reply_text if failure_at == "message" else context.job_queue.run_once
    failing_call.side_effect = RuntimeError("publication failed")
    await duel_handlers.duel(update, context)
    duel_id = next(iter(context.chat_data["duels"]))
    results = await context.application.wait_tasks()
    assert isinstance(results[0], RuntimeError)
    assert context.chat_data["duels"] == {}
    assert (await context.bot_data["spy_game"].get_duel_wager(duel_id)).status is DuelWagerStatus.REFUNDED
    if failure_at == "timer":
        context.bot.delete_message.assert_awaited_once_with(chat_id=-100, message_id=900)


@pytest.mark.asyncio
async def test_narration_does_not_block_or_resettle_and_cannot_be_cancelled(context, monkeypatch):
    await duel_handlers.duel(command(), context)
    assert await context.application.wait_tasks() == [None]
    duel_id = next(iter(context.chat_data["duels"]))
    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)
    await duel_handlers.duel_callback(callback(duel_id, 1, "move:defend"), context)
    narrating, release = asyncio.Event(), asyncio.Event()

    async def narrate(_duel, winner_key):
        narrating.set()
        await release.wait()
        return {"winner": "opponent", "narration": "Done", "reason": "Server result"}

    narrator = AsyncMock(side_effect=narrate)
    monkeypatch.setattr(duel_handlers, "_narrate_wagered_duel", narrator)
    last = callback(duel_id, 2, "move:attack")
    await asyncio.wait_for(duel_handlers.duel_callback(last, context), timeout=1)
    await asyncio.wait_for(narrating.wait(), timeout=1)
    persisted = await context.bot_data["spy_game"].get_duel_wager(duel_id)
    assert persisted.status is DuelWagerStatus.WON
    assert persisted.winner_user_id == 1
    assert context.chat_data["duels"][duel_id]["status"] == "judging"

    await duel_handlers.duel_callback(callback(duel_id, 2, "move:attack"), context)
    cancellation = command()
    await duel_handlers.duel_cancel(cancellation, context)
    assert "Результат дуэли уже определён" in cancellation.message.reply_text.await_args.args[0]
    narrator.assert_awaited_once()
    release.set()
    assert await context.application.wait_tasks() == [None, None]
    assert context.chat_data["duels"] == {}
    assert "Победитель: @agent1" in last.callback_query.edit_message_text.await_args.args[0]
    assert (await context.bot_data["spy_game"].get_duel_wager(duel_id)).winner_user_id == 1


@pytest.mark.asyncio
async def test_stale_narration_cannot_publish_or_remove_replacement(context, monkeypatch):
    old = {
        "id": "old",
        "status": "judging",
        "players": {
            "challenger": {"id": 1, "name": "one"},
            "opponent": {"id": 2, "name": "two"},
        },
        "scenario": SCENARIO,
        "actions": {"1": "defend", "2": "attack"},
    }
    context.chat_data["duels"] = {"old": old}
    replacement = dict(old)

    async def stale_result(*_args):
        context.chat_data["duels"]["old"] = replacement
        return {"winner": "challenger", "narration": "Old", "reason": "Old"}

    monkeypatch.setattr(duel_handlers, "_narrate_wagered_duel", stale_result)
    update = callback("old", 2, "move:attack")
    await duel_handlers._publish_duel_verdict(update, context, old, "challenger")
    assert context.chat_data["duels"]["old"] is replacement
    update.callback_query.edit_message_text.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["connect", "stream"])
@pytest.mark.parametrize("operation", ["scenario", "narration"])
async def test_duel_model_timeout_covers_connection_and_stream(monkeypatch, phase, operation):
    closed = asyncio.Event()

    class Stream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            closed.set()

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.Event().wait()

    async def create(**_kwargs):
        if phase == "connect":
            await asyncio.Event().wait()
        return Stream()

    monkeypatch.setattr(duel_handlers, "DUEL_MODEL_TIMEOUT_SECONDS", 0.01)
    monkeypatch.setattr(
        duel_handlers, "get_client", lambda: SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    )
    if operation == "scenario":
        pending = duel_handlers._generate_scenario("one", "two")
    else:
        duel = {
            "players": {
                "challenger": {"id": 1, "name": "one"},
                "opponent": {"id": 2, "name": "two"},
            },
            "scenario": SCENARIO,
            "actions": {"1": "defend", "2": "attack"},
        }
        pending = duel_handlers._narrate_wagered_duel(duel, "opponent")
    result = await asyncio.wait_for(pending, timeout=1)
    if operation == "scenario":
        assert result in duel_handlers._FALLBACK_SCENARIOS
    else:
        assert "two" in result["narration"]
    assert closed.is_set() is (phase == "stream")


async def _start_wager(context):
    await duel_handlers.duel(command(), context)
    await context.application.wait_tasks()
    return next(iter(context.chat_data["duels"]))


async def _assert_settlement(service, duel_id, resolution, balances):
    row = await service.get_duel_wager(duel_id)
    assert row.resolution == resolution
    actual = [
        next(a.amount for a in await service.get_agents(uid) if a.agent_type == "informant")
        for uid in (1, 2)
    ]
    assert actual == balances
    history = await service.database.read(
        lambda conn: conn.execute(
            "SELECT outcome FROM spy_duel_history WHERE duel_id = ?", (duel_id,)
        ).fetchall()
    )
    assert [entry["outcome"] for entry in history] == [resolution]


@pytest.mark.asyncio
@pytest.mark.parametrize("first_move", [False, True])
async def test_restored_duel_uses_original_deadline_and_tick_releases_chat(context, first_move):
    service = context.bot_data["spy_game"]
    duel_id = await _start_wager(context)
    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)
    wager = await service.get_duel_wager(duel_id)
    context.chat_data.clear()
    context.job_queue.run_once.reset_mock()

    if first_move:
        await duel_handlers.duel_callback(callback(duel_id, 1, "move:defend"), context)
    else:
        await duel_handlers.duel(command(), context)
    timeout = context.job_queue.run_once.call_args
    assert timeout.args == (duel_handlers.duel_move_timeout, wager.expires_at)
    assert timeout.kwargs["data"]["message_id"] == 900

    await service.tick(now=wager.expires_at + timedelta(seconds=1))
    await _assert_settlement(
        service, duel_id,
        "move_timeout" if first_move else "move_timeout_no_moves",
        [11, 9] if first_move else [10, 10],
    )
    replacement = await _start_wager(context)
    assert replacement != duel_id
    stale = callback(duel_id, 2, "move:attack")
    await duel_handlers.duel_callback(stale, context)
    assert "принят" not in stale.callback_query.answer.await_args.args[0]
    assert list(context.chat_data["duels"]) == [replacement]
    assert (await service.get_duel_wager(replacement)).status is DuelWagerStatus.PENDING


@pytest.mark.asyncio
async def test_late_move_does_not_reopen_technical_win(context):
    service = context.bot_data["spy_game"]
    duel_id = await _start_wager(context)
    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)
    await duel_handlers.duel_callback(callback(duel_id, 1, "move:defend"), context)
    wager = await service.get_duel_wager(duel_id)
    await service.tick(now=wager.expires_at + timedelta(seconds=1))

    late = callback(duel_id, 2, "move:attack")
    await duel_handlers.duel_callback(late, context)

    assert "принят" not in late.callback_query.answer.await_args.args[0]
    assert "Победитель: @agent1" in late.callback_query.edit_message_text.await_args.args[0]
    assert not late.callback_query.edit_message_text.await_args.kwargs.get("reply_markup")
    assert context.chat_data["duels"] == {}
    await _assert_settlement(service, duel_id, "move_timeout", [11, 9])


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["answer", "edit_message_text"])
async def test_second_move_after_restart_frees_chat_despite_telegram_failure(context, monkeypatch, failure):
    service = context.bot_data["spy_game"]
    duel_id = await _start_wager(context)
    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)
    await duel_handlers.duel_callback(callback(duel_id, 1, "move:defend"), context)
    context.chat_data.clear()
    last = callback(duel_id, 2, "move:attack")
    getattr(last.callback_query, failure).side_effect = RuntimeError("Telegram unavailable")
    monkeypatch.setattr(
        duel_handlers, "_narrate_wagered_duel",
        AsyncMock(return_value={"winner": "challenger", "narration": "Done", "reason": "Server"}),
    )

    await duel_handlers.duel_callback(last, context)
    assert await context.application.wait_tasks() == [None, None]
    assert context.chat_data["duels"] == {}
    await _assert_settlement(service, duel_id, "moves", [11, 9])
    assert await _start_wager(context) != duel_id


@pytest.mark.asyncio
async def test_duel_progress_and_timeout_edits_recover_without_repeating_escrow(context, monkeypatch):
    from time_utils import moscow_now

    clock = [moscow_now()]
    monkeypatch.setattr("spy_game.use_cases.duels.moscow_now", lambda: clock[0])
    service = context.bot_data["spy_game"]
    duel_id = await _start_wager(context)
    accept = callback(duel_id, 2, "accept")
    accept.callback_query.answer.side_effect = NetworkError("offline")
    accept.callback_query.edit_message_text.side_effect = NetworkError("offline")
    await duel_handlers.duel_callback(accept, context)
    edit = context.bot.edit_message_text = AsyncMock()
    clock[0] += timedelta(seconds=3)
    await retry_card_edits(context)
    assert edit.await_args.kwargs["reply_markup"] is not None
    assert not await service.duels.pending_cards()
    clock[0] = (await service.get_duel_wager(duel_id)).expires_at
    await service.tick(now=clock[0])
    clock[0] += timedelta(seconds=5)
    await asyncio.gather(retry_card_edits(context), retry_card_edits(context))
    assert edit.await_count == 2
    assert "возвращены" in edit.await_args.kwargs["text"]
    assert edit.await_args.kwargs["reply_markup"] is None
    await _assert_settlement(service, duel_id, "move_timeout_no_moves", [10, 10])


@pytest.mark.asyncio
async def test_pending_restart_rearms_timer_and_handles_refund(context):
    service = context.bot_data["spy_game"]
    duel_id = await _start_wager(context)
    wager = await service.get_duel_wager(duel_id)
    context.chat_data.clear()
    context.job_queue.run_once.reset_mock()
    await duel_handlers.duel(command(), context)
    timer = context.job_queue.run_once.call_args
    assert timer.args == (duel_handlers.duel_accept_timeout, wager.expires_at)
    context.job = SimpleNamespace(data=timer.kwargs["data"])
    context.bot.edit_message_text = AsyncMock(side_effect=RuntimeError("Telegram unavailable"))
    await service.tick(now=wager.expires_at + timedelta(seconds=1))
    await duel_handlers.duel_accept_timeout(context)
    context.bot.edit_message_text.assert_awaited_once()
    assert context.chat_data["duels"] == {}
    await _assert_settlement(service, duel_id, "accept_timeout", [10, 10])


@pytest.mark.asyncio
async def test_only_opponent_can_accept_challenge(context):
    duel_id = await _start_wager(context)
    wrong = callback(duel_id, 1, "accept")
    await duel_handlers.duel_callback(wrong, context)
    wrong.callback_query.answer.assert_awaited_once_with(
        "Эта кнопка предназначена только вызванному дуэлянту.", show_alert=True
    )
    assert context.chat_data["duels"][duel_id]["status"] == "pending"


@pytest.mark.asyncio
async def test_mentioned_username_is_bound_to_user_id_on_accept(context):
    challenge = command()
    challenge.message.reply_to_message = None
    challenge.message.entities = [SimpleNamespace(type="mention")]
    challenge.message.parse_entity = lambda _: "@AGENT2"
    context.args = ["@AGENT2"]
    await duel_handlers.duel(challenge, context)
    await context.application.wait_tasks()
    duel_id = next(iter(context.chat_data["duels"]))
    assert context.chat_data["duels"][duel_id]["players"]["opponent"]["id"] is None

    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)

    duel = context.chat_data["duels"][duel_id]
    assert duel["status"] == "choosing"
    assert duel["players"]["opponent"]["id"] == 2
    assert (await context.bot_data["spy_game"].get_duel_wager(duel_id)).opponent_user_id == 2


@pytest.mark.asyncio
async def test_outsider_cannot_choose_a_move(context):
    duel_id = await _start_wager(context)
    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)
    outsider = callback(duel_id, 42, "move:attack")
    await duel_handlers.duel_callback(outsider, context)
    outsider.callback_query.answer.assert_awaited_once_with(
        "Наблюдатели не могут вмешиваться в дуэль.", show_alert=True
    )
    assert not context.chat_data["duels"][duel_id]["actions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("uid, action", [(1, "cancel"), (2, "decline")])
async def test_pending_callback_returns_stake(context, uid, action):
    duel_id = await _start_wager(context)
    await duel_handlers.duel_callback(callback(duel_id, uid, action), context)
    assert not context.chat_data["duels"]
    await _assert_settlement(context.bot_data["spy_game"], duel_id, action, [10, 10])


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [["-5"], ["3.0"], ["1", "3"], ["bad"], ["2"], ["@other", "1"], ["²"]])
async def test_invalid_reply_stake_never_generates_or_reserves(context, args):
    context.args = args
    challenge = command()
    await duel_handlers.duel(challenge, context)
    await context.application.wait_tasks()
    duel_handlers._generate_scenario.assert_not_awaited()
    assert not context.chat_data["duels"]
    challenge.message.reply_text.assert_awaited_once()
    service = context.bot_data["spy_game"]
    assert (await service.get_active_duel_wager(-100)).status is DuelWagerStatus.NOT_FOUND
    assert next(agent.amount for agent in await service.get_agents(1) if agent.agent_type == "informant") == 10


@pytest.mark.asyncio
@pytest.mark.parametrize("args", [["5", "@agent2"], ["@agent2", "3", "5"], ["@agent2", "-5"]])
async def test_invalid_mention_stake_does_not_start_duel(context, args):
    challenge = command()
    challenge.message.reply_to_message = None
    challenge.message.entities = [SimpleNamespace(type="mention")]
    challenge.message.parse_entity = lambda _: "@agent2"
    context.args = args
    await duel_handlers.duel(challenge, context)
    assert not context.application.tasks
    assert not context.chat_data["duels"]
    challenge.message.reply_text.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("amount", [1, 3, 5])
@pytest.mark.parametrize("target", ["reply", "mention", "text_mention"])
async def test_valid_duel_commands_reserve_exact_amount(context, amount, target):
    challenge = command()
    if target != "reply":
        label = "Agent Two" if target == "text_mention" else "@agent2"
        challenge.message.reply_to_message = None
        challenge.message.entities = [SimpleNamespace(type=target, user=user(2))]
        challenge.message.parse_entity = lambda _: label
        context.args = label.split()
    context.args.append(str(amount))
    await duel_handlers.duel(challenge, context)
    await context.application.wait_tasks()
    wager = await context.bot_data["spy_game"].get_active_duel_wager(-100)
    assert wager.status is DuelWagerStatus.PENDING
    assert wager.stake_amount == amount


@pytest.mark.asyncio
async def test_pause_keeps_wager_settlement_available(context):
    duel_id = await _start_wager(context)
    await duel_handlers.duel_callback(callback(duel_id, 2, "accept"), context)
    context.bot_data["paused"] = True
    await duel_handlers.duel_callback(callback(duel_id, 1, "forfeit"), context)
    await _assert_settlement(context.bot_data["spy_game"], duel_id, "forfeit", [9, 11])
