"""Death operation persistence; uses the caller-owned SQLite transaction."""
from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timedelta
from ..models import AgentHolding, DeathOperationResult, DeathOperationStatus, Reward
from .economy import EconomyRepository
from .lifecycle import LifecycleRepository
from .base import RepositoryComponent, RepositoryContext, _iso, _datetime


class DeathOperationRepository(RepositoryComponent):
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

    def run_death_operation(
        self,
        connection: sqlite3.Connection,
        event_id: str,
        chat_id: int,
        user_id: int,
        username: str | None,
        display_name: str | None,
        now: datetime,
        *,
        request_id: str | None = None,
        confirmation_token: str | None = None,
    ) -> DeathOperationResult:
        event = connection.execute(
            "SELECT * FROM game_events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if event is None:
            return DeathOperationResult(DeathOperationStatus.NOT_FOUND, event_id)
        if event["chat_id"] != chat_id:
            return DeathOperationResult(DeathOperationStatus.WRONG_CHAT, event_id)
        if (
            json.loads(event["payload_json"]).get("config_id") == "death_choice_v1"
            or connection.execute(
                "SELECT 1 FROM death_mission_runs WHERE user_id=? AND status='in_run'",
                (user_id,),
            ).fetchone()
        ):
            return DeathOperationResult(DeathOperationStatus.INVALID_ACTION, event_id)
        if event["event_type"] != "death_operation":
            return DeathOperationResult(
                DeathOperationStatus.INVALID_ACTION,
                event_id,
            )
        if event["status"] == "expired":
            return DeathOperationResult(DeathOperationStatus.EXPIRED, event_id)
        participant = connection.execute(
            """
            SELECT status, payload_json FROM event_participants
            WHERE event_id = ? AND user_id = ?
            """,
            (event_id, user_id),
        ).fetchone()
        payload = {}
        if participant:
            try:
                data = json.loads(participant["payload_json"])
                if isinstance(data, dict):
                    payload = data
            except (TypeError, json.JSONDecodeError):
                pass
        if event["status"] != "active":
            if (
                event["winner_user_id"] == user_id
                and confirmation_token
                and payload.get("confirmation_token") == confirmation_token
                and payload.get("outcome") in {"won", "lost"}
            ):
                return DeathOperationResult(
                    DeathOperationStatus(payload["outcome"]),
                    event_id,
                    staked=tuple(AgentHolding(**item) for item in payload["staked"]),
                    rewards=tuple(Reward(**item) for item in payload["rewards"]),
                    winner_user_id=user_id,
                    event_message_id=event["message_id"],
                    replayed=True,
                )
            return DeathOperationResult(
                DeathOperationStatus.ALREADY_RESOLVED,
                event_id,
                winner_user_id=event["winner_user_id"],
            )

        now_value = _iso(now)
        if event["expires_at"] <= now_value:
            self.lifecycle.expire_row(connection, event, now_value)
            return DeathOperationResult(DeathOperationStatus.EXPIRED, event_id)

        self.economy.ensure_user(connection, user_id, username, display_name, now_value)
        staked = self.economy.get_agents(connection, user_id)
        if not staked:
            return DeathOperationResult(
                DeathOperationStatus.INSUFFICIENT_AGENTS,
                event_id,
            )

        stake_payload = [
            {"agent_type": holding.agent_type, "amount": holding.amount}
            for holding in staked
        ]
        terms = {
            "staked": stake_payload,
            "success_percent": self.settings.death_operation_success_percent,
            "reward_multiplier": self.settings.death_operation_reward_multiplier,
        }
        try:
            expires_at = _datetime(payload.get("confirmation_expires_at"))
        except (TypeError, ValueError):
            expires_at = None
        valid_preview = (
            participant is not None
            and participant["status"] == "pending"
            and payload.get("confirmation_token")
            and expires_at is not None
            and expires_at > now
            and all(payload.get(key) == value for key, value in terms.items())
        )
        # A preview never spends agents, including after a lost Telegram reply
        # or when an older installation left a tokenless pending participant.
        if confirmation_token is None:
            if request_id and payload.get("preview_id") == request_id:
                if not valid_preview:
                    return DeathOperationResult(
                        DeathOperationStatus.STALE_CONFIRMATION, event_id
                    )
                return DeathOperationResult(
                    DeathOperationStatus.CONFIRMATION_REQUIRED,
                    event_id,
                    staked=staked,
                    confirmation_expires_at=expires_at,
                    confirmation_token=payload["confirmation_token"],
                    replayed=True,
                )
            token = secrets.token_hex(10)
            confirmation_expires_at = min(
                now
                + timedelta(seconds=self.settings.death_operation_confirmation_seconds),
                _datetime(event["expires_at"]),
            )
            preview = json.dumps(
                {
                    **terms,
                    "preview_id": request_id,
                    "confirmation_token": token,
                    "confirmation_expires_at": _iso(confirmation_expires_at),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            connection.execute(
                """
                INSERT INTO event_participants(
                    event_id, user_id, status, payload_json, created_at, updated_at
                ) VALUES (?, ?, 'pending', ?, ?, ?)
                ON CONFLICT(event_id, user_id) DO UPDATE SET
                    status = 'pending',
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (event_id, user_id, preview, now_value, now_value),
            )
            return DeathOperationResult(
                DeathOperationStatus.CONFIRMATION_REQUIRED,
                event_id,
                staked=staked,
                confirmation_expires_at=confirmation_expires_at,
                confirmation_token=token,
            )

        if (
            not valid_preview
            or not request_id
            or request_id == payload.get("preview_id")
            or confirmation_token != payload["confirmation_token"]
        ):
            return DeathOperationResult(
                DeathOperationStatus.STALE_CONFIRMATION, event_id
            )

        claimed = connection.execute(
            """
            UPDATE game_events
            SET status = 'resolved', winner_user_id = ?, resolved_at = ?
            WHERE id = ? AND chat_id = ? AND event_type = 'death_operation'
              AND status = 'active' AND expires_at > ?
            """,
            (user_id, now_value, event_id, chat_id, now_value),
        )
        if claimed.rowcount != 1:
            current = connection.execute(
                "SELECT status, winner_user_id FROM game_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            status = (
                DeathOperationStatus.EXPIRED
                if current["status"] == "expired"
                else DeathOperationStatus.ALREADY_RESOLVED
            )
            return DeathOperationResult(
                status,
                event_id,
                winner_user_id=current["winner_user_id"],
            )

        connection.execute(
            "UPDATE user_agents SET amount = 0 WHERE user_id = ? AND amount > 0",
            (user_id,),
        )
        roll = self.rng.randint(1, 100)
        won = roll <= self.settings.death_operation_success_percent
        rewards: list[Reward] = []
        if won:
            for holding in staked:
                reward = Reward(
                    holding.agent_type,
                    holding.amount * self.settings.death_operation_reward_multiplier,
                )
                self.economy.add_reward(connection, user_id, reward)
                rewards.append(reward)
            bonus_index = self.rng.randint(
                0,
                len(self.settings.death_operation_bonus_pool) - 1,
            )
            bonus = Reward(self.settings.death_operation_bonus_pool[bonus_index], 1)
            self.economy.add_reward(connection, user_id, bonus)
            rewards.append(bonus)

        outcome = "won" if won else "lost"
        metadata_data = {
            "config_id": "all_in_v1",
            "success_percent": self.settings.death_operation_success_percent,
            "roll": roll,
            "staked": stake_payload,
            "rewards": [
                {"agent_type": reward.agent_type, "amount": reward.amount}
                for reward in rewards
            ],
        }
        metadata = json.dumps(
            metadata_data,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        connection.execute(
            """
            INSERT INTO event_history(
                idempotency_key, event_id, chat_id, user_id, event_type,
                outcome, reward_type, reward_id, reward_amount,
                metadata_json, created_at
            ) VALUES (?, ?, ?, ?, 'death_operation', ?, ?, ?, ?, ?, ?)
            """,
            (
                f"death-operation:{event_id}",
                event_id,
                chat_id,
                user_id,
                outcome,
                "agent_bundle" if won else None,
                (
                    f"all_agents_x{self.settings.death_operation_reward_multiplier}"
                    "+tier3"
                    if won
                    else None
                ),
                sum(reward.amount for reward in rewards) if won else None,
                metadata,
                now_value,
            ),
        )
        connection.execute(
            """
            UPDATE event_participants
            SET status = 'resolved', payload_json = ?, updated_at = ?
            WHERE event_id = ? AND user_id = ?
            """,
            (
                json.dumps(
                    {
                        **metadata_data,
                        "outcome": outcome,
                        "confirmation_token": confirmation_token,
                    },
                    separators=(",", ":"),
                ),
                now_value,
                event_id,
                user_id,
            ),
        )
        return DeathOperationResult(
            DeathOperationStatus.WON if won else DeathOperationStatus.LOST,
            event_id,
            staked=staked,
            rewards=tuple(rewards),
            winner_user_id=user_id,
            event_message_id=event["message_id"],
        )
