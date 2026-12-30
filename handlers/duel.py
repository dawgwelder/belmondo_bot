"""Server-settled Spy duels with AI narration."""

import asyncio
import json
import random
import re
import secrets

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import ContextTypes

import const
from config import get_client, logger
from guards import ensure_master_in_chat_for_ai, pause
from handlers.spy.context import _event_lock
from spy_game.models import DuelWager, DuelWagerStatus
from spy_game.service import SpyGameService
from spy_game.settings import AGENT_TYPES
from spy_game.telegram_messages import answer_callback, edit_retry_delay
from state import ensure_chat_state, remember_chat_user
from telegram_utils import parse_stream

DUEL_CALLBACK_PATTERN = r"^duel:"
DUEL_MODEL = "deepseek-v4-flash"
DUEL_MODEL_TIMEOUT_SECONDS = 45

_ACTIONS = {
    "attack": ("Атаковать", "переходит в прямую атаку"),
    "defend": ("Защищаться", "занимает оборонительную позицию"),
    "trick": ("Обмануть", "пытается обмануть соперника"),
    "environment": ("Использовать окружение", "использует окружение"),
    "risk": ("Рискованный манёвр", "совершает рискованный манёвр"),
}

_FALLBACK_SCENARIOS = (
    {
        "title": "Операция «Последний вагон»",
        "setting": "Ночной поезд мчится к границе. Свет погас, а на полу скользят незакреплённые чемоданы.",
        "condition": "Побеждает тот, кто первым обезоружит соперника или вытеснит его из вагона-ресторана.",
    },
    {
        "title": "Операция «Разбитый багет»",
        "setting": "Крыша марсельского отеля под ливнем. Рядом один вертолёт, но двигатель ещё не запущен.",
        "condition": "Побеждает тот, кто получит контроль над вертолётом и не даст сопернику подняться на борт.",
    },
    {
        "title": "Операция «Тихий аукцион»",
        "setting": "Закрытый аукционный зал после полуночи. Между дуэлянтами витрины, сигнализация и один подозрительный чемодан.",
        "condition": "Побеждает тот, кто завладеет чемоданом и удержит его до прибытия эвакуационной группы.",
    },
)

def _compact(value: str, max_length: int) -> str:
    return " ".join(value.strip().split())[:max_length]


def _duel_ai_messages(prompt: str) -> list[dict]:
    """Build every duel AI request with the mandatory Belmondo persona."""
    return [
        {"role": "system", "content": const.professional_prompt},
        {"role": "user", "content": prompt},
    ]


def _naturalize_judgement_text(text: str, duel: dict) -> str:
    """Replace internal player role labels with names safe for user-facing text."""
    replacements = {
        "challenger": duel["players"]["challenger"]["name"],
        "opponent": duel["players"]["opponent"]["name"],
    }
    result = text
    for role, name in replacements.items():
        result = re.sub(rf"\b{role}\b", lambda _: name, result, flags=re.IGNORECASE)
    return result


def _duel_store(context: ContextTypes.DEFAULT_TYPE) -> dict:
    return ensure_chat_state(context)["duels"]


def _spy_service(context: ContextTypes.DEFAULT_TYPE) -> SpyGameService | None:
    service = getattr(context, "bot_data", {}).get("spy_game")
    return service if isinstance(service, SpyGameService) else None


def _spy_public_name(user) -> str:
    return f"@{user.username.lstrip('@')}" if user.username else "Скрытый агент"


def _agent_amount_text(agent_type: str, amount: int) -> str:
    agent = AGENT_TYPES[agent_type]
    return f"{agent.emoji} {agent.display_name} ×{amount}"


def _requested_stake(context: ContextTypes.DEFAULT_TYPE, mention: str = "") -> int | None:
    """Only an omitted amount defaults to one. A text mention may span several words."""
    args = tuple(getattr(context, "args", ()) or ())
    target = tuple(mention.split())
    if args[:len(target)] != target:
        return None
    amount = args[len(target):]
    if not amount:
        return 1
    if len(amount) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", amount[0]):
        return None
    return int(amount[0])


