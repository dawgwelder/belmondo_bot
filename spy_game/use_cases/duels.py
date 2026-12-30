"""Spy Clicker duels use cases and transaction boundaries."""
from __future__ import annotations

from datetime import datetime
from time_utils import moscow_iso
from ..duels import DUEL_ACTIONS
from ..models import DuelWager, DuelWagerStatus
from .base import UseCases, moscow_now


class DuelsUseCases(UseCases):
    async def pending_cards(self):
        return await self.database.read(
            lambda c: [r[0] for r in c.execute(
                """SELECT id FROM spy_duels WHERE card_due_at<=? AND message_id IS NOT NULL
                   ORDER BY card_due_at LIMIT 20""",
                (moscow_iso(moscow_now()),),
            )]
        )

    async def card(self, duel_id, *, due):
        def read(c):
            row = self.duel_repository._row(c, duel_id)
            if not row or row["message_id"] is None:
                return None
            if due and (not row["card_due_at"] or row["card_due_at"] > moscow_iso(moscow_now())):
                return None
            return self.duel_repository._model(row)

        return await self.database.read(read)

    async def finish_card(self, wager, delay=None):
        # A slow edit must not acknowledge a newer turn or the final settlement.
        await self.database.transaction(
            lambda c: c.execute(
                """UPDATE spy_duels SET card_due_at=? WHERE id=?
                   AND resolution IS ? AND challenger_action IS ? AND opponent_action IS ?""",
                (moscow_iso(moscow_now() + delay) if delay is not None else None,
                 wager.duel_id, wager.resolution, wager.challenger_action, wager.opponent_action),
            ).rowcount,
            immediate=True,
        )

    async def create_duel_wager(
        self,
        *,
        duel_id: str,
        chat_id: int,
        challenger_user_id: int,
        challenger_username: str | None,
        challenger_display_name: str | None,
        opponent_user_id: int | None,
        opponent_username: str | None,
        opponent_display_name: str | None,
        stake_amount: int,
        scenario: dict,
        now: datetime | None = None,
    ) -> DuelWager:
        if not self.chat_is_available(chat_id):
            return DuelWager(DuelWagerStatus.DISABLED, duel_id, chat_id=chat_id)
        if stake_amount not in self.settings.duel_stake_amounts:
            raise ValueError("invalid duel stake")
        if not isinstance(scenario, dict):
            raise ValueError("invalid duel scenario")
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.create(
                connection,
                duel_id=duel_id,
                chat_id=chat_id,
                challenger_user_id=challenger_user_id,
                challenger_username=challenger_username,
                challenger_display_name=challenger_display_name,
                opponent_user_id=opponent_user_id,
                opponent_username=opponent_username,
                opponent_display_name=opponent_display_name,
                stake_amount=stake_amount,
                scenario=scenario,
                tie_breaker_role=(
                    "challenger" if self.rng.randint(0, 1) == 0 else "opponent"
                ),
                now=current,
            ),
            immediate=True,
        )

    async def attach_duel_message(
        self,
        duel_id: str,
        message_id: int,
    ) -> DuelWager:
        return await self.database.transaction(
            lambda connection: self.duel_repository.attach_message(
                connection,
                duel_id,
                message_id,
            ),
            immediate=True,
        )

    async def get_duel_wager(
        self,
        duel_id: str,
        *,
        now: datetime | None = None,
    ) -> DuelWager:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.get(
                connection,
                duel_id,
                current,
            ),
            immediate=True,
        )

    async def get_active_duel_wager(
        self,
        chat_id: int,
        *,
        now: datetime | None = None,
    ) -> DuelWager:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.get_active_for_chat(
                connection,
                chat_id,
                current,
            ),
            immediate=True,
        )

    async def accept_duel_wager(
        self,
        *,
        duel_id: str,
        user_id: int,
        username: str | None,
        display_name: str | None,
        now: datetime | None = None,
    ) -> DuelWager:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.accept(
                connection,
                duel_id=duel_id,
                user_id=user_id,
                username=username,
                display_name=display_name,
                now=current,
            ),
            immediate=True,
        )

    async def choose_duel_move(
        self,
        *,
        duel_id: str,
        user_id: int,
        action: str,
        now: datetime | None = None,
    ) -> DuelWager:
        if action not in DUEL_ACTIONS:
            raise ValueError("invalid duel action")
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.choose(
                connection,
                duel_id=duel_id,
                user_id=user_id,
                action=action,
                now=current,
            ),
            immediate=True,
        )

    async def forfeit_duel_wager(
        self,
        duel_id: str,
        user_id: int,
        *,
        now: datetime | None = None,
    ) -> DuelWager:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.forfeit(
                connection,
                duel_id,
                user_id,
                current,
            ),
            immediate=True,
        )

    async def close_pending_duel_wager(
        self,
        *,
        duel_id: str,
        user_id: int,
        username: str | None,
        action: str,
        now: datetime | None = None,
    ) -> DuelWager:
        if action not in {"cancel", "decline"}:
            raise ValueError("invalid pending duel action")
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.close_pending(
                connection,
                duel_id=duel_id,
                user_id=user_id,
                username=username,
                action=action,
                now=current,
            ),
            immediate=True,
        )

    async def cancel_duel_wager_as_master(
        self,
        duel_id: str,
        *,
        now: datetime | None = None,
    ) -> DuelWager:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.master_cancel(
                connection,
                duel_id,
                current,
            ),
            immediate=True,
        )

    async def expire_duel_wager(
        self,
        duel_id: str,
        *,
        now: datetime | None = None,
    ) -> DuelWager:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.duel_repository.expire(
                connection,
                duel_id,
                current,
            ),
            immediate=True,
        )
