"""Spy Clicker composition root and scheduler lifecycle.

Use-case components share one runtime and SQLite executor. The service keeps the
established adapter-facing instance API; use_cases/ owns scenario validation and
transaction boundaries, persistence/ owns SQL operations.
"""
from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta
from time_utils import moscow_iso
from .activity import ActivityTracker, MemberTouch
from .database import SQLiteDatabase
from .director import GameDirector, build_director
from .duels import SpyDuelRepository
from .mole_generator import MoleCaseGenerator
from .models import AdminResult, ChatMembership, ChatStatus, DashboardSnapshot, TickResult
from .repositories import SpyRepository
from .rewards import RewardResolver
from .scheduler import ActivityPolicy, ActivityTriggerSettings, RandomSource
from .settings import ACTIVITY_PROFILES, SpySettings
from .use_cases.base import UseCaseContext, UseCases, moscow_now
from .use_cases.missions import MissionsUseCases
from .use_cases.html5 import Html5UseCases
from .use_cases.duels import DuelsUseCases
from .use_cases.events import EventsUseCases
from .use_cases.economy import EconomyUseCases
from .use_cases.slots import SlotsUseCases
from .use_cases.seasons import SeasonUseCases
from . import auto_transition, season_observation, seasons
from .use_cases.achievements import AchievementsUseCases
from .persistence.achievements import AchievementsRepository
from .persistence import delivery

logger = logging.getLogger("Belmondo Logger")