def _duel_data_from_wager(wager: DuelWager) -> dict:
    actions = {}
    if wager.challenger_action and wager.challenger_user_id is not None:
        actions[str(wager.challenger_user_id)] = wager.challenger_action
    if wager.opponent_action and wager.opponent_user_id is not None:
        actions[str(wager.opponent_user_id)] = wager.opponent_action
    return {
        "id": wager.duel_id,
        "status": wager.status.value,
        "stake_amount": wager.stake_amount,
        "agent_type": wager.agent_type,
        "players": {
            "challenger": {
                "id": wager.challenger_user_id,
                "name": wager.challenger_name,
            },
            "opponent": {
                "id": wager.opponent_user_id,
                "name": wager.opponent_name,
                "username": wager.opponent_username,
            },
        },
        "scenario": wager.scenario,
        "actions": actions,
    }


def _extract_json(text: str) -> dict:
    """Extract a JSON object from a model response."""
    source = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", source, flags=re.S)
    if fenced:
        source = fenced.group(1)
    else:
        start = source.find("{")
        end = source.rfind("}")
        if start >= 0 and end > start:
            end += 1
            source = source[start:end]
    return json.loads(source)


async def _request_duel_json(prompt: str) -> dict:
    async def request():
        stream = await get_client().chat.completions.create(
            model=DUEL_MODEL,
            messages=_duel_ai_messages(prompt),
            stream=True,
        )
        async with stream:
            return _extract_json(await parse_stream(stream))

    return await asyncio.wait_for(request(), timeout=DUEL_MODEL_TIMEOUT_SECONDS)


async def _generate_scenario(challenger_name: str, opponent_name: str) -> dict:
    prompt = (
        "Ты гейм-мастер короткой шуточной дуэли двух профессионалов. "
        f"Дуэлянты: {challenger_name} и {opponent_name}. "
        "Придумай кинематографичную, но компактную сцену без преимущества для одного из игроков. "
        "Верни только JSON с ключами title, setting, condition. "
        "Каждое значение должно быть строкой, setting и condition — не длиннее двух предложений."
    )
    try:
        result = await _request_duel_json(prompt)
        if all(
            isinstance(result.get(key), str)
            for key in ("title", "setting", "condition")
        ):
            return {
                "title": _compact(result["title"], 120),
                "setting": _compact(result["setting"], 700),
                "condition": _compact(result["condition"], 400),
            }
    except Exception:
        logger.exception("duel: failed to generate scenario")
    return dict(random.choice(_FALLBACK_SCENARIOS))


async def _narrate_wagered_duel(duel: dict, winner_key: str) -> dict:
    """Narrate a server-settled wager without letting AI change its winner."""
    challenger = duel["players"]["challenger"]
    opponent = duel["players"]["opponent"]
    scenario = duel["scenario"]
    winner = duel["players"][winner_key]
    prompt = (
        "Ты комментатор уже завершённой дуэли. Победитель определён сервером, "
        "его нельзя менять. Напиши кинематографичный финал без ничьей.\n\n"
        f"Название: {scenario['title']}\n"
        f"Сцена: {scenario['setting']}\n"
        f"Условие победы: {scenario['condition']}\n"
        f"{challenger['name']}: "
        f"{_ACTIONS[duel['actions'][str(challenger['id'])]][1]}.\n"
        f"{opponent['name']}: "
        f"{_ACTIONS[duel['actions'][str(opponent['id'])]][1]}.\n"
        f"Зафиксированный победитель: {winner['name']}.\n\n"
        "Верни только JSON с полями narration и reason. В narration — 2-4 "
        "предложения, в reason — одно короткое предложение."
    )
    try:
        result = await _request_duel_json(prompt)
        if isinstance(result.get("narration"), str) and isinstance(
            result.get("reason"), str
        ):
            return {
                "narration": _compact(
                    _naturalize_judgement_text(result["narration"], duel), 1800
                ),
                "reason": _compact(
                    _naturalize_judgement_text(result["reason"], duel), 500
                ),
            }
    except Exception:
        logger.exception("duel: failed to narrate wagered duel")
    return {
        "narration": (
            "Связь с комментатором прервалась, но полевая автоматика уже "
            f"зафиксировала результат: инициативу удержал {winner['name']}."
        ),
        "reason": "Комбинация ходов разрешена по протоколу дуэльной подготовки.",
    }


def _challenge_keyboard(duel_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "Принять вызов", callback_data=f"duel:{duel_id}:accept"
                ),
                InlineKeyboardButton(
                    "Отступить", callback_data=f"duel:{duel_id}:decline"
                ),
            ],
            [
                InlineKeyboardButton(
                    "Отменить вызов", callback_data=f"duel:{duel_id}:cancel"
                )
            ],
        ]
    )


