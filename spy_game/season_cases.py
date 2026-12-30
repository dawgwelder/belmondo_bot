"""Season 2 weekly cases. The caller authorizes the chat and owns the transaction."""

import json
import secrets
from datetime import timedelta

from time_utils import moscow_iso

from .season_case_content import CHAPTERS, VERSION


def _bridge(conn, chat_id, week, now, week_start):
    chapter = CHAPTERS[week]
    rows = conn.execute(
        "SELECT role, user_id, joined_at FROM season_case_roles WHERE week=? AND chat_id=?",
        (week, chat_id),
    ).fetchall()
    members = {row["role"]: row["user_id"] for row in rows}
    fallback = week_start + timedelta(days=1)
    early = len(rows) == 2 and all(row["joined_at"] < moscow_iso(fallback) for row in rows)
    completed = conn.execute(
        "SELECT COUNT(*) FROM season_cases WHERE week=? AND answered_chat_id=?",
        (week, chat_id),
    ).fetchone()[0]
    public = dict(
        week=week,
        title=chapter.title,
        brief=chapter.brief,
        roles={role: role in members for role in ("signal", "noise")},
        scene=chapter.scene if early else None,
        completed=completed,
        unlocked=early or now >= fallback,
    )
    return public, members


def public_case(conn, chat_id, week, now, week_start):
    """Only these fields may be shared with a group, including after the deadline."""
    public, _ = _bridge(conn, chat_id, week, now, week_start)
    return public


def previous_cases(conn, user_id, current_week):
    """Use the archived personal variant or a brief recap of a missed chapter."""
    rows = {
        row["week"]: row
        for row in conn.execute(
            "SELECT week,puzzle_json,correct FROM season_cases WHERE user_id=? AND week<? ORDER BY week",
            (user_id, current_week),
        )
    }
    result = []
    for week in range(1, current_week):
        chapter = CHAPTERS[week]
        row = rows.get(week)
        puzzle = json.loads(row["puzzle_json"]) if row else {}
        result.append(
            dict(
                week=week,
                title=puzzle.get("title", chapter.title),
                brief=puzzle.get("brief", chapter.brief),
                explanation=puzzle.get("explanation", chapter.reveal),
                correct=bool(row["correct"]) if row and row["correct"] is not None else None,
            )
        )
    return result


