import asyncio

import pytest

import horoscope


@pytest.fixture(autouse=True)
def reset_horoscope_cache(monkeypatch):
    monkeypatch.setattr(horoscope, "_mail_cache_date", None)
    monkeypatch.setattr(horoscope, "_mail_cache", {})


@pytest.mark.asyncio
async def test_mail_pages_limit_concurrency_and_cache_results(monkeypatch):
    active_requests = 0
    max_active_requests = 0
    fetched_signs = []

    async def fetch(sign):
        nonlocal active_requests, max_active_requests

        fetched_signs.append(sign)
        active_requests += 1
        max_active_requests = max(max_active_requests, active_requests)
        await asyncio.sleep(0.01)
        active_requests -= 1
        return horoscope.HoroscopePage(f"{sign} full", f"{sign} first")

    monkeypatch.setattr(horoscope, "_fetch_mail_page", fetch)

    first_result = await horoscope._get_mail_pages(horoscope.horo_list)
    second_result = await horoscope._get_mail_pages(horoscope.horo_list)

    assert set(first_result) == set(horoscope.horo_list)
    assert second_result == first_result
    assert sorted(fetched_signs) == sorted(horoscope.horo_list)
    assert max_active_requests == horoscope._HTTP_CONCURRENCY


@pytest.mark.asyncio
async def test_failed_mail_page_is_not_cached(monkeypatch):
    attempts = 0

    async def fetch(sign):
        nonlocal attempts

        attempts += 1
        if attempts == 1:
            raise asyncio.TimeoutError
        return horoscope.HoroscopePage("full", "first")

    monkeypatch.setattr(horoscope, "_fetch_mail_page", fetch)

    assert await horoscope.get_horoscope("aries") == (
        "Не удалось загрузить гороскоп. Попробуйте позже."
    )
    assert await horoscope.get_horoscope("aries") == "first"
    assert attempts == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("html,expected", [
    ("<p> </p><p>Первый <b>знак</b></p><p>Второй</p>", "Первый знак"),
    ("<body></body>", ""),
])
async def test_html_parser_works_with_declared_dependencies(monkeypatch, html, expected):
    from unittest.mock import Mock, AsyncMock

    session = Mock()
    session.get.return_value.__aenter__ = AsyncMock(
        return_value=Mock(text=AsyncMock(return_value=html))
    )
    session.get.return_value.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(horoscope, "_get_http_client", lambda: session)
    assert (await horoscope._fetch_page("local")).first_paragraph == expected


@pytest.mark.asyncio
async def test_empty_mail_pages_are_retried_and_do_not_trigger_paid_generation(monkeypatch, tmp_path):
    from unittest.mock import AsyncMock
    from handlers import ai, godnoscope
    from test_ai_background import request

    monkeypatch.chdir(tmp_path)
    fetch = AsyncMock(return_value=horoscope.HoroscopePage("", ""))
    monkeypatch.setattr(horoscope, "_fetch_mail_page", fetch)
    monkeypatch.setattr(ai, "ensure_master_in_chat_for_ai", AsyncMock(return_value=True))
    monkeypatch.setattr(ai, "_send_placeholder", AsyncMock(return_value=None))
    monkeypatch.setattr(ai, "_generate_text", AsyncMock())
    for handler in (godnoscope.get_horoscope, ai.ai_horoscope):
        update, context = request()
        await handler(update, context)
        await context.application.tasks[-1]
        assert "Не удалось" in context.bot.send_message.await_args.kwargs["text"]
    assert fetch.await_count == 2 * len(horoscope.horo_list)
    assert not horoscope._mail_cache
    ai._generate_text.assert_not_awaited()