def _actions_keyboard(duel_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "⚔️ Атаковать", callback_data=f"duel:{duel_id}:move:attack"
                ),
                InlineKeyboardButton(
                    "🛡 Защищаться", callback_data=f"duel:{duel_id}:move:defend"
                ),
            ],
            [
                InlineKeyboardButton(
                    "🎭 Обмануть", callback_data=f"duel:{duel_id}:move:trick"
                ),
                InlineKeyboardButton(
                    "🔎 Окружение", callback_data=f"duel:{duel_id}:move:environment"
                ),
            ],
            [
                InlineKeyboardButton(
                    "💥 Рискованный манёвр", callback_data=f"duel:{duel_id}:move:risk"
                )
            ],
            [
                InlineKeyboardButton(
                    "🏳 Сдаться", callback_data=f"duel:{duel_id}:forfeit"
                )
            ],
        ]
    )


def _challenge_text(duel: dict, accept_seconds: int) -> str:
    challenger = duel["players"]["challenger"]["name"]
    opponent = duel["players"]["opponent"]["name"]
    scenario = duel["scenario"]
    amount = duel["stake_amount"]
    return (
        f"{scenario['title']}\n\n"
        f"{scenario['setting']}\n\n"
        f"Условие победы: {scenario['condition']}\n\n"
        f"{challenger} вызывает {opponent} на дуэль профессионалов.\n"
        "Только вызванный дуэлянт может принять или отклонить вызов.\n"
        f"На принятие вызова даётся {accept_seconds} секунд.\n\n"
        f"Ставка каждого: {_agent_amount_text(duel['agent_type'], amount)}. "
        f"Банк победителя: ×{amount * 2}."
    )


def _round_text(duel: dict) -> str:
    challenger = duel["players"]["challenger"]
    opponent = duel["players"]["opponent"]
    selected = duel["actions"]

    def status(player: dict) -> str:
        return "ход выбран" if str(player["id"]) in selected else "ожидается ход"

    return (
        f"{duel['scenario']['title']}\n\n"
        f"{duel['scenario']['setting']}\n\n"
        f"Условие победы: {duel['scenario']['condition']}\n\n"
        "Гейм-мастер наблюдает. Выберите действия тайно:\n"
        f"• {challenger['name']}: {status(challenger)}\n"
        f"• {opponent['name']}: {status(opponent)}"
        f"\nБанк: {_agent_amount_text(duel['agent_type'], duel['stake_amount'] * 2)}."
    )


