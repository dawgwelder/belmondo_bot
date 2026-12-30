"""Persisted chase timers and serialized Telegram updates."""
import asyncio

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter

from config import logger
from spy_game.chase_rules import CHASE_SECONDS
from spy_game.models import ChaseStatus
from spy_game.settings import AGENT_TYPES, ITEM_TYPES
from time_utils import MOSCOW, moscow_now
from spy_game.telegram_messages import answer_callback, clear_stale_keyboard, edit_retry_delay
from .context import _event_lock, _service
from .formatting import _display_name
from .publication import edit_progress


def chase_text(result):
    rewards = []
    for reward in result.rewards:
        catalog = AGENT_TYPES if reward.reward_type == "agent" else ITEM_TYPES
        item = catalog[reward.reward_id]
        rewards.append(f"{item.emoji} {item.display_name} ×{reward.amount}")
    prize = ", ".join(rewards)
    if result.status is ChaseStatus.COMPLETED:
        return f"✅ Погоня завершена. {result.leader_name} забирает приз:\n{prize}"
    deadline = result.deadline.astimezone(MOSCOW).strftime("%H:%M:%S МСК")
    limit = (
        "Лимит ходов достигнут. Ждём финиша."
        if result.turn == len(CHASE_SECONDS)
        else "Другой игрок может перехватить цель и увеличить приз."
    )
    return (
        f"🏎 Погоня · ход {result.turn}/{len(CHASE_SECONDS)}\n"
        f"Лидер: {result.leader_name}\nПриз: {prize}\n"
        f"Финиш: {deadline} · таймер хода {result.hold_seconds} сек.\n{limit}"
    )


async def render_chase(context, service, result):
    if result.message_id is None or result.status not in (ChaseStatus.STARTED, ChaseStatus.COMPLETED):
        return
    completed = result.status is ChaseStatus.COMPLETED
    if completed and not await service.claim_chase_notification(result.event_id):
        return
    keyboard = None
    if result.status is ChaseStatus.STARTED and result.turn < len(CHASE_SECONDS):
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "Перехватить цель", callback_data=f"spy:chase:{result.event_id}"
                    )
                ]
            ]
        )
    text = chase_text(result)
    edit = context.bot.edit_message_text(
        chat_id=result.chat_id,
        message_id=result.message_id,
        text=text,
        reply_markup=keyboard,
    )
    if not completed:
        await edit_progress(service, result.event_id, edit)
        return
    try:
        try:
            await asyncio.wait_for(edit, timeout=10)
        except BadRequest as error:
            reason = str(error).lower()
            if "message is not modified" in reason:
                pass
            elif any(
                message in reason
                for message in ("message to edit not found", "message can't be edited")
            ):
                await asyncio.wait_for(
                    context.bot.send_message(chat_id=result.chat_id, text=text), timeout=10
                )
            else:
                raise
    except (BadRequest, Forbidden) as error:
        # A rejected edit will be rejected again; keep the payout, drop the card.
        logger.warning(
            "spy_chase: result unavailable event_id=%s error=%s",
            result.event_id, type(error).__name__,
        )
    except (NetworkError, RetryAfter, OSError, asyncio.TimeoutError) as error:
        await service.defer_chase_notification(
            result.event_id, moscow_now() + edit_retry_delay(error)
        )
        raise
    await service.mark_chase_notified(result.event_id)


async def chase_tick(context):
    service = _service(context)
    try:
        results = await service.settle_chases()
        for result in results:
            try:
                async with _event_lock(context, result.event_id):
                    await render_chase(
                        context, service, await service.get_chase(result.event_id)
                    )
            except Exception:
                logger.exception(
                    "spy_chase: result delivery failed event_id=%s", result.event_id
                )
    except Exception:
        logger.exception("spy_chase: timer failed")


async def handle_chase(update, context, category, value):
    service = _service(context)
    query, user, chat = (
        update.callback_query,
        update.effective_user,
        update.effective_chat,
    )
    async with _event_lock(context, value):
        try:
            result = await service.advance_chase(
                event_id=value,
                chat_id=chat.id,
                user_id=user.id,
                username=user.username,
                display_name=_display_name(user),
            )
            messages = {
                ChaseStatus.STARTED: "Вы лидируете. Удержите цель до конца таймера!",
                ChaseStatus.ALREADY_LEADING: "Вы уже лидер. Перехватить может другой игрок.",
                ChaseStatus.LIMIT_REACHED: "Лимит ходов достигнут. Ждём финиша.",
                ChaseStatus.COMPLETED: "Время вышло. Приз получил последний лидер.",
                ChaseStatus.ALREADY_RESOLVED: "Погоня уже завершена.",
                ChaseStatus.EXPIRED: "Цель ушла от преследования.",
            }
            await answer_callback(
                query,
                messages.get(result.status, "Погоня недоступна."), show_alert=True
            )
            if result.status in {ChaseStatus.EXPIRED, ChaseStatus.ALREADY_RESOLVED}:
                await clear_stale_keyboard(service, update, value)
            if result.status in {
                ChaseStatus.STARTED,
                ChaseStatus.COMPLETED,
                ChaseStatus.ALREADY_LEADING,
                ChaseStatus.LIMIT_REACHED,
            }:
                # Re-read: a timer could have settled the event while answering Telegram.
                await render_chase(context, service, await service.get_chase(value))
        except Exception:
            logger.exception("spy_chase: callback failed event_id=%s", value)
