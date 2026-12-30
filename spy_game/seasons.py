"""Second Channel standings and score journal, inside a caller-owned transaction."""
from __future__ import annotations

from datetime import datetime, timedelta

from time_utils import MOSCOW, moscow_iso
from .achievements import SEASON_AWARDS
from .persistence.achievements import AchievementsRepository
from .persistence.economy import EconomyRepository

WEEK = timedelta(days=7)
S1_RARE = (
    "analyst",
    "saboteur",
    "sleeper",
    "double_agent",
    "resident",
    "illegal_agent",
    "ghost_agent",
    "intelligence_director",
)
# One score per user and source, regardless of inventory or the number of drops.
LANES = {
    "exchange": ("Обмен", 3, 3, "development"),
    "growth": ("Повышение или 4-й обмен", 5, 1, "development"),
    "net": ("Набор", 1, 4, "events"),
    "team": ("Группа", 2, 2, "events"),
    "chase": ("Погоня", 2, 2, "events"),
    "intel": ("Разведка", 1, 5, "investigations"),
    "case": ("Дело недели", 5, 1, "investigations"),
    "contract": ("Контракт недели", 4, 1, "contract"),
}
CONTRACTS = {
    1: ("Новые связи", ("exchange", "net", "intel")),
    2: ("Наблюдатели", ("exchange", "team", "intel")),
    3: ("Быстрый набор", ("exchange", "net", "chase")),
    4: ("По горячим следам", ("exchange", "chase", "intel")),
    5: ("Сбор группы", ("exchange", "net", "team")),
    6: ("Выход из кольца", ("exchange", "team", "chase")),
}
RANGE_LANES = {"net", "team", "chase", "intel"}
RESULTS = {
    ("handler", "exchanged"): "exchange",
    ("npc", "exchanged"): "exchange",
    ("recruitment", "won"): "net",
    ("cooperative_operation", "rewarded"): "team",
    ("chase", "rewarded"): "chase",
    ("find_mole", "won"): "intel",
    ("dead_drop", "won"): "intel",
    ("intercept", "won"): "intel",
    ("intercept", "correct"): "intel",
}


def schedule(c):
    return c.execute("SELECT * FROM spy_seasons WHERE id=2").fetchone()


def paused(c, now):
    row = schedule(c)
    return bool(row and (not row["frozen_at"] or moscow_iso(now) < row["start_at"]))


def second_channel(c, now):
    row = schedule(c)
    return bool(row and row["frozen_at"] and moscow_iso(now) >= row["start_at"])


def active_week(c, now):
    row = schedule(c)
    if not row or not row["frozen_at"] or row["closed_at"]:
        return None
    age = now - datetime.fromisoformat(row["start_at"])
    if timedelta(0) <= age < 6 * WEEK:
        return age // WEEK + 1
    return None


def entry_closed(c, event, now):
    if not event["entry_deadline"] or moscow_iso(now) < event["entry_deadline"]:
        return False
    return paused(c, now) or (
        event["season_week"] is not None and active_week(c, now) != event["season_week"]
    )


def prepare(c, start, now):
    """Stop new events and wagers, leaving in-flight operations playable."""
    start = datetime.fromisoformat(moscow_iso(start))
    if start.weekday() != 0 or any((start.hour, start.minute, start.second, start.microsecond)):
        raise ValueError("Начало должно приходиться на понедельник 00:00 МСК")
    row = schedule(c)
    if row:
        if row["start_at"] != moscow_iso(start):
            raise ValueError("Для S2 уже указана другая дата")
        return
    if start <= now:
        raise ValueError("Нельзя назначить начало задним числом")
    c.execute(
        "INSERT INTO spy_seasons(id,start_at,end_at) VALUES(2,?,?)",
        (moscow_iso(start), moscow_iso(start + 6 * WEEK)),
    )
    # An already extended legacy lock may keep its advertised time, but no
    # further chain of entrants can extend the drain indefinitely.
    c.execute(
        """UPDATE game_events SET entry_deadline=coalesce(entry_deadline,expires_at)
                 WHERE status='active'"""
    )