def _resolve_opponent(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    if message.reply_to_message and message.reply_to_message.from_user:
        return message.reply_to_message.from_user, ""

    for entity in message.entities or ():
        if entity.type == MessageEntity.TEXT_MENTION and entity.user:
            return entity.user, message.parse_entity(entity)
        if entity.type == MessageEntity.MENTION:
            mention = message.parse_entity(entity)
            username = mention.lstrip("@").lower()
            known = ensure_chat_state(context)["known_chat_users"]
            return known.get(username) or username, mention
    return None, ""


def _cancel_duel_timeout(context: ContextTypes.DEFAULT_TYPE, duel_data: dict) -> None:
    job_queue = getattr(context, "job_queue", None)
    timeout_job_name = duel_data.get("timeout_job_name")
    if job_queue is None or timeout_job_name is None:
        return
    for job in job_queue.get_jobs_by_name(timeout_job_name):
        job.schedule_removal()


def _release_duel(context, duel_id: str) -> None:
    duel_data = _duel_store(context).pop(duel_id, None)
    if duel_data is not None:
        _cancel_duel_timeout(context, duel_data)


def _schedule_wager_timeout(context, wager: DuelWager, duel_data: dict) -> None:
    """Schedule the persisted deadline, including after a process restart."""
    if context.job_queue is None or wager.message_id is None:
        logger.warning("duel: timeout relies on Spy tick duel=%s", wager.duel_id)
        return
    pending = wager.status is DuelWagerStatus.PENDING
    phase = "accept" if pending else "move"
    name = f"duel-{phase}-timeout:{wager.chat_id}:{wager.duel_id}"
    context.job_queue.run_once(
        duel_accept_timeout if pending else duel_move_timeout,
        wager.expires_at,
        data={
            "duel_id": wager.duel_id,
            "chat_id": wager.chat_id,
            "message_id": wager.message_id,
        },
        name=name,
        chat_id=wager.chat_id,
    )
    duel_data["timeout_job_name"] = name


def _restore_wager(context, wager: DuelWager) -> dict:
    duels = _duel_store(context)
    current = duels.get(wager.duel_id)
    duel_data = _duel_data_from_wager(wager)
    duels[wager.duel_id] = duel_data
    if (
        current and current["status"] == duel_data["status"]
        and current.get("timeout_job_name")
    ):
        duel_data["timeout_job_name"] = current["timeout_job_name"]
    else:
        if current:
            _cancel_duel_timeout(context, current)
        try:
            _schedule_wager_timeout(context, wager, duel_data)
        except Exception:
            # The wager has already been published. The periodic Spy tick will settle it.
            logger.exception("duel: failed to restore timer duel=%s", wager.duel_id)
    return duel_data


async def _active_duel(context, chat_id: int) -> dict | None:
    duels = _duel_store(context)
    cached = next(iter(duels.values()), None)
    if cached and cached["status"] in {"preparing", "judging"}:
        return cached
    service = _spy_service(context)
    if service is None:
        return cached
    wager = await service.get_active_duel_wager(chat_id)
    active = wager.status in {DuelWagerStatus.PENDING, DuelWagerStatus.CHOOSING}
    if cached and (not active or cached["id"] != wager.duel_id):
        _release_duel(context, cached["id"])
    return _restore_wager(context, wager) if active else None


def _settlement_text(result: DuelWager) -> str:
    """Describe the stored resolution, even if a different button was clicked late."""
    if result.status is DuelWagerStatus.WON:
        reason = {
            "move_timeout": "Время на ход вышло. Техническая победа.",
            "forfeit": "Дуэлянт сдаётся. Техническая победа.",
        }.get(result.resolution, "Дуэль завершена.")
        bank = _agent_amount_text(result.agent_type, result.stake_amount * 2)
        return f"{reason}\n\nПобедитель: {result.winner_name}\nБанк: {bank}."
    return {
        "accept_timeout": "Время на принятие вызова вышло. Ставка возвращена.",
        "move_timeout_no_moves": "Ни один дуэлянт не сделал ход вовремя. Обе ставки возвращены.",
        "decline": f"{result.opponent_name} отказывается от дуэли. Ставка возвращена.",
        "cancel": "Вызов отозван. Ставка возвращена.",
        "master_cancel": "Дуэль отменена владельцем. Ставки возвращены.",
    }.get(result.resolution, "Дуэль завершена. Ставки возвращены.")


async def edit_duel_card(context, duel_id, query=None, *, verdict=None, due=False):
    service = _spy_service(context)
    async with _event_lock(context, f"duel:{duel_id}"):
        wager = await service.duels.card(duel_id, due=due)
        if not wager:
            return
        keyboard = None
        if wager.status is DuelWagerStatus.CHOOSING:
            text = _round_text(_duel_data_from_wager(wager))
            keyboard = _actions_keyboard(duel_id)
        elif wager.status in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}:
            text = verdict or _settlement_text(wager)
        else:
            return
        delay = None
        try:
            if query is not None and query.message.message_id == wager.message_id:
                edit = query.edit_message_text(text, reply_markup=keyboard)
            else:
                edit = context.bot.edit_message_text(
                    chat_id=wager.chat_id, message_id=wager.message_id, text=text, reply_markup=keyboard
                )
            await asyncio.wait_for(edit, timeout=10)
        except (BadRequest, Forbidden) as error:
            if "message is not modified" not in str(error).lower():
                logger.warning("duel: card unavailable duel=%s", duel_id)
        except Exception as error:
            delay = edit_retry_delay(error)
            logger.warning("duel: card retry duel=%s error=%s", duel_id, type(error).__name__)
        await service.duels.finish_card(wager, delay)


async def _finish_wager_callback(context, query, result: DuelWager) -> None:
    _release_duel(context, result.duel_id)
    await answer_callback(query, "Дуэль завершена.")
    await edit_duel_card(context, result.duel_id, query)


