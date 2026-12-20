"""Rotation safety on synthetic games only, with a reproducible archive measurement."""

import gzip
import json
import sqlite3
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from spy_game import practice_archive
from spy_game.death_mission_simulation import choose
from spy_game.service import SpyGameService
from spy_game.settings import SpySettings
from time_utils import MOSCOW
from test_death_mission import CHAT, begin, event, grant, mutate


START = datetime(2026, 12, 20, 12, tzinfo=MOSCOW)
CUTOFF = (START + timedelta(days=1)).date()


@pytest_asyncio.fixture
async def game(tmp_path, monkeypatch):
    service = SpyGameService(SpySettings(
        mode="dev", enabled=True, database_path=tmp_path / "test.sqlite3",
        allowed_chat_ids=frozenset({CHAT}), allow_manual_spawn=True, death_mission_enabled=True,
    ))
    await service.initialize()
    await service.enable_chat(CHAT)
    monkeypatch.setattr(practice_archive, "moscow_now", lambda: START + timedelta(days=2))
    try:
        yield service
    finally:
        await service.close()


async def practice(game, user, now=START):
    return await game.missions.start_death_practice(
        user_id=user, chat_id=CHAT, username="test", display_name="Test", now=now,
    )


async def replies(game):
    return await game.database.read(lambda c: [
        dict(row) for row in c.execute("SELECT * FROM death_mission_practice_actions ORDER BY run_id, operation_id")
    ])


@pytest.mark.asyncio
async def test_archive_roundtrip_and_storage_savings(game, tmp_path, monkeypatch):
    database = game.settings.database_path
    for index in range(5):
        with monkeypatch.context() as patch:
            patch.setattr("spy_game.death_mission_practice.secrets.token_hex", lambda size: f"practice-{index}")
            state = await practice(game, 1)
        token = state.launch_token
        while state.status == "in_run":
            before = state
            choice = {"id": choose(before.payload["mission"], "careful")}
            state = await mutate(game, token, before, "action", choice, now=START)

    original = await replies(game)
    dry = practice_archive.archive_practice(database, prune_before=CUTOFF)
    assert dry["mode"] == "dry-run" and dry["deleted"] == 0
    assert dry["runs"] == 5 and dry["replies"] == len(original)
    assert dry["response_bytes"] == sum(len(row["response_json"].encode()) for row in original)
    assert await replies(game) == original
    copy = practice_archive.archive_practice(database, archive=tmp_path / "copy.jsonl.gz")
    assert copy["mode"] == "archive" and copy["deleted"] == 0
    assert (await mutate(game, token, before, "action", choice, now=START)).payload == state.payload
    assert await replies(game) == original

    archive = tmp_path / "rotate.jsonl.gz"
    stats = practice_archive.archive_practice(database, archive=archive, prune_before=CUTOFF)
    assert stats["deleted"] == len(original)
    assert stats["archive_bytes"] == archive.stat().st_size < stats["response_bytes"] // 2
    print(stats)
    with gzip.open(archive, "rt", encoding="utf-8") as data:
        assert [json.loads(line) for line in data] == original
    replay = await mutate(game, token, before, "action", choice, now=START + timedelta(days=3))
    assert replay.status == state.status and replay.payload["error"] == "ALREADY_FINISHED"
    assert not await replies(game)


@pytest.mark.asyncio
async def test_only_expired_terminal_replies_before_cutoff_are_rotated(game, tmp_path, monkeypatch):
    await grant(game)
    await event(game)
    real_token, real_state = await begin(game, monkeypatch)

    def protected(connection):
        return [
            [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")]
            for table in ("death_mission_runs", "death_mission_actions", "death_mission_stakes",
                          "death_mission_ledger", "death_mission_practice")
        ]

    for key, user, at, action in (
        ("old", 2, START, "abandon"),
        ("active", 3, START, "action"),
        ("boundary", 4, START.replace(hour=23, minute=45), "abandon"),
        ("recent", 5, START + timedelta(days=1), "abandon"),
        ("unexpired", 6, START + timedelta(days=2), "abandon"),
    ):
        state = await practice(game, user, at)
        choice = {"id": "archive"} if action == "action" else {}
        await mutate(game, state.launch_token, state, action, choice, key=key, now=at)
    before = await game.database.read(protected)
    assert practice_archive.archive_practice(game.settings.database_path)["replies"] == 3
    result = practice_archive.archive_practice(
        game.settings.database_path, archive=tmp_path / "practice.jsonl.gz", prune_before=CUTOFF
    )
    assert result["deleted"] == 1
    assert {row["operation_id"] for row in await replies(game)} == {"active", "boundary", "recent", "unexpired"}
    assert await game.database.read(protected) == before
    assert (await game.get_death_mission(real_token)).payload == real_state.payload


@pytest.mark.asyncio
async def test_archive_errors_and_failed_delete_preserve_all_replies(game, tmp_path, monkeypatch):
    state = await practice(game, 2)
    await mutate(game, state.launch_token, state, "abandon", now=START)
    original = await replies(game)
    archive = tmp_path / "archive.jsonl.gz"
    archive.write_bytes(b"already exists")
    database = game.settings.database_path
    with pytest.raises(FileExistsError):
        practice_archive.archive_practice(database, archive=archive, prune_before=CUTOFF)
    assert archive.read_bytes() == b"already exists" and await replies(game) == original

    verify = practice_archive._verify

    def corrupt(connection, parameters, stream):
        stream.truncate(4)
        verify(connection, parameters, stream)

    with monkeypatch.context() as patch:
        patch.setattr(practice_archive, "_verify", corrupt)
        with pytest.raises(EOFError):
            practice_archive.archive_practice(database, archive=tmp_path / "broken.gz", prune_before=CUTOFF)
    assert not (tmp_path / "broken.gz").exists()
    assert await replies(game) == original

    await game.database.transaction(lambda c: c.execute(
        "CREATE TRIGGER block_delete BEFORE DELETE ON death_mission_practice_actions "
        "BEGIN SELECT RAISE(ABORT, 'blocked'); END"
    ))
    with pytest.raises(sqlite3.IntegrityError, match="blocked"):
        practice_archive.archive_practice(database, archive=tmp_path / "verified.gz", prune_before=CUTOFF)
    assert await replies(game) == original
