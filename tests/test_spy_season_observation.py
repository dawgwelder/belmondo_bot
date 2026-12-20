"""Moscow-day snapshots for the potential first-promotion discount."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
import pytest_asyncio

from spy_game import season_admin, seasons
from spy_game.database import SQLiteDatabase
from spy_game.season_observation import eligible_count, observe, report
from time_utils import MOSCOW, moscow_iso

START = datetime(2026, 12, 21, tzinfo=MOSCOW)
DAY = timedelta(days=1)


@pytest_asyncio.fixture
async def game(tmp_path):
    database = SQLiteDatabase(tmp_path / "test.sqlite3")
    try:
        await database.initialize()
    finally:
        await database.close()
    with closing(sqlite3.connect(database.path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        before = START - DAY
        with conn:
            assert not observe(conn, before)
            seasons.prepare(conn, START, before)
            assert not observe(conn, START)
            seasons.freeze(conn, before)
            stamp = moscow_iso(START)
            conn.execute(
                "INSERT INTO chat_state(chat_id,activity_updated_at,updated_at) VALUES (-1,?,?)",
                (stamp, stamp),
            )
            for uid in range(1, 10):
                conn.execute(
                    "INSERT INTO users(user_id,created_at,updated_at) VALUES (?,?,?)",
                    (uid, stamp, stamp),
                )
                conn.execute("INSERT INTO user_agents VALUES (?, 'informant', 30)", (uid,))
        yield conn, database.path


def _play(conn, day, uid, *, manual=False, published=True):
    stamp = moscow_iso(START + day * DAY + timedelta(hours=5))
    event = f"{uid}-{day}"
    conn.execute(
        """INSERT INTO game_events(id, chat_id, event_type, status, message_id, payload_json, created_at, expires_at)
           VALUES (?,-1,'intercept','resolved',?,?,?,?)""",
        (
            event,
            1 if published else None,
            '{"manual":true}' if manual else '{"manual":false}',
            stamp,
            moscow_iso(START + (day + 1) * DAY),
        ),
    )
    conn.execute(
        """INSERT INTO event_history(idempotency_key,event_id,chat_id,user_id,event_type,outcome,created_at)
           VALUES (?,?,-1,?,'intercept','incorrect',?)""",
        (event, event, uid, stamp),
    )


@pytest.mark.asyncio
async def test_observe_first_tick_only_no_backfill_no_empty_day_inference(game):
    conn, _ = game
    with conn:
        assert not observe(conn, START - timedelta(microseconds=1))
        assert observe(conn, START.astimezone(timezone.utc))
        assert not observe(conn, START + DAY - timedelta(microseconds=1))
        assert observe(conn, START + DAY)
        _play(conn, 1, 1)
        assert observe(conn, START + 3 * DAY)
        assert not observe(conn, START + 2 * DAY)
        for day in range(4, 8):
            assert observe(conn, START + day * DAY)
        assert eligible_count(conn) == 0  # Seven samples, with a calendar gap.
        conn.execute("UPDATE users SET reputation=1")
        assert observe(conn, START + 8 * DAY)
        assert conn.execute("SELECT COUNT(*) FROM season_observation_days").fetchone()[0] == 8
        assert not observe(conn, START + 42 * DAY)
        assert not observe(conn, START + 90 * DAY)


@pytest.mark.asyncio
async def test_exact_conditions_and_participation_window(game):
    conn, _ = game
    with conn:
        conn.execute("UPDATE user_agents SET amount=29 WHERE user_id=2")
        conn.execute("UPDATE users SET reputation=1 WHERE user_id=3")
        for agent in ("operative", "observer", "courier"):
            conn.execute("INSERT INTO user_agents VALUES (4,?,1)", (agent,))
            conn.execute(
                "INSERT INTO user_agents VALUES (1,?,?)", (agent, 0 if agent == "courier" else 3)
            )
        for uid in (1, 2, 3, 4, 5, 6):
            _play(conn, 0, uid)
        _play(conn, 2, 1)
        _play(conn, 2, 7, manual=True)
        _play(conn, 2, 8, published=False)
        for day in range(7):
            if day == 3:
                conn.execute("UPDATE users SET agency_level=1 WHERE user_id=5")
            assert observe(conn, START + day * DAY)
        assert eligible_count(conn) == 2  # 1 and 6. Player 9 did not participate.
        assert observe(conn, START + 7 * DAY)
        assert eligible_count(conn) == 1  # Player 6 last played eight dates ago.


@pytest.mark.asyncio
async def test_status_requires_fourteen_completed_dates_and_never_awards_items(
    game, monkeypatch, capsys
):
    conn, path = game
    with conn:
        for day in range(14):
            assert observe(conn, START + day * DAY)
        for uid in (1, 2, 3):
            _play(conn, 9, uid)
    assert "данных пока мало" in report(
        conn, seasons.schedule(conn), START + 14 * DAY - timedelta(seconds=1)
    )
    monkeypatch.setattr(season_admin, "moscow_now", lambda: START + 14 * DAY)
    assert season_admin.main(["--db", str(path), "status"]) == 0
    text = capsys.readouterr().out
    assert (
        "подходят за 7 дней 3" in text and "порог достигнут" in text and "Скидка выключена" in text
    )
    assert [tuple(row) for row in conn.execute("SELECT agent_type, amount FROM user_agents")] == [
        ("informant", 30)
    ] * 9
    assert not conn.execute("SELECT 1 FROM economy_history").fetchone()
