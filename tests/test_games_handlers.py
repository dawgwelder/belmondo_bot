import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from time_utils import MOSCOW

import handlers.games as game_handlers
from games import GamePhase
from games.scenarios import SCENARIOS


class FakeJob:
    def __init__(self, name):
        self.name = name
        self.removed = False

    def schedule_removal(self):
        self.removed = True


class FakeJobQueue:
    def __init__(self):
        self.jobs = []

    def run_once(self, callback, when, **kwargs):
        job = FakeJob(kwargs["name"])
        job.callback = callback
        job.when = when
        job.data = kwargs["data"]
        job.chat_id = kwargs["chat_id"]
        self.jobs.append(job)
        return job

    def get_jobs_by_name(self, name):
        return tuple(job for job in self.jobs if job.name == name and not job.removed)


class FakeApplication:
    def __init__(self):
        self.tasks = []

    def create_task(self, coroutine, update=None, *, name=None):
        task = asyncio.create_task(coroutine, name=name)
        self.tasks.append(task)
        return task

    async def wait_tasks(self):
        if self.tasks:
            tasks = list(self.tasks)
            self.tasks.clear()
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=1)


class FakeMessage:
    def __init__(self, message_id, user=None, text=None, reply_to_message=None):
        self.message_id = message_id
        self.from_user = user
        self.text = text
        self.reply_to_message = reply_to_message
        self.date = datetime.now(MOSCOW)
        self.replies = []

    async def reply_text(self, text, **kwargs):
        sent = FakeMessage(1000 + len(self.replies))
        sent.text = text
        sent.reply_markup = kwargs.get("reply_markup")
        self.replies.append(sent)
        return sent


class FakeBot:
    def __init__(self):
        self.sent = []
        self.deleted = []

    async def send_message(self, **kwargs):
        sent = FakeMessage(2000 + len(self.sent))
        sent.text = kwargs["text"]
        self.sent.append((kwargs, sent))
        return sent

    async def delete_message(self, **kwargs):
        self.deleted.append(kwargs)


class FakeQuery:
    def __init__(self, data, message=None):
        self.data = data
        self.message = message
        self.answers = []
        self.edits = []

    async def answer(self, text=None, **kwargs):
        self.answers.append((text, kwargs))

    async def edit_message_text(self, text, **kwargs):
        self.edits.append((text, kwargs))


class FakeScenario:
    game_type = "alibi"
    title = "Алиби, месье"
    command = "/alibi"
    lobby_intro = "Тестовое лобби."

    async def generate_opening(self, _game):
        return {"incident": "incident", "common_question": "question"}

    async def generate_round_two(self, _game):
        return {"questions": {"1": "q1", "2": "q2", "3": "q3"}}

    async def generate_verdict(self, _game):
        return {
            "analysis": "done",
            "winner_id": 1,
            "suspect_id": 2,
            "nominations": [],
        }

    def format_opening_message(self, _game, opening):
        return f"{opening['incident']}\n{opening['common_question']}"

    def format_round_two_message(self, _game, payload):
        return "\n".join(payload["questions"].values())

    def format_verdict_message(self, _game, verdict):
        return f"winner={verdict['winner_id']}"


def user(user_id, name):
    return SimpleNamespace(id=user_id, username=None, full_name=name, is_bot=False)


def context():
    return SimpleNamespace(
        chat_data={},
        bot_data={"master": 999, "paused": False, "self_id": 777, "spam_mode": "none"},
        job_queue=FakeJobQueue(),
        bot=FakeBot(),
        application=FakeApplication(),
    )


def message_update(user_value, message, chat_id=-100):
    return SimpleNamespace(
        message=message,
        callback_query=None,
        effective_user=user_value,
        effective_chat=SimpleNamespace(id=chat_id),
    )


def callback_update(user_value, data, chat_id=-100, message=None):
    query = FakeQuery(data, message=message)
    return (
        SimpleNamespace(
            message=None,
            callback_query=query,
            effective_user=user_value,
            effective_chat=SimpleNamespace(id=chat_id),
        ),
        query,
    )