async def duel_accept_timeout(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _expire_duel(context, "pending")


async def duel_move_timeout(context: ContextTypes.DEFAULT_TYPE) -> None:
    await _expire_duel(context, "choosing")


async def _expire_duel(context, expected_status: str) -> None:
    data = context.job.data
    duel_id = data["duel_id"]
    duels = _duel_store(context)
    duel_data = duels.get(duel_id)
    if duel_data is None or duel_data["status"] != expected_status:
        return
    service = _spy_service(context)
    if service is None:
        logger.error("duel: wager service unavailable on timeout duel=%s", duel_id)
        return
    result = await service.expire_duel_wager(duel_id)
    if result.resolution not in {"accept_timeout", "move_timeout", "move_timeout_no_moves"}:
        return
    if duels.get(duel_id) is not duel_data:
        return
    duels.pop(duel_id, None)
    await edit_duel_card(context, duel_id)


@pause
async def duel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Create a duel challenge against a mentioned or replied-to user."""
    if (
        update.message is None
        or update.effective_user is None
        or update.effective_chat is None
    ):
        return
    if not await ensure_master_in_chat_for_ai(update, context):
        return

    remember_chat_user(context, update.effective_user)
    opponent, mention = _resolve_opponent(update, context)
    if opponent is None:
        await update.message.reply_text(
            "Не удалось определить соперника. Ответь командой /duel на его сообщение "
            "или добавь @username после команды."
        )
        return

    duels = _duel_store(context)
    if await _active_duel(context, update.effective_chat.id) is not None:
        await update.message.reply_text(
            "В этом чате уже идёт дуэль. Дождитесь её завершения."
        )
        return

    stake_amount = _requested_stake(context, mention)
    service = _spy_service(context)
    if service is None or not service.chat_is_available(update.effective_chat.id):
        await update.message.reply_text(
            "Ставочная дуэль доступна только в активированном Spy Clicker чате."
        )
        return
    if stake_amount not in service.settings.duel_stake_amounts:
        allowed = ", ".join(map(str, service.settings.duel_stake_amounts))
        await update.message.reply_text(
            f"Допустимые ставки осведомителями: {allowed}."
        )
        return

    duel_id = secrets.token_hex(4)
    challenger_data = {
        "id": update.effective_user.id,
        "name": _spy_public_name(update.effective_user),
    }
    if isinstance(opponent, str):
        if (
            update.effective_user.username
            and opponent == update.effective_user.username.lower()
        ):
            await update.message.reply_text(
                "Дуэль с самим собой отменена медицинской комиссией."
            )
            return
        opponent_data = {"id": None, "name": f"@{opponent}", "username": opponent}
    else:
        if opponent.id == update.effective_user.id:
            await update.message.reply_text(
                "Дуэль с самим собой отменена медицинской комиссией."
            )
            return
        if opponent.is_bot:
            await update.message.reply_text(
                "Другие боты не допущены к профессиональным дуэлям."
            )
            return
        opponent_data = {
            "id": opponent.id,
            "name": _spy_public_name(opponent),
            "username": opponent.username.lower() if opponent.username else None,
        }
    duel_data = {
        "id": duel_id,
        "status": "preparing",
        "players": {"challenger": challenger_data, "opponent": opponent_data},
    }
    duels[duel_id] = duel_data
    _schedule_duel_task(
        update,
        context,
        duel_data,
        _prepare_duel(update, context, duel_data, opponent, stake_amount),
    )


def _schedule_duel_task(update, context, duel_data: dict, continuation) -> None:
    try:
        duel_data["task"] = context.application.create_task(
            continuation,
            update=update,
            name=f"duel:{duel_data['id']}:{duel_data['status']}",
        )
        duel_data["task"].add_done_callback(lambda _: continuation.close())
    except BaseException:
        continuation.close()
        if _duel_store(context).get(duel_data["id"]) is duel_data:
            _duel_store(context).pop(duel_data["id"])
        raise


async def _prepare_duel(update, context, duel_data, opponent, stake_amount) -> None:
    duels = _duel_store(context)
    duel_id = duel_data["id"]
    challenger_data = duel_data["players"]["challenger"]
    opponent_data = duel_data["players"]["opponent"]
    service = _spy_service(context)
    wager_attempted = False
    published = False
    challenge_message = None
    try:
        scenario = await _generate_scenario(challenger_data["name"], opponent_data["name"])
        if duels.get(duel_id) is not duel_data:
            return
        wager_attempted = True
        wager = await service.create_duel_wager(
            duel_id=duel_id,
            chat_id=update.effective_chat.id,
            challenger_user_id=update.effective_user.id,
            challenger_username=update.effective_user.username,
            challenger_display_name=update.effective_user.full_name,
            opponent_user_id=opponent_data["id"],
            opponent_username=opponent_data.get("username"),
            opponent_display_name=(
                opponent.full_name if not isinstance(opponent, str) else None
            ),
            stake_amount=stake_amount,
            scenario=scenario,
        )
        if duels.get(duel_id) is not duel_data:
            return
        if wager.status is not DuelWagerStatus.PENDING:
            failure = {
                DuelWagerStatus.INSUFFICIENT_AGENTS:
                    f"Для вызова нужно минимум {stake_amount} осведомителей.",
                DuelWagerStatus.ACTIVE_DUEL_EXISTS:
                    "В этом чате уже идёт ставочная дуэль. Дождитесь её завершения.",
                DuelWagerStatus.DISABLED:
                    "Сначала владелец должен включить Spy Clicker в этом чате.",
            }.get(wager.status, "Не удалось зарезервировать ставку.")
            await update.message.reply_text(failure)
            return
        duel_data.update(_duel_data_from_wager(wager))
        # Callbacks must wait until the challenge and its timeout are ready.
        duel_data["status"] = "preparing"
        challenge_message = await update.message.reply_text(
            _challenge_text(duel_data, service.settings.duel_accept_seconds),
            reply_markup=_challenge_keyboard(duel_id),
        )
        wager = await service.attach_duel_message(duel_id, challenge_message.message_id)
        if duels.get(duel_id) is not duel_data or wager.status is not DuelWagerStatus.PENDING:
            return
        _schedule_wager_timeout(context, wager, duel_data)
        duel_data["status"] = "pending"
        published = True
        logger.info(
            "duel: challenge created chat=%s challenger=%s opponent=%s",
            update.effective_chat.id,
            challenger_data["id"],
            opponent_data["id"],
        )
    finally:
        duel_data.pop("task", None)
        if not published:
            try:
                if wager_attempted:
                    await service.cancel_duel_wager_as_master(duel_id)
            finally:
                if duels.get(duel_id) is duel_data:
                    duels.pop(duel_id)
                if challenge_message is not None:
                    try:
                        await context.bot.delete_message(
                            chat_id=update.effective_chat.id,
                            message_id=challenge_message.message_id,
                        )
                    except Exception:
                        logger.exception("duel: failed to delete stale challenge %s", duel_id)


async def duel_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Cancel the active duel when requested by a participant or the bot master."""
    if (
        update.message is None
        or update.effective_user is None
        or update.effective_chat is None
    ):
        return

    duels = _duel_store(context)
    duel_data = await _active_duel(context, update.effective_chat.id)
    if duel_data is None:
        await update.message.reply_text("В этом чате нет активной дуэли.")
        return
    duel_id = duel_data["id"]
    participant_ids = {
        duel_data["players"]["challenger"]["id"],
        duel_data["players"]["opponent"]["id"],
    }
    master_id = context.bot_data["master"]
    username = getattr(update.effective_user, "username", None)
    username = username.lower() if username else None
    is_named_opponent = duel_data["players"]["opponent"][
        "id"
    ] is None and username == duel_data["players"]["opponent"].get("username")
    allowed_ids = participant_ids | {master_id}
    if update.effective_user.id not in allowed_ids and not is_named_opponent:
        await update.message.reply_text("Отменить эту дуэль могут только её участники.")
        return

    if duel_data["status"] == "preparing":
        duels.pop(duel_id)
        task = duel_data.get("task")
        if task is not None:
            task.cancel()
        await update.message.reply_text("Подготовка дуэли отменена.")
        return
    if duel_data["status"] == "judging":
        await update.message.reply_text(
            "Результат дуэли уже определён. Гейм-мастер готовит итог."
        )
        return

    service = _spy_service(context)
    if service is None:
        await update.message.reply_text("Экономика Spy Clicker недоступна.")
        return
    is_master = update.effective_user.id == master_id
    if is_master:
        result = await service.cancel_duel_wager_as_master(duel_id)
    elif duel_data["status"] == "pending":
        close_action = (
            "cancel"
            if update.effective_user.id == duel_data["players"]["challenger"]["id"]
            else "decline"
        )
        result = await service.close_pending_duel_wager(
            duel_id=duel_id,
            user_id=update.effective_user.id,
            username=update.effective_user.username,
            action=close_action,
        )
    else:
        result = await service.forfeit_duel_wager(
            duel_id,
            update.effective_user.id,
        )
    if result.status not in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}:
        await update.message.reply_text("Не удалось закрыть ставочную дуэль.")
        return
    _release_duel(context, duel_id)
    await update.message.reply_text(_settlement_text(result))


