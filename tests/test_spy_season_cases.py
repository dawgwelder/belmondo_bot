"""Second Channel casebook, personal submissions and chat-scoped cooperation."""

import asyncio
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from spy_game import season_cases as cases, seasons
from spy_game.database import SQLiteDatabase
from spy_game.season_case_content import CHAPTERS, _puzzle
from time_utils import MOSCOW, moscow_iso

MONDAY = datetime(2026, 12, 21, tzinfo=MOSCOW)
TUESDAY = MONDAY + timedelta(days=1)
A, B = -1001, -1002


@pytest_asyncio.fixture
async def db(tmp_path):
    database = SQLiteDatabase(tmp_path / "cases.sqlite3")

    def seed(c):
        before = MONDAY - timedelta(minutes=1)
        seasons.prepare(c, MONDAY, before)
        seasons.freeze(c, before)
        stamp = moscow_iso(MONDAY)
        c.executemany(
            "INSERT INTO users(user_id, created_at, updated_at) VALUES (?,?,?)",
            ((uid, stamp, stamp) for uid in (1, 2, 3)),
        )
        c.executemany(
            "INSERT INTO chat_state(chat_id, enabled, activity_updated_at, updated_at) VALUES (?,1,?,?)",
            ((chat, stamp, stamp) for chat in (A, B)),
        )

    try:
        await database.initialize()
        await database.transaction(seed, immediate=True)
        yield database
    finally:
        await database.close()


def test_each_chapter_has_three_different_solutions_and_stable_short_callback_ids():
    assert list(CHAPTERS) == [1, 2, 3, 4, 5, 6]
    for chapter in CHAPTERS.values():
        variants = chapter.variants
        assert len(variants) == 3
        ids = {option["id"] for option in variants[0]["options"]}
        assert len(ids) == 3
        assert all(len(key.encode("ascii")) <= 7 for key in ids)
        assert {variant["solution"] for variant in variants} == ids
        assert len({(v["clue"], v["network_clue"]) for v in variants}) == 3
        for variant in variants:
            assert {option["id"] for option in variant["options"]} == ids
            solution = next(o for o in variant["options"] if o["id"] == variant["solution"])
            assert solution["name"] in variant["explanation"]
    first = CHAPTERS[1].variants[0]
    assert first["solution"] == "station"
    assert [(o["id"], o["bank"], o["light"]) for o in first["options"]] == [
        ("port", "east", "blue"),
        ("museum", "west", "amber"),
        ("station", "west", "blue"),
    ]


@pytest.mark.parametrize(
    "matches",
    [
        ((True, True), (True, True), (False, False)),  # two solutions
        ((True, True), (False, True), (False, False)),  # personal clue sufficient
        ((True, True), (True, False), (False, False)),  # transmission sufficient
        ((True, False), (False, True), (False, False)),  # no solution
    ],
)
def test_reject_ambiguous_or_redundant_clues(matches):
    with pytest.raises(ValueError):
        _puzzle(
            "record", "signal", [(key, key) for key in "abc"], [("detail", *m) for m in matches]
        )


