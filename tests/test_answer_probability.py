import pytest

import utils


@pytest.mark.parametrize(
    ("mode", "value", "expected"),
    [
        ("chaos", 0, False),
        ("chaos", 0.001, True),
        ("soft", 0.5, False),
        ("soft", 0.501, True),
        ("medium", 0.749, False),
        ("medium", 0.75, True),
        ("rare", 0.949, False),
        ("rare", 0.95, True),
    ],
)
def test_probability_thresholds_are_unchanged(monkeypatch, mode, value, expected):
    monkeypatch.setattr(utils.random, "random", lambda: value)
    assert utils.answer_probability(mode) is expected


def test_unknown_mode_is_invalid():
    with pytest.raises(ValueError, match="spam_mode"):
        utils.answer_probability("unknown")


def test_all_configured_rules_preserve_boolean_selection(monkeypatch):
    import triggers

    monkeypatch.setattr(utils.random, "random", lambda: 0.99)
    rules = triggers.speaking
    assert rules
    for key, rule in rules.items():
        monkeypatch.setattr(triggers, "speaking", {key: rule})
        for word in rule["triggers"]:
            text, should_send = triggers.ifs(word)
            assert text in rule["answers"]
            assert should_send is (
                not any(exclusion in word for exclusion in rule["exclude_words"])
            )


def test_legacy_exclude_uids_force_reply_unless_words_are_excluded(monkeypatch):
    import triggers

    rule = dict(
        triggers=["слово"],
        answers=["ответ"],
        prob=-1,
        exclude_uids=[11],
        exclude_words=["пропуск"],
        exact=False,
    )
    monkeypatch.setattr(triggers, "speaking", {"test": rule})
    monkeypatch.setattr(utils.random, "random", lambda: 0)
    assert triggers.ifs("слово", 11) == ("ответ", True)
    assert triggers.ifs("слово", 12) == ("ответ", False)
    assert triggers.ifs("слово пропуск", 11) == ("ответ", False)
    assert triggers.ifs("мимо", 11) == ("", False)


@pytest.mark.parametrize(
    "sides",
    ["0", "1", "1000001", "10000000000000000000", "9" * 5000],
    ids=["zero", "one", "over", "overflow", "integer-limit"],
)
def test_custom_dice_rejects_out_of_range_without_drawing(monkeypatch, sides):
    monkeypatch.setattr(
        utils.random, "randint", lambda *_: pytest.fail("unexpected draw")
    )
    assert "от 2 до 1000000" in utils.roll_custom_dice(f"кубик {sides}")


def test_custom_dice_limits_and_native_dice(monkeypatch):
    monkeypatch.setattr(utils.random, "randint", lambda start, end: end)
    assert utils.roll_custom_dice("кубик 2").endswith("Выпало 2")
    assert utils.roll_custom_dice("Кубик 1000000?").endswith("Выпало 1000000")
    assert utils.roll_custom_dice("кубик 06") == "default"