def blockers(c):
    queries = {
        "events": "SELECT count(*) FROM game_events WHERE status='active'",
        "publications": "SELECT count(*) FROM event_delivery WHERE kind='publish'",
        "duels": "SELECT count(*) FROM spy_duels WHERE status IN ('choosing','pending')",
        "duel_history": """SELECT count(*) FROM spy_duels d
            WHERE status IN ('resolved','refunded') AND
            (SELECT count(*) FROM spy_duel_history WHERE duel_id=d.id)<>1""",
        "missions": "SELECT count(*) FROM death_mission_runs WHERE status='in_run'",
        "reserves": """SELECT count(*) FROM death_mission_ledger r
            WHERE action='reserve' AND NOT EXISTS (SELECT 1 FROM death_mission_ledger
                WHERE run_id=r.run_id AND action='settle')""",
    }
    return {key: n for key, sql in queries.items() if (n := c.execute(sql).fetchone()[0])}


def progress(c, uid, metric, value, timestamp):
    """Use the existing archive and title picker, never auto-equip a medal."""
    AchievementsRepository.peak(c, uid, metric, value)
    for award in SEASON_AWARDS:
        if award.metric == metric and value >= award.target:
            c.execute(
                """INSERT OR IGNORE INTO user_achievements
                         (user_id,achievement_id,unlocked_at) VALUES(?,?,?)""",
                (uid, award.id, timestamp),
            )


def _medals(c, sid, timestamp):
    for uid, rank in c.execute(
        """SELECT user_id, rank FROM season_standings
                                 WHERE season_id=? AND rank <= 3""",
        (sid,),
    ):
        medal = ("gold", "silver", "bronze")[rank - 1]
        progress(c, uid, f"s{sid}{medal}", 1, timestamp)


def _veterans(c, stamp):
    # Membership or opening an empty profile alone is not participation.
    # A recorded attempt counts even if the player lost the entire network.
    players = c.execute(
        """SELECT user_id FROM season_standings WHERE season_id=1 AND (
            rank<=3 OR total_agents>0 OR reputation>0 OR agency_level>0 OR user_id IN (
                SELECT user_id FROM user_items WHERE amount>0
                UNION ALL SELECT user_id FROM event_history WHERE user_id IS NOT NULL
                UNION ALL SELECT user_id FROM event_participants
                UNION ALL SELECT user_id FROM intercept_game_runs
                UNION ALL SELECT user_id FROM dead_drop_game_runs
                UNION ALL SELECT user_id FROM find_mole_game_runs
                UNION ALL SELECT r.user_id FROM death_mission_ledger l
                    JOIN death_mission_runs r ON r.id=l.run_id WHERE l.action='reserve'
                UNION ALL SELECT user_id FROM economy_history
                UNION ALL SELECT user_id FROM agency_history
                UNION ALL SELECT user_id FROM slot_spins
                UNION ALL SELECT challenger_user_id FROM spy_duel_history
                UNION ALL SELECT opponent_user_id FROM spy_duel_history
            )
        )"""
    )
    for (uid,) in players:
        progress(c, uid, "s1veteran", 1, stamp)


