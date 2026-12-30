"""Exercise startup without credentials, external sessions, sockets or a real bot."""

import asyncio
import signal
from configparser import ConfigParser
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from telegram import Chat, Message, MessageEntity, Update, User

import app
import config
from time_utils import MOSCOW


def test_minimal_config_and_optional_telethon(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "config", ConfigParser(interpolation=None))
    path = tmp_path / "test.conf"
    with pytest.raises(ValueError):
        config.load_config(path)
    path.write_text("[auth]\n")
    with pytest.raises(ValueError, match="openai_api_key"):
        config.load_config(path)
    path.write_text("[auth]\nopenai_api_key = test\napi_id = 1\n")
    with pytest.raises(ValueError, match="phone"):
        config.load_config(path)
    path.write_text("[auth]\nopenai_api_key = test\n")
    config.load_config(path)
    assert app._build_handlers() and app._build_callback_handlers()
    assert config._client is None


@pytest.mark.parametrize(
    "args",
    [{"mode": "bad", "token": "test"}, {"spam_mode": "bad", "token": "test"}, {"token": None}],
)
def test_bad_launch_arguments_are_nonzero(args, monkeypatch):
    monkeypatch.setattr(app, "load_config", Mock())
    with pytest.raises(SystemExit) as exc:
        app.run_bot(**args)
    assert exc.value.code != 0
    app.load_config.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["database", "register", "initialize", "start", "web", "poll", "stop"])
async def test_partial_startup_releases_every_resource(monkeypatch, failure, caplog):
    error = RuntimeError("no secrets")
    service = SimpleNamespace(initialize=AsyncMock(), close=AsyncMock(), database=Mock())
    web = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    updater = SimpleNamespace(running=False, start_polling=AsyncMock(), stop=AsyncMock())
    application = SimpleNamespace(
        running=False, initialize=AsyncMock(), start=AsyncMock(), stop=AsyncMock(),
        shutdown=AsyncMock(), bot_data={}, bot=Mock(), updater=updater,
        add_handler=Mock(), add_error_handler=Mock(), job_queue=Mock(),
    )
    builder = Mock()
    builder.token.return_value = builder.read_timeout.return_value = builder.connect_timeout.return_value = builder
    builder.build.return_value = application
    monkeypatch.setattr(app, "load_config", Mock())
    monkeypatch.setattr(app, "check_media_resources", Mock())
    monkeypatch.setattr(app, "Application", SimpleNamespace(builder=lambda: builder))
    monkeypatch.setattr(app, "SpyGameService", lambda *args: service)
    monkeypatch.setattr(app, "SpyWebAppServer", lambda *args, **kwargs: web)
    monkeypatch.setattr(app.SpySettings, "from_env", lambda mode: SimpleNamespace(enabled=True, tick_seconds=10))
    monkeypatch.setattr(app.SpyWebAppSettings, "from_env", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(app, "load_tarot_deck", lambda: [])
    monkeypatch.setattr(app, "build_narrator", Mock())
    monkeypatch.setattr(app, "close_horoscope_http_client", AsyncMock())
    monkeypatch.setattr(app, "close_client", AsyncMock())

    async def start():
        application.running = True

    application.start.side_effect = start
    step = {
        "database": service.initialize, "register": application.add_handler,
        "initialize": application.initialize, "start": application.start, "web": web.start,
        "poll": updater.start_polling, "stop": updater.stop,
    }[failure]
    step.side_effect = error
    if failure == "stop":
        updater.running = True
        updater.start_polling.side_effect = RuntimeError("poll failed")
    with pytest.raises(RuntimeError, match="no secrets"):
        await app.main(token="test")
    app.check_media_resources.assert_called_once()
    assert "Bot started" not in caplog.text
    service.close.assert_awaited_once()
    application.shutdown.assert_awaited_once()
    app.close_horoscope_http_client.assert_awaited_once()
    app.close_client.assert_awaited_once()
    assert application.stop.await_count == web.close.await_count == int(failure in {"web", "poll", "stop"})
    assert updater.stop.await_count == int(failure == "stop")
    if failure in {"web", "poll", "stop"}:
        jobs = {call.kwargs["name"] for call in application.job_queue.run_repeating.call_args_list}
        assert "spy-mission-results" in jobs
        assert "spy-card-edits" in jobs


def _stub_startup(monkeypatch):
    """Replace every external startup dependency with a stub for the signal test."""
    service = SimpleNamespace(initialize=AsyncMock(), close=AsyncMock(), database=Mock())
    web = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    updater = SimpleNamespace(running=False, start_polling=AsyncMock(), stop=AsyncMock())
    application = SimpleNamespace(
        running=False, initialize=AsyncMock(), start=AsyncMock(), stop=AsyncMock(),
        shutdown=AsyncMock(), bot_data={}, bot=Mock(), updater=updater,
        add_handler=Mock(), add_error_handler=Mock(), job_queue=Mock(),
    )
    builder = Mock()
    builder.token.return_value = builder.read_timeout.return_value = builder.connect_timeout.return_value = builder
    builder.build.return_value = application
    monkeypatch.setattr(app, "load_config", Mock())
    monkeypatch.setattr(app, "check_media_resources", Mock())
    monkeypatch.setattr(app, "Application", SimpleNamespace(builder=lambda: builder))
    monkeypatch.setattr(app, "SpyGameService", lambda *args: service)
    monkeypatch.setattr(app, "SpyWebAppServer", lambda *args, **kwargs: web)
    monkeypatch.setattr(app.SpySettings, "from_env", lambda mode: SimpleNamespace(enabled=True, tick_seconds=10))
    monkeypatch.setattr(app.SpyWebAppSettings, "from_env", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(app, "load_tarot_deck", lambda: [])
    monkeypatch.setattr(app, "build_narrator", Mock())
    monkeypatch.setattr(app, "close_horoscope_http_client", AsyncMock())
    monkeypatch.setattr(app, "close_client", AsyncMock())
    return service, web, updater, application


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("signum", "default"),
    [(signal.SIGTERM, signal.SIG_DFL), (signal.SIGINT, signal.default_int_handler)],
    ids=["sigterm", "sigint"],
)
async def test_sigterm_unwinds_every_resource(monkeypatch, signum, default):
    service, web, updater, application = _stub_startup(monkeypatch)

    async def start():
        application.running = True

    async def start_polling(**kwargs):
        updater.running = True
        # Never raise the signal at the test runner unless the loop owns the handler.
        assert signal.getsignal(signum) is not default
        signal.raise_signal(signum)

    application.start.side_effect = start
    updater.start_polling.side_effect = start_polling
    assert signal.getsignal(signum) is default
    await asyncio.wait_for(app.main(token="test"), timeout=5)
    updater.start_polling.assert_awaited_once()
    updater.stop.assert_awaited_once()
    application.stop.assert_awaited_once()
    web.close.assert_awaited_once()
    service.close.assert_awaited_once()
    application.shutdown.assert_awaited_once()
    app.close_client.assert_awaited_once()
    app.close_horoscope_http_client.assert_awaited_once()
    assert signal.getsignal(signum) is default


def test_only_new_commands_reach_handlers():
    handlers = app._build_handlers()
    for handler in handlers:
        text = "/" + next(iter(handler.commands))
        message = Message(
            4, datetime.now(MOSCOW), Chat(123, "group"), from_user=User(42, "user", False),
            text=text, entities=[MessageEntity("bot_command", 0, len(text))],
        )
        message.set_bot(SimpleNamespace(username="test_bot"))
        assert handler.check_update(Update(42, message=message))
        assert not handler.check_update(Update(43, edited_message=message))
