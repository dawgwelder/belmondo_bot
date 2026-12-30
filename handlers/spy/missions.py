"""Spy Clicker Telegram missions."""
from __future__ import annotations

from telegram import CallbackGame, InlineKeyboardButton, InlineKeyboardMarkup
from config import logger
from spy_game import death_mission_ui
from spy_game.telegram_messages import answer_callback, clear_stale_keyboard, retry_edit
from .context import _service
from .formatting import _display_name


async def _death_mission_callback(update, context, category, value):
    service = _service(context)
    message_id = getattr(update.callback_query.message, "message_id", None)
    async with death_mission_ui.delivery_lock(service, update.effective_chat.id, message_id):
        await _death_mission_callback_locked(update, context, category, value)


async def _death_mission_callback_locked(update, context, category, value):
    query, user, chat = (
        update.callback_query,
        update.effective_user,
        update.effective_chat,
    )
    service = _service(context)
    if query.message is None:
        await answer_callback(query, "Откройте сообщение операции в группе.", show_alert=True)
        return
    message_id = query.message.message_id
    nav = None
    revision = None
    try:
        if category == "deathmenu":
            logger.info("spy_death_funnel stage=click transport=telegram event_id=%s", value)
            result = await service.start_death_mission(
                chat_id=chat.id,
                message_id=message_id,
                user_id=user.id,
                username=user.username,
                display_name=_display_name(user),
                text_event_id=value,
            )
            if result.status == "not_found":
                await answer_callback(query, "Это сообщение другой операции.", show_alert=True)
                return
            if not result.run_id:
                await answer_callback(
                    query,
                    "Операция уже занята или недоступна.", show_alert=True
                )
                return
            run_id = result.run_id
        else:
            run_id, raw_revision, code = value.split(".")
            revision = int(raw_revision)
            if death_mission_ui.is_navigation(code):
                nav = code
            else:
                action, choice = death_mission_ui.decode(code)
                result = await service.mission_callback(
                    run_id=run_id,
                    user_id=user.id,
                    chat_id=chat.id,
                    message_id=message_id,
                    action=action,
                    revision=revision,
                    operation_id=query.id,
                    choice=choice,
                )
                if result.status == "forbidden":
                    await answer_callback(query, "Это операция другого агента.", show_alert=True)
                    return
                if result.payload.get("error"):
                    await answer_callback(
                        query,
                        death_mission_ui.ERRORS.get(
                            result.payload["error"], "Действие недоступно."
                        ),
                        show_alert=True,
                    )
                else:
                    await answer_callback(query)

        # Read the latest revision, including after an idempotent retry.
        def current(connection):
            row = service.repository.death_mission.row(connection, run_id=run_id)
            if not row or (row["user_id"], row["chat_id"], row["message_id"]) != (
                user.id,
                chat.id,
                message_id,
            ):
                return None
            from spy_game.service import moscow_now

            row = service.repository.death_mission.refresh(connection, row, moscow_now())
            return (
                service.repository.death_mission.view(connection, row).payload,
                row["event_id"],
            )

        latest = await service.database.transaction(current, immediate=True)
        if latest is None:
            await answer_callback(query, "Это операция другого агента.", show_alert=True)
            return
        payload, event_id = latest
        if nav and revision != payload["revision"]:
            await answer_callback(query, death_mission_ui.ERRORS["STALE_REVISION"], show_alert=True)
            nav = None
        elif category == "deathmenu" or nav:
            await answer_callback(query)
        if payload["status"] in death_mission_ui.TERMINAL:
            await clear_stale_keyboard(service, update, event_id)
            return
        if nav == "askextract" and not payload["mission"].get("checkpoint"):
            return
        markup = death_mission_ui.keyboard(payload, run_id, event_id, nav)
        copy = death_mission_ui.text(payload, nav)
        if getattr(query.message, "game", None) is not None:
            markup = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "Открыть HTML5", callback_game=CallbackGame()
                        )
                    ],
                    *(markup.inline_keyboard if markup else []),
                ]
            )
        await retry_edit(query.edit_message_text, text=copy, reply_markup=markup)
        if category == "deathmenu" and payload["status"] == "preview":
            logger.info("spy_death_funnel stage=display transport=telegram event_id=%s", event_id)
            try:
                await service.missions.mark_preview_seen(run_id)
            except Exception:
                logger.warning("spy_game: could not record Telegram preview event_id=%s", event_id)
    except (ValueError, TypeError):
        await answer_callback(query, "Некорректное действие операции.", show_alert=True)
    except Exception:
        logger.exception("death mission callback failed")
        await answer_callback(
            query,
            "Не удалось получить ответ. Откройте операцию повторно: состояние сохранено на сервере.",
            show_alert=True,
        )