def freeze(c, now, *, reset_economy=False):
    """Freeze the complete S1 ordering exactly once, including empty profiles."""
    row = schedule(c)
    if not row or row["rules_version"] != 1:
        raise ValueError("Сначала подготовьте переход S1 → S2")
    if row["frozen_at"]:
        return False
    if moscow_iso(now) > row["start_at"]:
        raise ValueError("Срок запуска прошёл. Перенесите старт до фиксации S1")
    if pending := blockers(c):
        raise ValueError(f"Есть незакрытые обязательства {pending}")
    first = EconomyRepository.get_leaderboard(c, -1, rare_agents=S1_RARE)
    if first != EconomyRepository.get_leaderboard(c, -1):
        raise ValueError("Порядок S1 расходится с текущей таблицей")
    expected = [
        (
            1,
            r.user_id,
            r.rank,
            r.display_name,
            r.agency_level,
            r.reputation,
            r.rare_agents,
            r.total_agents,
            None,
        )
        for r in first
    ]
    c.executemany("INSERT INTO season_standings VALUES(?,?,?,?,?,?,?,?,?)", expected)
    actual = [
        tuple(r)
        for r in c.execute("SELECT * FROM season_standings WHERE season_id=1 ORDER BY rank")
    ]
    if actual != expected or len(actual) != c.execute("SELECT count(*) FROM users").fetchone()[0]:
        raise ValueError("Не все места S1 подтверждены")
    if c.execute("SELECT 1 FROM season_scores LIMIT 1").fetchone():
        raise ValueError("Журнал S2 не пуст")
    _medals(c, 1, moscow_iso(now))
    _veterans(c, moscow_iso(now))
    if reset_economy:
        from . import season_reset

        season_reset.reset_economy(c, now)
    c.execute("UPDATE spy_seasons SET frozen_at=? WHERE id=2", (moscow_iso(now),))
    return True


def _weeks(c, uid):
    weeks = [0] * 6
    for week, points in c.execute(
        "SELECT week,sum(points) FROM season_scores WHERE user_id=? GROUP BY week", (uid,)
    ):
        weeks[week - 1] = points
    return weeks


def best_five(weeks):
    return sum(weeks) - min(weeks)


def _counts(c, uid, week):
    return dict(
        c.execute(
            """SELECT lane,count(*) FROM season_scores
            WHERE user_id=? AND week=? AND points>0 GROUP BY lane""",
            (uid, week),
        )
    )


def contract_brief(week):
    """Public route, without a player's checkmarks."""
    title, steps = CONTRACTS[week]
    return title + " · " + " + ".join(LANES[step][0].lower() for step in steps)


def _contract(week, counts):
    title, steps = CONTRACTS[week]
    return dict(
        title=title,
        description=" · ".join(("✓ " if step in counts else "") + LANES[step][0] for step in steps),
        count=sum(step in counts for step in steps),
        limit=len(steps),
        completed="contract" in counts,
    )


def _record(c, uid, week, lane, source, stamp, *, kind="event", correct=True):
    counts = _counts(c, uid, week)
    # A fourth paid exchange is an alternative to promotion, never a second bonus.
    if lane == "exchange" and counts.get(lane) == LANES[lane][2] and "growth" not in counts:
        lane = "growth"
    _, points, limit, _ = LANES[lane]
    count = counts.get(lane, 0)
    reason = "incorrect" if not correct else "limit" if count >= limit else "earned"
    points = points if reason == "earned" else 0
    weeks = _weeks(c, uid)
    before = best_five(weeks)
    weeks[week - 1] += points
    wrote = c.execute(
        """INSERT INTO season_scores
        (season_id,user_id,week,lane,source_kind,source_id,points,delta,reason,created_at)
        VALUES(2,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(season_id,user_id,source_kind,source_id) DO NOTHING""",
        (uid, week, lane, kind, source, points, best_five(weeks) - before, reason, stamp),
    )
    if not wrote.rowcount or not points:
        return
    counts[lane] = count + 1
    progress(c, uid, "s2steady", sum(n > 0 for n in weeks), stamp)
    if kind == "case":
        solved = c.execute(
            """SELECT count(*) FROM season_scores
            WHERE user_id=? AND lane='case' AND points>0""",
            (uid,),
        ).fetchone()[0]
        progress(c, uid, "s2cases", solved, stamp)
    if lane in RANGE_LANES:
        progress(c, uid, "s2range", len(RANGE_LANES.intersection(counts)), stamp)
    # Only a newly qualified step can finish the route. The award has its own
    # idempotency key and delta, including when week six displaces another week.
    _, steps = CONTRACTS[week]
    if not count and lane in steps and all(step in counts for step in steps):
        _record(c, uid, week, "contract", str(week), stamp, kind="contract")


