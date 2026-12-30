import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from handlers.errors import _CALLBACK_TEXT, on_error


MARKER = "SECRET-MARKER"


def _raised(error):
    """Return the error with a real traceback, as the dispatcher would pass it."""
    try:
        raise error
    except Exception as caught:
        return caught


def _context(error=None):
    return SimpleNamespace(error=_raised(error or RuntimeError(MARKER)))


def _records(caplog, level):
    return [record for record in caplog.records if record.levelno == level]


@pytest.mark.asyncio
async def test_callback_update_is_answered_and_logged(caplog):
    query = SimpleNamespace(answer=AsyncMock())
    update = SimpleNamespace(update_id=7, callback_query=query)

    with caplog.at_level(logging.INFO):
        await on_error(update, _context())

    query.answer.assert_awaited_once_with(_CALLBACK_TEXT, show_alert=True)
    assert _CALLBACK_TEXT == "Что-то пошло не так. Попробуйте ещё раз."
    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    assert "type=RuntimeError" in errors[0].getMessage()
    assert "update_id=7" in errors[0].getMessage()
    assert errors[0].exc_info[0] is RuntimeError
    assert not _records(caplog, logging.WARNING)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "update",
    [None, SimpleNamespace(update_id=8, callback_query=None), SimpleNamespace(update_id=9)],
    ids=["job", "no-callback", "no-attribute"],
)
async def test_update_without_callback_is_only_logged(update, caplog):
    with caplog.at_level(logging.INFO):
        await on_error(update, _context())

    errors = _records(caplog, logging.ERROR)
    assert len(errors) == 1
    assert "type=RuntimeError" in errors[0].getMessage()
    assert not _records(caplog, logging.WARNING)


@pytest.mark.asyncio
async def test_failed_callback_answer_is_swallowed(caplog):
    query = SimpleNamespace(answer=AsyncMock(side_effect=RuntimeError(MARKER)))
    update = SimpleNamespace(update_id=10, callback_query=query)

    with caplog.at_level(logging.INFO):
        await on_error(update, _context(ValueError(MARKER)))

    query.answer.assert_awaited_once()
    assert len(_records(caplog, logging.ERROR)) == 1
    warnings = _records(caplog, logging.WARNING)
    assert len(warnings) == 1
    assert "callback answer failed error=RuntimeError" in warnings[0].getMessage()
    assert warnings[0].exc_info is None


@pytest.mark.asyncio
async def test_exception_text_stays_out_of_log_messages(caplog):
    query = SimpleNamespace(answer=AsyncMock(side_effect=RuntimeError(MARKER)))
    update = SimpleNamespace(update_id=11, callback_query=query)

    with caplog.at_level(logging.INFO):
        await on_error(update, _context(RuntimeError(MARKER)))

    assert len(caplog.records) == 2
    for record in caplog.records:
        assert MARKER not in record.getMessage()