def _file(conn, user_id, week, now, unlocked):
    row = conn.execute(
        "SELECT * FROM season_cases WHERE week=? AND user_id=?", (week, user_id)
    ).fetchone()
    if row is None:
        chapter = CHAPTERS[week]
        variant = secrets.randbelow(len(chapter.variants))
        puzzle = dict(chapter.variants[variant], title=chapter.title, brief=chapter.brief)
        puzzle["explanation"] += " " + chapter.reveal
        conn.execute(
            """INSERT INTO season_cases(week, user_id, variant, content_version, puzzle_json, unlocked_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                week,
                user_id,
                variant + 1,
                VERSION,
                json.dumps(puzzle, ensure_ascii=False),
                moscow_iso(now) if unlocked else None,
            ),
        )
    elif unlocked and row["unlocked_at"] is None:
        # A player who has read the transmission keeps it after switching chats.
        conn.execute(
            "UPDATE season_cases SET unlocked_at=? WHERE week=? AND user_id=?",
            (moscow_iso(now), week, user_id),
        )
    else:
        return row
    return conn.execute(
        "SELECT * FROM season_cases WHERE week=? AND user_id=?", (week, user_id)
    ).fetchone()


def _vote(conn, user_id, chat_id):
    row = conn.execute(
        "SELECT choice FROM season_case_votes WHERE chat_id=? AND user_id=?", (chat_id, user_id)
    ).fetchone()
    return row[0] if row else None


def case_view(conn, user_id, chat_id, week, now, week_start, *, readonly=False):
    """Open or resume a private case. A first visit persists the assigned variant."""
    if now < week_start:
        raise ValueError("case is not open")
    public, members = _bridge(conn, chat_id, week, now, week_start)
    unlocked = public.pop("unlocked")
    if readonly:
        row = conn.execute(
            "SELECT * FROM season_cases WHERE week=? AND user_id=?", (week, user_id)
        ).fetchone()
        if row is None:
            return None
    else:
        row = _file(conn, user_id, week, now, unlocked)
    puzzle = json.loads(row["puzzle_json"])
    reveal = row["answer"] is not None or now >= week_start + timedelta(weeks=1)
    return {
        **public,
        "title": puzzle["title"],
        "brief": puzzle["brief"],
        "options": puzzle["options"],
        "clue": puzzle["clue"],
        "network_clue": puzzle["network_clue"] if row["unlocked_at"] else None,
        "unlocked_here": unlocked,
        "unlock_at": moscow_iso(week_start + timedelta(days=1)),
        "my_role": next((role for role, member in members.items() if member == user_id), None),
        "answer": row["answer"],
        "correct": bool(row["correct"]) if row["correct"] is not None else None,
        "explanation": puzzle["explanation"] if reveal else None,
        "vote": _vote(conn, user_id, chat_id) if week == 6 else None,
    }


def act(conn, user_id, chat_id, week, now, week_start, action, choice):
    """Resolve a role, final answer, or finale vote once, including retries from another adapter."""
    if week not in CHAPTERS or chat_id is None or not isinstance(choice, str):
        return "invalid"
    if not week_start <= now < week_start + timedelta(weeks=1):
        return "closed"
    if action == "role" and choice in ("signal", "noise"):
        changed = conn.execute(
            """INSERT INTO season_case_roles(week, chat_id, role, user_id, joined_at)
               VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            (week, chat_id, choice, user_id, moscow_iso(now)),
        ).rowcount
        if changed:
            return "ok"
        own = conn.execute(
            "SELECT role FROM season_case_roles WHERE week=? AND chat_id=? AND user_id=?",
            (week, chat_id, user_id),
        ).fetchone()
        if own is None:
            return "taken"
        return "ok" if own["role"] == choice else "already_joined"

    if action == "vote" and week == 6 and choice in ("rescue", "listen"):
        if not conn.execute(
            "SELECT 1 FROM season_cases WHERE week=6 AND user_id=? AND answer IS NOT NULL",
            (user_id,),
        ).fetchone():
            return "locked"
        conn.execute(
            """INSERT INTO season_case_votes(chat_id, user_id, choice, voted_at)
               VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING""",
            (chat_id, user_id, choice, moscow_iso(now)),
        )
        return "ok" if _vote(conn, user_id, chat_id) == choice else "already_voted"

    if action != "answer":
        return "invalid"
    public = public_case(conn, chat_id, week, now, week_start)
    row = _file(conn, user_id, week, now, public["unlocked"])
    if row["answer"] is not None:
        return "ok" if row["answer"] == choice else "already_answered"
    if row["unlocked_at"] is None:
        return "locked"
    puzzle = json.loads(row["puzzle_json"])
    if not any(option["id"] == choice for option in puzzle["options"]):
        return "invalid"
    correct = choice == puzzle["solution"]
    conn.execute(
        """UPDATE season_cases SET answer=?, correct=?, answered_at=?, answered_chat_id=?
           WHERE week=? AND user_id=?""",
        (choice, correct, moscow_iso(now), chat_id, week, user_id),
    )
    from .seasons import score_case

    score_case(conn, user_id, week, correct, now)
    return "ok"


def epilogue(conn, chat_id):
    """Read the chat's ending after the voting deadline. A tie favours extraction."""
    votes = dict(
        conn.execute(
            "SELECT choice, COUNT(*) FROM season_case_votes WHERE chat_id=? GROUP BY choice",
            (chat_id,),
        )
    )
    if votes.get("listen", 0) > votes.get("rescue", 0):
        return (
            "Канал остался открытым. Связные передали координаты и замолчали. "
            "Через минуту на той же частоте новый голос спросил пароль куратора."
        )
    return (
        "Группа выведена. На рассвете последний связной перешёл мост и отключил передатчик. "
        "Второй канал замолчал, все вернулись домой."
    )
