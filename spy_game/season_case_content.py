"""Second Channel. Derive solutions from the same facts the player sees."""

from dataclasses import dataclass

VERSION = 1


@dataclass(frozen=True)
class Chapter:
    title: str
    brief: str
    scene: str
    reveal: str
    variants: tuple[dict, ...]


def _puzzle(clue, network_clue, names, facts):
    """Each clue excludes one option. Neither can solve the case alone."""
    options = []
    excluded = [[], []]
    matches = []
    for (key, name), (detail, personal, network) in zip(names, facts, strict=True):
        options.append(dict(id=key, name=name, detail=detail))
        if not personal:
            excluded[0].append(name)
        if not network:
            excluded[1].append(name)
        if personal and network:
            matches.append((key, name))
    if len(options) != 3 or len(matches) != 1 or any(len(group) != 1 for group in excluded):
        raise ValueError(f"Ambiguous case or redundant clue: {clue}")
    solution, name = matches[0]
    return dict(
        clue=clue,
        network_clue=network_clue,
        options=options,
        solution=solution,
        explanation=(
            f"Личная запись исключает вариант «{excluded[0][0]}». "
            f"Расшифровка исключает вариант «{excluded[1][0]}». "
            f"Обеим уликам соответствует «{name}»."
        ),
    )


def _train(bank, colour, stations):
    banks = {"east": "Восточный", "west": "Западный"}
    colours = {"blue": "синий", "amber": "янтарный", "green": "зелёный"}
    location = "на западном" if bank == "west" else "на восточном"
    puzzle = _puzzle(
        f"Курьер остался {location} берегу. Реку он не пересекал.",
        f"На билете пометка связного — {colours[colour]} маяк.",
        (("port", "Порт"), ("museum", "Музей"), ("station", "Вокзал")),
        (
            (f"{banks[side]} берег · {colours[light]} маяк", side == bank, light == colour)
            for side, light in stations
        ),
    )
    for option, (side, light) in zip(puzzle["options"], stations, strict=True):
        option.update(bank=side, light=light)
    return puzzle


def _calls(first, middle, last, orders):
    return _puzzle(
        f"Позывной «{first}» прозвучал раньше, чем «{middle}».",
        f"Позывной «{last}» прозвучал позже, чем «{middle}».",
        (("red", "Красная лента"), ("grey", "Серая лента"), ("blue", "Синяя лента")),
        (
            (
                " → ".join(calls),
                calls.index(first) < calls.index(middle),
                calls.index(last) > calls.index(middle),
            )
            for calls in orders
        ),
    )


def _badge(start, end, door, entries):
    return _puzzle(
        f"Чужой пропуск использовали во время пересменки, с {start} до {end}.",
        f"Сработал датчик двери «{door}».",
        (("a12", "А-12"), ("b07", "Б-07"), ("p39", "П-39")),
        ((f"{at} · {place}", start <= at < end, place == door) for at, place in entries),
    )


def _witness(place, vehicle, statements):
    return _puzzle(
        f"Камера зафиксировала место встречи — {place}.",
        f"На записи слышно, как связной называет свой транспорт — {vehicle}.",
        (("owl", "Сова"), ("rook", "Грач"), ("kite", "Коршун")),
        (
            (f"{location} · {car}", location != place, car != vehicle)
            for location, car in statements
        ),
    )


def _route(relay, patrol, routes):
    return _puzzle(
        f"Действующий ретранслятор на карте обозначен точкой «{relay}».",
        f"В точке «{patrol}» началась облава. Обойдите её.",
        (("north", "Северный"), ("west", "Западный"), ("east", "Восточный")),
        ((" → ".join(path), relay in path, patrol not in path) for path in routes),
    )


def _order(at, line, messages):
    return _puzzle(
        f"Центр отправил приказ в {at}. Часы у всех приёмников синхронизированы.",
        f"Подлинник шёл по линии «{line}».",
        (("m17", "Приказ 17"), ("m28", "Приказ 28"), ("m46", "Приказ 46")),
        ((f"{stamp} · {channel}", stamp == at, channel == line) for stamp, channel in messages),
    )