@pytest.mark.asyncio
async def test_game_command_shows_menu():
    ctx = context()
    creator = user(1, "Анна")
    message = FakeMessage(10, creator, "/game")

    await game_handlers.game(message_update(creator, message), ctx)

    reply = message.replies[0]
    buttons = [button for row in reply.reply_markup.inline_keyboard for button in row]
    assert reply.text == "Выберите игру:"
    assert [(button.text, button.callback_data) for button in buttons] == [
        ("Шпионская операция", "game:select:operation"),
        ("Создай алиби", "game:select:alibi"),
        ("Продай это Бельмондо", "game:select:pitch"),
        ("Погоня на чём попало", "game:select:chase"),
        ("Кастинг злодеев", "game:select:villain_casting"),
        ("Ограбление за 12 франков", "game:select:budget_heist"),
        ("Объясните прессе", "game:select:press_conference"),
        ("Рулетка", "game:select:roulette"),
    ]


@pytest.mark.parametrize(
    "game_type",
    [
        "operation",
        "alibi",
        "pitch",
        "chase",
        "villain_casting",
        "budget_heist",
        "press_conference",
    ],
)
@pytest.mark.asyncio
async def test_game_menu_selection_creates_lobby(monkeypatch, game_type):
    monkeypatch.setattr(
        game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True)
    )
    ctx = context()
    creator = user(1, "Анна")
    menu_message = FakeMessage(10, creator, "/game")
    update, query = callback_update(
        creator, f"game:select:{game_type}", message=menu_message
    )

    await game_handlers.game_callback(update, ctx)

    game = ctx.chat_data["llm_games"][-100]
    assert game.game_type == game_type
    assert query.answers[0] == ("Запускаю игру.", {})
    assert menu_message.replies[0].reply_markup.inline_keyboard


@pytest.mark.asyncio
async def test_command_creates_lobby_for_each_registered_game(monkeypatch):
    monkeypatch.setattr(
        game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True)
    )
    for command, game_type in (
        (game_handlers.alibi, "alibi"),
        (game_handlers.operation, "operation"),
        (game_handlers.pitch, "pitch"),
    ):
        ctx = context()
        creator = user(1, "Анна")
        message = FakeMessage(10, creator, f"/{game_type}")

        before = datetime.now(MOSCOW).timestamp()
        await command(message_update(creator, message), ctx)
        after = datetime.now(MOSCOW).timestamp()

        game = ctx.chat_data["llm_games"][-100]
        assert game.game_type == game_type
        assert game.participants == (1,)
        assert game.phase is GamePhase.LOBBY
        assert message.replies[0].reply_markup.inline_keyboard
        assert ctx.job_queue.jobs[0].name == game.timeout_job_name
        assert game.timeout_deadline.tzinfo is MOSCOW
        seconds = ctx.job_queue.jobs[0].when
        assert before + seconds <= game.timeout_deadline.timestamp() <= after + seconds


@pytest.mark.asyncio
async def test_start_rejects_non_creator(monkeypatch):
    monkeypatch.setattr(
        game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True)
    )
    ctx = context()
    creator = user(1, "Анна")
    message = FakeMessage(10, creator, "/alibi")
    await game_handlers.alibi(message_update(creator, message), ctx)
    game = ctx.chat_data["llm_games"][-100]

    update, query = callback_update(
        user(2, "Борис"), f"game:alibi:{game.game_id}:start"
    )
    await game_handlers.game_callback(update, ctx)

    assert game.phase is GamePhase.LOBBY
    assert query.answers[0] == (
        "Начать может только автор лобби.",
        {"show_alert": True},
    )


@pytest.mark.asyncio
async def test_join_is_answered_and_duplicate_is_friendly(monkeypatch):
    monkeypatch.setattr(
        game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True)
    )
    ctx = context()
    creator = user(1, "Анна")
    message = FakeMessage(10, creator, "/alibi")
    await game_handlers.alibi(message_update(creator, message), ctx)
    game = ctx.chat_data["llm_games"][-100]

    joiner = user(2, "Борис")
    first_update, first_query = callback_update(
        joiner, f"game:alibi:{game.game_id}:join"
    )
    second_update, second_query = callback_update(
        joiner, f"game:alibi:{game.game_id}:join"
    )
    await game_handlers.game_callback(first_update, ctx)
    await game_handlers.game_callback(second_update, ctx)

    assert game.participants == (1, 2)
    assert first_query.answers[0][0] == "Ты в игре."
    assert "уже" in second_query.answers[0][0]


