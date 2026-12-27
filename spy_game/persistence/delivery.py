"""Pending Telegram work, changed on the same connection as its game event."""
from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import asdict
from datetime import datetime, timedelta

from ..models import ExpiredEvent, MoleCaseTemplate, MoleSuspect, SpawnEvent
from .base import _datetime, _iso

logger = logging.getLogger("Belmondo Logger")


def enqueue(connection: sqlite3.Connection, event: SpawnEvent, now: datetime) -> None:
    # Preserve generated cases and lore verbatim across restarts without a
    # second generation request. The snapshot is deleted on successful attach.
    payload = asdict(event)
    payload["expires_at"] = _iso(event.expires_at)
    connection.execute(
        "INSERT INTO event_delivery(event_id, kind, next_attempt_at, payload_json) "
        "VALUES (?, 'publish', ?, ?)",
        (event.event_id, _iso(now), json.dumps(payload, ensure_ascii=False)),
    )


def _restore_event(payload: str) -> SpawnEvent:
    data = json.loads(payload)
    data["expires_at"] = _datetime(data["expires_at"])
    for field in ("lore_context", "recent_narratives"):
        data[field] = tuple(data[field])
    case = data["mole_case"]
    if case:
        for field in ("clues", "solution_tags"):
            case[field] = tuple(case[field])
        case["suspects"] = tuple(
            MoleSuspect(**{**s, "evidence_tags": tuple(s["evidence_tags"])})
            for s in case["suspects"]
        )
        data["mole_case"] = MoleCaseTemplate(**case)
    return SpawnEvent(**data)


def pending_publications(connection, now_value, allowed_chat_ids):
    if not allowed_chat_ids:
        return ()
    placeholders = ",".join("?" for _ in allowed_chat_ids)
    rows = connection.execute(
        f"""SELECT d.payload_json, e.id, e.chat_id, e.event_type, e.expires_at
            FROM event_delivery d
            JOIN game_events e ON e.id = d.event_id
            JOIN chat_state c ON c.chat_id = e.chat_id
            WHERE d.kind='publish' AND d.next_attempt_at <= ? AND c.enabled = 1
              AND e.status='active' AND e.message_id IS NULL AND e.expires_at > ?
              AND e.chat_id IN ({placeholders})
            ORDER BY d.next_attempt_at, d.event_id LIMIT 20""",
        (now_value, now_value, *sorted(allowed_chat_ids)),
    )
    pending = []
    for row in rows.fetchall():
        try:
            event = _restore_event(row["payload_json"])
            if (
                event.event_id != row["id"]
                or event.chat_id != row["chat_id"]
                or event.event_type != row["event_type"]
                or event.expires_at != _datetime(row["expires_at"])
            ):
                raise ValueError("publication does not match stored event")
        except (KeyError, TypeError, ValueError):
            # Do not publish a corrupt snapshot or keep it ahead of other
            # chats. Normal expiry will remove it without charging activity.
            logger.warning(
                "spy_game: invalid queued publication event_id=%s", row["id"]
            )
            defer(connection, row["id"], "publish", _datetime(row["expires_at"]))
            continue
        pending.append(event)
    return tuple(pending)


def pending_closures(connection, now_value):
    rows = connection.execute(
        """SELECT e.id, e.chat_id, e.message_id, e.event_type, e.status
           FROM event_delivery d JOIN game_events e ON e.id = d.event_id
           WHERE d.kind='close' AND d.next_attempt_at <= ?
           ORDER BY d.next_attempt_at, d.event_id LIMIT 20""",
        (now_value,),
    )
    return tuple(
        ExpiredEvent(
            row["id"],
            row["chat_id"],
            row["message_id"],
            row["event_type"],
            cancelled=row["status"] == "cancelled",
        )
        for row in rows
    )


def queue_progress(connection, event_id, now):
    connection.execute(
        """INSERT INTO event_delivery(event_id, kind, next_attempt_at)
           SELECT id, 'progress', ? FROM game_events
           WHERE id=? AND status='active' AND message_id IS NOT NULL
           ON CONFLICT(event_id) DO UPDATE SET next_attempt_at=excluded.next_attempt_at
           WHERE kind='progress'""",
        (_iso(now + timedelta(seconds=5)), event_id),
    )


def pending_edits(connection, now):
    # Give the original callback time to attach the formatted result first.
    return connection.execute(
        """SELECT d.event_id, d.kind, e.chat_id, e.message_id, e.event_type
           FROM event_delivery d CROSS JOIN game_events e ON e.id=d.event_id
           WHERE d.kind IN ('result','progress') AND d.next_attempt_at <= ?
             AND (d.kind='progress' OR d.payload_json IS NOT NULL OR e.resolved_at <= ?)
           ORDER BY d.next_attempt_at, d.event_id LIMIT 20""",
        (_iso(now), _iso(now - timedelta(seconds=10))),
    ).fetchall()


def claim_result(connection, event_id, text, now):
    if not claim(connection, event_id, "result", now):
        return None
    if text is not None:
        connection.execute(
            "UPDATE event_delivery SET payload_json=json_quote(?) WHERE event_id=?",
            (text, event_id),
        )
    return connection.execute(
        """SELECT e.chat_id, e.message_id, e.event_type, u.username,
                  json_extract(d.payload_json, '$') AS text
           FROM event_delivery d JOIN game_events e ON e.id=d.event_id
           LEFT JOIN users u ON u.user_id=e.winner_user_id
           WHERE d.event_id=?""",
        (event_id,),
    ).fetchone()


def claim(connection, event_id, kind, now):
    """Lease an edit or send for longer than the adapter's network timeout."""
    now_value = _iso(now)
    return (
        connection.execute(
            """UPDATE event_delivery SET next_attempt_at=?
           WHERE event_id=? AND kind=? AND next_attempt_at <= ?
             AND (kind!='publish' OR EXISTS (
               SELECT 1 FROM game_events e JOIN chat_state c ON c.chat_id=e.chat_id
               WHERE e.id=event_delivery.event_id AND c.enabled=1 AND e.status='active'
                 AND e.message_id IS NULL AND e.expires_at > ?
             ))""",
            (_iso(now + timedelta(seconds=60)), event_id, kind, now_value, now_value),
        ).rowcount
        == 1
    )


def defer(connection, event_id, kind, retry_at):
    connection.execute(
        "UPDATE event_delivery SET next_attempt_at=? WHERE event_id=? AND kind=?",
        (_iso(retry_at), event_id, kind),
    )


def complete(connection, event_id, kind):
    connection.execute(
        "DELETE FROM event_delivery WHERE event_id=? AND kind=?", (event_id, kind)
    )
