# Как воспроизвести ошибки Belmondo Bot

[Аудит](project-audit-2026-12-20.md) · [План исправлений](audit-plan-2026-12-20.md) · Срез `15ae980`

Десять проверок на девять проблем. В A02 отдельно проверяются повтор одного события и потеря предупреждения. В каждой проверке задано **ожидаемое корректное поведение**. На проверенной ревизии все десять проверок падают. Они хранятся здесь отдельно от штатных тестов и не меняют результат обычного запуска pytest.

## Запуск из корня проекта

Нужны Git, Python из проектной `.venv` и установленные зависимости. Команды создают временную копию отслеживаемых файлов. Настоящие ключи, история чатов и рабочая БД не нужны. Telegram и HTTP заменяются заглушками. Для повторной проверки после правок укажите ревизию с исправлением вместо `15ae980` и при необходимости адаптируйте импорт внутренних функций. Временный каталог остаётся доступен для изучения.

```sh
set -eu
py="$PWD/.venv/bin/python"
work=$(mktemp -d)
git archive 15ae980 | tar -xf - -C "$work"
awk '/^```python$/{f=1; next} /^```$/{f=0} f' docs/audit-checks-2026-12-20.md > "$work/tests/audit_probes.py"
cd "$work"
printf '[auth]\nopenai_api_key = audit-test\n[paths]\ngonoscopes_path = godnoscopes.json\n' > auth.conf
"$py" -m pytest -q tests/audit_probes.py --tb=short
```

| Проверка | Что произошло на исходной ревизии |
| --- | --- |
| A01 | В тексте ошибки HTTP 400 найден тестовый маркер токена. |
| A02 × 2 | В обоих случаях осталось 0 агентов из 10 при заведомо проигрышном броске. |
| A03 | Обе кнопки подтверждения и возврата остались без обработчика. |
| A04 | SQLite рассчитала дуэль по времени, новый вызов отклонён из-за старой записи в памяти. |
| A05 | Обновление из второго чата дождалось снятия блокировки первого. |
| A06 | Первая игра осталась активной без сообщения. Оба счётчика по 6 вернулись в буфер. |
| A07 | Beautiful Soup поднял `FeatureNotFound` на локальном HTML. |
| B01 | После исключения в таблице осталась одна строка. |
| B02 | Два запроса вернули победу. В истории одна запись, резервных отправок две. |

## Проверки для переноса в регрессионные тесты

В A04 используется временная БД из существующей фикстуры. В A05 моделируется потеря времени в последовательной очереди PTB. В A06 SQL-триггер искусственно прерывает вставку во втором чате. В B02 обе корутины сначала читают незавершённое состояние и встречаются на чтении JSON. При переносе в постоянный набор стоит заменить обращения к приватным полям PTB общей тестовой фикстурой и проверять публичный результат.