CHAPTERS = {
    1: Chapter(
        "Ночной поезд",
        "Курьер оставил билет без названия станции. Где он сошёл с поезда?",
        "Сквозь треск пробился стук колёс. На другом конце провода кто-то компостирует билет.",
        "Копия приказа пришла из поезда. У курьера нашли плёнку с тремя звонками.",
        (
            _train("west", "blue", (("east", "blue"), ("west", "amber"), ("west", "blue"))),
            _train("east", "amber", (("east", "amber"), ("east", "blue"), ("west", "amber"))),
            _train("west", "green", (("west", "blue"), ("west", "green"), ("east", "green"))),
        ),
    ),
    2: Chapter(
        "Лишняя минута",
        "На трёх лентах одни и те же звонки, но в разном порядке. Выберите подлинную запись.",
        "Обе катушки запустились одновременно. Третий звонок зазвучал дважды.",
        "Дубликат приказа всегда опаздывает на минуту. Его источник спрятан в архиве.",
        (
            _calls(
                "Рубеж",
                "Мост",
                "Центр",
                (
                    ("Рубеж", "Мост", "Центр"),
                    ("Рубеж", "Центр", "Мост"),
                    ("Мост", "Рубеж", "Центр"),
                ),
            ),
            _calls(
                "Мост",
                "Центр",
                "Рубеж",
                (
                    ("Центр", "Мост", "Рубеж"),
                    ("Мост", "Центр", "Рубеж"),
                    ("Мост", "Рубеж", "Центр"),
                ),
            ),
            _calls(
                "Центр",
                "Рубеж",
                "Мост",
                (
                    ("Центр", "Мост", "Рубеж"),
                    ("Рубеж", "Центр", "Мост"),
                    ("Центр", "Рубеж", "Мост"),
                ),
            ),
        ),
    ),
    3: Chapter(
        "Чужой пропуск",
        "Охранник заметил в архиве постороннего. По какому пропуску тот вошёл?",
        "Замок щёлкнул дважды. Кто-то вернул пропуск в ящик дежурного.",
        "В архив вошли по настоящему пропуску. Охранник оставил нам показания свидетелей.",
        (
            _badge(
                "22:00", "22:15", "Зал", (("22:05", "Склад"), ("21:59", "Зал"), ("22:14", "Зал"))
            ),
            _badge(
                "08:30", "08:40", "Пост", (("08:41", "Пост"), ("08:38", "Пост"), ("08:34", "Зал"))
            ),
            _badge(
                "16:10",
                "16:20",
                "Склад",
                (("16:12", "Склад"), ("16:11", "Пост"), ("16:23", "Склад")),
            ),
        ),
    ),
    4: Chapter(
        "Немой свидетель",
        "Свидетели назвали место встречи и транспорт связного. Кто ошибся сразу в обоих фактах?",
        "Вместо голоса в эфире слышен шорох листов. На полях кто-то рисует схему Секции 7.",
        "Этот свидетель сам подменил голос на записи и выдал расположение передатчика.",
        (
            _witness(
                "Причал", "такси", (("Рынок", "трамвай"), ("Причал", "автобус"), ("Рынок", "такси"))
            ),
            _witness(
                "Сквер", "трамвай", (("Сквер", "такси"), ("Рынок", "трамвай"), ("Причал", "такси"))
            ),
            _witness(
                "Рынок",
                "автобус",
                (("Причал", "автобус"), ("Сквер", "такси"), ("Рынок", "трамвай")),
            ),
        ),
    ),
    5: Chapter(
        "Линия возврата",
        "Нужно пройти через действующий ретранслятор и не попасть в облаву. Выберите маршрут.",
        "За помехами слышен короткий вызов. Связной повторяет номер заброшенной секции.",
        "Из Секции 7 подали сигнал бедствия. Центр отправил приказ, а в эфире появились три.",
        (
            _route("Маяк", "Мост", (("Маяк", "Мост"), ("Пирс", "Маяк"), ("Рынок", "Пирс"))),
            _route("Пирс", "Рынок", (("Пирс", "Мост"), ("Маяк", "Мост"), ("Пирс", "Рынок"))),
            _route("Мост", "Пирс", (("Рынок", "Маяк"), ("Мост", "Пирс"), ("Рынок", "Мост"))),
        ),
    ),
    6: Chapter(
        "Второй канал",
        "Из Секции 7 зовут на помощь. Оригинал приходит сразу, копия опаздывает на минуту. "
        "Проверьте время и линию передачи, чтобы найти подлинный приказ.",
        "Обе частоты совпали. Впервые за шесть недель вы услышали всех связных одновременно.",
        "Второй голос принадлежит группе, которую Центр давно списал. Решите её судьбу вместе с чатом.",
        (
            _order(
                "23:17", "Янтарь", (("23:18", "Янтарь"), ("23:17", "Янтарь"), ("23:17", "Кварц"))
            ),
            _order("05:59", "Кварц", (("05:59", "Янтарь"), ("06:00", "Кварц"), ("05:59", "Кварц"))),
            _order("14:28", "Медь", (("14:28", "Медь"), ("14:28", "Кварц"), ("14:29", "Медь"))),
        ),
    ),
}