class SpyGameService(UseCases):
    def __init__(
        self,
        settings: SpySettings,
        *,
        rng: RandomSource | None = None,
        director: GameDirector | None = None,
    ) -> None:
        random_source = rng or random.SystemRandom()
        super().__init__(
            UseCaseContext(
                settings=settings,
                database=SQLiteDatabase(settings.database_path),
                repository=SpyRepository(
                    settings,
                    ActivityPolicy(settings),
                    random_source,
                    RewardResolver(settings),
                ),
                duel_repository=SpyDuelRepository(settings),
                rng=random_source,
            )
        )
        self.activity = ActivityTracker(settings.activity_user_debounce_seconds)
        self.director = director or build_director(settings, self.rng)
        self.mole_generator = MoleCaseGenerator(settings, self.rng)
        self.missions = MissionsUseCases(self.context)
        self.html5 = Html5UseCases(self.context, missions=self.missions)
        self.duels = DuelsUseCases(self.context)
        self.events = EventsUseCases(self.context)
        self.economy = EconomyUseCases(self.context)
        self.slots = SlotsUseCases(self.context)
        self.spin_slots = self.slots.spin_slots
        self.slot_state = self.slots.slot_state
        self.achievement_repository = AchievementsRepository(settings)
        self.achievements = AchievementsUseCases(
            self.context, self.achievement_repository
        )
        self.season = SeasonUseCases(self.context)
        self.database.before_commit = self._project_results
        self.get_achievements = self.achievements.get_achievements
        self.select_achievement_title = self.achievements.select_title
        self.mark_achievements_seen = self.achievements.mark_seen

        # Preserve instance entry points consumed by Telegram and HTTP adapters.
        self.start_death_mission = self.missions.start_death_mission
        self.get_death_mission = self.missions.get_death_mission
        self.mutate_death_mission = self.missions.mutate_death_mission
        self.mission_callback = self.missions.mission_callback
        self.death_mission_run_id = self.missions.death_mission_run_id
        self.reserved_mission_agents = self.missions.reserved_mission_agents
        self.start_intercept_game = self.html5.start_intercept_game
        self.start_html5_game = self.html5.start_html5_game
        self.start_dead_drop_game = self.html5.start_dead_drop_game
        self.get_dead_drop_game = self.html5.get_dead_drop_game
        self.guess_dead_drop_game = self.html5.guess_dead_drop_game
        self.get_intercept_game = self.html5.get_intercept_game
        self.start_find_mole_game = self.html5.start_find_mole_game
        self.get_find_mole_game = self.html5.get_find_mole_game
        self.get_html5_game = self.html5.get_html5_game
        self.accuse_find_mole_game = self.html5.accuse_find_mole_game
        self.accuse_find_mole_event = self.html5.accuse_find_mole_event
        self.finish_intercept_game = self.html5.finish_intercept_game
        self.create_duel_wager = self.duels.create_duel_wager
        self.attach_duel_message = self.duels.attach_duel_message
        self.get_duel_wager = self.duels.get_duel_wager
        self.get_active_duel_wager = self.duels.get_active_duel_wager
        self.accept_duel_wager = self.duels.accept_duel_wager
        self.choose_duel_move = self.duels.choose_duel_move
        self.forfeit_duel_wager = self.duels.forfeit_duel_wager
        self.close_pending_duel_wager = self.duels.close_pending_duel_wager
        self.cancel_duel_wager_as_master = self.duels.cancel_duel_wager_as_master
        self.expire_duel_wager = self.duels.expire_duel_wager
        self.claim_event = self.events.claim_event
        self.get_recruitment_progress = self.events.get_recruitment_progress
        self.exchange_with_handler = self.events.exchange_with_handler
        self.search_dead_drop = self.events.search_dead_drop
        self.run_death_operation = self.events.run_death_operation
        self.answer_intercept = self.events.answer_intercept
        self.contribute_cooperative = self.events.contribute_cooperative
        self.advance_chase = self.events.advance_chase
        self.get_chase = self.events.get_chase
        self.settle_chases = self.events.settle_chases
        self.mark_chase_notified = self.events.mark_chase_notified
        self.claim_chase_notification = self.events.claim_chase_notification
        self.defer_chase_notification = self.events.defer_chase_notification
        self.interact_with_npc = self.events.interact_with_npc
        self.exchange_with_contact = self.economy.exchange_with_contact
        self.increase_reputation = self.economy.increase_reputation
        self.found_agency = self.economy.found_agency
        self.get_profile = self.economy.get_profile
        self.get_agents = self.economy.get_agents
        self.get_inventory = self.economy.get_inventory
        self.get_leaderboard = self.economy.get_leaderboard
        self.equip_item = self.economy.equip_item
        self.unequip_item = self.economy.unequip_item

    def _project_results(self, connection):
        seasons.drain(connection)
        self.achievement_repository.drain(connection)

    async def initialize(self, *, now: datetime | None = None) -> None:
        await self.database.initialize()
        current = now or moscow_now()
        await self.database.transaction(
            lambda connection: self.repository.death_mission.reconcile(
                connection, current
            ),
            immediate=True,
        )
        await self.database.transaction(
            lambda connection: self.repository.lifecycle.reconcile(connection, current),
            immediate=True,
        )

        def reconcile_season(connection):
            self.duel_repository.reconcile(connection, current)
            seasons.close_if_due(connection, current)

        await self.database.transaction(reconcile_season, immediate=True)

    async def close(self) -> None:
        await self.database.close()

    async def record_activity(
        self,
        chat_id: int,
        user_id: int,
        *,
        now: datetime | None = None,
        title: str | None = None,
    ) -> bool:
        if not self.chat_is_available(chat_id):
            return False
        return await self.activity.record(
            chat_id, user_id, now or moscow_now(), title
        )

    async def touch_member(
        self,
        chat_id: int,
        user_id: int,
        *,
        title: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Buffer chat membership; the next tick persists it."""

        if not self.settings.chat_is_allowed(chat_id):
            return
        await self.activity.touch(chat_id, user_id, now or moscow_now(), title)

    async def touch_member_now(
        self,
        chat_id: int,
        user_id: int,
        *,
        title: str | None = None,
        now: datetime | None = None,
    ) -> None:
        """Persist chat membership immediately (used by /spy)."""

        if not self.settings.chat_is_allowed(chat_id):
            return
        touch = MemberTouch(now or moscow_now(), title)
        await self.database.transaction(
            lambda connection: self.repository.lifecycle.upsert_members(
                connection, {(chat_id, user_id): touch}
            ),
            immediate=True,
        )

    async def member_chats(self, user_id: int) -> tuple[ChatMembership, ...]:
        if not self.settings.enabled:
            return ()
        return await self.database.read(
            lambda connection: self.repository.lifecycle.list_member_chats(
                connection, user_id
            )
        )

    async def tick(self, *, now: datetime | None = None) -> TickResult:
        current = now or moscow_now()
        # Housekeeping for side systems must not stall events in every chat.
        for name, reconcile in (
            ("duel", self.duel_repository.reconcile),
            ("death_mission", self.repository.death_mission.reconcile),
        ):
            try:
                await self.database.transaction(
                    lambda connection, reconcile=reconcile: reconcile(connection, current),
                    immediate=True,
                )
            except Exception:
                logger.exception("spy_game: %s reconcile failed", name)
        if not self.settings.enabled:
            return TickResult()
        # A separate transaction keeps the backup identical to the last
        # committed S1 state. Queue all other game writes behind the handover.
        transition = await self.database.transaction(
            lambda c: auto_transition.advance(c, self.database.path, now),
            immediate=True,
        )
        if transition:
            logger.info("spy_game: S1 to S2 transition stage=%s", transition)
        counts = await self.activity.drain(now=current)
        touches = await self.activity.drain_touches()

        def prepare(connection):
            self.repository.lifecycle.upsert_members(connection, touches)
            prepared = self.repository.scheduling.prepare_tick(
                connection,
                counts,
                self.settings.allowed_chat_ids,
                current,
            )
            seasons.close_if_due(connection, current)
            season_observation.observe(connection, current)
            return prepared

        try:
            prepared = await self.database.transaction(prepare, immediate=True)
        except Exception:
            await self.activity.restore(counts, touches)
            raise

        # Activity and expirations have already committed. Each chat can now
        # fail independently without losing other chats' publication results.
        spawned = list(prepared.pending)
        for state in prepared.due:
            try:
                decision = await self.director.choose_event(state)
                mole_case = (
                    await self.mole_generator.generate()
                    if decision.event_type == "find_mole"
                    else None
                )
                spawn_time = current if now is not None else moscow_now()
                event = await self.database.transaction(
                    lambda connection, state=state, decision=decision: (
                        self.repository.scheduling.spawn_due(
                            connection,
                            state,
                            spawn_time,
                            decision,
                            mole_case,
                        )
                    ),
                    immediate=True,
                )
            except Exception:
                logger.exception(
                    "spy_game: automatic event failed chat_id=%s", state.chat_id
                )
                continue
            if event is not None:
                spawned.append(event)
        return TickResult(tuple(spawned), prepared.expired)

    async def enable_chat(
        self,
        chat_id: int,
        *,
        now: datetime | None = None,
    ) -> AdminResult:
        if not self.settings.enabled:
            return AdminResult(False, "Глобальный SPY_GAME_ENABLED выключен.")
        if not self.settings.chat_is_allowed(chat_id):
            return AdminResult(False, "Этот чат отсутствует в beta allowlist.")
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.repository.lifecycle.enable_chat(
                connection, chat_id, current
            ),
            immediate=True,
        )

    async def disable_chat(
        self,
        chat_id: int,
        *,
        now: datetime | None = None,
    ) -> AdminResult:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.repository.lifecycle.disable_chat(
                connection, chat_id, current
            ),
            immediate=True,
        )

    def activity_trigger_settings(
        self,
        profile: str | None = None,
    ) -> ActivityTriggerSettings:
        return self.repository.activity_policy.trigger_settings(profile)

    async def set_activity_profile(
        self,
        chat_id: int,
        profile: str,
        *,
        now: datetime | None = None,
    ) -> AdminResult:
        if not self.settings.enabled:
            return AdminResult(False, "Глобальный SPY_GAME_ENABLED выключен.")
        if not self.settings.chat_is_allowed(chat_id):
            return AdminResult(False, "Этот чат отсутствует в beta allowlist.")
        if profile not in ACTIVITY_PROFILES:
            return AdminResult(
                False,
                "Неизвестный профиль. Доступны: calm, balanced, aggressive.",
            )
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.repository.scheduling.set_activity_profile(
                connection,
                chat_id,
                profile,
                current,
            ),
            immediate=True,
        )

    async def manual_spawn(
        self,
        chat_id: int,
        *,
        event_type: str = "recruitment",
        now: datetime | None = None,
    ) -> AdminResult:
        if not self.chat_is_available(chat_id):
            return AdminResult(False, "Игра недоступна в этом чате.")
        if not self.settings.allow_manual_spawn:
            return AdminResult(False, "Ручной spawn запрещён конфигурацией.")
        if event_type not in {
            "recruitment",
            "dead_drop",
            "handler",
            "death_operation",
            "intercept",
            "cooperative_operation",
            "chase",
            "npc",
            "find_mole",
        }:
            return AdminResult(False, "Неизвестный тип события.")
        if event_type == "find_mole":
            status = await self.get_chat_status(chat_id)
            if not status.enabled or status.active_event_id is not None:
                return AdminResult(
                    False,
                    "Нельзя создать событие: игра выключена или уже есть активное.",
                )
            mole_case = await self.mole_generator.generate()
        else:
            mole_case = None
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.repository.scheduling.manual_spawn(
                connection,
                chat_id,
                current,
                event_type,
                mole_case,
            ),
            immediate=True,
        )

    async def claim_event_delivery(self, event_id: str, kind: str) -> bool:
        return await self.database.transaction(
            lambda c: delivery.claim(c, event_id, kind, moscow_now()),
            immediate=True,
        )

    async def defer_event_delivery(
        self, event_id: str, kind: str, delay: timedelta
    ) -> None:
        await self.database.transaction(
            lambda c: delivery.defer(c, event_id, kind, moscow_now() + delay),
            immediate=True,
        )

    async def pending_card_edits(self):
        return await self.database.read(lambda c: delivery.pending_edits(c, moscow_now()))

    async def pending_closures(self):
        return await self.database.read(
            lambda c: delivery.pending_closures(c, moscow_iso(moscow_now()))
        )

    async def is_closed_card(self, event_id, chat_id, message_id):
        return await self.database.read(
            lambda c: c.execute(
                """SELECT 1 FROM game_events e WHERE e.id=? AND e.chat_id=? AND e.message_id=?
                   AND e.status!='active' AND NOT EXISTS (
                       SELECT 1 FROM event_delivery WHERE event_id=e.id
                   )""",
                (event_id, chat_id, message_id),
            ).fetchone() is not None
        )

    async def claim_event_result(self, event_id: str, text: str | None):
        return await self.database.transaction(
            lambda c: delivery.claim_result(c, event_id, text, moscow_now()),
            immediate=True,
        )

    async def complete_event_delivery(self, event_id: str, kind: str) -> None:
        await self.database.transaction(
            lambda c: delivery.complete(c, event_id, kind),
            immediate=True,
        )

    async def attach_message(
        self, event_id: str, message_id: int, *, now: datetime | None = None
    ) -> bool:
        return await self.database.transaction(
            lambda connection: self.repository.lifecycle.attach_message(
                connection, event_id, message_id, now or moscow_now()
            ),
            immediate=True,
        )

    async def cancel_publication(
        self,
        event_id: str,
        *,
        now: datetime | None = None,
    ) -> bool:
        current = now or moscow_now()
        return await self.database.transaction(
            lambda connection: self.repository.lifecycle.cancel_publication(
                connection, event_id, current
            ),
            immediate=True,
        )

    async def dashboard_snapshot(self, *, user_id, username, display_name, chat_id) -> DashboardSnapshot:
        economy = self.repository.economy
        # Register the profile and drain achievements via the normal commit hook
        # before opening the read-only snapshot for every field of the dashboard.
        current = moscow_now()

        def prepare(connection):
            economy.ensure_user(
                connection, user_id, username, display_name, moscow_iso(current)
            )
            self.season.prepare_dashboard(connection, user_id, chat_id, current)

        await self.database.transaction(prepare, immediate=True)

        def read(connection):
            return DashboardSnapshot(
                profile=economy.get_profile(connection, user_id),
                agents=economy.get_agents(connection, user_id),
                inventory=economy.get_inventory(connection, user_id),
                achievements=self.achievement_repository.archive(connection, user_id),
                leaderboard=economy.get_leaderboard(connection, 10),
                chat_status=self.repository.lifecycle.get_chat_status(
                    connection, chat_id
                )
                if chat_id is not None
                else None,
                slots=self.slots.state_from(connection, user_id, chat_id),
                reserved_agents=self.repository.death_mission.reserved_agents(
                    connection, user_id
                ),
                season=self.season.dashboard(connection, user_id, chat_id, current),
            )

        return await self.database.snapshot(read)

    async def get_chat_status(self, chat_id: int) -> ChatStatus:
        return await self.database.read(
            lambda connection: self.repository.lifecycle.get_chat_status(
                connection, chat_id
            )
        )