@pytest.mark.asyncio
async def test_two_distinct_players_unlock_the_bridge_and_no_private_data_reaches_group(db):
    async def join(user, role):
        return await db.transaction(
            lambda c: cases.act(c, user, A, 1, MONDAY, MONDAY, "role", role), immediate=True
        )

    def before(c):
        dossier = cases.case_view(c, 3, A, 1, MONDAY, MONDAY)
        assert dossier["network_clue"] is dossier["answer"] is dossier["explanation"] is None
        assert "solution" not in dossier
        assert cases.act(c, 3, A, 1, MONDAY, MONDAY, "answer", "station") == "locked"
        assert cases.act(c, 3, A, 1, MONDAY, MONDAY, "role", "other") == "invalid"

    await db.transaction(before, immediate=True)
    race = await asyncio.gather(join(1, "signal"), join(2, "signal"))
    assert sorted(race) == ["ok", "taken"]
    owner = race.index("ok") + 1
    assert await join(owner, "signal") == "ok"
    assert await join(owner, "noise") == "already_joined"
    assert await join(3 - owner, "noise") == "ok"

    def after(c):
        public = cases.public_case(c, A, 1, MONDAY, MONDAY)
        assert set(public) == {"week", "title", "brief", "roles", "scene", "completed", "unlocked"}
        assert public["unlocked"] and public["scene"]
        assert public["roles"] == {"signal": True, "noise": True}
        assert cases.case_view(c, owner, A, 1, MONDAY, MONDAY)["my_role"] == "signal"
        assert not cases.public_case(c, B, 1, MONDAY, MONDAY)["unlocked"]
        assert cases.case_view(c, 3, B, 1, MONDAY, MONDAY)["network_clue"] is None
        first = cases.case_view(c, 3, A, 1, MONDAY, MONDAY)
        assert first["network_clue"]
        switched = cases.case_view(c, 3, B, 1, MONDAY, MONDAY)
        for key in ("options", "clue", "network_clue"):
            assert switched[key] == first[key]
        assert first["unlocked_here"] and not switched["unlocked_here"]
        assert switched["scene"] is None
        assert cases.act(c, 3, B, 1, MONDAY, MONDAY, "answer", "museum") == "ok"
        assert cases.public_case(c, B, 1, MONDAY, MONDAY)["completed"] == 1
        assert cases.public_case(c, A, 1, MONDAY, MONDAY)["completed"] == 0
        assert c.execute("SELECT COUNT(*) FROM game_events").fetchone()[0] == 0

    await db.transaction(after, immediate=True)


@pytest.mark.asyncio
async def test_readonly_snapshot_never_creates_or_unlocks_a_file(db):
    async def read():
        return await db.snapshot(
            lambda c: cases.case_view(c, 1, A, 1, TUESDAY, MONDAY, readonly=True)
        )

    assert await read() is None
    await db.transaction(lambda c: cases.case_view(c, 1, A, 1, MONDAY, MONDAY), immediate=True)
    assert (await read())["network_clue"] is None
    opened = await db.transaction(
        lambda c: cases.case_view(c, 1, A, 1, TUESDAY, MONDAY), immediate=True
    )
    assert opened["network_clue"]
    assert await read() == opened


