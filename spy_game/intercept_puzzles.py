"""Reconstruct a published shift puzzle from its versioned scenario id."""
from itertools import permutations

from .models import InterceptOption, InterceptScenario


_ORDERS = tuple(permutations(range(3)))
_SHIFTS = (
    (
        "Какой канал принял сигнал",
        (("alpha", "Альфа"), ("bravo", "Браво"), ("charlie", "Чарли")),
        23 * 60 + 30,
        "access_code",
    ),
    (
        "Где дежурил связной",
        (
            ("north", "Северный вокзал"),
            ("museum", "Старый музей"),
            ("harbor", "Речной порт"),
        ),
        18 * 60,
        "intel_file",
    ),
)


def new_signal_id(rng) -> str:
    return f"signal_v2_{rng.randint(0, len(_SHIFTS) * 90 * len(_ORDERS) - 1)}"


def _clock(minute: int) -> str:
    return f"{minute // 60 % 24:02}:{minute % 60:02}"


def signal_scenario(config_id: str) -> InterceptScenario | None:
    if not isinstance(config_id, str) or not config_id.startswith("signal_v2_"):
        return None
    raw = config_id.removeprefix("signal_v2_")
    if not raw.isdigit() or len(raw) > 4 or not raw.isascii():
        return None
    offset, order = divmod(int(raw), len(_ORDERS))
    theme, minute = divmod(offset, 90)
    if theme >= len(_SHIFTS):
        return None
    question, shifts, start, reward = _SHIFTS[theme]
    schedule = "\n".join(
        f"{name} · {_clock(start + i * 30)}–{_clock(start + i * 30 + 29)}"
        for i, (_, name) in enumerate(shifts)
    )
    return InterceptScenario(
        id=config_id,
        prompt=f"{schedule}\n\n{question} в {_clock(start + minute)}?",
        options=tuple(InterceptOption(*shifts[i]) for i in _ORDERS[order]),
        correct_option_id=shifts[minute // 30][0],
        reward_item=reward,
    )
