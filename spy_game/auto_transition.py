"""Persist the one-off S1 → S2 handover and run it inside the game's SQLite writer."""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from time_utils import moscow_iso, moscow_now
from . import seasons


def plan(conn):
    return conn.execute("SELECT * FROM spy_season_transition WHERE id=2").fetchone()


def schedule(conn, db, start, backup_dir, now, *, reset_economy=False):
    existing = plan(conn)
    source = str(db.resolve(strict=True))
    folder = backup_dir.resolve(strict=True)
    if existing:
        if (existing["db_path"], existing["start_at"], existing["backup_dir"]) != (
            source,
            moscow_iso(start),
            str(folder),
        ):
            raise ValueError("Уже есть другой план перехода")
        if existing["reset_economy"] == reset_economy:
            return
        if existing["reset_economy"]:
            raise ValueError("План уже включает сброс экономики. Сначала отмените план.")
    if seasons.schedule(conn):
        raise ValueError("Переход уже начат")
    if not folder.is_dir() or folder.stat().st_mode & 0o077:
        raise ValueError("Для копий укажите закрытый каталог с правами 0700")
    start = datetime.fromisoformat(moscow_iso(start))
    if start.weekday() or start.time() != datetime.min.time():
        raise ValueError("Старт должен приходиться на понедельник 00:00 МСК")
    drain = start - timedelta(minutes=45)
    if now >= drain:
        raise ValueError("Назначьте переход до начала 45-минутного окна")
    # Verify permissions and hard links on the actual backup filesystem.
    with TemporaryDirectory(dir=folder) as temp:
        probe = Path(temp) / "probe"
        probe.touch(mode=0o600)
        os.link(probe, Path(temp) / "linked")
    if existing:
        # Explicit opt-in before drain. Require a fresh acknowledgement by the writer.
        conn.execute(
            "UPDATE spy_season_transition SET reset_economy=1,first_seen_at=NULL WHERE id=2"
        )
        return
    conn.execute(
        """INSERT INTO spy_season_transition
           (id,db_path,drain_at,freeze_at,start_at,backup_dir,reset_economy)
           VALUES(2,?,?,?,?,?,?)""",
        (
            source,
            moscow_iso(drain),
            moscow_iso(start - timedelta(minutes=5)),
            moscow_iso(start),
            str(folder),
            int(reset_economy),
        ),
    )


def advance(conn, db, now=None):
    """Call in a dedicated BEGIN IMMEDIATE transaction, before any other writes.

    A scheduled handover never relies on an SSH session. Each completed stage
    survives restarts. A delayed or failed backup cannot close S1 after midnight.
    """
    info = plan(conn)
    if not info or info["backup_path"]:
        return
    stamp = now or moscow_now()
    current = moscow_iso(stamp)
    if current >= info["start_at"]:
        return
    # Backups restored for inspection must never execute the production plan.
    if str(db.resolve(strict=True)) != info["db_path"]:
        return
    if not info["first_seen_at"]:
        conn.execute("UPDATE spy_season_transition SET first_seen_at=? WHERE id=2", (current,))
    if current < info["drain_at"]:
        return
    season = seasons.schedule(conn)
    if not season:
        seasons.prepare(conn, datetime.fromisoformat(info["start_at"]), stamp)
        return "draining"  # commit the pause before taking a backup
    if season["start_at"] != info["start_at"] or season["frozen_at"]:
        raise ValueError("План перехода расходится с состоянием S1")
    if current < info["freeze_at"] or seasons.blockers(conn):
        return
    target = (
        Path(info["backup_dir"]) / f"spy-before-s2-{info['start_at'][:10]}-{uuid4().hex}.sqlite3"
    )
    backup(db, target)
    seasons.freeze(conn, now or moscow_now(), reset_economy=bool(info["reset_economy"]))
    conn.execute("UPDATE spy_season_transition SET backup_path=? WHERE id=2", (str(target),))
    return "frozen"


def open_db(path, mode="ro"):
    uri = path.resolve(strict=True).as_uri()
    conn = sqlite3.connect(f"{uri}?mode={mode}", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def backup(source, target):
    """A second connection sees all commits before the writer acquired BEGIN IMMEDIATE."""
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.lexists(str(target) + suffix):
            raise ValueError(
                "Файл копии или его служебные файлы уже существуют. Укажите новый путь"
            )
    with TemporaryDirectory(prefix=".season-", dir=target.parent) as temp:
        staged = Path(temp) / "backup.sqlite3"
        with closing(open_db(source)) as reader, closing(sqlite3.connect(staged)) as copy:
            reader.backup(copy)
            # Produce a standalone database even when the game is in WAL mode.
            copy.execute("PRAGMA journal_mode=DELETE")
        with closing(open_db(staged)) as check:
            if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError("Нарушена целостность резервной копии")
            if check.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("Нарушены внешние ключи резервной копии")
        staged.chmod(0o600)
        # Publish only a complete copy. link() refuses an existing destination
        # even if it appeared during backup or verification.
        os.link(staged, target)
