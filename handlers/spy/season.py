"""Group broadcasts never render personal clues. DM and Mini App share a single file."""
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden, RetryAfter

from config import logger
from spy_game.webapp_auth import chat_handle
from spy_game.telegram_messages import answer_callback, edit_retry_delay, retry_edit
from .context import _service
from .formatting import LEGACY_MARKS, _display_name
from .transport import _send_temporary_rich

ROLES = {"signal": "Ловить сигнал", "noise": "Снять помехи"}
VOTES = {"rescue": "Вывести группу", "listen": "Оставить канал открытым"}
TABS = {"current": "Сезон 2", "archive": "Итоги S1", "career": "Карьера"}
ERRORS = {
    "stale": "Эта неделя завершена. Откройте /spy.",
    "disabled": "Выберите доступный игровой чат через /spy.",
    "taken": "Эту роль уже заняли. Выберите другую.",
    "already_joined": "Вы уже помогаете сети. Нужен другой связной.",
    "locked": "Дождитесь второй улики или завершите дело перед голосованием.",
    "already_answered": "Ваша версия уже принята.",
    "already_voted": "Голос уже принят.",
}


def button(label, data=None, *, url=None, primary=False):
    return InlineKeyboardButton(
        label, callback_data=data, url=url, api_kwargs={"style": "primary"} if primary else None
    )


def app_link(context, target):
    server = context.bot_data.get("spy_webapp")
    base = getattr(getattr(server, "settings", None), "launch_url", None)
    if not base or not server.settings.enabled:
        return None
    parts = urlsplit(base)
    query = dict(parse_qsl(parts.query), startapp=target)
    return urlunsplit(parts._replace(query=urlencode(query)))


def _personal_links(context, week):
    rows = []
    link = app_link(context, f"s2_w{week}")
    if link:
        rows.append([button("Открыть дело ↗", url=link, primary=True)])
    if username := getattr(context.bot, "username", None):
        rows.append(
            [button("Дело в личных сообщениях", url=f"https://t.me/{username}?start=spycase")]
        )
    return rows


