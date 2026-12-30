"""Rehearse the operator workflow against a migrated, temporary WAL database."""

import sqlite3
from contextlib import closing
from datetime import datetime

import pytest
import pytest_asyncio

from spy_game import season_admin as admin
from spy_game.database import SQLiteDatabase
from time_utils import MOSCOW, moscow_iso

NOW = datetime(2026, 12, 20, 23, 30, tzinfo=MOSCOW)
START = "2026-12-21"


@pytest_asyncio.fixture
async def game(tmp_path, monkeypatch):
    database = SQLiteDatabase(tmp_path / "spy #1.sqlite3")
    try:
        await database.initialize()
    finally:
        await database.close()
    monkeypatch.setattr(admin, "moscow_now", lambda: NOW)
    with closing(sqlite3.connect(database.path)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA wal_autocheckpoint=0")
        with conn:
            conn.executemany(
                """INSERT INTO users(user_id, username, display_name, reputation, created_at, updated_at)
                   VALUES (?,?,?,?,?,?)""",
                (
                    (
                        10000 + n,
                        None if n == 2 else f"agent_{n}",
                        f"private-{n}",
                        32 - n,
                        moscow_iso(NOW),
                        moscow_iso(NOW),
                    )
                    for n in range(1, 33)
                ),
            )
        yield database.path, conn


def run(path, *args):
    return admin.main(["--db", str(path), *map(str, args)])


@pytest.mark.asyncio
async def test_verified_pre_freeze_backup_with_pending_wal_and_public_podium(
    game, tmp_path, capsys, monkeypatch
):
    path, conn = game
    backup = tmp_path / "s1.db"
    assert run(path, "status") == 0
    assert "Профилей 32" in capsys.readouterr().out
    assert run(path, "podium") == 1
    assert run(path, "drain", "--start", START) == 0
    assert run(path, "drain", "--start", START) == 0
    assert run(path, "drain", "--start", "2026-12-28") == 1
    assert run(path, "freeze", "--start", "2026-12-28", "--backup", backup) == 1
    assert not backup.exists()
    real_backup = admin._backup

    def checked(source, target):
        with closing(sqlite3.connect(source, timeout=0)) as contender:
            with pytest.raises(sqlite3.OperationalError, match="locked"):
                contender.execute("BEGIN IMMEDIATE")
        assert conn.execute("SELECT COUNT(*) FROM season_standings").fetchone()[0] == 0
        real_backup(source, target)

    monkeypatch.setattr(admin, "_backup", checked)
    freeze = ("freeze", "--start", START, "--backup", backup)
    assert run(path, *freeze) == 0
    assert backup.stat().st_mode & 0o777 == 0o600
    original = backup.read_bytes()
    with closing(sqlite3.connect(backup)) as copy:
        assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not copy.execute("PRAGMA foreign_key_check").fetchall()
        assert copy.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 32
        assert copy.execute("SELECT COUNT(*) FROM season_standings").fetchone()[0] == 0
        assert copy.execute("SELECT frozen_at FROM spy_seasons").fetchone()[0] is None
    assert (
        conn.execute("SELECT COUNT(*) FROM season_standings WHERE season_id=1").fetchone()[0] == 32
    )
    with conn:
        conn.execute("UPDATE users SET username='changed', reputation=0 WHERE user_id=10001")
    assert run(path, *freeze) == 0
    assert backup.read_bytes() == original
    assert run(path, "cancel") == 1
    assert run(path, "drain", "--start", START) == 1
    assert run(path, "freeze", "--start", "2026-12-28", "--backup", backup) == 1
    capsys.readouterr()
    assert run(path, "podium") == 0
    podium = capsys.readouterr().out
    assert podium.splitlines() == [
        "🏆 Spy Clicker · Итоги первого сезона",
        "🥇 @agent_1",
        "🥈 Скрытый агент",
        "🥉 @agent_3",
    ]
    assert run(path, "announcement") == 0
    note = capsys.readouterr().out
    assert "🥇 @agent_1 · Первый резидент" in note
    assert "🥈 Скрытый агент · Правая рука Центра" in note
    assert "private-" not in note and "changed" not in note
    assert len(note.encode("utf-16-le")) // 2 <= 4096


@pytest.mark.asyncio
async def test_cancel_before_freeze_and_blocked_events(game, tmp_path, capsys):
    path, conn = game
    backup = tmp_path / "backup"
    freeze = ("freeze", "--start", START, "--backup", backup)
    assert run(path, *freeze) == 1
    assert run(path, "drain", "--start", START) == 0
    with conn:
        conn.execute(
            "INSERT INTO chat_state(chat_id,activity_updated_at,updated_at) VALUES (-1,?,?)",
            (moscow_iso(NOW), moscow_iso(NOW)),
        )
        conn.execute(
            """INSERT INTO game_events(id, chat_id, event_type, status, payload_json, created_at, expires_at)
               VALUES ('pending', -1, 'recruitment', 'active', '{}', ?, ?)""",
            (moscow_iso(NOW), START),
        )
    assert run(path, "status") == 0
    assert "events=1" in capsys.readouterr().out
    assert run(path, *freeze) == 1
    assert not backup.exists()
    assert run(path, "cancel") == 0
    assert conn.execute("SELECT COUNT(*) FROM spy_seasons").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM game_events").fetchone()[0] == "active"


@pytest.mark.asyncio
async def test_no_overwrite_of_existing_backup_and_invalid_foreign_keys_abort_freeze(
    game, tmp_path
):
    path, conn = game
    assert run(path, "drain", "--start", START) == 0
    existing = tmp_path / "existing"
    existing.write_bytes(b"untouched")
    assert run(path, "freeze", "--start", START, "--backup", existing) == 1
    assert existing.read_bytes() == b"untouched"
    with conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO user_agents(user_id, agent_type, amount) VALUES (-100,'informant',1)"
        )
    failed = tmp_path / "invalid"
    assert run(path, "freeze", "--start", START, "--backup", failed) == 1
    assert not failed.exists()
    assert conn.execute("SELECT frozen_at FROM spy_seasons").fetchone()[0] is None


@pytest.mark.asyncio
async def test_failure_after_verified_backup_rolls_back_archive_and_medals(
    game, tmp_path, monkeypatch
):
    path, conn = game
    assert run(path, "drain", "--start", START) == 0
    real_freeze = admin.seasons.freeze

    def interrupt(c, now, *, reset_economy):
        assert reset_economy
        assert real_freeze(c, now, reset_economy=reset_economy)
        raise sqlite3.OperationalError("simulated failure")

    monkeypatch.setattr(admin.seasons, "freeze", interrupt)
    backup = tmp_path / "before"
    assert run(path, "freeze", "--start", START, "--backup", backup, "--reset-economy") == 1
    assert backup.exists()
    assert conn.execute("SELECT frozen_at FROM spy_seasons").fetchone()[0] is None
    assert conn.execute("SELECT COUNT(*) FROM season_standings").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM user_achievements").fetchone()[0] == 0


def test_missing_database_does_not_create_empty_file(tmp_path):
    missing = tmp_path / "wrong-database"
    assert run(missing, "status") == 1
    assert run(missing, "drain", "--start", START) == 1
    assert not missing.exists()
