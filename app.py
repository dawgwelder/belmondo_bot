"""Application bootstrap: build the Telegram Application and register handlers."""

import asyncio
import signal
from contextlib import AsyncExitStack
from functools import partial

from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from config import close_client, load_config, logger
from handlers.ai import (
    MAGIC_PREDICTION_CALLBACK,
    ai_horoscope,
    clear_context,
    load_tarot_deck,
    magic_prediction,
    magic_prediction_callback,
    tarot,
)
from handlers.commands import paused, quote, roll_dice
from handlers.content import (
    send_goblin,
    send_morning,
    send_oxxxy,
    show_day,
    show_holidays,
)
from handlers.duel import DUEL_CALLBACK_PATTERN, duel, duel_callback, duel_cancel
from handlers.errors import on_error
from handlers.games import (
    GAME_CALLBACK_PATTERN,
    game,
    game_callback,
    game_cancel,
)
from handlers.godnoscope import (
    GODNOSCOPE_CALLBACK_PATTERN,
    button_godnoscope,
    get_horoscope,
    godnoscope,
)
from handlers.messages import delete_dice, parse_message, spam_gif_detector
from handlers.roulette import ROULETTE_CALLBACK_PATTERN, roulette_callback
from handlers.spy.jobs import retry_card_edits
from handlers.spy.season import start_case
from handlers.spy_game import (
    SPY_CALLBACK_PATTERN,
    SPY_HTML5_GAME_PATTERN,
    spy_admin,
    spy_callback,
    spy_game_tick,
    spy_html5_game_launch,
    spy_menu,
    track_spy_activity,
)
from handlers.tldr import tldr
from horoscope import close_horoscope_http_client
from media_assets import check_media_resources
from spy_game import SpyGameService, SpySettings
from spy_game.death_mission_ui import publish_pending
from spy_game.narrator import build_narrator
from spy_game.webapp import SpyWebAppServer, SpyWebAppSettings
from state import vars_dict
from triggers import trigger_media_paths
from utils import validate_spam_mode


def _build_handlers() -> list:
    command = partial(CommandHandler, filters=filters.UpdateType.MESSAGE)
    return [
        command("quote", quote),
        command("goblin", send_goblin),
        command("oxxxy", send_oxxxy),
        command("day", show_day),
        command("holiday", show_holidays),
        command("zavod", send_morning),
        command("roll", roll_dice),
        command("horoscope", godnoscope),
        command("horoscope_mail", get_horoscope),
        command("pause", paused),
        command("ai_horoscope", ai_horoscope),
        command("clear_context", clear_context),
        command("tarot", tarot),
        command("magic_prediction", magic_prediction),
        command("tldr", tldr),
        command("duel", duel),
        command("duel_cancel", duel_cancel),
        command("game", game),
        command("game_cancel", game_cancel),
        command("spy", spy_menu),
        command("start", start_case),
        command("spy_admin", spy_admin),
    ]


def _build_callback_handlers() -> list:
    return [
        CallbackQueryHandler(
            spy_html5_game_launch,
            game_pattern=SPY_HTML5_GAME_PATTERN,
        ),
        CallbackQueryHandler(duel_callback, pattern=DUEL_CALLBACK_PATTERN),
        CallbackQueryHandler(game_callback, pattern=GAME_CALLBACK_PATTERN),
        CallbackQueryHandler(roulette_callback, pattern=ROULETTE_CALLBACK_PATTERN),
        CallbackQueryHandler(spy_callback, pattern=SPY_CALLBACK_PATTERN),
        CallbackQueryHandler(
            magic_prediction_callback, pattern=f"^{MAGIC_PREDICTION_CALLBACK}$"
        ),
        CallbackQueryHandler(button_godnoscope, pattern=GODNOSCOPE_CALLBACK_PATTERN),
    ]


async def _deliver_mission_results(context) -> None:
    await publish_pending(context.bot_data["spy_game"], context.bot)


