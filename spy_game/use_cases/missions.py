"""Spy Clicker missions use cases and transaction boundaries."""
from __future__ import annotations

import re
import secrets
from dataclasses import replace
from ..death_mission_repository import DeathMissionRun
from .base import UseCases, moscow_now


class MissionsUseCases(UseCases):

    async def mark_preview_seen(self, run_id):
        await self.database.transaction(
            lambda c: c.execute(
                """UPDATE death_mission_runs SET preview_seen=1
                   WHERE id=? AND status='preview' AND preview_seen=0""",
                (run_id,),
            ).rowcount,
            immediate=True,
        )

    async def start_death_practice(self, *, user_id, chat_id, username, display_name, now=None):
        token = secrets.token_urlsafe(32)
        result = await self.database.transaction(
            lambda connection: self.repository.death_practice.start(
                connection,
                user_id=user_id,
                chat_id=chat_id,
                username=username,
                display_name=display_name,
                token_hash=self._game_token_hash(token),
                now=now or moscow_now(),
            ),
            immediate=True,
        )
        return replace(result, launch_token=token) if "revision" in result.payload else result

    def _mission_repository(self, connection, token_hash):
        if self.repository.death_practice.row(connection, token_hash) is not None:
            return self.repository.death_practice
        return self.repository.death_mission

    async def start_death_mission(
        self, *, chat_id, message_id, user_id, username, display_name, now=None, text_event_id=None
    ) -> DeathMissionRun:
        if not self.chat_is_available(chat_id):
            return DeathMissionRun(
                {"game_type": "death_operation", "status": "disabled"}
            )
        token = secrets.token_urlsafe(32) if text_event_id is None else None
        result = await self.database.transaction(
            lambda connection: self.repository.death_mission.start(
                connection,
                chat_id=chat_id,
                message_id=message_id,
                user_id=user_id,
                username=username,
                display_name=display_name,
                token_hash=self._game_token_hash(token) if token is not None else None,
                text_event_id=text_event_id,
                now=now or moscow_now(),
            ),
            immediate=True,
        )
        if token is not None and "revision" in result.payload:
            return replace(result, launch_token=token)
        return result

    async def get_death_mission(self, token, *, now=None) -> DeathMissionRun:
        if not isinstance(token, str) or not token or len(token) > 256:
            return DeathMissionRun(
                {"game_type": "death_operation", "status": "not_found"}
            )
        return await self.database.transaction(
            lambda connection: self._mission_repository(connection, self._game_token_hash(token)).get(
                connection,
                self._game_token_hash(token),
                now or moscow_now(),
            ),
            immediate=True,
        )

    @staticmethod
    def _validate_mission_action(action, revision, operation_id, choice):
        if action not in {"arm", "back", "commit", "action", "extract", "abandon"}:
            raise ValueError("Неизвестное действие")
        if type(revision) is not int or revision < 0:
            raise ValueError("Некорректная revision")
        if not isinstance(operation_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{1,64}", operation_id
        ):
            raise ValueError("Некорректный ключ операции")
        if (
            not isinstance(choice, dict)
            or len(choice) > 3
            or any(
                k not in {"id", "mode", "tactic", "bonus"}
                or not isinstance(v, str)
                or len(v) > 32
                for k, v in choice.items()
            )
        ):
            raise ValueError("Некорректный выбор")

    async def mutate_death_mission(
        self, token, *, action, revision, operation_id, choice, now=None
    ):
        self._validate_mission_action(action, revision, operation_id, choice)
        if not isinstance(token, str) or not token or len(token) > 256:
            return DeathMissionRun(
                {"game_type": "death_operation", "status": "not_found"}
            )
        return await self.database.transaction(
            lambda connection: self._mission_repository(connection, self._game_token_hash(token)).mutate(
                connection,
                token_hash=self._game_token_hash(token),
                action=action,
                revision=revision,
                operation_id=operation_id,
                choice=choice,
                now=now or moscow_now(),
            ),
            immediate=True,
        )

    async def mission_callback(
        self,
        *,
        run_id,
        user_id,
        chat_id,
        message_id,
        action,
        revision,
        operation_id,
        choice,
        now=None,
    ):
        self._validate_mission_action(action, revision, operation_id, choice)

        def operation(connection):
            row = self.repository.death_mission.row(connection, run_id=run_id)
            if not row or (row["user_id"], row["chat_id"], row["message_id"]) != (
                user_id,
                chat_id,
                message_id,
            ):
                return DeathMissionRun(
                    {"game_type": "death_operation", "status": "forbidden"}
                )
            return self.repository.death_mission.mutate(
                connection,
                token_hash=row["token_hash"],
                action=action,
                revision=revision,
                operation_id=operation_id,
                choice=choice,
                now=now or moscow_now(),
            )

        return await self.database.transaction(operation, immediate=True)

    async def death_mission_run_id(self, token):
        return await self.database.read(
            lambda connection: self.repository.death_mission.row(
                connection, token_hash=self._game_token_hash(token)
            )["id"]
        )

    async def reserved_mission_agents(self, user_id):
        return await self.database.read(
            lambda connection: self.repository.death_mission.reserved_agents(connection, user_id)
        )
