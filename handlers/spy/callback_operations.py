"""Spy Clicker Telegram callback operations."""
from __future__ import annotations

import math
from contextlib import nullcontext
from datetime import datetime
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes
from config import logger
from spy_game.telegram_messages import compact_event_query, publish_event_result
from spy_game.models import CooperativeStatus, DeathOperationStatus
from spy_game.settings import AGENT_TYPES
from time_utils import MOSCOW
from .cleanup import schedule_menu_cleanup
from .context import _event_lock, _service
from .publication import show_cooperative
from .formatting import _display_name, _public_label


async def handle_cooperate(
    update: Update, context: ContextTypes.DEFAULT_TYPE, category: str, value: str
) -> None:
    query = update.callback_query
    user = update.effective_user
    chat = update.effective_chat
    service = _service(context)
    try:
        result = await service.contribute_cooperative(
            event_id=value,
            pair_exit=category == "pairexit",
            chat_id=chat.id,
            user_id=user.id,
            username=user.username,
            display_name=_display_name(user),
        )
    except Exception:
        logger.exception("spy_game: cooperative operation failed event_id=%s", value)
        await query.answer(
            "Центр не принял вклад. Попробуйте ещё раз.", show_alert=True
        )
        return
    status = result.status
    progress = f"{result.contributions}/{result.required_contributions}"
    messages = {
        CooperativeStatus.CONTRIBUTED: f"Вклад принят · {progress} участников.",
        CooperativeStatus.ALREADY_CONTRIBUTED: f"Ваш вклад уже учтён · {progress}.",
        CooperativeStatus.EXIT_UNAVAILABLE: "Решать об отходе могут только двое участников группы.",
        CooperativeStatus.EXIT_VOTED: "Голос учтён. Ждём решения второго участника или входа третьего.",
        CooperativeStatus.ALREADY_VOTED: "Вы уже согласились уйти вдвоём.",
        CooperativeStatus.PAIR_EXIT: "Пакет передан. Вы получили одного осведомителя.",
        CooperativeStatus.ALREADY_RESOLVED: "Операция уже завершена.",
        CooperativeStatus.EXPIRED: "Окно совместной операции закрыто.",
    }
    if status is CooperativeStatus.EXIT_EARLY:
        answer = f"Уйти вдвоём можно с {result.exit_opens_at:%H:%M:%S} МСК. Нужны оба голоса."
    elif status is CooperativeStatus.COMPLETED:
        amount = result.reward.amount + int(user.id in result.radio_bonus_user_ids)
        answer = f"Группа в сборе. Ваша награда — {AGENT_TYPES[result.reward.agent_type].display_name} ×{amount}."
    else:
        answer = messages.get(status, "Операция недоступна.")
    try:
        await query.answer(answer, show_alert=True)
    except TelegramError:
        logger.warning("spy_game: cooperative alert failed event_id=%s", value)

    # The transaction has already finished. Only serialize the Telegram edits,
    # and re-read progress under the lock so an old edit cannot restore buttons.
    async with (_event_lock(context, value) if result.expires_at else nullcontext()):
        if status is CooperativeStatus.COMPLETED:
            agent = AGENT_TYPES[result.reward.agent_type]
            body = (
                f"{result.contributions} участников замкнули сеть наблюдения. "
                f"Каждому начислено: {agent.emoji} {agent.display_name} "
                f"×{result.reward.amount}."
            )
            if result.radio_bonus_user_ids:
                body += f" Бонус рации: +1 осведомитель владельцам ({len(result.radio_bonus_user_ids)} чел.)."
            text = f"✅ ОПЕРАЦИЯ ЗАВЕРШЕНА\n{body}"
        elif status is CooperativeStatus.PAIR_EXIT:
            text = (
                "✅ ПАКЕТ ПЕРЕДАН\nДвое ушли с пакетом. Каждому по одному осведомителю. "
                "Очки сезона и заряд рации сохранены без изменений."
            )
        elif status is CooperativeStatus.EXPIRED:
            await compact_event_query(query, "⌛ Событие закрыто: время истекло.")
            return
        elif result.expires_at and status in {
            CooperativeStatus.CONTRIBUTED,
            CooperativeStatus.EXIT_VOTED,
            CooperativeStatus.ALREADY_CONTRIBUTED,
            CooperativeStatus.ALREADY_VOTED,
        }:
            try:
                await show_cooperative(query.edit_message_text, service, value)
            except TelegramError:
                logger.warning("spy_game: cooperative edit failed event_id=%s", value)
            return
        else:
            return
        await publish_event_result(context.bot, chat.id, query.message.message_id, text)


