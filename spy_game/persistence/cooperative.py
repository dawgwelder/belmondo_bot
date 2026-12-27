"""Cooperative persistence; uses the caller-owned SQLite transaction."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime
from ..models import CooperativeResult, CooperativeStatus, Reward
from .economy import EconomyRepository
from .lifecycle import LifecycleRepository
from .base import RepositoryComponent, RepositoryContext, _datetime, _iso
from .delivery import queue_progress


class CooperativeRepository(RepositoryComponent):
    def __init__(
        self,
        context: RepositoryContext,
        *,
        economy: EconomyRepository,
        lifecycle: LifecycleRepository,
    ) -> None:
        super().__init__(context)
        self.economy = economy
        self.lifecycle = lifecycle

    def progress(self, connection, event_id: str) -> CooperativeResult | None:
        event = connection.execute(
            """SELECT * FROM game_events WHERE id=? AND event_type='cooperative_operation'
               AND status='active' AND season_id=2""",
            (event_id,),
        ).fetchone()
        return self._group(connection, event) if event else None

    def _group(self, connection, event) -> CooperativeResult:
        payload = json.loads(event["payload_json"])
        participants = connection.execute(
            """SELECT user_id, json_extract(payload_json, '$.pair_vote') AS voted
               FROM event_participants WHERE event_id=? AND status='resolved'
               ORDER BY created_at, user_id""",
            (event["id"],),
        ).fetchall()
        return CooperativeResult(
            CooperativeStatus.CONTRIBUTED,
            event["id"],
            len(participants),
            payload.get(
                "required_contributions",
                self.settings.cooperative_required_contributions,
            ),
            tuple(row["user_id"] for row in participants),
            expires_at=_datetime(event["expires_at"])
            if event["season_id"] == 2
            else None,
            exit_votes=sum(bool(row["voted"]) for row in participants),
            ranked=bool(event["season_week"]) and payload.get("manual") is False,
        )

    def contribute_cooperative(
        self,
        connection: sqlite3.Connection,
        event_id: str,
        chat_id: int,
        user_id: int,
        username: str | None,
        display_name: str | None,
        now: datetime,
        *,
        pair_exit: bool = False,
    ) -> CooperativeResult:
        event = connection.execute(
            "SELECT * FROM game_events WHERE id = ?",
            (event_id,),
        ).fetchone()
        required = self.settings.cooperative_required_contributions
        if event is None:
            return CooperativeResult(
                CooperativeStatus.NOT_FOUND,
                event_id,
                required_contributions=required,
            )
        if event["chat_id"] != chat_id:
            return CooperativeResult(
                CooperativeStatus.WRONG_CHAT,
                event_id,
                required_contributions=required,
            )
        if event["event_type"] != "cooperative_operation":
            return CooperativeResult(
                CooperativeStatus.NOT_FOUND,
                event_id,
                required_contributions=required,
            )
        if event["status"] == "expired":
            return CooperativeResult(
                CooperativeStatus.EXPIRED,
                event_id,
                required_contributions=required,
                expires_at=_datetime(event["expires_at"])
                if event["season_id"] == 2
                else None,
            )
        if event["status"] != "active":
            return CooperativeResult(
                CooperativeStatus.ALREADY_RESOLVED,
                event_id,
                required_contributions=required,
            )
        now_value = _iso(now)
        if event["expires_at"] <= now_value:
            self.lifecycle.expire_row(connection, event, now_value)
            return CooperativeResult(
                CooperativeStatus.EXPIRED,
                event_id,
                required_contributions=required,
                expires_at=_datetime(event["expires_at"])
                if event["season_id"] == 2
                else None,
            )

        if pair_exit:
            group = self._group(connection, event)
            if (
                group.exit_opens_at is None
                or group.contributions != 2
                or user_id not in group.participant_user_ids
            ):
                return replace(group, status=CooperativeStatus.EXIT_UNAVAILABLE)
            if now < group.exit_opens_at:
                return replace(group, status=CooperativeStatus.EXIT_EARLY)
            voted = connection.execute(
                """UPDATE event_participants
                   SET payload_json=json_set(payload_json, '$.pair_vote', 1), updated_at=?
                   WHERE event_id=? AND user_id=?
                     AND json_extract(payload_json, '$.pair_vote') IS NULL""",
                (now_value, event_id, user_id),
            )
            if voted.rowcount != 1:
                return replace(group, status=CooperativeStatus.ALREADY_VOTED)
            group = replace(
                group,
                status=CooperativeStatus.EXIT_VOTED,
                exit_votes=group.exit_votes + 1,
            )
            if group.exit_votes < 2:
                queue_progress(connection, event_id, now)
                return group
        else:
            self.economy.ensure_user(
                connection, user_id, username, display_name, now_value
            )
            inserted = connection.execute(
                """
                INSERT OR IGNORE INTO event_participants(
                    event_id, user_id, status, payload_json, created_at, updated_at
                ) VALUES (?, ?, 'resolved', '{"contribution":1}', ?, ?)
                """,
                (event_id, user_id, now_value, now_value),
            )
            group = self._group(connection, event)
            if inserted.rowcount != 1:
                return replace(group, status=CooperativeStatus.ALREADY_CONTRIBUTED)
            connection.execute(
                """
                INSERT INTO event_history(
                    idempotency_key, event_id, chat_id, user_id, event_type,
                    outcome, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, 'cooperative_operation', 'contributed', ?, ?)
                """,
                (
                    f"coop-contribution:{event_id}:{user_id}",
                    event_id,
                    chat_id,
                    user_id,
                    json.dumps(
                        {
                            "contributions": group.contributions,
                            "required": group.required_contributions,
                        },
                        separators=(",", ":"),
                    ),
                    now_value,
                ),
            )
            if group.contributions < group.required_contributions:
                if group.expires_at:
                    queue_progress(connection, event_id, now)
                return group

        participant_ids = group.participant_user_ids
        required = group.required_contributions
        resolved = connection.execute(
            """
            UPDATE game_events
            SET status = 'resolved', winner_user_id = ?, resolved_at = ?
            WHERE id = ? AND chat_id = ?
              AND event_type = 'cooperative_operation'
              AND status = 'active' AND expires_at > ?
            """,
            (user_id, now_value, event_id, chat_id, now_value),
        )
        if resolved.rowcount != 1:
            raise RuntimeError("cooperative event changed during settlement")
        reward = Reward(
            self.settings.cooperative_reward_agent,
            1 if pair_exit else self.settings.cooperative_reward_amount,
        )
        radio_bonus_user_ids = []
        for participant_id in participant_ids:
            participant_reward = reward
            if not pair_exit and self.economy.equipment.consume(
                connection,
                participant_id,
                "radio",
                f"cooperative:{event_id}",
                now_value,
            ):
                radio_bonus_user_ids.append(participant_id)
                participant_reward = Reward(reward.agent_type, reward.amount + 1)
            self.economy.add_reward(connection, participant_id, participant_reward)
            connection.execute(
                """
                INSERT INTO event_history(
                    idempotency_key, event_id, chat_id, user_id, event_type,
                    outcome, reward_type, reward_id, reward_amount,
                    metadata_json, created_at
                ) VALUES (?, ?, ?, ?, 'cooperative_operation', ?,
                          'agent', ?, ?, ?, ?)
                """,
                (
                    f"coop-reward:{event_id}:{participant_id}",
                    event_id,
                    chat_id,
                    participant_id,
                    "pair_exit" if pair_exit else "rewarded",
                    participant_reward.agent_type,
                    participant_reward.amount,
                    json.dumps(
                        {"participants": participant_ids, "required": required},
                        separators=(",", ":"),
                    ),
                    now_value,
                ),
            )
        self.lifecycle.advance_story(
            connection,
            chat_id,
            "cooperative_operation",
            now_value,
        )
        return replace(
            group,
            status=CooperativeStatus.PAIR_EXIT
            if pair_exit
            else CooperativeStatus.COMPLETED,
            reward=reward,
            radio_bonus_user_ids=tuple(radio_bonus_user_ids),
        )
