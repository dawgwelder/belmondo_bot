"""Synthetic model replies for each complete two-round game."""

SCENARIO_PAYLOADS = {
    "alibi": (
        {"incident": "Исчезли бутерброды.", "common_question": "Где вы были?"},
        {"questions": {"1": "Что на тарелке?", "2": "Куда делся сыр?"}},
        {"analysis": "Алиби надёжно.", "winner_id": 1, "suspect_id": 2, "nominations": []},
    ),
    "operation": (
        {"operation": "Достать микрофильм.", "round_one_task": "Как проникнуть в музей?"},
        {"twist": "Музей закрыт.", "round_two_task": "Что теперь?"},
        {"analysis": "План сработал.", "winner_id": 2, "nominations": []},
    ),
    "pitch": (
        {"item": "Плащ", "client": "Агент", "round_one_task": "Продайте плащ."},
        {"new_requirement": "Нет карманов.", "round_two_task": "Что делать?"},
        {"analysis": "Клиент счастлив.", "winner_id": 1, "nominations": []},
    ),
    "chase": (
        {
            "mission": "Перехватить дипломата.",
            "location": "Набережная",
            "transport_rule": "Все автомобили исчезли.",
            "round_one_task": "На чём вы поедете?",
        },
        {"twist": "Начался парад.", "round_two_task": "Как продолжите?"},
        {
            "analysis": "Победа получилась эффектной.",
            "winner_id": 1,
            "nominations": [{"player_id": 2, "title": "Дрифт", "reason": "Без колёс."}],
        },
    ),
    "villain_casting": (
        {
            "movie": "Последний сыр Парижа.",
            "villain_goal": "Похитить все титры.",
            "required_prop": "Зонт",
            "round_one_task": "Представьте злодея.",
        },
        {"challenges": {"1": "Спасите монолог.", "2": "Войдите в кадр."}},
        {
            "analysis": "Режиссёр сделал выбор.",
            "winner_id": 2,
            "post_credits_scene": "Зонт получает отдельный трейлер.",
            "nominations": [],
        },
    ),
    "budget_heist": (
        {
            "target": "Золотой билет",
            "location": "Музей",
            "security": "Семь турникетов",
            "budget_problem": "Всё ушло на кофе.",
            "available_tools": "Шнурок, багет и чек",
            "round_one_task": "Каков ваш план?",
        },
        {
            "complication": "Билет больше двери.",
            "round_two_task": "Как спасёте операцию?",
        },
        {
            "analysis": "Операция почти окупилась.",
            "winner_id": 1,
            "budget_result": "Осталось два франка и чек.",
            "nominations": [],
        },
    ),
    "press_conference": (
        {
            "scandal": "Финальная погоня прошла через телестудию.",
            "team_role": "Отдел специальных поручений",
            "round_one_task": "Почему это успех?",
        },
        {"questions": {"1": "Где отчёт?", "2": "Куда делась камера?"}},
        {
            "analysis": "Пресса получила больше ответов, чем ожидала.",
            "winner_id": 1,
            "exposed_id": 2,
            "headlines": ["Отчёт найден в прямом эфире"],
        },
    ),
}
