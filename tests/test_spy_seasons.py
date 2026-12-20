"""Cross-adapter and finalization invariants for the Second Channel."""
import asyncio
import json
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from spy_game import seasons
from spy_game.service import SpyGameService
from test_spy_game import CHAT_ID, FixedRandom, grant_agents, settings
from time_utils import MOSCOW, moscow_iso


START = datetime(2026, 12, 21, tzinfo=MOSCOW)
END = START + 6 * seasons.WEEK
OTHER_CHAT = CHAT_ID - 1
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def game(tmp_path):
    cfg = replace(settings(tmp_path), allowed_chat_ids=frozenset((CHAT_ID, OTHER_CHAT)))
    service = SpyGameService(cfg, rng=FixedRandom())
    await service.initialize(now=START)
    try:
        for chat in (CHAT_ID, OTHER_CHAT):
            await service.enable_chat(chat, now=START)
            for uid in range(1, 5):
                await service.touch_member_now(chat, uid, now=START)
        for uid in range(1, 5):
            await grant_agents(service, uid, {"analyst": 5 - uid})
        assert await service.select_achievement_title(1, "first")
        assert await service.season.view(1, now=START) is None
        before = START - timedelta(minutes=5)
        await service.database.transaction(lambda c: seasons.prepare(c, START, before))
        await service.database.transaction(lambda c: seasons.freeze(c, before))
        yield service
    finally:
        await service.close()


async def medals(game, uid):
    archive = await game.get_achievements(uid)
    assert archive["total"] == 49
    return {
        entry["id"]
        for entry in archive["entries"]
        if entry["unlocked"] and entry["id"].startswith(("s1", "s2"))
    }


async def test_s1_fixed_podium_titles_and_scheduled_pause(game):
    for uid, expected in enumerate([{"s1gold"}, {"s1silver"}, {"s1bronze"}, set()], 1):
        assert await medals(game, uid) == expected | {"s1veteran"}
        expected_badge = ("gold", "silver", "bronze", "veteran")[uid - 1]
        assert (await game.season.view(uid, now=START))["legacy"] == expected_badge
    assert (await game.get_achievements(1))["title_id"] == "first"
    assert not await game.select_achievement_title(4, "s1gold")
    assert await game.select_achievement_title(1, "s1gold")
    assert (await game.get_achievements(1))["title"] == "Первый резидент"
    now = START - timedelta(microseconds=1)
    assert not (await game.manual_spawn(CHAT_ID, event_type="recruitment", now=now)).event
    data = await game.season.view(1, CHAT_ID, now=now)
    assert data["status"] == "scheduled" and not data["case"]
    assert data["boards"]["archive"] == data["boards"]["career"]
    await grant_agents(game, 4, {"analyst": 100})
    assert not await game.database.transaction(lambda c: seasons.freeze(c, START))
    updated = await game.season.view(1, CHAT_ID, now=START)
    assert updated["boards"]["archive"] == data["boards"]["archive"]
    assert updated["boards"]["career"][0]["total_agents"] == 100
    with pytest.raises(sqlite3.IntegrityError, match="frozen"):
        await game.database.transaction(lambda c: c.execute("DELETE FROM season_standings"))
    assert await medals(game, 4) == {"s1veteran"}
    assert await game.select_achievement_title(4, "s1veteran")
    assert (await game.get_achievements(4))["title"] == "Ветеран сети"


def history(
    c, key, kind, outcome, *, when=START, uid=1, chat=CHAT_ID, n=1, manual=False, message=55
):
    c.execute(
        """INSERT INTO game_events (id,chat_id,event_type,status,payload_json,created_at,
                 expires_at,resolved_at,message_id) VALUES(?,?,?,'resolved',?,?,?,?,?)""",
        (
            key,
            chat,
            kind,
            json.dumps(dict(manual=manual)),
            moscow_iso(when),
            moscow_iso(when + timedelta(seconds=30)),
            moscow_iso(when),
            message,
        ),
    )
    c.executemany(
        """INSERT INTO event_history
        (idempotency_key,event_id,chat_id,user_id,event_type,outcome,created_at)
        VALUES(?,?,?,?,?,?,?)""",
        [(f"{key}-{i}", key, chat, uid, kind, outcome, moscow_iso(when)) for i in range(n)],
    )