async def duel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle challenge and move buttons while enforcing participant ownership."""
    query = update.callback_query
    if query is None or update.effective_user is None:
        return

    parts = query.data.split(":")
    if len(parts) < 3:
        await query.answer("Некорректная команда дуэли.", show_alert=True)
        return

    duel_id, action = parts[1], parts[2]
    duels = _duel_store(context)
    duel_data = duels.get(duel_id)
    service = _spy_service(context)
    if service is None:
        await query.answer("Экономика Spy Clicker недоступна.", show_alert=True)
        return
    if duel_data is None:
        wager = await service.get_duel_wager(duel_id)
        if (
            wager.status is DuelWagerStatus.NOT_FOUND
            or wager.chat_id != update.effective_chat.id
            or wager.message_id != query.message.message_id
        ):
            await query.answer(
                "Эта дуэль уже завершена или потеряна после перезапуска.",
                show_alert=True,
            )
            return
        if wager.status in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}:
            await answer_callback(query, "Эта ставочная дуэль уже рассчитана.", show_alert=True)
            if getattr(query.message, "reply_markup", None):
                await edit_duel_card(context, duel_id, query)
            return
        duel_data = _restore_wager(context, wager)

    if duel_data["status"] in {"preparing", "judging"}:
        await query.answer("Гейм-мастер готовит дуэль или её итог.", show_alert=True)
        return

    challenger_id = duel_data["players"]["challenger"]["id"]
    opponent_id = duel_data["players"]["opponent"]["id"]
    user_id = update.effective_user.id
    opponent_username = duel_data["players"]["opponent"].get("username")
    callback_username_value = getattr(update.effective_user, "username", None)
    callback_username = (
        callback_username_value.lower() if callback_username_value else None
    )
    is_opponent = user_id == opponent_id or (
        opponent_id is None and callback_username == opponent_username
    )

    if action in ("accept", "decline") and not is_opponent:
        await query.answer(
            "Эта кнопка предназначена только вызванному дуэлянту.", show_alert=True
        )
        return
    if action == "cancel" and user_id != challenger_id:
        await query.answer("Отменить вызов может только его автор.", show_alert=True)
        return

    if action in {"decline", "cancel"}:
        result = await service.close_pending_duel_wager(
            duel_id=duel_id,
            user_id=user_id,
            username=callback_username_value,
            action=action,
        )
        if result.status in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}:
            await _finish_wager_callback(context, query, result)
        else:
            await query.answer("Не удалось вернуть ставку.", show_alert=True)
        return

    if action == "accept":
        if duel_data["status"] != "pending":
            await query.answer("Вызов уже принят.", show_alert=True)
            return
        result = await service.accept_duel_wager(
            duel_id=duel_id,
            user_id=user_id,
            username=callback_username_value,
            display_name=update.effective_user.full_name,
        )
        if result.status is DuelWagerStatus.INSUFFICIENT_AGENTS:
            await query.answer(
                f"Для принятия нужно {duel_data['stake_amount']} осведомителей.",
                show_alert=True,
            )
            return
        if result.status in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}:
            await _finish_wager_callback(context, query, result)
            return
        if result.status is not DuelWagerStatus.CHOOSING:
            await query.answer("Вызов уже недоступен.", show_alert=True)
            return
        duel_data = _restore_wager(context, result)
        await answer_callback(query, "Дуэль начинается.")
        await edit_duel_card(context, duel_id, query)
        return

    if action == "forfeit":
        if duel_data["status"] != "choosing":
            await query.answer("Сейчас нельзя сдаться.", show_alert=True)
            return
        if user_id not in (challenger_id, opponent_id):
            await query.answer("Наблюдатели не могут завершить дуэль.", show_alert=True)
            return
        result = await service.forfeit_duel_wager(duel_id, user_id)
        if result.status in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}:
            await _finish_wager_callback(context, query, result)
        else:
            await query.answer("Не удалось рассчитать банк.", show_alert=True)
        return

    if action != "move" or len(parts) != 4 or parts[3] not in _ACTIONS:
        await query.answer("Неизвестный ход.", show_alert=True)
        return
    if duel_data["status"] != "choosing":
        await query.answer("Сейчас нельзя выбирать ход.", show_alert=True)
        return
    if user_id not in (challenger_id, opponent_id):
        await query.answer("Наблюдатели не могут вмешиваться в дуэль.", show_alert=True)
        return

    action_key = parts[3]
    if str(user_id) in duel_data["actions"]:
        await query.answer("Твой ход уже зафиксирован.", show_alert=True)
        return

    wager_result = await service.choose_duel_move(
        duel_id=duel_id,
        user_id=user_id,
        action=action_key,
    )
    if wager_result.status is DuelWagerStatus.ALREADY_MOVED:
        await query.answer("Твой ход уже зафиксирован.", show_alert=True)
        return
    if (
        wager_result.status in {DuelWagerStatus.WON, DuelWagerStatus.REFUNDED}
        and wager_result.resolution != "moves"
    ):
        await _finish_wager_callback(context, query, wager_result)
        return
    if wager_result.status not in {
        DuelWagerStatus.CHOOSING,
        DuelWagerStatus.WON,
    }:
        await query.answer("Ход не принят.", show_alert=True)
        return
    timeout_job_name = duel_data.get("timeout_job_name")
    duel_data = _duel_data_from_wager(wager_result)
    duel_data["timeout_job_name"] = timeout_job_name
    duels[duel_id] = duel_data
    await answer_callback(query, f"Ход «{_ACTIONS[action_key][0]}» принят.")

    if wager_result.status is DuelWagerStatus.CHOOSING:
        await edit_duel_card(context, duel_id, query)
        return

    duel_data["status"] = "judging"
    try:
        await asyncio.wait_for(
            query.edit_message_text(_round_text(duel_data) + "\n\nГейм-мастер выносит вердикт..."),
            timeout=5,
        )
    except Exception:
        logger.exception("duel: failed to announce judgement %s", duel_id)
    winner_key = (
        "challenger" if wager_result.winner_user_id == challenger_id else "opponent"
    )
    _cancel_duel_timeout(context, duel_data)
    _schedule_duel_task(
        update,
        context,
        duel_data,
        _publish_duel_verdict(update, context, duel_data, winner_key),
    )


async def _publish_duel_verdict(update, context, duel_data: dict, winner_key) -> None:
    duels = _duel_store(context)
    duel_id = duel_data["id"]
    challenger_id = duel_data["players"]["challenger"]["id"]
    opponent_id = duel_data["players"]["opponent"]["id"]
    try:
        judgement = await _narrate_wagered_duel(duel_data, winner_key)
        if duels.get(duel_id) is not duel_data or duel_data["status"] != "judging":
            return
        winner = duel_data["players"][winner_key]
        challenger_action = _ACTIONS[duel_data["actions"][str(challenger_id)]][0]
        opponent_action = _ACTIONS[duel_data["actions"][str(opponent_id)]][0]
        verdict = (
            f"{duel_data['scenario']['title']}\n\n"
            f"{duel_data['players']['challenger']['name']}: {challenger_action}\n"
            f"{duel_data['players']['opponent']['name']}: {opponent_action}\n\n"
            f"{judgement['narration']}\n\n"
            f"Победитель: {winner['name']}\n"
            f"Вердикт гейм-мастера: {judgement['reason']}"
            f"\nБанк: {_agent_amount_text(duel_data['agent_type'], duel_data['stake_amount'] * 2)}."
        )
        await edit_duel_card(context, duel_id, update.callback_query, verdict=verdict)
        logger.info(
            "duel: completed chat=%s winner=%s challenger=%s opponent=%s",
            update.effective_chat.id,
            winner["id"],
            challenger_id,
            opponent_id,
        )
    except Exception:
        logger.exception("duel: failed to publish verdict duel=%s", duel_id)
    finally:
        duel_data.pop("task", None)
        if duels.get(duel_id) is duel_data:
            duels.pop(duel_id)
