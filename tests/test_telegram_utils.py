from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from telegram.error import BadRequest, NetworkError


from telegram_utils import send_long_message


PARSE_ERROR = (
    "Can't parse entities: can't find end of the entity starting at byte offset 3361"
)


@pytest.mark.asyncio
@pytest.mark.parametrize("parse_mode", [None, "markdown"])
async def test_send_long_message_preserves_valid_text(parse_mode):
    bot = SimpleNamespace(send_message=AsyncMock())
    kwargs = dict(chat_id=42, text="\n*Сводка*\n\n", reply_to_message_id=10)

    await send_long_message(bot, **kwargs, parse_mode=parse_mode)

    if parse_mode:
        kwargs["parse_mode"] = parse_mode
    bot.send_message.assert_awaited_once_with(**kwargs)


@pytest.mark.asyncio
async def test_send_long_message_retries_invalid_markdown_as_plain_text():
    bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=[BadRequest(PARSE_ERROR), None])
    )
    kwargs = dict(chat_id=42, text="Сводка от user_name", reply_to_message_id=10)

    await send_long_message(bot, **kwargs, parse_mode="markdown")

    assert bot.send_message.await_args_list == [
        call(**kwargs, parse_mode="markdown"),
        call(**kwargs, parse_mode=None),
    ]


@pytest.mark.asyncio
async def test_send_long_message_retries_only_rejected_chunk(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("telegram_utils.asyncio.sleep", sleep)
    bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=[None, BadRequest(PARSE_ERROR), None, None])
    )

    await send_long_message(
        bot,
        42,
        "*Первая*\nuser_name\n*Третья*",
        parse_mode="markdown",
        reply_to_message_id=10,
        max_length=10,
    )

    assert bot.send_message.await_args_list == [
        call(
            chat_id=42, text="*Первая*", parse_mode="markdown", reply_to_message_id=10
        ),
        call(chat_id=42, text="user_name", parse_mode="markdown"),
        call(chat_id=42, text="user_name", parse_mode=None),
        call(chat_id=42, text="*Третья*", parse_mode="markdown"),
    ]
    assert sleep.await_args_list == [call(0.1), call(0.1)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,parse_mode",
    [
        (BadRequest("Chat not found"), "markdown"),
        (NetworkError("Connection lost"), "markdown"),
        (BadRequest(PARSE_ERROR), None),
    ],
)
async def test_send_long_message_propagates_other_errors(error, parse_mode):
    bot = SimpleNamespace(send_message=AsyncMock(side_effect=error))

    with pytest.raises(type(error)) as raised:
        await send_long_message(bot, 42, "Сводка", parse_mode=parse_mode)

    assert raised.value is error
    bot.send_message.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_long_message_propagates_failed_plain_text_retry():
    failure = BadRequest("Chat not found")
    bot = SimpleNamespace(
        send_message=AsyncMock(side_effect=[BadRequest(PARSE_ERROR), failure])
    )

    with pytest.raises(BadRequest) as raised:
        await send_long_message(bot, 42, "user_name", parse_mode="markdown")

    assert raised.value is failure
    assert bot.send_message.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 429, 500, None])
async def test_rich_http_errors_have_no_token_in_logs(status, caplog):
    import logging
    import httpx
    from telegram_utils import TelegramAPIError, send_rich_message

    marker = "SYNTHETIC_TOKEN"

    def failure(request):
        if status:
            return httpx.Response(status, json={"ok": False, "description": marker})
        try:
            raise RuntimeError(marker)
        except RuntimeError as cause:
            raise httpx.ReadError(str(request.url)) from cause

    with caplog.at_level(logging.INFO):
        with pytest.raises(TelegramAPIError) as error:
            try:
                await send_rich_message(marker, 1, [], transport=httpx.MockTransport(failure))
            except TelegramAPIError:
                logging.exception("Request rejected")
                raise
    assert error.value.rejected == (status == 400)
    assert marker not in caplog.text
    assert str(status or "ReadError") in caplog.text


@pytest.mark.asyncio
async def test_dice_and_bot_deletions_release_update_before_delay():
    from handlers.messages import delete_dice
    from processors.bots import process_bot_messages
    import const

    context = SimpleNamespace(job_queue=Mock(), bot_data={}, bot=AsyncMock())
    message = SimpleNamespace(chat_id=42, message_id=1, dice=SimpleNamespace(emoji="🎯"),
                              via_bot=SimpleNamespace(id=-1), from_user=SimpleNamespace(id=1))
    update = SimpleNamespace(message=message)
    await delete_dice(update, context)
    await process_bot_messages(update, context)
    context.bot.delete_message.assert_not_awaited()
    calls = context.job_queue.run_once.call_args_list
    assert len(calls) == 2
    for scheduled, delays in zip(calls, (const.CHOICES, const.DELAY_CHOICES)):
        assert scheduled.args[1] in delays
        context.job = SimpleNamespace(data=scheduled.kwargs["data"])
        await scheduled.args[0](context)
    assert context.bot.delete_message.await_args_list == [call(42, 1)] * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["length", "content_filter", None, "stop"])
async def test_parse_stream_requires_complete_text(reason):
    from telegram_utils import IncompleteStreamError, parse_stream

    async def stream():
        yield SimpleNamespace(choices=[])
        for text, finish in [("first", None), (" second", reason)]:
            yield SimpleNamespace(choices=[SimpleNamespace(
                delta=SimpleNamespace(content=text), finish_reason=finish
            )])

    from contextlib import aclosing
    async with aclosing(stream()) as response:
        if reason == "stop":
            assert await parse_stream(response) == "first second"
        else:
            with pytest.raises(IncompleteStreamError):
                await parse_stream(response)