def _register_handlers(application, spy_settings) -> None:
    try:
        application.bot_data["tarot_deck"] = load_tarot_deck()
        logger.info(
            "Bot start: loaded tarot deck (%s cards)",
            len(application.bot_data["tarot_deck"]),
        )
    except Exception:
        logger.exception("Bot start: failed to load tarot deck")
        application.bot_data["tarot_deck"] = []

    new_text = filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND
    for handler in _build_handlers():
        application.add_handler(handler)

    application.add_handler(
        MessageHandler(new_text, track_spy_activity),
        group=-1,
    )

    application.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.Dice.ALL, delete_dice))
    application.add_handler(
        MessageHandler(new_text, parse_message)
    )
    media_spam_filter = (
        filters.Document.GIF
        | filters.Document.MP4
        | filters.ANIMATION
        | filters.Sticker.ALL
    )
    application.add_handler(MessageHandler(filters.UpdateType.MESSAGE & media_spam_filter, spam_gif_detector))

    for handler in _build_callback_handlers():
        application.add_handler(handler)
    application.add_error_handler(on_error)

    if application.job_queue is None:
        raise RuntimeError("Spy Game requires python-telegram-bot JobQueue")
    application.job_queue.run_repeating(
        spy_game_tick,
        interval=spy_settings.tick_seconds,
        first=1,
        name="spy-game-tick",
        job_kwargs={"max_instances": 1, "coalesce": True},
    )
    if spy_settings.enabled:
        from handlers.spy.chase import chase_tick

        application.job_queue.run_repeating(
            chase_tick,
            interval=1,
            first=1,
            name="spy-chase-tick",
            job_kwargs={"max_instances": 1, "coalesce": True},
        )
    # Drain saved results even when starting with new games disabled.
    application.job_queue.run_repeating(
        retry_card_edits,
        interval=3,
        first=1,
        name="spy-card-edits",
        job_kwargs={"max_instances": 1, "coalesce": True},
    )
    application.job_queue.run_repeating(
        _deliver_mission_results,
        interval=3,
        first=1,
        name="spy-mission-results",
        job_kwargs={"max_instances": 1, "coalesce": True},
    )


async def _stop_running(component) -> None:
    if component.running:
        await component.stop()


async def main(mode: str = "dev", spam_mode: str = "medium", token: str = None) -> None:
    """Start resources in dependency order and unwind every started component."""
    if mode not in {"dev", "prod"}:
        raise ValueError("Invalid mode")
    validate_spam_mode(spam_mode)
    if not token or not token.strip():
        raise ValueError("Telegram token is required")
    load_config()
    check_media_resources(trigger_media_paths())
    spy_settings = SpySettings.from_env(mode)
    web_settings = SpyWebAppSettings.from_env()

    application = (
        Application.builder()
        .token(token)
        .read_timeout(30)
        .connect_timeout(10)
        .build()
    )
    application.bot_data.update(vars_dict, mode=mode, spam_mode=spam_mode)
    if mode == "dev":
        application.bot_data["self_id"] = vars_dict["self_id_dev"]

    async with AsyncExitStack() as cleanup:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(signum, stop.set)
            except (NotImplementedError, RuntimeError):
                # Windows and non-main threads keep the default behaviour.
                continue
            cleanup.callback(loop.remove_signal_handler, signum)
        spy_service = SpyGameService(spy_settings)
        cleanup.push_async_callback(spy_service.close)
        cleanup.push_async_callback(close_client)
        cleanup.push_async_callback(close_horoscope_http_client)
        cleanup.push_async_callback(application.shutdown)
        await spy_service.initialize()
        application.bot_data["spy_game"] = spy_service
        application.bot_data["spy_narrator"] = build_narrator(
            spy_settings, spy_service.database
        )
        _register_handlers(application, spy_settings)
        await application.initialize()
        cleanup.push_async_callback(_stop_running, application)
        await application.start()
        if web_settings.enabled:
            webapp = SpyWebAppServer(spy_service, token, web_settings, bot=application.bot)
            application.bot_data["spy_webapp"] = webapp
            cleanup.push_async_callback(webapp.close)
            await webapp.start()

        cleanup.push_async_callback(_stop_running, application.updater)
        try:
            await application.updater.start_polling(allowed_updates=Update.ALL_TYPES)
            logger.info(
                "Bot started mode=%s spy=%s webapp=%s",
                mode, spy_settings.enabled, web_settings.enabled,
            )
            await stop.wait()
        except KeyboardInterrupt:
            # Signals set `stop`; an interrupt raised inside the task still unwinds cleanly.
            pass
        logger.info("Shutting down bot")


def run_bot(mode: str = "dev", spam_mode: str = "medium", token: str = None) -> None:
    """Return a nonzero exit code without logging exception data or secrets."""
    try:
        asyncio.run(main(mode, spam_mode, token))
    except KeyboardInterrupt:
        logger.info("Bot stopped by KeyboardInterrupt")
    except Exception as error:
        logger.error("Bot failed to start or run (%s)", type(error).__name__)
        raise SystemExit(1) from None