@pytest.mark.asyncio
async def test_tuesday_fallback_and_exclusive_deadline_with_archived_explanation(db):
    def check(c):
        before = TUESDAY - timedelta(microseconds=1)
        end = MONDAY + timedelta(weeks=1)
        assert not cases.case_view(c, 1, A, 1, before, MONDAY)["network_clue"]
        unlocked = cases.case_view(c, 1, A, 1, TUESDAY, MONDAY)
        assert unlocked["unlock_at"] == moscow_iso(TUESDAY)
        assert unlocked["network_clue"] and not unlocked["scene"]
        assert cases.act(c, 1, A, 1, TUESDAY, MONDAY, "answer", "bogus") == "invalid"
        assert cases.act(c, 1, A, 1, TUESDAY, MONDAY, "vote", "listen") == "invalid"
        assert cases.act(c, 1, A, 1, end, MONDAY, "answer", "port") == "closed"
        assert cases.act(c, 1, A, 1, end, MONDAY, "role", "signal") == "closed"
        archived = cases.case_view(c, 1, A, 1, end, MONDAY)
        assert archived["explanation"] and archived["answer"] is archived["correct"] is None
        assert c.execute("SELECT COUNT(*) FROM season_scores").fetchone()[0] == 0
        with pytest.raises(ValueError):
            cases.case_view(c, 1, A, 2, TUESDAY, end)

    await db.transaction(check, immediate=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, points", [("station", 5), ("port", 0)])
async def test_single_attempt_and_score_survive_restart_and_content_changes(
    db, monkeypatch, answer, points
):
    monkeypatch.setattr(cases.secrets, "randbelow", lambda n: 0)
    await db.transaction(lambda c: cases.case_view(c, 1, A, 1, TUESDAY, MONDAY), immediate=True)
    monkeypatch.setitem(CHAPTERS, 1, CHAPTERS[2])

    def submit(c):
        assert cases.act(c, 1, A, 1, TUESDAY, MONDAY, "answer", answer) == "ok"
        return cases.case_view(c, 1, A, 1, TUESDAY, MONDAY)

    result = await db.transaction(submit, immediate=True)
    assert result["correct"] is bool(points)
    assert "Вокзал" in result["explanation"]
    await db.close()
    restarted = SQLiteDatabase(db.path)

    def replay(c):
        assert submit(c) == result
        assert cases.act(c, 1, B, 1, TUESDAY, MONDAY, "answer", "museum") == "already_answered"
        assert cases.case_view(c, 1, B, 1, TUESDAY, MONDAY)["answer"] == answer
        assert [
            tuple(row)
            for row in c.execute("SELECT source_kind, user_id, week, points FROM season_scores")
        ] == [("case", 1, 1, points)]

    try:
        await restarted.initialize()
        await restarted.transaction(replay, immediate=True)
    finally:
        await restarted.close()


@pytest.mark.asyncio
async def test_score_failure_rolls_back_answer(db, monkeypatch):
    def fail(*args):
        raise RuntimeError("score unavailable")

    monkeypatch.setattr(seasons, "score_case", fail)
    await db.transaction(lambda c: cases.case_view(c, 1, A, 1, TUESDAY, MONDAY), immediate=True)
    with pytest.raises(RuntimeError, match="score unavailable"):
        await db.transaction(
            lambda c: cases.act(c, 1, A, 1, TUESDAY, MONDAY, "answer", "port"), immediate=True
        )
    assert (
        await db.read(lambda c: c.execute("SELECT answer FROM season_cases").fetchone()[0]) is None
    )


@pytest.mark.asyncio
async def test_finale_requires_an_answer_and_counts_one_vote_per_chat_without_extra_rewards(
    db, monkeypatch
):
    monkeypatch.setattr(cases.secrets, "randbelow", lambda n: 0)
    start = MONDAY + timedelta(weeks=5)
    now = start + timedelta(days=1)

    def check(c):
        assert "Группа выведена" in cases.epilogue(c, A)
        assert cases.act(c, 1, A, 6, now, start, "vote", "listen") == "locked"
        for user in (1, 2):
            cases.case_view(c, user, A, 6, now, start)
            assert (
                cases.act(c, user, A, 6, now, start, "answer", "m17") == "ok"
            )  # wrong answers can vote
        assert cases.act(c, 1, A, 6, now, start, "vote", "listen") == "ok"
        assert cases.act(c, 1, A, 6, now, start, "vote", "listen") == "ok"
        assert cases.act(c, 1, A, 6, now, start, "vote", "rescue") == "already_voted"
        assert cases.case_view(c, 1, A, 6, now, start)["vote"] == "listen"
        assert "Канал остался открытым" in cases.epilogue(c, A)
        assert "Группа выведена" in cases.epilogue(c, B)
        assert cases.act(c, 2, A, 6, now, start, "vote", "rescue") == "ok"
        assert "Группа выведена" in cases.epilogue(c, A)
        assert cases.act(c, 1, B, 6, now, start, "vote", "listen") == "ok"
        assert (
            cases.act(c, 2, B, 6, start + timedelta(weeks=1), start, "vote", "rescue") == "closed"
        )
        assert "Канал остался открытым" in cases.epilogue(c, B)
        assert c.execute("SELECT SUM(points) FROM season_scores").fetchone()[0] == 0

    await db.transaction(check, immediate=True)
