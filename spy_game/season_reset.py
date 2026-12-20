"""Reset spendable resources inside the verified S1 freeze transaction."""
from __future__ import annotations

import sqlite3
from datetime import datetime

from time_utils import moscow_iso


def economy_start(c: sqlite3.Connection) -> str | None:
    """First allowed timestamp for new purchases, or None for a continuous career."""
    row = c.execute(
        "SELECT start_at FROM spy_seasons WHERE id=2 AND economy_reset_at IS NOT NULL"
    ).fetchone()
    return row[0] if row else None


def _close_previews(c: sqlite3.Connection, stamp: str) -> None:
    # All real events have finished. Losing/abandoned browser sessions may
    # still be 'ready' until their next visit. Never run a payout here.
    for table in ("intercept_game_runs", "dead_drop_game_runs", "find_mole_game_runs"):
        c.execute(
            f"UPDATE {table} SET status='expired', completed_at=? WHERE status='ready'",
            (stamp,),
        )
    c.execute(
        """UPDATE death_mission_runs SET status='expired', revision=revision+1,
                  armed_at=NULL, completed_at=? WHERE status IN ('preview','armed')""",
        (stamp,),
    )
    c.execute(
        """UPDATE event_participants SET status='resolved', updated_at=?,
                  payload_json=json_remove(payload_json,'$.confirmation_token',
                                           '$.confirmation_expires_at','$.preview_id')
           WHERE status='pending' AND event_id IN
              (SELECT id FROM game_events WHERE event_type='death_operation')""",
        (stamp,),
    )
    c.execute(
        """UPDATE death_mission_practice SET status='timed_out', revision=revision+1,
                  state_json=json_set(state_json,'$.phase','done','$.outcome','timed_out'),
                  expires_at=min(expires_at,?) WHERE status='in_run'""",
        (stamp,),
    )


def reset_economy(c: sqlite3.Connection, now: datetime) -> None:
    """Called only by seasons.freeze after checking blockers, S1 rows and medals.

    The caller owns BEGIN IMMEDIATE and the commit. No deletes from journals:
    their operation IDs must remain unique, even across a reset.
    """
    stamp = moscow_iso(now)
    if (
        not c.in_transaction
        or not c.execute(
            """SELECT 1 FROM spy_seasons WHERE id=2 AND frozen_at IS NULL
               AND economy_reset_at IS NULL AND start_at>=?""",
            (stamp,),
        ).fetchone()
    ):
        raise ValueError("Сброс допустим только при первой фиксации S1")
    if c.execute(
        """SELECT 1 FROM users u LEFT JOIN season_standings s
           ON s.user_id=u.user_id AND s.season_id=1
           WHERE s.user_id IS NULL OR s.reputation IS NOT u.reputation
              OR s.agency_level IS NOT u.agency_level
              OR s.total_agents IS NOT coalesce(
                  (SELECT sum(amount) FROM user_agents a WHERE a.user_id=u.user_id),0)
           LIMIT 1"""
    ).fetchone():
        raise ValueError("Сброс запрещён до полной фиксации состава S1")
    if c.execute(
        """SELECT 1 FROM death_mission_stakes s WHERE NOT EXISTS (
               SELECT 1 FROM death_mission_ledger l
               WHERE l.run_id=s.run_id AND l.action='settle') LIMIT 1"""
    ).fetchone():
        raise ValueError("Остались нерассчитанные ставки смертельных операций")

    _close_previews(c, stamp)
    # Inventory and progression triggers also fire on administrative changes.
    # Retain queued gameplay/backfill facts and discard only synthetic snapshots.
    tail = c.execute("SELECT coalesce(max(id),0) FROM achievement_queue").fetchone()[0]
    c.execute("DELETE FROM equipped_items")
    c.execute("DELETE FROM item_durability")
    c.execute("DELETE FROM user_items")
    c.execute("DELETE FROM user_agents")
    c.execute(
        """UPDATE users SET reputation=0, agency_level=0, updated_at=?
           WHERE reputation<>0 OR agency_level<>0""",
        (stamp,),
    )
    c.execute(
        "DELETE FROM achievement_queue WHERE id>? AND kind IN ('inventory','progress')",
        (tail,),
    )
    if c.execute(
        """SELECT 1 WHERE EXISTS (SELECT 1 FROM user_agents)
           OR EXISTS (SELECT 1 FROM user_items) OR EXISTS (SELECT 1 FROM equipped_items)
           OR EXISTS (SELECT 1 FROM item_durability)
           OR EXISTS (SELECT 1 FROM users WHERE reputation<>0 OR agency_level<>0)"""
    ).fetchone():
        raise ValueError("Не все ресурсы S1 обнулены")
    marker = c.execute(
        "UPDATE spy_seasons SET economy_reset_at=? WHERE id=2 AND economy_reset_at IS NULL",
        (stamp,),
    )
    if marker.rowcount != 1:
        raise ValueError("Не удалось сохранить отметку о сбросе S1")