def score_case(c, user_id, week, correct, now):
    if week != active_week(c, now):
        raise ValueError("Дело этой недели недоступно")
    _record(c, user_id, week, "case", str(week), moscow_iso(now), kind="case", correct=correct)


def drain(c):
    """Project charged operations and published server outcomes before commit."""
    actions = c.execute(
        """SELECT source_kind,source_id,user_id,lane,created_at
           FROM season_development_pending ORDER BY rowid"""
    ).fetchall()
    for kind, source, uid, lane, stamp in actions:
        if week := active_week(c, datetime.fromisoformat(stamp)):
            _record(c, uid, week, lane, str(source), stamp, kind=kind)
    if actions:
        c.execute("DELETE FROM season_development_pending")
    pending = c.execute("SELECT event_id FROM season_pending").fetchall()
    if not pending:
        return
    for (event_id,) in pending:
        rows = c.execute(
            """SELECT h.user_id,e.season_week,e.event_type,h.outcome,h.created_at
            FROM game_events e JOIN event_history h ON h.event_id=e.id
            JOIN spy_seasons s ON s.id=e.season_id
            WHERE e.id=? AND e.message_id IS NOT NULL AND e.season_week IS NOT NULL
              AND e.status<>'cancelled' AND h.user_id IS NOT NULL AND h.event_type=e.event_type
              AND h.chat_id=e.chat_id AND json_extract(e.payload_json,'$.manual')=0
              AND s.closed_at IS NULL ORDER BY h.id""",
            (event_id,),
        )
        seen = set()
        for uid, week, event_type, outcome, stamp in rows:
            lane = RESULTS.get((event_type, outcome))
            if lane and uid not in seen:
                _record(c, uid, week, lane, event_id, stamp)
                seen.add(uid)
    c.execute("DELETE FROM season_pending")


def _live(c):
    # Missing weeks contribute zero. Only six played weeks require dropping one.
    rows = c.execute(
        """WITH weekly AS (
        SELECT user_id,week,sum(points) AS value FROM season_scores
        GROUP BY user_id,week
    ), totals AS (
        SELECT user_id,sum(value)-CASE WHEN count(*)=6 THEN min(value) ELSE 0 END AS score
        FROM weekly GROUP BY user_id
    )
    SELECT t.user_id,rank() OVER (ORDER BY score DESC) AS place,u.username,score
    FROM totals t LEFT JOIN users u ON u.user_id=t.user_id
    WHERE score>0 ORDER BY score DESC,t.user_id"""
    )
    return [
        (uid, place, EconomyRepository.user_label(name, None), score)
        for uid, place, name, score in rows
    ]


def close_if_due(c, now):
    row = schedule(c)
    if not row or not row["frozen_at"] or row["closed_at"] or moscow_iso(now) < row["end_at"]:
        return False
    if c.execute(
        """SELECT 1 FROM game_events WHERE status='active'
                    AND season_week IS NOT NULL LIMIT 1"""
    ).fetchone():
        return False
    # A Telegram send can finish after the last result. Allow the publisher
    # to attach the message before sealing, but never block on a lost send.
    if c.execute(
        """SELECT 1 FROM game_events e
        WHERE season_week=6 AND message_id IS NULL AND status IN ('resolved','expired')
          AND resolved_at>? AND json_extract(payload_json,'$.manual')=0
          AND EXISTS (SELECT 1 FROM event_history h WHERE h.event_id=e.id AND h.user_id IS NOT NULL)
        LIMIT 1""",
        (moscow_iso(now - timedelta(minutes=2)),),
    ).fetchone():
        return False
    drain(c)
    c.executemany(
        """INSERT INTO season_standings
        (season_id,user_id,rank,public_name,score) VALUES(2,?,?,?,?)""",
        _live(c),
    )
    _medals(c, 2, moscow_iso(now))
    c.execute("UPDATE spy_seasons SET closed_at=? WHERE id=2", (moscow_iso(now),))
    return True