@pytest.mark.asyncio
async def test_reply_must_target_prompt_and_is_consumed_once():
    ctx = context()
    game = game_handlers.GameState("g1", "alibi", -100, 1, participants=[1, 2, 3])
    game.start(1)
    game.set_prompt_message(55)
    ctx.chat_data["llm_games"] = {-100: game}
    ctx.chat_data["llm_game_sessions"] = {
        "g1": {
            "players": {
                1: {"user_id": 1, "name": "Анна"},
                2: {"user_id": 2, "name": "Борис"},
                3: {"user_id": 3, "name": "Вера"},
            },
            "content": {"opening": {"incident": "i", "common_question": "q"}},
            "operation": None,
            "operation_token": None,
        }
    }
    wrong_reply = FakeMessage(54)
    right_reply = FakeMessage(55)

    wrong = FakeMessage(60, user(1, "Анна"), "Дома", wrong_reply)
    right = FakeMessage(61, user(1, "Анна"), "Дома", right_reply)

    assert (
        await game_handlers.process_game_reply(
            message_update(user(1, "Анна"), wrong), ctx
        )
        is False
    )
    assert (
        await game_handlers.process_game_reply(
            message_update(user(1, "Анна"), right), ctx
        )
        is True
    )
    assert game.submissions[GamePhase.ROUND_ONE] == {1: "Дома"}

    duplicate = FakeMessage(62, user(1, "Анна"), "Снова", right_reply)
    assert (
        await game_handlers.process_game_reply(
            message_update(user(1, "Анна"), duplicate), ctx
        )
        is True
    )
    assert game.submissions[GamePhase.ROUND_ONE] == {1: "Дома"}


@pytest.mark.asyncio
async def test_full_game_flow_advances_in_background(monkeypatch):
    monkeypatch.setattr(
        game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True)
    )
    monkeypatch.setitem(SCENARIOS, "alibi", FakeScenario())
    ctx = context()
    creator = user(1, "Анна")
    message = FakeMessage(10, creator, "/alibi")
    await game_handlers.alibi(message_update(creator, message), ctx)
    game = ctx.chat_data["llm_games"][-100]

    for participant in (user(2, "Борис"), user(3, "Вера")):
        update, _query = callback_update(participant, f"game:alibi:{game.game_id}:join")
        await game_handlers.game_callback(update, ctx)

    update, _query = callback_update(creator, f"game:alibi:{game.game_id}:start")
    await game_handlers.game_callback(update, ctx)
    await ctx.application.wait_tasks()
    assert game.phase is GamePhase.ROUND_ONE
    assert game.current_prompt_message_id == 2000

    round_one_prompt = FakeMessage(game.current_prompt_message_id)
    for participant in (creator, user(2, "Борис"), user(3, "Вера")):
        move = FakeMessage(70 + participant.id, participant, "answer", round_one_prompt)
        assert await game_handlers.process_game_reply(
            message_update(participant, move), ctx
        )
    await ctx.application.wait_tasks()
    assert game.phase is GamePhase.ROUND_TWO
    assert game.current_prompt_message_id is not None

    round_two_prompt = FakeMessage(game.current_prompt_message_id)
    for participant in (creator, user(2, "Борис"), user(3, "Вера")):
        move = FakeMessage(80 + participant.id, participant, "answer", round_two_prompt)
        assert await game_handlers.process_game_reply(
            message_update(participant, move), ctx
        )
    await ctx.application.wait_tasks()

    assert ctx.chat_data["llm_games"] == {}
    assert any(sent.text == "winner=1" for _kwargs, sent in ctx.bot.sent)


async def _start_from_menu(ctx, game_type):
    creator, other = user(1, "Анна"), user(2, "Борис")
    menu = FakeMessage(10, creator, "/game")
    update, _ = callback_update(creator, f"game:select:{game_type}", message=menu)
    await game_handlers.game_callback(update, ctx)
    game = ctx.chat_data["llm_games"][-100]
    for player, action in ((other, "join"), (creator, "start")):
        update, _ = callback_update(player, f"game:{game_type}:{game.game_id}:{action}")
        await game_handlers.game_callback(update, ctx)
    return game