def public_card(context, data):
    week = data["week"]
    lines, rows = [], []
    if week == 7:
        lines.extend(["📻 ВТОРОЙ КАНАЛ · ФИНАЛ", data["epilogue"]])
    else:
        lines.extend([f"📡 ВТОРОЙ КАНАЛ · {week}/6 · {data['title']}", data["brief"]])
        if data["unlocked"]:
            lines.append(data["scene"] or "Центр прислал резервную расшифровку.")
            lines.append("Обе улики доступны. Каждый отвечает сам.")
        else:
            lines.append(f"Радиомост · {sum(data['roles'].values())}/2. Нужны два разных связных.")
            lines.extend("✓ " + label for key, label in ROLES.items() if data["roles"][key])
            lines.append("Резервная расшифровка придёт во вторник в 00:00 МСК.")
            rows.append(
                [
                    button(label, f"spy:s2:{week}_{key}", primary=True)
                    for key, label in ROLES.items()
                    if not data["roles"][key]
                ]
            )
        lines.extend(
            [
                "Верный ответ даёт 5 очков. Попытка одна.",
                f"📋 Контракт +4 · {data['contract']}",
                f"Ответили {data['completed']} · до {data['deadline']:%d.%m %H:%M} МСК",
            ]
        )
        rows.extend(_personal_links(context, week))
    if podium := data.get("podium"):
        lines.append("\n🏆 Итоги S2")
        lines.extend(f"{place}. {name}" for place, name in podium[:12])
        if len(podium) > 12:
            lines.append("Все призёры — в рейтинге.")
    rows.append([button("Рейтинг", "spy:s2:current"), button("Мой вклад", "spy:s2:mine")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _publish(bot, chat, message, text, keyboard):
    kwargs = dict(chat_id=chat, text=text, reply_markup=keyboard)
    if message:
        try:
            await bot.edit_message_text(message_id=message, **kwargs)
        except BadRequest as error:
            if "message is not modified" not in str(error).lower():
                raise
        return message
    result = await bot.send_message(disable_notification=True, **kwargs)
    return result.message_id


async def publish_week(context):
    service = _service(context).season
    for chat, data, prev in await service.announcements():
        week = data["week"]
        text, keyboard = public_card(context, data)
        if prev and prev["published_text"] == text:
            continue
        if not await service.claim_post(chat, week, prev):
            continue
        message = prev and prev["message_id"]
        try:
            if note := data.get("announcement"):
                sent = await context.bot.send_message(
                    chat_id=chat, text=note, disable_notification=True
                )
                prev = await service.save_announcement(chat, sent.message_id)
                if not await service.claim_post(chat, week, prev):
                    continue
            try:
                message = await _publish(context.bot, chat, message, text, keyboard)
            except BadRequest:
                plain = InlineKeyboardMarkup(
                    [
                        [button(b.text, b.callback_data, url=b.url) for b in row]
                        for row in keyboard.inline_keyboard
                    ]
                )
                message = await _publish(context.bot, chat, message, text, plain)
            await service.save_post(chat, week, message, text)
        except (BadRequest, Forbidden, RetryAfter) as error:
            delay = None
            if message:
                # A refused edit is refused again; back off instead of the 2-minute lease.
                delay = (
                    edit_retry_delay(error)
                    if isinstance(error, RetryAfter)
                    else timedelta(hours=1)
                )
            await service.post_rejected(chat, week, delay)
            logger.warning(
                "spy_game: weekly publication rejected week=%s error=%s", week, type(error).__name__
            )
        except Exception as error:
            logger.warning(
                "spy_game: weekly publication week=%s error=%s", week, type(error).__name__
            )


async def send_board(update, context, data, tab):
    private = update.effective_chat.type == "private"
    entries = [e for e in data["boards"][tab] if e["rank"] <= 10 or private]
    heading = "🏆 " + TABS[tab]
    if tab == "current":
        basis = "Пять лучших недель из шести · до 200 очков"
        if data["status"] == "scheduled":
            basis = f"Старт {datetime.fromisoformat(data['start_at']):%d.%m %H:%M} МСК"
    else:
        basis = "Служба · репутация · Tier 3+ · всего агентов"
    lines = []
    for r in entries:
        values = (
            f"{r['score']} очк."
            if tab == "current"
            else f"{r['agency_level']} · {r['reputation']} · {r['rare_agents']} · {r['total_agents']}"
        )
        medal = (tab == "archive" or (tab == "current" and data["status"] == "closed")) and r[
            "rank"
        ] <= 3
        mark = ("🥇", "🥈", "🥉")[r["rank"] - 1] if medal else str(r["rank"]) + "."
        badge = LEGACY_MARKS.get(r.get("legacy"))
        suffix = f"  {badge}" if badge and tab != "archive" else ""
        lines.append(f"{mark} {r['name']}{suffix}  ·  {values}")
    if not lines:
        lines.append("Пока нет участников.")
    if len(lines) > 35:
        lines = lines[:35] + ["Все места — в оперативном центре."]
    visible = max(3, sum(e["rank"] <= 3 for e in entries))
    blocks = [
        {"type": "paragraph", "text": heading},
        {"type": "paragraph", "text": basis},
        {"type": "paragraph", "text": "\n".join(lines[:visible])},
    ]
    if len(lines) > visible:
        blocks.append(
            {
                "type": "details",
                "summary": "Остальные места",
                "blocks": [{"type": "paragraph", "text": "\n".join(lines[visible:])}],
            }
        )
    own = (
        button("Мой вклад", "spy:s2:mine")
        if tab == "current"
        else button("Моё место", f"spy:s2:my_{tab}")
    )
    keyboard = InlineKeyboardMarkup(
        [
            [button(label, f"spy:s2:{key}", primary=key == tab) for key, label in TABS.items()],
            [own, button("Дело недели", "spy:s2:case")],
        ]
    )
    await _send_temporary_rich(
        context,
        update.effective_chat,
        blocks,
        fallback_text="\n".join([heading, basis, *lines]),
        reply_markup=keyboard,
    )


def _case_text(data, handle, selected=None):
    case = data["case"]
    week = case["week"]

    def key(label, action, choice, primary=False):
        return button(label, f"spy:sc:{week}_{handle}_{action}_{choice}", primary=primary)

    lines = [
        f"📡 {case['title']} · {week}/6",
        case["brief"],
        "",
        f"Ваша улика · {case['clue']}",
        "Улика сети · " + (case["network_clue"] or "ожидается к 00:00 МСК вторника"),
        "",
    ]
    lines.extend(f"{o['name']} — {o['detail']}" for o in case["options"])
    rows = []
    if case["explanation"]:
        lines += [
            "",
            ("✅ +5 очков" if case["correct"] else "Дело закрыто · 0 очков"),
            case["explanation"],
        ]
        if week == 6 and case["answer"] and data["status"] == "active":
            if case["vote"]:
                lines.append("Ваш выбор · " + VOTES[case["vote"]])
            else:
                lines.append("Решите судьбу связных. Голос изменить нельзя.")
                rows.extend([[key(label, "vote", k)] for k, label in VOTES.items()])
    elif case["network_clue"]:
        option = next((o for o in case["options"] if o["id"] == selected), None)
        if option:
            lines += ["", "После подтверждения версию изменить нельзя."]
            rows.append([key("Подтвердить · " + option["name"], "answer", selected, True)])
            rows.append([key("Изменить выбор", "open", "file")])
        else:
            rows.extend([[key(o["name"], "pick", o["id"])] for o in case["options"]])
    else:
        if not case["my_role"]:
            rows.extend(
                [
                    [key(label, "role", role)]
                    for role, label in ROLES.items()
                    if not case["roles"][role]
                ]
            )
        rows.append([key("Проверить связь", "open", "file")])
    lines.extend(["", f"Сезон · {data['score']}/200"])
    if data["epilogue"]:
        lines.append(data["epilogue"])
    return "\n".join(lines), InlineKeyboardMarkup(rows) if rows else None


async def open_case(update, context, *, handle=None, selected=None, selected_week=None, edit=False):
    user, chat = update.effective_user, update.effective_chat
    if chat.type != "private":
        return
    service = _service(context)
    chats = await service.member_chats(user.id)
    options = {chat_handle(context.bot.token, user.id, c.chat_id): c for c in chats}
    if not options or (handle and handle not in options):
        await context.bot.send_message(chat.id, "Вызовите /spy в доступном игровом чате.")
        return
    if not handle and len(options) > 1:
        keyboard = InlineKeyboardMarkup(
            [
                [button(c.title or f"Чат {i}", f"spy:sc:0_{key}_open_file")]
                for i, (key, c) in enumerate(options.items(), 1)
            ]
        )
        await context.bot.send_message(chat.id, "Выберите сеть для дела.", reply_markup=keyboard)
        return
    handle = handle or next(iter(options))
    await service.get_profile(
        user_id=user.id, username=user.username, display_name=_display_name(user)
    )
    data = await service.season.view(user.id, options[handle].chat_id)
    if not data or not data["case"]:
        await context.bot.send_message(chat.id, "Новое дело пока недоступно.")
        return
    text, keyboard = _case_text(data, handle, selected if selected_week == data["week"] else None)
    if edit:
        try:
            await retry_edit(update.callback_query.edit_message_text, text, reply_markup=keyboard)
            return
        except BadRequest as error:
            if "message is not modified" in str(error).lower():
                return
    await context.bot.send_message(chat.id, text, reply_markup=keyboard)


async def start_case(update, context):
    if context.args == ["spycase"] and update.effective_chat.type == "private":
        await open_case(update, context)


async def handle_private(update, context, category, value):
    query, user = update.callback_query, update.effective_user
    if update.effective_chat.type != "private":
        await answer_callback(query, "Откройте личное дело.", show_alert=True)
        return
    week, handle, action, choice = value.split("_", 3)
    service = _service(context)
    chat = next(
        (
            c.chat_id
            for c in await service.member_chats(user.id)
            if chat_handle(context.bot.token, user.id, c.chat_id) == handle
        ),
        None,
    )
    if chat is None:
        await answer_callback(query, ERRORS["disabled"], show_alert=True)
        return
    if action in ("answer", "role", "vote"):
        status = await service.season.action(
            user_id=user.id,
            chat_id=chat,
            username=user.username,
            display_name=_display_name(user),
            week=int(week),
            action=action,
            choice=choice,
        )
        if status != "ok":
            await answer_callback(query, ERRORS.get(status, "Недоступно."), show_alert=True)
            return
    await answer_callback(query)
    await open_case(
        update,
        context,
        handle=handle,
        selected=choice if action == "pick" else None,
        selected_week=int(week),
        edit=True,
    )


async def handle_season(update, context, category, value, *, data=None):
    query, user, chat = update.callback_query, update.effective_user, update.effective_chat
    service = _service(context)
    group = chat.type in ("group", "supergroup")
    if not service.settings.enabled or (group and not service.chat_is_available(chat.id)):
        await answer_callback(query, ERRORS["disabled"], show_alert=True)
        return
    if group and value[1:2] == "_" and value[:1] in "123456" and value[2:] in ROLES:
        await service.touch_member_now(chat.id, user.id, title=chat.title)
        result = await service.season.action(
            user_id=user.id,
            chat_id=chat.id,
            username=user.username,
            display_name=_display_name(user),
            week=int(value[0]),
            action="role",
            choice=value[2:],
        )
        await answer_callback(
            query,
            "Связь установлена." if result == "ok" else ERRORS.get(result, "Недоступно."),
            show_alert=result != "ok",
        )
        return
    data = data or await service.season.view(user.id)
    if not data:
        await answer_callback(query, "Сезон 2 пока не открыт.", show_alert=True)
        return
    if value in ("my_archive", "my_career"):
        tab = value[3:]
        row = next((entry for entry in data["boards"][tab] if entry["mine"]), None)
        if row:
            result = (
                f"{TABS[tab]} · место {row['rank']}\n"
                f"Служба {row['agency_level']} · репутация {row['reputation']}\n"
                f"Агентов Tier 3+ {row['rare_agents']} · всего {row['total_agents']}"
            )
        else:
            result = (
                "Вы не участвовали в первом сезоне."
                if tab == "archive"
                else "Создайте досье через /spy."
            )
        await answer_callback(query, result, show_alert=True)
        return
    if value == "mine":
        rank = data["rank"] or "—"
        totals = {}
        for item in data["progress"]:
            group = item["group"]
            totals[group] = totals.get(group, 0) + item["count"] * item["points"]
        contract = data["contract"]
        lines = [
            f"Место {rank} · {data['score']}/200 · нед. {data['week']} · {data['weeks'][data['week']-1]}/40",
            f"Развитие {totals['development']}/14 · События {totals['events']}/12",
            f"Расследования {totals['investigations']}/10 · Контракт {totals['contract']}/4",
            f"«{contract['title']}» · {contract['count']}/{contract['limit']}",
            contract["description"],
        ]
        await answer_callback(query, "\n".join(lines), show_alert=True)
        return
    await answer_callback(query)
    if value in TABS:
        await send_board(update, context, data, value)
    elif value == "case":
        if group:
            rows = _personal_links(context, data["week"])
            await _send_temporary_rich(
                context,
                chat,
                [{"type": "paragraph", "text": "📡 Дело недели"}],
                fallback_text="📡 Дело недели",
                reply_markup=InlineKeyboardMarkup(rows) if rows else None,
            )
        else:
            await open_case(update, context)