async def handle_death(
    update: Update, context: ContextTypes.DEFAULT_TYPE, category: str, value: str
) -> None:
    query = update.callback_query
    user = update.effective_user
    chat = update.effective_chat
    service = _service(context)
    event_id, _, token = value.partition(".")
    if category == "death":
        logger.info(
            "spy_death_funnel stage=click transport=legacy event_id=%s", event_id
        )
    try:
        result = await service.run_death_operation(
            event_id=event_id,
            action=category,
            confirmation_token=token or None,
            request_id=query.id,
            chat_id=chat.id,
            user_id=user.id,
            username=user.username,
            display_name=_display_name(user),
        )
    except Exception:
        logger.exception("spy_game: death operation failed event_id=%s", event_id)
        await query.answer(
            "Центр потерял связь. Состав не изменён, попробуйте ещё раз.",
            show_alert=True,
        )
        return
    if result.status is DeathOperationStatus.CONFIRMATION_REQUIRED:
        total = sum(holding.amount for holding in result.staked)
        seconds = max(
            1,
            math.ceil(
                (result.confirmation_expires_at - datetime.now(MOSCOW)).total_seconds()
            ),
        )
        try:
            await query.answer(
                f"На кону вся сеть · {total}. Шанс успеха "
                f"{service.settings.death_operation_success_percent}%. "
                f"При провале вернётся 0. Предметы и экипировка останутся. "
                f"Без списания до подтверждения. Осталось {seconds} с.",
                show_alert=True,
            )
            logger.info(
                "spy_death_funnel stage=display transport=legacy event_id=%s", event_id
            )
        except TelegramError:
            logger.warning("spy_game: stake warning failed event_id=%s", event_id)
            return
        if result.replayed:
            return
        confirmation = await context.bot.send_message(
            chat_id=chat.id,
            reply_to_message_id=query.message.message_id,
            text=(
                f"{_public_label(user)}, подтвердите ставку до "
                f"{result.confirmation_expires_at:%H:%M:%S} МСК. "
                "При провале вы потеряете всех агентов."
            ),
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "Подтверждаю ставку всей сети",
                            callback_data=f"spy:deathconfirm:{event_id}.{result.confirmation_token}",
                        )
                    ]
                ]
            ),
        )
        schedule_menu_cleanup(context, chat, confirmation.message_id, seconds=seconds)
        return
    if result.status in {
        DeathOperationStatus.WON,
        DeathOperationStatus.LOST,
    }:
        total_staked = sum(holding.amount for holding in result.staked)
        if result.status is DeathOperationStatus.WON:
            bonus = AGENT_TYPES[result.rewards[-1].agent_type]
            title = "✅ НЕВОЗМОЖНОЕ ВЫПОЛНЕНО"
            body = (
                f"{_public_label(user)} вернул сеть из {total_staked} агентов "
                "в составе "
                f"×{service.settings.death_operation_reward_multiplier} "
                "и получил бонус: "
                f"{bonus.emoji} {bonus.display_name}."
            )
            answer = (
                f"Операция успешна: состав ×{service.settings.death_operation_reward_multiplier}, "
                "Tier 3 зачислен."
            )
        else:
            title = "☠️ СВЯЗЬ ПОТЕРЯНА"
            body = (
                f"{_public_label(user)} отправил на задание всю сеть — "
                f"{total_staked} агентов. Никто не вернулся."
            )
            answer = "Операция провалена. Все поставленные агенты потеряны."
        try:
            await query.answer(answer, show_alert=True)
        except TelegramError:
            logger.warning("spy_game: result alert failed event_id=%s", event_id)
        if result.replayed:
            return
        logger.info(
            "spy_event_resolved event_id=%s chat_id=%s winner_id=%s "
            "outcome=%s stake=%s",
            result.event_id,
            chat.id,
            user.id,
            result.status.value,
            total_staked,
        )
        await publish_event_result(
            context.bot,
            chat.id,
            result.event_message_id or query.message.message_id,
            f"{title}\n{body}",
        )
        if (
            result.event_message_id
            and result.event_message_id != query.message.message_id
        ):
            await compact_event_query(
                query, "Ставка принята. Итог указан в сообщении операции."
            )
    elif result.status is DeathOperationStatus.STALE_CONFIRMATION:
        await query.answer(
            "Кнопка устарела или предназначена другому игроку. "
            "Проверьте ставку в сообщении операции.",
            show_alert=True,
        )
    elif result.status is DeathOperationStatus.INSUFFICIENT_AGENTS:
        await query.answer("Для операции нужен хотя бы один агент.", show_alert=True)
    elif result.status is DeathOperationStatus.EXPIRED:
        await query.answer("Операция уже отменена Центром.", show_alert=True)
        await compact_event_query(query, "⌛ Событие закрыто: время истекло.")
    elif result.status is DeathOperationStatus.ALREADY_RESOLVED:
        await query.answer("Операция уже завершена.", show_alert=True)
    else:
        await query.answer("Операция недоступна.", show_alert=True)
    return
