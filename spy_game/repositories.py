"""Composition root for Spy Clicker persistence.

Concrete SQL operations live in persistence/. All repositories use the SQLite
connection supplied by the service, so multi-step settlement stays atomic.
"""
from __future__ import annotations

from collections.abc import Callable
from .death_mission_repository import DeathMissionRepository
from .death_mission_practice import DeathMissionPractice
from .rewards import RewardResolver
from .scheduler import ActivityPolicy, RandomSource
from .settings import SpySettings
from .persistence.base import RepositoryComponent, RepositoryContext, _new_event_id
from .persistence.economy import EconomyRepository
from .persistence.lifecycle import LifecycleRepository
from .persistence.scheduling import SchedulingRepository
from .persistence.recruitment import RecruitmentRepository
from .persistence.dead_drop import DeadDropRepository
from .persistence.death_operation import DeathOperationRepository
from .persistence.intercept import InterceptRepository
from .persistence.find_mole import FindMoleRepository
from .persistence.cooperative import CooperativeRepository
from .persistence.chase import ChaseRepository
from .persistence.contacts import ContactsRepository
from .persistence.progression import ProgressionRepository
from .persistence.slots import SlotsRepository


class SpyRepository(RepositoryComponent):
    def __init__(
        self,
        settings: SpySettings,
        activity_policy: ActivityPolicy,
        rng: RandomSource,
        reward_resolver: RewardResolver,
        event_id_factory: Callable[[], str] = _new_event_id,
    ) -> None:
        super().__init__(
            RepositoryContext(
                settings, activity_policy, rng, reward_resolver, event_id_factory
            )
        )
        self.economy = EconomyRepository(self.context)
        self.slots = SlotsRepository(self.context, economy=self.economy)
        self.chase = ChaseRepository(self.context, economy=self.economy)
        self.death_mission = DeathMissionRepository(self.economy)
        self.death_practice = DeathMissionPractice(self.death_mission)
        self.lifecycle = LifecycleRepository(
            self.context, death_mission=self.death_mission, chase=self.chase
        )
        self.scheduling = SchedulingRepository(self.context, lifecycle=self.lifecycle)
        self.recruitment = RecruitmentRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.dead_drop = DeadDropRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.death_operation = DeathOperationRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.intercept = InterceptRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.find_mole = FindMoleRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.cooperative = CooperativeRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.contacts = ContactsRepository(
            self.context, economy=self.economy, lifecycle=self.lifecycle
        )
        self.progression = ProgressionRepository(self.context, economy=self.economy)