async def test_global_caps_and_exactly_once_per_automatic_published_outcome(game):
    def results(c):
        history(c, "pre", "recruitment", "won", when=START - timedelta(hours=1))
        history(c, "test", "recruitment", "won", manual=True)
        history(c, "unpublished", "recruitment", "won", message=None)
        history(c, "instant", "dead_drop", "searched")
        history(c, "wrong", "intercept", "incorrect")
        history(c, "wager", "death_operation", "won")
        history(c, "join", "cooperative_operation", "contributed")
        for i in range(5):
            chat = CHAT_ID if i % 2 else OTHER_CHAT
            history(c, f"net{i}", "recruitment", "won", chat=chat)
            history(c, f"coop{i}", "cooperative_operation", "rewarded", chat=chat)
            history(c, f"chase{i}", "chase", "rewarded", chat=chat, n=6)
        for i, kind in enumerate(("dead_drop", "intercept", "find_mole", "intercept")):
            history(c, f"intel{i}", kind, "correct" if i == 1 else "won")

    await game.database.transaction(results)
    data = await game.season.view(1, now=START)
    assert data["score"] == 16 and data["rank"] == 1
    assert data["weeks"] == [16, 0, 0, 0, 0, 0]
    assert [p["count"] for p in data["progress"]] == [0, 0, 4, 2, 2, 4, 0, 0]
    assert data["contract"]["count"] == 2 and not data["contract"]["completed"]
    assert len(data["history"]) == 19
    assert sum(entry["reason"] == "limit" for entry in data["history"]) == 7
    assert await medals(game, 1) == {"s1gold", "s1veteran", "s2range"}
    await game.database.transaction(
        lambda c: c.execute("INSERT INTO season_pending SELECT id FROM game_events")
    )
    assert (await game.season.view(1, now=START))["history"] == data["history"]


async def action(game, uid, when, kind, choice, chat=CHAT_ID):
    return await game.season.action(
        user_id=uid,
        username=f"u{uid}",
        display_name=None,
        week=(when - START) // seasons.WEEK + 1,
        chat_id=chat,
        now=when,
        action=kind,
        choice=choice,
    )


async def puzzle(game, uid, week):
    return await game.database.read(
        lambda c: json.loads(
            c.execute(
                "SELECT puzzle_json FROM season_cases WHERE user_id=? AND week=?", (uid, week)
            ).fetchone()[0]
        )
    )


async def test_personal_cases_two_chats_resume_and_achievements(game):
    assert await action(game, 5, START, "role", "signal") == "disabled"
    assert await action(game, 1, START, "role", "signal") == "ok"
    assert await action(game, 1, START, "role", "noise") == "already_joined"
    data = await game.season.view(1, CHAT_ID, now=START)
    assert data["case"]["network_clue"] is None
    assert await action(game, 2, START, "role", "noise") == "ok"
    assert await medals(game, 2) == {"s1silver", "s1veteran", "s2bridge"}
    for week in range(1, 7):
        when = START + (week - 1) * seasons.WEEK + timedelta(days=int(week > 1))
        data = await game.season.view(1, CHAT_ID, now=when)
        p = await puzzle(game, 1, week)
        assert data["case"]["network_clue"] == p["network_clue"]
        assert "solution" not in data["case"] and not data["case"]["explanation"]
        choice = p["solution"]
        answers = await asyncio.gather(
            *(action(game, 1, when, "answer", choice, chat) for chat in (CHAT_ID, OTHER_CHAT))
        )
        assert answers == ["ok", "ok"]
        assert await action(game, 1, when, "answer", "another") == "already_answered"
        assert (await game.season.view(1, OTHER_CHAT, now=when))["case"]["correct"]
    assert await action(game, 1, when, "vote", "listen") == "ok"
    assert await action(game, 1, when, "vote", "rescue") == "already_voted"
    assert await medals(game, 1) == {
        "s1gold",
        "s1veteran",
        "s2bridge",
        "s2case",
        "s2decode",
        "s2steady",
        "s2vote",
    }
    assert await action(game, 4, when, "role", "signal") == "ok"
    assert "s2bridge" not in await medals(game, 4)
    data = await game.season.view(1, CHAT_ID, now=when)
    assert data["weeks"] == [5] * 6 and data["score"] == 25
    assert len(data["history"]) == 6 and data["history"][0]["delta"] == 0
    await game.close()
    restarted = SpyGameService(game.settings, rng=FixedRandom())
    try:
        await restarted.initialize(now=END)
        final = await restarted.season.view(1, CHAT_ID, now=END)
        assert final["status"] == "closed" and "открытым" in final["epilogue"]
        assert "s2gold" in await medals(restarted, 1)
        assert final["score"] == 25
        assert (await restarted.get_achievements(1))["title_id"] == "first"
        assert await action(restarted, 1, END, "answer", choice) == "stale"
    finally:
        await restarted.close()


async def test_tied_podium_partial_delta_and_late_message_before_freeze(game):
    def results(c):
        for uid in (1, 2):
            for i in range(5):
                history(
                    c, f"{uid}-{i}", "chase", "rewarded", uid=uid, when=START + i * seasons.WEEK
                )
            # Week six starts with one point. The late chase adds two but only
            # improves the best-five total by one.
            history(c, f"last{uid}", "recruitment", "won", uid=uid, when=END - timedelta(minutes=1))
            history(
                c,
                f"late{uid}",
                "chase",
                "rewarded",
                uid=uid,
                when=END - timedelta(seconds=1),
                message=None,
            )
        history(c, "third", "dead_drop", "won", uid=3)
        history(c, "unranked", "intercept", "won", when=END, uid=4)

    await game.database.transaction(results)
    assert not await game.database.transaction(lambda c: seasons.close_if_due(c, END))
    for uid in (1, 2):
        assert not await game.attach_message(f"late{uid}", 123, now=END)
    await game.tick(now=END)
    data = await game.season.view(1, now=END)
    assert data["status"] == "closed"
    assert data["score"] == 11 and data["history"][0]["delta"] == 1
    assert [e["rank"] for e in data["boards"]["current"]] == [1, 1, 3]
    assert "s2gold" in await medals(game, 1)
    assert "s2gold" in await medals(game, 2)
    assert "s2bronze" in await medals(game, 3)
    assert await medals(game, 4) == {"s1veteran"}
    assert not await game.database.transaction(lambda c: seasons.close_if_due(c, END))