def boards(c, uid, closed):
    badges = {
        user: ("gold", "silver", "bronze")[rank - 1] if rank <= 3 else "veteran"
        for user, rank in c.execute(
            """SELECT s.user_id,s.rank FROM season_standings s
               JOIN user_achievements a ON a.user_id=s.user_id
               WHERE s.season_id=1 AND a.achievement_id='s1veteran'"""
        )
    }
    career = [
        dict(
            rank=r.rank,
            name=r.display_name,
            mine=r.user_id == uid,
            legacy=badges.get(r.user_id),
            agency_level=r.agency_level,
            reputation=r.reputation,
            rare_agents=r.rare_agents,
            total_agents=r.total_agents,
        )
        for r in EconomyRepository.get_leaderboard(c, -1)
        if r.rank <= 10 or r.user_id == uid
    ]
    archive = [
        dict(
            rank=r["rank"],
            name=r["public_name"],
            mine=r["user_id"] == uid,
            legacy=badges.get(r["user_id"]),
            agency_level=r["agency_level"],
            reputation=r["reputation"],
            rare_agents=r["rare_agents"],
            total_agents=r["total_agents"],
        )
        for r in c.execute(
            """SELECT * FROM season_standings
            WHERE season_id=1 AND (rank<=10 OR user_id=?) ORDER BY rank""",
            (uid,),
        )
    ]
    current = (
        c.execute(
            """SELECT user_id,rank,public_name,score FROM season_standings
                           WHERE season_id=2 ORDER BY rank,user_id"""
        )
        if closed
        else _live(c)
    )
    return dict(
        career=career,
        archive=archive,
        current=[
            dict(rank=rank, name=name, mine=user == uid, score=score, legacy=badges.get(user))
            for user, rank, name, score in current
            if rank <= 10 or user == uid
        ],
    )


def summary(c, uid, now):
    row = schedule(c)
    if not row or not row["frozen_at"]:
        return None
    start = datetime.fromisoformat(row["start_at"]).astimezone(MOSCOW)
    week = max(1, min(6, (now - start) // WEEK + 1))
    status = (
        "closed"
        if row["closed_at"]
        else "scheduled"
        if now < start
        else "active"
        if now < start + 6 * WEEK
        else "settling"
    )
    tables = boards(c, uid, status == "closed")
    mine = next((r for r in tables["current"] if r["mine"]), {})
    counts = _counts(c, uid, week)
    history = [
        dict(label=LANES[lane][0], week=w, points=p, delta=d, created_at=t, reason=r)
        for lane, w, p, d, t, r in c.execute(
            """SELECT lane,week,points,delta,created_at,reason
            FROM season_scores WHERE user_id=? ORDER BY id DESC LIMIT 30""",
            (uid,),
        )
    ]
    settling = [
        r[0]
        for r in c.execute(
            """SELECT DISTINCT season_week FROM game_events
        WHERE status='active' AND season_week<? ORDER BY 1""",
            (week + (status == "settling"),),
        )
    ]
    return dict(
        status=status,
        economy_reset=bool(row["economy_reset_at"]),
        legacy=next((r["legacy"] for r in tables["archive"] if r["mine"]), None),
        start_at=row["start_at"],
        end_at=row["end_at"],
        week=week,
        week_end=moscow_iso(start + week * WEEK),
        settling_weeks=settling,
        score=mine.get("score", 0),
        rank=mine.get("rank"),
        weeks=_weeks(c, uid),
        contract=_contract(week, counts),
        progress=[
            dict(label=name, points=points, limit=limit, count=counts.get(key, 0), group=group)
            for key, (name, points, limit, group) in LANES.items()
        ],
        history=history,
        boards=tables,
        case=None,
        epilogue=None,
    )
