"""Authenticated Telegram and Mini App operations on one shared weekly file."""
from datetime import datetime, timedelta

from time_utils import moscow_iso, moscow_now
from .. import season_announcement, season_cases, seasons
from .base import UseCases


def week_start(row, week):
    return datetime.fromisoformat(row["start_at"]) + (week - 1) * seasons.WEEK


class SeasonUseCases(UseCases):
    def _member(self, c, uid, chat):
        return (
            chat is not None
            and self.chat_is_available(chat)
            and c.execute(
                """SELECT 1 FROM chat_members m JOIN chat_state s ON s.chat_id=m.chat_id
                WHERE m.user_id=? AND m.chat_id=? AND s.enabled=1""",
                (uid, chat),
            ).fetchone()
            is not None
        )

    def prepare_dashboard(self, c, uid, chat, now):
        row = seasons.schedule(c)
        if not row or not row["frozen_at"] or moscow_iso(now) < row["start_at"]:
            return
        if self._member(c, uid, chat):
            week = seasons.active_week(c, now) or 6
            season_cases.case_view(c, uid, chat, week, now, week_start(row, week))

    def dashboard(self, c, uid, chat, now, *, readonly=True):
        data = seasons.summary(c, uid, now)
        if not data or data["status"] == "scheduled" or not self._member(c, uid, chat):
            return data
        start = datetime.fromisoformat(data["week_end"]) - seasons.WEEK
        data["previous_cases"] = season_cases.previous_cases(c, uid, data["week"])
        data["case"] = season_cases.case_view(
            c, uid, chat, data["week"], now, start, readonly=readonly
        )
        if data["status"] == "closed":
            data["epilogue"] = season_cases.epilogue(c, chat)
        return data

    async def view(self, user_id, chat_id=None, *, now=None):
        def read(c):
            current = now or moscow_now()
            if (
                chat_id is not None
                and self._member(c, user_id, chat_id)
                and seasons.second_channel(c, current)
            ):
                c.execute(
                    """INSERT OR IGNORE INTO users (user_id,created_at,updated_at)
                    VALUES (?,?,?)""",
                    (user_id, moscow_iso(current), moscow_iso(current)),
                )
            return self.dashboard(c, user_id, chat_id, current, readonly=False)

        if chat_id is None:
            return await self.database.snapshot(read)
        return await self.database.transaction(read, immediate=True)

    async def action(
        self, *, user_id, chat_id, username, display_name, week, action, choice, now=None
    ):
        def apply(c):
            current = now or moscow_now()
            if not self._member(c, user_id, chat_id):
                return "disabled"
            if type(week) is not int or week != seasons.active_week(c, current):
                return "stale"
            stamp = moscow_iso(current)
            self.repository.economy.ensure_user(c, user_id, username, display_name, stamp)
            start = week_start(seasons.schedule(c), week)
            status = season_cases.act(c, user_id, chat_id, week, current, start, action, choice)
            if status == "ok" and action == "role" and current < start + timedelta(days=1):
                members = list(
                    c.execute(
                        "SELECT user_id FROM season_case_roles WHERE week=? AND chat_id=?",
                        (week, chat_id),
                    )
                )
                if len(members) == 2:
                    for (uid,) in members:
                        seasons.progress(c, uid, "s2bridge", 1, stamp)
            if status == "ok" and action == "vote":
                seasons.progress(c, user_id, "s2vote", 1, stamp)
            return status

        return await self.database.transaction(apply, immediate=True)

    async def announcements(self, *, now=None):
        """One launch note per chat, then a card each week. Week 7 is the epilogue."""

        def read(c):
            current = now or moscow_now()
            row = seasons.schedule(c)
            week = seasons.active_week(c, current)
            if row and row["closed_at"]:
                week = 7
            if not week or not self.settings.enabled:
                return []
            result = []
            start = week_start(row, week)
            for (chat,) in c.execute("SELECT chat_id FROM chat_state WHERE enabled=1"):
                if not self.chat_is_available(chat):
                    continue
                prev = c.execute(
                    "SELECT * FROM season_posts WHERE chat_id=? AND week=?", (chat, week)
                ).fetchone()
                if prev and (prev["sending"] or prev["next_attempt_at"] > moscow_iso(current)):
                    continue
                if week == 7:
                    data = dict(week=7, epilogue=season_cases.epilogue(c, chat))
                    data["podium"] = [
                        tuple(r)
                        for r in c.execute(
                            """SELECT rank,public_name FROM season_standings
                           WHERE season_id=2 AND rank<=3 ORDER BY rank,user_id"""
                        )
                    ]
                else:
                    data = season_cases.public_case(c, chat, week, current, start)
                    data["contract"] = seasons.contract_brief(week)
                    data["deadline"] = start + seasons.WEEK
                    if week == 1 and not (prev and (prev["announcement_id"] or prev["message_id"])):
                        data["announcement"] = season_announcement.announcement(c, row)
                result.append((chat, data, dict(prev) if prev else None))
            return result

        return await self.database.snapshot(read)

    async def claim_post(self, chat, week, prev, *, now=None):
        def claim(c):
            current = now or moscow_now()
            row = seasons.schedule(c)
            expected = 7 if row and row["closed_at"] else seasons.active_week(c, current)
            if (
                week != expected
                or not self.chat_is_available(chat)
                or not c.execute(
                    "SELECT 1 FROM chat_state WHERE chat_id=? AND enabled=1", (chat,)
                ).fetchone()
            ):
                return False
            # A send has no idempotency key. A timeout with no message ID
            # requires operator reconciliation. Edits can safely be retried.
            lease = moscow_iso(current + timedelta(minutes=2))
            if not prev:
                return (
                    c.execute(
                        """INSERT OR IGNORE INTO season_posts(chat_id,week,next_attempt_at,sending)
                    VALUES (?,?,?,1)""",
                        (chat, week, lease),
                    ).rowcount
                    == 1
                )
            return (
                c.execute(
                    """UPDATE season_posts
                SET next_attempt_at=?,sending=(message_id IS NULL)
                WHERE chat_id=? AND week=? AND sending=0 AND next_attempt_at<=?
                  AND announcement_id IS ? AND message_id IS ? AND published_text IS ?""",
                    (
                        lease,
                        chat,
                        week,
                        moscow_iso(current),
                        prev["announcement_id"],
                        prev["message_id"],
                        prev["published_text"],
                    ),
                ).rowcount
                == 1
            )

        return await self.database.transaction(claim, immediate=True)

    async def save_announcement(self, chat, message):
        """Commit the receipt before claiming the card. A restart can resume between sends."""

        def save(c):
            changed = c.execute(
                """UPDATE season_posts SET announcement_id=?,sending=0,next_attempt_at=?
                   WHERE chat_id=? AND week=1 AND sending=1
                     AND announcement_id IS NULL AND message_id IS NULL""",
                (message, moscow_iso(moscow_now()), chat),
            )
            if changed.rowcount != 1:
                raise RuntimeError("Не удалось подтвердить публикацию патчноута")
            return dict(
                c.execute(
                    "SELECT * FROM season_posts WHERE chat_id=? AND week=1", (chat,)
                ).fetchone()
            )

        return await self.database.transaction(save, immediate=True)

    async def post_rejected(self, chat, week, delay=None):
        def reject(c):
            if delay is None:
                return c.execute(
                    "UPDATE season_posts SET sending=0 WHERE chat_id=? AND week=?", (chat, week)
                ).rowcount
            return c.execute(
                "UPDATE season_posts SET sending=0,next_attempt_at=? WHERE chat_id=? AND week=?",
                (moscow_iso(moscow_now() + delay), chat, week),
            ).rowcount

        await self.database.transaction(reject, immediate=True)

    async def save_post(self, chat, week, message, text):
        await self.database.transaction(
            lambda c: c.execute(
                """UPDATE season_posts SET message_id=?,published_text=?,next_attempt_at=?,sending=0
                WHERE chat_id=? AND week=?""",
                (message, text, moscow_iso(moscow_now()), chat, week),
            ).rowcount,
            immediate=True,
        )
