"""Russian plural forms and spacing in the timedelta formatter."""

from datetime import timedelta

import pytest

import utils


@pytest.mark.parametrize(
    ("td", "expected"),
    [
        (timedelta(days=4912), "4912 дней"),
        (timedelta(days=111), "111 дней"),
        (timedelta(days=21), "21 день"),
        (timedelta(days=2, hours=3, minutes=11), "2 дня 3 часа 11 минут"),
        (timedelta(minutes=1), "1 минута"),
        (timedelta(hours=22, seconds=5), "22 часа 5 секунд"),
        (timedelta(0), ""),
    ],
)
def test_td_convert_declines_units_and_joins_with_single_spaces(td, expected):
    assert utils.td_convert(td) == expected