async def test_event_cannot_advertise_entry_past_final_deadline(game):
    for kind in ("recruitment", "find_mole", "chase", "cooperative_operation"):
        assert not await game.database.transaction(
            lambda c: game.repository.scheduling._insert_event(
                c, CHAT_ID, END - timedelta(seconds=1), event_type=kind, manual=False
            )
        )
    result = await game.manual_spawn(CHAT_ID, event_type="recruitment", now=END)
    assert result.event and result.event.season_id == 2
    assert (
        await game.database.read(
            lambda c: c.execute(
                "SELECT season_week FROM game_events WHERE id=?", (result.event.event_id,)
            ).fetchone()[0]
        )
        is None
    )


async def test_upgrade_v25_preserves_active_operation_and_counts_only_new_week(
    tmp_path, monkeypatch
):
    from pathlib import Path
    from shutil import copyfile
    from spy_game import database
    from spy_game.models import ClaimStatus

    cfg = settings(tmp_path)
    old = database.SQLiteDatabase(cfg.database_path)
    before = START - timedelta(minutes=5)
    stamp = moscow_iso(before)
    sources = Path(database.__file__).with_name("migrations")
    folder = tmp_path / "migrations"
    folder.mkdir()
    for path in sources.glob("*.sql"):
        if int(path.name.split("_", 1)[0]) <= 25:
            copyfile(path, folder / path.name)
    with monkeypatch.context() as legacy:
        legacy.setattr(database, "__file__", str(tmp_path / "database.py"))
        await old.initialize()

    def legacy_game(c):
        assert c.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 25
        c.execute(
            "INSERT INTO users(user_id,username,created_at,updated_at) VALUES(1,'bond',?,?)",
            (stamp, stamp),
        )
        c.execute("INSERT INTO user_agents VALUES(1,'analyst',17)")
        c.execute(
            """INSERT INTO chat_state(chat_id,enabled,activity_updated_at,updated_at)
                  VALUES(?,1,?,?)""",
            (CHAT_ID, stamp, stamp),
        )
        c.execute(
            """INSERT INTO game_events (id,chat_id,event_type,status,payload_json,created_at,
                 expires_at,message_id) VALUES('legacy',?,'recruitment','active',?,?,?,1)""",
            (
                CHAT_ID,
                json.dumps(
                    dict(
                        action="claim",
                        reward_pool="basic_recruitment",
                        required_claims=3,
                        manual=False,
                    )
                ),
                stamp,
                moscow_iso(before + timedelta(minutes=1)),
            ),
        )

    await old.transaction(legacy_game)
    await old.close()
    game = SpyGameService(cfg, rng=FixedRandom())
    try:
        await game.initialize(now=before)
        await game.database.transaction(lambda c: seasons.prepare(c, START, before))
        with pytest.raises(ValueError, match="events"):
            await game.database.transaction(lambda c: seasons.freeze(c, before))

        async def claim(key, when):
            return await game.claim_event(
                event_id=key,
                chat_id=CHAT_ID,
                user_id=1,
                username="bond",
                display_name=None,
                action="claim",
                now=when,
            )

        assert (await claim("legacy", before)).status == ClaimStatus.WON
        later = before + timedelta(minutes=2)
        await game.tick(now=later)
        await game.database.transaction(lambda c: seasons.freeze(c, later))
        data = await game.season.view(1, now=START)
        top = data["boards"]["archive"][0]
        assert top["rare_agents"] == 17 and top["total_agents"] > 17
        assert data["score"] == 0 and await medals(game, 1) == {"s1gold", "s1veteran"}
        event = await game.database.transaction(
            lambda c: game.repository.scheduling._insert_event(
                c, CHAT_ID, START, event_type="recruitment", manual=False
            )
        )
        assert await game.attach_message(event.event_id, 2, now=START)
        assert (await claim(event.event_id, START)).status == ClaimStatus.WON
        assert (await claim(event.event_id, START)).status == ClaimStatus.ALREADY_CLAIMED
        data = await game.season.view(1, now=START)
        assert data["score"] == 1 and data["boards"]["archive"][0] == top
        assert data["boards"]["career"][0]["total_agents"] > top["total_agents"]
    finally:
        await game.close()