@pytest.mark.asyncio
@pytest.mark.parametrize("game_type", SCENARIOS)
async def test_menu_to_verdict_for_every_scenario(monkeypatch, game_type):
    from game_examples import SCENARIO_PAYLOADS

    responses = iter(SCENARIO_PAYLOADS[game_type])

    async def fake_request_json(_prompt, validator, *, corrective_hint):
        return validator(next(responses))

    monkeypatch.setattr("games.scenarios.request_json", fake_request_json)
    monkeypatch.setattr(game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    ctx = context()
    game = await _start_from_menu(ctx, game_type)
    await ctx.application.wait_tasks()

    for phase in (GamePhase.ROUND_ONE, GamePhase.ROUND_TWO):
        assert game.phase is phase
        assert ctx.job_queue.jobs[-1].when == 300
        assert ctx.job_queue.jobs[-2].removed
        prompt = ctx.bot.sent[-1][1]
        assert game.current_prompt_message_id == prompt.message_id
        for participant in (user(1, "Анна"), user(2, "Борис")):
            reply = FakeMessage(65 + participant.id, participant, "План", prompt)
            assert await game_handlers.process_game_reply(message_update(participant, reply), ctx)
        await ctx.application.wait_tasks()

    assert game.phase is GamePhase.FINISHED
    assert SCENARIOS[game_type].title in ctx.bot.sent[-1][1].text
    assert SCENARIO_PAYLOADS[game_type][-1]["analysis"] in ctx.bot.sent[-1][1].text
    assert not ctx.chat_data["llm_games"]
    assert not ctx.chat_data["llm_game_sessions"]
    assert all(job.removed for job in ctx.job_queue.jobs)


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", ["model", "telegram"])
async def test_cancel_during_round_publication_ignores_late_result(monkeypatch, delay):
    monkeypatch.setattr(game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    ctx = context()
    started, release = asyncio.Event(), asyncio.Event()
    fake = FakeScenario()
    monkeypatch.setitem(SCENARIOS, "alibi", fake)
    target, method = (fake, "generate_opening") if delay == "model" else (ctx.bot, "send_message")
    original = getattr(target, method)

    async def blocked(*args, **kwargs):
        started.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(target, method, blocked)
    await _start_from_menu(ctx, "alibi")
    await asyncio.wait_for(started.wait(), timeout=1)
    creator = user(1, "Анна")
    await game_handlers.game_cancel(message_update(creator, FakeMessage(11)), ctx)
    await game_handlers.alibi(message_update(creator, FakeMessage(12)), ctx)
    replacement = ctx.chat_data["llm_games"][-100]
    release.set()
    await ctx.application.wait_tasks()
    assert ctx.chat_data["llm_games"][-100] is replacement
    assert replacement.phase is GamePhase.LOBBY
    assert list(ctx.chat_data["llm_game_sessions"]) == [replacement.game_id]
    if delay == "model":
        assert not ctx.bot.sent
    else:
        assert ctx.bot.deleted == [{"chat_id": -100, "message_id": 2000}]


@pytest.mark.asyncio
@pytest.mark.parametrize("game_type", ["alibi", "roulette"])
async def test_paused_menu_acknowledges_without_starting(monkeypatch, game_type):
    monkeypatch.setattr(game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    ctx = context()
    ctx.bot_data["paused"] = True
    menu = FakeMessage(2)
    update, query = callback_update(user(1, "Анна"), f"game:select:{game_type}", message=menu)
    await game_handlers.game_callback(update, ctx)
    assert query.answers and "пауз" in query.answers[0][0]
    assert not menu.replies
    assert not ctx.chat_data.get("llm_games")
    assert not ctx.chat_data.get("roulette_games")


@pytest.mark.asyncio
async def test_pause_keeps_existing_lobby_cancellable(monkeypatch):
    monkeypatch.setattr(game_handlers, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    ctx = context()
    creator = user(1, "Анна")
    await game_handlers.alibi(message_update(creator, FakeMessage(11)), ctx)
    game = ctx.chat_data["llm_games"][-100]
    game.join(2)
    ctx.bot_data["paused"] = True
    for action in ("start", "cancel"):
        update, query = callback_update(creator, f"game:alibi:{game.game_id}:{action}")
        await game_handlers.game_callback(update, ctx)
        if action == "start":
            assert query.answers and "пауз" in query.answers[0][0]
            assert game.phase is GamePhase.LOBBY
            assert not ctx.application.tasks
    assert not ctx.chat_data["llm_games"]
