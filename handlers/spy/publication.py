"""Spy Clicker Telegram publication."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import ContextTypes
from config import logger
from spy_game.models import RecruitmentProgress, SpawnEvent
from spy_game.service import SpyGameService
from spy_game.telegram_messages import deliver_result, edit_retry_delay
from spy_game.settings import (
    DEFAULT_HANDLER_RECIPES,
    DEFAULT_INTERCEPT_SCENARIOS,
    DEFAULT_MOLE_CASES,
    DEFAULT_NPC_RECIPES,
)
from .context import _event_lock, _narrator
from .event_views import (
    RISK_PREVIEW,
    _claim_keyboard,
    _cooperative_card,
    _event_keyboard,
    _html5_game_keyboard,
    _recruitment_message_text,
    build_event_blocks,
)
from .transport import _remove_event_keyboard, _send_rich


def retry_delay(error: Exception) -> timedelta:
    if isinstance(error, RetryAfter):
        delay = error.retry_after
        return delay if isinstance(delay, timedelta) else timedelta(seconds=delay)
    return timedelta(seconds=30)


async def publish_and_attach(
    context, service: SpyGameService, event: SpawnEvent
) -> bool:
    if not await service.claim_event_delivery(event.event_id, "publish"):
        return False
    try:
        message_id = await asyncio.wait_for(
            publish_spy_event(context, event), timeout=40
        )
    except Exception as error:
        logger.warning(
            "spy_game: publication failed event_id=%s error=%s",
            event.event_id,
            type(error).__name__,
        )
        if isinstance(error, (BadRequest, Forbidden)):
            await service.cancel_publication(event.event_id)
        else:
            await service.defer_event_delivery(
                event.event_id, "publish", retry_delay(error)
            )
        return False

    try:
        attached = await service.attach_message(event.event_id, message_id)
    except Exception:
        await _remove_event_keyboard(context, event.chat_id, message_id)
        raise
    if not attached:
        await _remove_event_keyboard(context, event.chat_id, message_id)
        logger.warning(
            "spy_game: publication no longer current event_id=%s", event.event_id
        )
        return False
    logger.info(
        "spy_event_created event_id=%s chat_id=%s event_type=%s expires_at=%s",
        event.event_id,
        event.chat_id,
        event.event_type,
        event.expires_at.isoformat(),
    )
    return True


async def edit_progress(service, event_id, edit):
    try:
        await asyncio.wait_for(edit, timeout=10)
    except BadRequest as error:
        if "message is not modified" not in str(error).lower():
            logger.warning("spy_game: progress rejected event_id=%s", event_id)
    except Forbidden:
        logger.warning("spy_game: progress inaccessible event_id=%s", event_id)
    except Exception as error:
        logger.warning(
            "spy_game: progress retry event_id=%s error=%s", event_id, type(error).__name__
        )
        await service.defer_event_delivery(event_id, "progress", edit_retry_delay(error))
        return
    await service.complete_event_delivery(event_id, "progress")


async def edit_recruitment(context, service, event_id, write, source=None):
    progress = await service.get_recruitment_progress(event_id)
    if progress is None:
        return
    text = _recruitment_message_text(source or "Обнаружены потенциальные связные.", progress)
    if progress.completed and progress.claims >= progress.required_claims:
        await deliver_result(service, context.bot, event_id, text)
        return
    await edit_progress(
        service, event_id,
        write(text=text, reply_markup=None if progress.completed else _claim_keyboard(event_id)),
    )


async def _edit_recruitment_progress(context, query, service, event_id):
    async with _event_lock(context, event_id):
        source = getattr(getattr(query, "message", None), "text", None)
        await edit_recruitment(context, service, event_id, query.edit_message_text, source)


async def show_cooperative(write, service, event_id, **kwargs):
    group = await service.events.cooperative_progress(event_id)
    if group is None:
        return None
    amount = service.settings.cooperative_reward_amount
    try:
        return await write(**kwargs, **_cooperative_card(group, amount))
    except BadRequest as error:
        if "style" not in str(error).lower():
            raise
        return await write(**kwargs, **_cooperative_card(group, amount, styled=False))


async def publish_spy_event(
    context: ContextTypes.DEFAULT_TYPE,
    event: SpawnEvent,
) -> int:
    service = context.bot_data.get("spy_game")
    recipes = (
        service.settings.handler_recipes
        if isinstance(service, SpyGameService)
        else DEFAULT_HANDLER_RECIPES
    )
    is_handler = event.event_type == "handler"
    is_dead_drop = event.event_type == "dead_drop"
    is_death_operation = event.event_type == "death_operation"
    is_intercept = event.event_type == "intercept"
    is_cooperative = event.event_type == "cooperative_operation"
    is_chase = event.event_type == "chase"
    is_npc = event.event_type == "npc"
    is_mole = event.event_type == "find_mole"
    death_success_percent = (
        service.settings.death_operation_success_percent
        if isinstance(service, SpyGameService)
        else 35
    )
    death_reward_multiplier = (
        service.settings.death_operation_reward_multiplier
        if isinstance(service, SpyGameService)
        else 2
    )
    npc_reward_multiplier = (
        service.settings.npc_event_reward_multiplier
        if isinstance(service, SpyGameService)
        else 2
    )
    handler_reward_multiplier = (
        service.settings.handler_event_reward_multiplier
        if isinstance(service, SpyGameService)
        else 2
    )
    scenario = (
        service.settings.intercept_scenario(event.config_id or "")
        if isinstance(service, SpyGameService)
        else next(
            (
                candidate
                for candidate in DEFAULT_INTERCEPT_SCENARIOS
                if candidate.id == event.config_id
            ),
            None,
        )
    )
    mole_case = event.mole_case or (
        service.settings.mole_case(event.config_id or "")
        if isinstance(service, SpyGameService)
        else next(
            (
                candidate
                for candidate in DEFAULT_MOLE_CASES
                if candidate.id == event.config_id
            ),
            None,
        )
    )
    cooperative_required = (
        service.settings.cooperative_required_contributions
        if isinstance(service, SpyGameService)
        else 3
    )
    recruitment_required = (
        service.settings.recruitment_winner_count
        if isinstance(service, SpyGameService)
        else 3
    )
    webapp = context.bot_data.get("spy_webapp")
    use_html5 = (
        (
            is_dead_drop
            or (is_intercept and scenario is not None)
            or (is_death_operation and event.config_id == "death_choice_v1")
        )
        and getattr(webapp, "game_enabled", False)
    ) or (
        is_mole
        and mole_case is not None
        and getattr(webapp, "mole_game_enabled", False)
    )
    s2 = event.season_id == 2
    if s2 and is_cooperative:
        message = await show_cooperative(
            context.bot.send_message, service, event.event_id, chat_id=event.chat_id
        )
        if message is None:
            raise RuntimeError("cooperative event is no longer available")
        return message.message_id
    if use_html5:
        if (
            s2
            and is_intercept
            and not await service.events.set_intercept_mode(event.event_id, "html5")
        ):
            raise RuntimeError("intercept publication is no longer available")
        try:
            message = await context.bot.send_game(
                chat_id=event.chat_id,
                game_short_name=webapp.settings.game_short_name,
                reply_markup=_html5_game_keyboard(
                    event.event_type,
                    event.event_id,
                    event=event,
                    settings=getattr(service, "settings", None),
                ),
            )
            logger.info(
                "spy_narrative_selected event_id=%s event_type=%s source=html5_game",
                event.event_id,
                event.event_type,
            )
            return message.message_id
        except Exception:
            logger.exception(
                "spy_game: HTML5 game publication failed, using fallback "
                "event_id=%s event_type=%s",
                event.event_id,
                event.event_type,
            )
    if (
        s2
        and is_intercept
        and not await service.events.set_intercept_mode(event.event_id, "text")
    ):
        raise RuntimeError("intercept text fallback is no longer available")
    if is_death_operation and event.config_id == "death_choice_v1":
        message = await context.bot.send_message(
            chat_id=event.chat_id,
            text=(
                "СМЕРТЕЛЬНАЯ ОПЕРАЦИЯ\n\n"
                f"🎲 All-in: мгновенный исход, шанс {death_success_percent}%, "
                f"сеть ×{death_reward_multiplier} и Tier 3 ×1.\n\n"
                "🕵️ Личная миссия: проведите сеть через визуальный маршрут. "
                "Доступность и размер бонуса Tier 3 / Tier 4 показаны перед подтверждением. "
                "Есть аварийная эвакуация.\n\n"
                "В обоих режимах на кону вся доступная сеть. Точный возврат показан до подтверждения ставки."
            ),
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            RISK_PREVIEW if s2 else "Открыть выбор режима",
                            callback_data=f"spy:deathmenu:{event.event_id}",
                        )
                    ]
                ]
            ),
        )
        return message.message_id
    narrative = await _narrator(context).narrate(event)
    if event.event_type == "recruitment":
        progress = RecruitmentProgress(
            event_id=event.event_id,
            claims=0,
            required_claims=recruitment_required,
        )
        message = await context.bot.send_message(
            chat_id=event.chat_id,
            text=_recruitment_message_text(narrative.body, progress),
            reply_markup=_claim_keyboard(event.event_id),
        )
        logger.info(
            "spy_narrative_selected event_id=%s source=%s",
            event.event_id,
            narrative.source,
        )
        return message.message_id
    message_id = await _send_rich(
        context,
        event.chat_id,
        build_event_blocks(
            event,
            narrative,
            death_success_percent=death_success_percent,
            death_reward_multiplier=death_reward_multiplier,
            intercept_prompt=scenario.prompt if scenario else None,
            cooperative_required=cooperative_required,
            recruitment_required=recruitment_required,
            handler_reward_multiplier=handler_reward_multiplier,
            npc_reward_multiplier=npc_reward_multiplier,
            mole_case=mole_case,
        ),
        fallback_text=(
            "🔎 Найти крота\n"
            + mole_case.briefing
            + "\n\nУлики:\n"
            + "\n".join(mole_case.clues)
            + "\n\nДосье:\n"
            + "\n".join(
                f"{s.codename} · {s.role}: {s.dossier}" for s in mole_case.suspects
            )
            + "\nОдна финальная версия на игрока. Первый верный ответ получает предмет и 3 осведомителей."
            if is_mole
            else "💀 Смертельная операция\n"
            f"Поставьте всех агентов: {death_success_percent}% на возврат состава "
            f"×{death_reward_multiplier} и бонус Tier 3."
            if is_death_operation
            else f"📡 Перехват\n{scenario.prompt}\n\nОдна попытка на игрока. "
            f"Первый верный ответ принесёт предмет. До {event.expires_at:%H:%M:%S} МСК."
            if is_intercept and s2
            else "📡 Перехват\nВыберите верную расшифровку сигнала."
            if is_intercept
            else f"🤝 Совместная операция\nНужно участников: {cooperative_required}."
            if is_cooperative
            else "🏎 Погоня\nУдержите цель 30 секунд. Перехват другим игроком увеличивает приз "
            "и сокращает таймер: 25, 20, 15, 10, 5 секунд. Всего 6 ходов."
            if is_chase
            else "🗝 Специальный куратор\nРедкая встреча удваивает результат сделки."
            if is_npc
            else "🗂 Встреча с куратором\nРедкая встреча удваивает результат обмена."
            if is_handler
            else "📦 Тайник разведсети\nПервый обыскавший забирает содержимое."
            if is_dead_drop
            else "🚨 Сигнал разведсети\n"
            f"Замечены потенциальные связные. Первые {recruitment_required} "
            "разных пользователя получают агентов."
        ),
        reply_markup=_event_keyboard(
            event,
            recipes,
            (
                service.settings.intercept_scenarios
                if isinstance(service, SpyGameService)
                else DEFAULT_INTERCEPT_SCENARIOS
            ),
            (
                service.settings.npc_recipes
                if isinstance(service, SpyGameService)
                else DEFAULT_NPC_RECIPES
            ),
            handler_reward_multiplier,
            npc_reward_multiplier,
            ((mole_case,) if mole_case is not None else DEFAULT_MOLE_CASES),
        ),
    )
    logger.info(
        "spy_narrative_selected event_id=%s source=%s",
        event.event_id,
        narrative.source,
    )
    return message_id
