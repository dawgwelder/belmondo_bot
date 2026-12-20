"""Observe first-promotion bottlenecks in S2. Never change prices or award items."""

from datetime import date, timedelta

from time_utils import moscow_iso


def observe(connection, now) -> bool:
    """Sample available inventory on the first tick of a Moscow day, in the caller's transaction."""
    stamp = moscow_iso(now)
    day = stamp[:10]
    if not connection.execute(
        """SELECT 1 FROM spy_seasons
           WHERE id=2 AND frozen_at IS NOT NULL AND closed_at IS NULL
             AND start_at<=? AND ?<end_at
             AND NOT EXISTS (SELECT 1 FROM season_observation_days WHERE day>=?)""",
        (stamp, stamp, day),
    ).fetchone():
        return False
    connection.execute("INSERT INTO season_observation_days(day,sampled_at) VALUES (?,?)", (day, stamp))
    connection.execute(
        """INSERT INTO season_observation_profiles(day,user_id,agency_level)
           SELECT ?, u.user_id, u.agency_level
           FROM users u JOIN user_agents a ON a.user_id=u.user_id AND a.agent_type='informant'
           WHERE u.reputation=0 AND a.amount>=30
             AND (SELECT COUNT(*) FROM user_agents t WHERE t.user_id=u.user_id
                  AND t.agent_type IN ('operative','observer','courier') AND t.amount>0)<3""",
        (day,),
    )
    return True


def eligible_count(connection, through: str | None = None) -> int:
    """Count unique players matching all seven dates ending on 'through' (default: latest sample)."""
    return connection.execute(
        """WITH period AS (
               SELECT COALESCE(?, MAX(day)) AS last_day FROM season_observation_days
           ), candidates AS (
               SELECT user_id FROM season_observation_profiles, period
               WHERE day BETWEEN date(last_day,'-6 days') AND last_day
               GROUP BY user_id,agency_level HAVING COUNT(*)=7
           )
           SELECT COUNT(DISTINCT h.user_id)
           FROM event_history h JOIN game_events e ON e.id=h.event_id CROSS JOIN period
           WHERE h.user_id IN (SELECT user_id FROM candidates)
             AND substr(h.created_at,1,10) BETWEEN date(last_day,'-6 days') AND last_day
             AND e.season_week IS NOT NULL AND e.message_id IS NOT NULL
             AND json_valid(e.payload_json) AND json_extract(e.payload_json,'$.manual')=0""",
        (through,),
    ).fetchone()[0]


def report(connection, season, now) -> str:
    """The CLI compares complete dates only. Missing dates cannot prove a seven-day streak."""
    today = moscow_iso(now)[:10]
    if not season or not season["frozen_at"] or today < season["start_at"][:10]:
        return ""
    last = date.fromisoformat(min(today, season["end_at"][:10])) - timedelta(days=1)
    days, recent = connection.execute(
        """SELECT COUNT(*), COUNT(*) FILTER (WHERE day>=date(?,'-6 days'))
           FROM season_observation_days WHERE day<=?""",
        (last.isoformat(), last.isoformat()),
    ).fetchone()
    count = eligible_count(connection, last.isoformat()) if recent == 7 else None
    label = "данных пока мало"
    if days >= 14 and count is not None:
        label = "порог достигнут" if count >= 3 else "порог не достигнут"
    players = count if count is not None else "нет полной недели"
    return (
        f"\nУчебная тройка · полных дней с замером {days} · подходят за 7 дней {players} · {label}. Скидка выключена."
    )
