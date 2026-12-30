"""Offline export of expired practice replies. Only --archive plus --prune-before rotates."""

import argparse
import gzip
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import date, datetime, time
from pathlib import Path

from time_utils import MOSCOW, moscow_iso, moscow_now
from .death_mission_repository import TERMINAL, dump


_ELIGIBLE = f"""
    FROM death_mission_practice_actions
    WHERE run_id IN (
        SELECT id FROM death_mission_practice
        WHERE status IN ({','.join('?' for _ in TERMINAL)})
          AND julianday(expires_at) < julianday(?)
    )
"""


def _records(connection, parameters):
    query = "SELECT run_id, operation_id, request_hash, response_json " + _ELIGIBLE + " ORDER BY run_id, operation_id"
    for row in connection.execute(query, parameters):
        yield (dump(dict(row)) + "\n").encode()


def _verify(connection, parameters, stream):
    stream.seek(0)
    with gzip.GzipFile(fileobj=stream, mode="rb") as decoded:
        for expected in _records(connection, parameters):
            if decoded.readline() != expected:
                raise ValueError("Архив не совпадает с исходными записями")
        if decoded.read(1):
            raise ValueError("В архиве есть лишние записи")


def _archive(connection, parameters, destination):
    with tempfile.NamedTemporaryFile(dir=destination.parent) as output:
        with gzip.GzipFile(fileobj=output, mode="wb", filename="", mtime=0) as compressed:
            compressed.writelines(_records(connection, parameters))
        output.flush()
        os.fsync(output.fileno())
        _verify(connection, parameters, output)
        # Publish only a complete archive. A concurrent file or a previous backup
        # must never be replaced, even if it appeared during verification.
        os.link(output.name, destination)
        directory = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        return os.fstat(output.fileno()).st_size


def archive_practice(database: Path, *, archive: Path | None = None, prune_before: date | None = None):
    rotate = archive is not None and prune_before is not None
    uri = database.resolve(strict=True).as_uri() + ("?mode=rw" if rotate else "?mode=ro")
    cutoff = moscow_now()
    if prune_before is not None:
        cutoff = min(cutoff, datetime.combine(prune_before, time.min, tzinfo=MOSCOW))
    parameters = (*sorted(TERMINAL), moscow_iso(cutoff))
    with closing(sqlite3.connect(uri, uri=True, isolation_level=None)) as connection, connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE" if rotate else "BEGIN")
        stats = dict(connection.execute(
            "SELECT COUNT(DISTINCT run_id) AS runs, COUNT(*) AS replies, "
            "COALESCE(SUM(length(CAST(response_json AS BLOB))), 0) AS response_bytes " + _ELIGIBLE,
            parameters,
        ).fetchone())
        stats.update(cutoff=moscow_iso(cutoff), mode="dry-run", deleted=0)
        if archive is not None:
            size = _archive(connection, parameters, archive)
            stats.update(mode="archive", archive_bytes=size)
        if rotate:
            deleted = connection.execute("DELETE " + _ELIGIBLE, parameters).rowcount
            if deleted != stats["replies"]:
                raise ValueError("Число удалённых записей не совпало с архивом")
            stats.update(mode="rotate", deleted=deleted)
        return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="Существующая база SQLite")
    parser.add_argument("--archive", type=Path, help="Новый файл .jsonl.gz. Без файла только оценка.")
    parser.add_argument("--prune-before", type=date.fromisoformat, metavar="YYYY-MM-DD",
                        help="До 00:00 МСК этой даты. Только вместе с --archive удаляет сохранённые ответы.")
    print(json.dumps(archive_practice(**vars(parser.parse_args()))))


if __name__ == "__main__":
    main()