```python
import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from telegram.error import BadRequest, TimedOut

import app
import horoscope
from handlers import ai, duel as dh
from handlers.spy.callback_operations import handle_death
from spy_game import SpyGameService, death_mission_ui
from spy_game.database import SQLiteDatabase
from spy_game.webapp import SpyWebAppServer
from test_app_callbacks import callback_update
from test_duel_background import callback, command, context
from test_spy_game import FixedRandom, NOW, grant_agents
from test_spy_webapp import BOT_TOKEN, CHAT_ID, game_settings, web_settings
from time_utils import moscow_now

pytestmark = pytest.mark.asyncio


async def test_a01_logs(monkeypatch, caplog):
    marker = "AUDIT_SYNTHETIC_TOKEN"
    response = httpx.MockTransport(lambda req: httpx.Response(400, json={"ok": False}))
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request",
                        lambda self, request: response.handle_async_request(request))
    bot = Obj(token=marker, send_message=AsyncMock())
    await ai._send_ai_horoscope_structured(Obj(bot=bot), 1, "Пример")
    assert marker not in caplog.text


@pytest.mark.parametrize("lost_alert", [False, True])
async def test_a02_all_in(tmp_path, lost_alert):
    service = SpyGameService(game_settings(tmp_path), rng=FixedRandom(100))
    await service.initialize()
    try:
        await service.enable_chat(CHAT_ID)
        await grant_agents(service, 1, {"informant": 10})
        event = (await service.manual_spawn(CHAT_ID, event_type="death_operation")).event
        await service.attach_message(event.event_id, 900)
        bot = Obj(edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock(),
                  send_message=AsyncMock())
        ctx = Obj(bot_data={"spy_game": service}, bot=bot)
        q = Obj(id="click1", answer=AsyncMock(), message=Obj(message_id=900))
        u = Obj(callback_query=q, effective_chat=Obj(id=CHAT_ID),
                effective_user=Obj(id=1, username="u1", full_name="U"))
        if lost_alert:
            q.answer.side_effect = TimedOut()
        try:
            await handle_death(u, ctx, "death", event.event_id)
        except TimedOut:
            assert lost_alert
        if lost_alert:
            q.id, q.answer = "click2", AsyncMock()
        await handle_death(u, ctx, "death", event.event_id)
        assert sum(a.amount for a in await service.get_agents(1)) == 10
    finally:
        await service.close()


async def test_a03_router():
    keyboard = death_mission_ui.keyboard({"revision": 1, "status": "armed"}, "a"*24)
    missing = []
    for row in keyboard.inline_keyboard:
        for button in row:
            u = callback_update(button.callback_data)
            names = [h.callback.__name__ for h in app._build_callback_handlers()
                     if h.check_update(u)]
            if names != ["spy_callback"]:
                missing.append(button.callback_data)
    assert not missing


async def test_a04_duel(context):
    await dh.duel(command(), context)
    await context.application.wait_tasks()
    duel_id = next(iter(context.chat_data["duels"]))
    await dh.duel_callback(callback(duel_id, 2, "accept"), context)
    context.chat_data.clear()
    context.job_queue.run_once.reset_mock()
    await dh.duel_callback(callback(duel_id, 1, "move:defend"), context)
    service = context.bot_data["spy_game"]
    await service.tick(now=moscow_now() + timedelta(seconds=181))
    result = await service.get_duel_wager(duel_id)
    assert result.resolution == "move_timeout"
    again = command()
    await dh.duel(again, context)
    await context.application.wait_tasks()
    assert "уже идёт дуэль" not in str(again.message.reply_text.await_args)


async def test_a05_queue(monkeypatch):
    from telegram import Chat, Dice, Message, Update, User
    from telegram.ext import Application, TypeHandler
    import handlers.messages as messages

    application = Application.builder().token("123:test").updater(None).job_queue(None).build()
    application._initialized = application._running = True
    entered, release, second = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def hold(seconds):
        entered.set()
        await release.wait()

    async def dispatch(update, ctx):
        if update.update_id == 1:
            await messages.delete_dice(update, ctx)
        else:
            second.set()

    monkeypatch.setattr(messages, "asyncio", Obj(sleep=hold))
    monkeypatch.setattr(type(application.bot), "delete_message", AsyncMock())
    application.add_handler(TypeHandler(Update, dispatch))
    message = Message(10, NOW, Chat(-1, "group"), from_user=User(1, "A", False),
                      dice=Dice(value=3, emoji="🎯"))
    other = Message(11, NOW, Chat(-2, "group"), from_user=User(2, "B", False), text="test")
    fetcher = asyncio.create_task(application._update_fetcher())
    try:
        await application.update_queue.put(Update(1, message=message))
        await application.update_queue.put(Update(2, message=other))
        await asyncio.sleep(0.05)
        blocked = entered.is_set() and not second.is_set()
        release.set()
        await asyncio.wait_for(second.wait(), 1)
        assert not blocked
    finally:
        release.set()
        fetcher.cancel()
        await asyncio.gather(fetcher, return_exceptions=True)
        application._running = False


async def test_a06_tick(tmp_path):
    service = SpyGameService(game_settings(tmp_path, allowed_chat_ids=frozenset({-2,-1})),
                             rng=FixedRandom())
    await service.initialize(now=NOW)
    try:
        for chat in (-2, -1):
            await service.enable_chat(chat, now=NOW)
            for uid in range(1, 7):
                await service.record_activity(chat, uid, now=NOW)
        await service.database.transaction(lambda c: c.execute("""
            CREATE TRIGGER reject_second BEFORE INSERT ON game_events
            WHEN NEW.chat_id=-1 BEGIN SELECT RAISE(ABORT, 'second chat'); END
        """), immediate=True)
        from sqlite3 import IntegrityError
        try:
            result = await service.tick(now=NOW)
        except IntegrityError:
            result = None
        rows = await service.database.read(lambda c: [tuple(r) for r in c.execute(
            "SELECT chat_id, status, message_id FROM game_events")])
        counts = await service.activity.drain()
        assert result and [e.chat_id for e in result.spawned] == [-2] and not counts, (rows, counts)
    finally:
        await service.close()


async def test_a07_parser(monkeypatch):
    session = Mock()
    session.get.return_value.__aenter__ = AsyncMock(return_value=Obj(
        raise_for_status=Mock(), text=AsyncMock(return_value="<p>Прогноз</p>")))
    session.get.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(horoscope, "_get_http_client", lambda: session)
    assert (await horoscope._fetch_page("mock")).first_paragraph == "Прогноз"


async def test_b01_transaction(tmp_path):
    db = SQLiteDatabase(tmp_path / "audit.db")
    await db.initialize()
    try:
        await db.transaction(lambda c: c.execute("CREATE TABLE probe(id INTEGER)"), immediate=True)
        def fail(c):
            c.execute("INSERT INTO probe VALUES (1)")
            raise ValueError
        with pytest.raises(ValueError):
            await db.transaction(fail)
        assert await db.read(lambda c: c.execute("SELECT COUNT(*) FROM probe").fetchone()[0]) == 0
    finally:
        await db.close()


async def test_b02_notifications(tmp_path):
    service = SpyGameService(game_settings(tmp_path), rng=FixedRandom())
    await service.initialize()
    try:
        await service.enable_chat(CHAT_ID)
        event = (await service.manual_spawn(CHAT_ID, event_type="intercept")).event
        await service.attach_message(event.event_id, 900)
        run = await service.start_intercept_game(chat_id=CHAT_ID, message_id=900,
            user_id=42, username="demo", display_name="Demo")
        bot = Obj(edit_message_text=AsyncMock(side_effect=BadRequest("message to edit not found")),
                  edit_message_reply_markup=AsyncMock(), send_message=AsyncMock())
        server = SpyWebAppServer(service, BOT_TOKEN, web_settings(
            game_url="https://spy.example/spy-app/game/"), bot=bot)
        ready = asyncio.Event()
        waiting = 0

        async def body():
            nonlocal waiting
            waiting += 1
            if waiting == 2:
                ready.set()
            await asyncio.wait_for(ready.wait(), 2)
            return {"locks": [15]*5}

        req = Obj(headers={"X-Spy-Game-Token": run.launch_token}, json=body)
        replies = await asyncio.gather(server.game_finish(req), server.game_finish(req))
        assert [json.loads(r.text)["status"] for r in replies] == ["won", "won"]
        assert await service.database.read(lambda c: c.execute(
            "SELECT COUNT(*) FROM event_history WHERE event_id=?", (event.event_id,)
        ).fetchone()[0]) == 1
        assert bot.send_message.await_count == 1
    finally:
        await service.close()
```
