"""Rehearse the scheduled switch using the real SQLite worker and a simulated clock."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from spy_game import auto_transition, season_admin, seasons
from spy_game.service import SpyGameService
from test_spy_game import CHAT_ID, EndRandom, grant_agents, settings
from time_utils import MOSCOW, moscow_iso

pytestmark = pytest.mark.asyncio
START = datetime(2026, 12, 21, tzinfo=MOSCOW)
NOW = START - timedelta(hours=2)
DRAIN = START - timedelta(minutes=45)
FREEZE = START - timedelta(minutes=5)


@pytest_asyncio.fixture
async def game(tmp_path, monkeypatch):
    monkeypatch.setattr(season_admin, "moscow_now", lambda: NOW)
    service = SpyGameService(settings(tmp_path, lifetime=41 * 60), rng=EndRandom())
    try:
        await service.initialize(now=NOW)
        await service.enable_chat(CHAT_ID, now=NOW)
        await grant_agents(service, 1, {"analyst": 2})
        yield service
    finally:
        await service.close()


@pytest.fixture
def backups(tmp_path):
    directory = tmp_path / "копии #1"
    directory.mkdir(mode=0o700)
    return directory.resolve()


def cli(game, *args):
    return season_admin.main(["--db", str(game.database.path), *map(str, args)])


def schedule(game, directory, start="2026-12-21"):
    return cli(game, "schedule", "--start", start, "--backup-dir", directory)


async def advance(game, now):
    await game.database.transaction(
        lambda c: auto_transition.advance(c, game.database.path, now), immediate=True
    )


async def test_schedule_is_idempotent_and_visible_without_pausing_s1(game, backups, capsys):
    assert schedule(game, backups) == 0
    assert (await game.database.read(auto_transition.plan))["first_seen_at"] is None
    await game.tick(now=NOW)
    assert schedule(game, backups) == 0
    assert schedule(game, backups, "2026-12-28") == 1
    assert cli(game, "drain", "--start", "2026-12-21") == 1
    info = await game.database.read(auto_transition.plan)
    assert info["start_at"] == moscow_iso(START)
    assert info["drain_at"] == moscow_iso(DRAIN)
    assert info["freeze_at"] == moscow_iso(FREEZE)
    assert info["backup_dir"] == str(backups)
    assert info["backup_path"] is None
    assert info["first_seen_at"] == moscow_iso(NOW)
    capsys.readouterr()
    assert cli(game, "status") == 0
    status = capsys.readouterr().out
    assert all(value in status for value in ("2026-12-21", "23:15", "23:55", moscow_iso(NOW)))
    await advance(game, DRAIN - timedelta(microseconds=1))
    assert (await game.database.read(auto_transition.plan))["first_seen_at"] == moscow_iso(NOW)
    assert await game.database.read(seasons.schedule) is None
    assert not list(backups.iterdir())


async def test_schedule_refuses_missing_or_shared_backup_directory_and_past_start(game, backups):
    assert schedule(game, backups / "missing") == 1
    assert schedule(game, backups, "2026-12-14") == 1
    backups.chmod(0o755)
    assert schedule(game, backups) == 1
    assert await game.database.read(auto_transition.plan) is None
    assert await game.database.read(seasons.schedule) is None


async def test_only_explicit_reset_can_upgrade_a_pending_plan(game, backups, capsys):
    opts = ("schedule", "--start", "2026-12-21", "--backup-dir", backups, "--reset-economy")
    assert schedule(game, backups) == 0
    await advance(game, NOW)
    assert (await game.database.read(auto_transition.plan))["reset_economy"] == 0
    assert cli(game, *opts) == 0
    plan = await game.database.read(auto_transition.plan)
    assert plan["reset_economy"] == 1 and not plan["first_seen_at"]
    assert schedule(game, backups) == 1
    assert await game.select_achievement_title(1, "first")
    await advance(game, NOW)
    assert cli(game, *opts) == 0
    assert (await game.database.read(auto_transition.plan))["first_seen_at"] == moscow_iso(NOW)
    await advance(game, DRAIN)
    assert (await game.get_leaderboard())[0].total_agents == 2
    await advance(game, FREEZE)
    data = await game.season.view(1, now=FREEZE)
    assert data["economy_reset"] and data["legacy"] == "gold"
    assert data["boards"]["career"][0]["total_agents"] == 0
    assert data["boards"]["archive"][0]["total_agents"] == 2
    assert (await game.get_achievements(1))["title_id"] == "first"
    capsys.readouterr()
    assert cli(game, "announcement") == 0
    note = capsys.readouterr().out
    assert "сброшены" in note and "🥇 @u1" in note and "Ветеран сети" in note
    assert "40 очков" in note and "200 очков" in note
    with closing(auto_transition.open_db(next(backups.glob("*.sqlite3")))) as saved:
        assert saved.execute("SELECT sum(amount) FROM user_agents").fetchone()[0] == 2
        assert seasons.schedule(saved)["economy_reset_at"] is None
    await grant_agents(game, 1, {"informant": 3})
    await advance(game, START)
    assert (await game.get_leaderboard())[0].total_agents == 3


async def test_unarmed_drain_cannot_be_upgraded_to_reset(game, backups):
    assert schedule(game, backups) == 0
    await advance(game, DRAIN)
    assert (
        cli(game, "schedule", "--start", "2026-12-21", "--backup-dir", backups, "--reset-economy")
        == 1
    )
    await advance(game, FREEZE)
    assert not (await game.season.view(1, now=START))["economy_reset"]
    assert (await game.get_leaderboard())[0].total_agents == 2


async def test_reset_failure_rolls_back_medals_archive_and_inventory(game, backups):
    assert (
        cli(game, "schedule", "--start", "2026-12-21", "--backup-dir", backups, "--reset-economy")
        == 0
    )
    await advance(game, DRAIN)
    await game.database.transaction(
        lambda c: c.execute(
            """CREATE TRIGGER broken_freeze BEFORE UPDATE OF frozen_at ON spy_seasons
        BEGIN SELECT RAISE(ABORT, 'after reset'); END"""
        )
    )
    with pytest.raises(sqlite3.IntegrityError, match="after reset"):
        await advance(game, FREEZE)
    assert not (await game.database.read(auto_transition.plan))["backup_path"]
    assert not (await game.database.read(seasons.schedule))["economy_reset_at"]
    assert (await game.get_leaderboard())[0].total_agents == 2
    assert not await game.select_achievement_title(1, "s1veteran")
    assert not await game.database.read(
        lambda c: c.execute("SELECT 1 FROM season_standings").fetchone()
    )
    await game.database.transaction(lambda c: c.execute("DROP TRIGGER broken_freeze"))
    await advance(game, FREEZE + timedelta(seconds=30))
    assert (await game.season.view(1, now=START))["economy_reset"]
    assert len(list(backups.glob("*.sqlite3"))) == 2


async def test_badge_requires_s1_participation_but_not_a_winning_balance(game, backups):
    for uid in (2, 3):
        await grant_agents(game, uid, {"informant": 1})
    for uid in (4, 5):
        await grant_agents(game, uid, {})
    await game.database.transaction(
        lambda c: c.execute(
            """INSERT INTO economy_history(idempotency_key,user_id,action,recipe_id,created_at)
        VALUES('old-operation',4,'exchange','example',?)""",
            (moscow_iso(NOW),),
        )
    )
    assert schedule(game, backups) == 0
    await advance(game, DRAIN)
    await advance(game, FREEZE)
    assert (await game.season.view(4, now=START))["legacy"] == "veteran"
    for uid in (5, 6):
        await grant_agents(game, uid, {"informant": 10})
        assert (await game.season.view(uid, now=START))["legacy"] is None
        assert not await game.select_achievement_title(uid, "s1veteran")


@pytest.mark.parametrize("draining", [False, True])
async def test_cancel_before_freeze_prevents_future_ticks_from_rearming(game, backups, draining):
    assert schedule(game, backups) == 0
    if draining:
        await advance(game, DRAIN)
        assert await game.database.read(lambda c: seasons.paused(c, DRAIN))
    assert cli(game, "cancel") == 0
    await advance(game, FREEZE)
    assert await game.database.read(auto_transition.plan) is None
    assert await game.database.read(seasons.schedule) is None
    assert not list(backups.iterdir())
    assert (await game.manual_spawn(CHAT_ID, event_type="recruitment", now=FREEZE)).event


async def test_waits_for_active_operation_and_retries_before_midnight(game, backups):
    assert schedule(game, backups) == 0
    event = (await game.manual_spawn(CHAT_ID, now=DRAIN - timedelta(seconds=30))).event
    assert event.expires_at == FREEZE + timedelta(seconds=30)
    await advance(game, DRAIN)
    await advance(game, FREEZE)
    assert (await game.database.read(seasons.blockers))["events"] == 1
    assert (await game.database.read(seasons.schedule))["frozen_at"] is None
    assert not list(backups.iterdir())
    await game.tick(now=event.expires_at)
    await game.tick(now=FREEZE + timedelta(minutes=1))
    assert (await game.database.read(seasons.schedule))["frozen_at"]
    assert len(list(backups.glob("*.sqlite3"))) == 1


@pytest.mark.parametrize("draining", [False, True])
async def test_missed_start_never_backdates_or_silently_cancels(
    game, backups, draining, monkeypatch, capsys
):
    assert schedule(game, backups) == 0
    if draining:
        await advance(game, DRAIN)
    late = START + timedelta(seconds=30)
    await advance(game, late)
    info = await game.database.read(auto_transition.plan)
    assert info["backup_path"] is None
    assert not list(backups.iterdir())
    assert await game.database.read(lambda c: seasons.active_week(c, late)) is None
    assert not await game.database.read(
        lambda c: c.execute("SELECT 1 FROM season_standings").fetchone()
    )
    if draining:
        assert await game.database.read(lambda c: seasons.paused(c, late))
    monkeypatch.setattr(season_admin, "moscow_now", lambda: late)
    capsys.readouterr()
    assert cli(game, "status") == 0
    assert "Срок пропущен" in capsys.readouterr().out
    assert cli(game, "cancel") == 0


async def test_wall_clock_passes_midnight_during_backup(game, backups, monkeypatch):
    assert schedule(game, backups) == 0
    await advance(game, DRAIN)

    def clock():
        return START + timedelta(seconds=1) if list(backups.glob("*.sqlite3")) else FREEZE

    monkeypatch.setattr(auto_transition, "moscow_now", clock)
    with pytest.raises(ValueError):
        await advance(game, None)
    assert len(list(backups.glob("*.sqlite3"))) == 1
    assert (await game.database.read(auto_transition.plan))["backup_path"] is None
    assert (await game.database.read(seasons.schedule))["frozen_at"] is None


async def test_rollback_after_backup_retries_to_a_different_file(game, backups):
    assert schedule(game, backups) == 0
    await advance(game, DRAIN)

    def interrupt(conn):
        auto_transition.advance(conn, game.database.path, FREEZE)
        assert seasons.schedule(conn)["frozen_at"]
        raise sqlite3.OperationalError("interrupted before commit")

    with pytest.raises(sqlite3.OperationalError, match="interrupted before commit"):
        await game.database.transaction(interrupt, immediate=True)
    assert (await game.database.read(auto_transition.plan))["backup_path"] is None
    assert (await game.database.read(seasons.schedule))["frozen_at"] is None
    (first,) = backups.glob("*.sqlite3")
    original = first.read_bytes()
    await advance(game, FREEZE + timedelta(seconds=30))
    second = Path((await game.database.read(auto_transition.plan))["backup_path"])
    assert second != first and second.is_file()
    assert first.read_bytes() == original


async def test_tick_survives_restart_freezes_once_and_opens_s2_on_time(game, backups):
    assert schedule(game, backups) == 0
    await game.tick(now=DRAIN)
    assert not (await game.manual_spawn(CHAT_ID, event_type="recruitment", now=DRAIN)).event
    await game.close()
    restarted = SpyGameService(game.settings, rng=EndRandom())
    try:
        before = FREEZE - timedelta(microseconds=1)
        await restarted.initialize(now=before)
        await restarted.tick(now=before)
        assert (await restarted.database.read(seasons.schedule))["frozen_at"] is None
        assert not list(backups.iterdir())
        await restarted.tick(now=FREEZE)
        assert (await restarted.database.read(seasons.schedule))["frozen_at"] == moscow_iso(FREEZE)
        assert cli(restarted, "cancel") == 1
        info = await restarted.database.read(auto_transition.plan)
        backup = Path(info["backup_path"])
        assert list(backups.glob("*.sqlite3")) == [backup]
        assert backup.stat().st_mode & 0o777 == 0o600
        with closing(sqlite3.connect(backup)) as copy:
            copy.row_factory = sqlite3.Row
            assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not copy.execute("PRAGMA foreign_key_check").fetchall()
            assert copy.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
            assert copy.execute("SELECT COUNT(*) FROM season_standings").fetchone()[0] == 0
            # Opening the snapshot under another path must not execute the live plan.
            with copy:
                copy.execute("BEGIN IMMEDIATE")
                auto_transition.advance(copy, backup, FREEZE)
                assert seasons.schedule(copy)["frozen_at"] is None
                assert auto_transition.plan(copy)["backup_path"] is None
        original = backup.read_bytes()
        await grant_agents(restarted, 1, {"analyst": 5})
        just_before = START - timedelta(seconds=1)
        await restarted.tick(now=just_before)
        assert (await restarted.season.view(1, now=just_before))["status"] == "scheduled"
        await restarted.tick(now=START)
        data = await restarted.season.view(1, now=START)
        assert data["week"] == 1 and data["status"] == "active"
        assert data["boards"]["archive"][0]["total_agents"] == 2
        assert data["boards"]["career"][0]["total_agents"] == 5
        assert list(backups.glob("*.sqlite3")) == [backup]
        assert backup.read_bytes() == original
    finally:
        await restarted.close()
