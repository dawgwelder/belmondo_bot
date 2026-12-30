import asyncio
import json
import logging
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta

from time_utils import MOSCOW
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram.error import TimedOut

import handlers.spy_game as spy_handlers
from handlers.spy import transport as spy_transport
from spy_game.director import DirectorDecision, RuleBasedDirector
from spy_game.models import (
    AgencyStatus,
    ClaimStatus,
    CooperativeStatus,
    DeadDropGameStatus,
    DeathOperationStatus,
    DirectorState,
    EconomyStatus,
    EquipmentStatus,
    FindMoleGameStatus,
    InterceptGameStatus,
    InterceptStatus,
    NpcStatus,
    RecruitmentProgress,
    TickResult,
)
from spy_game.rewards import RewardResolver
from spy_game.scheduler import ActivityPolicy
from spy_game.service import SpyGameService
from spy_game.settings import SpySettings


NOW = datetime(2026, 8, 30, 12, 0, tzinfo=MOSCOW)
CHAT_ID = -100123


class FixedRandom:
    def __init__(self, value=None):
        self.value = value

    def randint(self, start, end):
        return self.value if self.value is not None else start


class SequenceRandom:
    def __init__(self, *values):
        self.values = iter(values)

    def randint(self, start, end):
        return next(self.values)


class EndRandom:
    def randint(self, start, end):
        return end


def settings(
    tmp_path: Path,
    *,
    debounce=0,
    lifetime=60,
    equipment_slots=3,
    peak_messages=2,
    cooldown=60,
    inertia_window=120,
    inertia_one_in=3,
    random_average=6 * 60 * 60,
    html5_mole=False,
) -> SpySettings:
    return SpySettings(
        llm_mole_enabled=False,
        mode="dev",
        enabled=True,
        database_path=tmp_path / "spy.sqlite3",
        allowed_chat_ids=frozenset({CHAT_ID}),
        event_lifetime_seconds=lifetime,
        activity_threshold=2,
        activity_peak_messages=peak_messages,
        activity_inertia_window_seconds=inertia_window,
        activity_inertia_one_in=inertia_one_in,
        activity_random_average_seconds=random_average,
        activity_event_cooldown_seconds=cooldown,
        activity_user_debounce_seconds=debounce,
        activity_half_life_seconds=100,
        allow_manual_spawn=True,
        equipment_slots=equipment_slots,
        html5_mole_enabled=html5_mole,
    )


async def initialized_service(tmp_path, **kwargs):
    service = SpyGameService(settings(tmp_path, **kwargs), rng=FixedRandom())
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    return service


async def grant_agents(service, user_id, holdings):
    await service.get_profile(
        user_id=user_id,
        username=f"u{user_id}",
        display_name=f"User {user_id}",
        now=NOW,
    )
    await service.database.transaction(
        lambda connection: connection.executemany(
            """
            INSERT INTO user_agents(user_id, agent_type, amount)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, agent_type) DO UPDATE SET amount = excluded.amount
            """,
            [(user_id, agent_type, amount) for agent_type, amount in holdings.items()],
        ),
        immediate=True,
    )


async def grant_items(service, user_id, holdings):
    await service.get_profile(
        user_id=user_id,
        username=f"u{user_id}",
        display_name=f"User {user_id}",
        now=NOW,
    )
    await service.database.transaction(
        lambda connection: connection.executemany(
            """
            INSERT INTO user_items(user_id, item_type, amount)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, item_type) DO UPDATE SET amount = excluded.amount
            """,
            [(user_id, item_type, amount) for item_type, amount in holdings.items()],
        ),
        immediate=True,
    )


async def spawn_event(service, event_type):
    return await service.database.transaction(
        lambda connection: service.repository.scheduling.manual_spawn(
            connection,
            CHAT_ID,
            NOW,
            event_type,
        ),
        immediate=True,
    )


@pytest.mark.asyncio
async def test_director_and_reward_resolver_keep_economy_server_side(tmp_path):
    config = settings(tmp_path)
    state = DirectorState(
        chat_id=CHAT_ID,
        activity_score=10,
        active_players=1,
        minutes_since_last_event=60,
        recent_events=(),
        story_arc=None,
        story_stage=0,
        allowed_events=tuple(item.event_type for item in config.event_weights),
    )
    assert (
        await RuleBasedDirector(config, FixedRandom(1)).choose_event(state)
    ).event_type == "recruitment"
    assert (
        await RuleBasedDirector(config, SequenceRandom(9, 0)).choose_event(state)
    ).event_type == "dead_drop"
    assert (
        await RuleBasedDirector(config, SequenceRandom(12, 0)).choose_event(state)
    ).event_type == "intercept"
    assert (
        await RuleBasedDirector(config, SequenceRandom(15, 0)).choose_event(state)
    ).event_type == "cooperative_operation"
    assert (
        await RuleBasedDirector(config, SequenceRandom(16, 0)).choose_event(state)
    ).event_type == "chase"
    assert (
        await RuleBasedDirector(config, SequenceRandom(18, 0)).choose_event(state)
    ).event_type == "handler"
    assert (
        await RuleBasedDirector(config, SequenceRandom(20, 0)).choose_event(state)
    ).event_type == "npc"
    assert (
        await RuleBasedDirector(config, SequenceRandom(21, 0)).choose_event(state)
    ).event_type == "death_operation"
    rare_state = DirectorState(**{**state.__dict__, "recent_events": ("handler",)})
    assert (
        await RuleBasedDirector(config, SequenceRandom(5, 0)).choose_event(rare_state)
    ).event_type == "recruitment"
    reward = RewardResolver(config).resolve("recruitment", reputation=2)
    assert (reward.agent_type, reward.amount) == ("informant", 3)


@pytest.mark.asyncio
async def test_director_history_ignores_unpublished_events_and_orders_timestamp_ties(
    tmp_path,
):
    service = await initialized_service(tmp_path)
    try:
        for index, event_type in enumerate(("recruitment", "dead_drop", "handler")):
            result = await spawn_event(service, event_type)
            if index < 2:
                await service.attach_message(result.event.event_id, 100 + index, now=NOW)
            await service.database.transaction(
                lambda c: c.execute(
                    "UPDATE game_events SET status='expired' WHERE id=?",
                    (result.event.event_id,),
                ),
                immediate=True,
            )
        prepared = await service.database.transaction(
            lambda c: service.repository.scheduling.prepare_tick(
                c,
                {CHAT_ID: 2},
                service.settings.allowed_chat_ids,
                NOW + timedelta(minutes=10),
            ),
            immediate=True,
        )
        assert len(prepared.due) == 1
        assert prepared.due[0].recent_events == ("dead_drop", "recruitment")
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["duel_repository", "death_mission"])
async def test_tick_survives_failed_reconcile(tmp_path, monkeypatch, caplog, target):
    service = await initialized_service(tmp_path)
    try:
        owner = (
            service.duel_repository
            if target == "duel_repository"
            else service.repository.death_mission
        )

        def corrupt(connection, now):
            raise RuntimeError("corrupt")

        monkeypatch.setattr(owner, "reconcile", corrupt)
        caplog.set_level(logging.ERROR, logger="Belmondo Logger")

        result = await service.tick(now=NOW)

        assert isinstance(result, TickResult)
        assert any(
            record.levelno == logging.ERROR
            and "reconcile failed" in record.getMessage()
            for record in caplog.records
        )
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_fresh_activity_peak_spawns_in_the_same_tick(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        assert await service.record_activity(CHAT_ID, 1, now=NOW)
        assert await service.record_activity(CHAT_ID, 2, now=NOW)

        first_tick = await service.tick(now=NOW)
        assert len(first_tick.spawned) == 1
        assert first_tick.spawned[0].chat_id == CHAT_ID
        assert first_tick.spawned[0].trigger_reason == "peak"
        status = await service.get_chat_status(CHAT_ID)
        assert status.next_event_at is None
        assert status.active_event_id == first_tick.spawned[0].event_id
        assert status.activity_score == 2
        assert await service.attach_message(first_tick.spawned[0].event_id, 10, now=NOW)
        status = await service.get_chat_status(CHAT_ID)
        assert status.activity_score == pytest.approx(0.9)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_activity_debounce_and_decay_are_deterministic(tmp_path):
    config = settings(tmp_path, debounce=20, peak_messages=3)
    policy = ActivityPolicy(config)
    assert policy.update_score(8, NOW, 0, NOW + timedelta(seconds=100)) == 4

    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        assert await service.record_activity(CHAT_ID, 1, now=NOW)
        assert not await service.record_activity(
            CHAT_ID, 1, now=NOW + timedelta(seconds=19)
        )
        assert await service.record_activity(
            CHAT_ID, 1, now=NOW + timedelta(seconds=20)
        )
        await service.tick(now=NOW + timedelta(seconds=20))
        status = await service.get_chat_status(CHAT_ID)
        assert status.activity_score == 2
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_accumulated_score_cannot_spawn_after_chat_goes_quiet(tmp_path):
    service = await initialized_service(tmp_path, peak_messages=3)
    try:
        await service.record_activity(CHAT_ID, 1, now=NOW)
        await service.record_activity(CHAT_ID, 2, now=NOW)
        active = await service.tick(now=NOW)
        assert active.spawned == ()

        status = await service.get_chat_status(CHAT_ID)
        assert status.activity_score == 2
        assert status.next_event_at is None

        quiet = await service.tick(now=NOW + timedelta(minutes=30))
        assert quiet.spawned == ()
        assert (await service.get_chat_status(CHAT_ID)).next_event_at is None

        new_peak_at = NOW + timedelta(minutes=30, seconds=1)
        for user_id in (3, 4, 5):
            await service.record_activity(CHAT_ID, user_id, now=new_peak_at)
        new_peak = await service.tick(now=new_peak_at)
        assert len(new_peak.spawned) == 1
    finally:
        await service.close()


def test_policy_prioritizes_peak_and_respects_common_cooldown(tmp_path):
    policy = ActivityPolicy(settings(tmp_path, peak_messages=3, cooldown=60))
    rng = FixedRandom()

    assert policy.trigger_reason(20, 2, NOW, None, NOW, rng) is None
    assert policy.trigger_reason(20, 3, NOW, None, NOW, rng) == "peak"
    assert (
        policy.trigger_reason(
            20,
            3,
            NOW,
            NOW,
            NOW + timedelta(seconds=59),
            rng,
        )
        is None
    )
    assert (
        policy.trigger_reason(
            20,
            3,
            NOW,
            NOW,
            NOW + timedelta(seconds=60),
            rng,
        )
        == "peak"
    )


def test_policy_supports_inertia_and_random_channels(tmp_path):
    policy = ActivityPolicy(settings(tmp_path, peak_messages=3))
    winning_roll = EndRandom()

    assert (
        policy.trigger_reason(
            20,
            1,
            NOW,
            None,
            NOW + timedelta(seconds=30),
            winning_roll,
        )
        == "inertia"
    )
    assert (
        policy.trigger_reason(
            0,
            0,
            NOW,
            None,
            NOW + timedelta(minutes=10),
            winning_roll,
        )
        == "random"
    )


def test_activity_profiles_resolve_to_distinct_trigger_settings(tmp_path):
    config = SpySettings(
        llm_mole_enabled=False,
        mode="dev",
        enabled=True,
        database_path=tmp_path / "profiles.sqlite3",
        allowed_chat_ids=frozenset({CHAT_ID}),
    )
    policy = ActivityPolicy(config)

    balanced = policy.trigger_settings("balanced")
    assert (
        balanced.threshold,
        balanced.peak_messages,
        balanced.inertia_one_in,
        balanced.random_average_seconds,
        balanced.event_cooldown_seconds,
    ) == (5.5, 3, 2, 90 * 60, 10 * 60)

    calm = policy.trigger_settings("calm")
    assert (
        calm.threshold,
        calm.peak_messages,
        calm.inertia_one_in,
        calm.random_average_seconds,
        calm.event_cooldown_seconds,
    ) == (6.0, 4, 3, 2 * 60 * 60, 12 * 60)

    aggressive = policy.trigger_settings("aggressive")
    assert (
        aggressive.threshold,
        aggressive.peak_messages,
        aggressive.inertia_window_seconds,
        aggressive.inertia_one_in,
        aggressive.random_average_seconds,
        aggressive.event_cooldown_seconds,
    ) == (4.5, 2, 3 * 60, 2, 45 * 60, 8 * 60)


@pytest.mark.asyncio
async def test_activity_profile_is_persisted_and_controls_chat_trigger(tmp_path):
    config = settings(tmp_path, peak_messages=3)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    try:
        for user_id in (1, 2):
            await first.record_activity(CHAT_ID, user_id, now=NOW)
        assert (await first.tick(now=NOW)).spawned == ()
        assert (await first.get_chat_status(CHAT_ID)).activity_score == 2

        result = await first.set_activity_profile(
            CHAT_ID,
            "aggressive",
            now=NOW + timedelta(seconds=1),
        )
        assert result.ok
        status = await first.get_chat_status(CHAT_ID)
        assert status.activity_profile == "aggressive"
        assert status.activity_score == 2

        for user_id in (3, 4):
            await first.record_activity(
                CHAT_ID,
                user_id,
                now=NOW + timedelta(seconds=30),
            )
        tick = await first.tick(now=NOW + timedelta(seconds=30))
        assert len(tick.spawned) == 1
        assert tick.spawned[0].trigger_reason == "peak"
    finally:
        await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=31))
    try:
        assert (await second.get_chat_status(CHAT_ID)).activity_profile == "aggressive"
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_inertia_channel_spawns_in_short_activity_tail(tmp_path):
    config = settings(
        tmp_path,
        peak_messages=4,
        inertia_one_in=2,
    )
    rng = SequenceRandom(1, 1, 2, 1, 0)
    service = SpyGameService(config, rng=rng)
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        for user_id in (1, 2, 3):
            await service.record_activity(CHAT_ID, user_id, now=NOW)
        assert (await service.tick(now=NOW)).spawned == ()

        result = await service.tick(now=NOW + timedelta(seconds=30))
        assert len(result.spawned) == 1
        assert result.spawned[0].trigger_reason == "inertia"
        payload = await service.database.read(
            lambda connection: connection.execute(
                "SELECT payload_json FROM game_events WHERE id = ?",
                (result.spawned[0].event_id,),
            ).fetchone()[0]
        )
        assert '"trigger_reason":"inertia"' in payload
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_random_channel_can_spawn_without_activity(tmp_path):
    config = settings(tmp_path, random_average=30)
    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        result = await service.tick(now=NOW)
        assert len(result.spawned) == 1
        assert result.spawned[0].trigger_reason == "random"
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_story_hook_loads_matching_lore_for_narrator(tmp_path):
    class StoryDirector:
        async def choose_event(self, _state):
            return DirectorDecision(
                "intercept",
                tone="paranoid",
                story_hook="section_7",
                intensity=2,
            )

    service = SpyGameService(
        settings(tmp_path),
        rng=FixedRandom(),
        director=StoryDirector(),
    )
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        await service.record_activity(CHAT_ID, 1, now=NOW)
        await service.record_activity(CHAT_ID, 2, now=NOW)
        result = await service.tick(now=NOW)
        assert result.spawned[0].story_hook == "section_7"
        assert any("Секция 7" in text for text in result.spawned[0].lore_context)
    finally:
        await service.close()


@pytest.mark.parametrize(
    ("story_stage", "mole_allowed"),
    ((2, False), (3, True), (4, True)),
)
@pytest.mark.asyncio
async def test_tick_allows_find_mole_from_story_stage_three(
    tmp_path,
    story_stage,
    mole_allowed,
):
    observed_states = []

    class CapturingDirector:
        async def choose_event(self, state):
            observed_states.append(state)
            return DirectorDecision("recruitment")

    service = SpyGameService(
        settings(tmp_path),
        rng=FixedRandom(),
        director=CapturingDirector(),
    )
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    await service.database.transaction(
        lambda connection: connection.execute(
            "UPDATE chat_state SET story_arc = 'mole_hunt', story_stage = ? "
            "WHERE chat_id = ?",
            (story_stage, CHAT_ID),
        ),
        immediate=True,
    )
    try:
        await service.record_activity(CHAT_ID, 1, now=NOW)
        await service.record_activity(CHAT_ID, 2, now=NOW)
        tick = await service.tick(now=NOW)

        assert len(tick.spawned) == 1
        assert len(observed_states) == 1
        assert ("find_mole" in observed_states[0].allowed_events) is mole_allowed
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_concurrent_claim_has_three_winners_and_one_reward_each(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        spawned = await service.manual_spawn(CHAT_ID, now=NOW)
        event_id = spawned.event.event_id

        async def claim(user_id):
            return await service.claim_event(
                event_id=event_id,
                action="claim",
                chat_id=CHAT_ID,
                user_id=user_id,
                username=f"u{user_id}",
                display_name=f"User {user_id}",
                now=NOW + timedelta(seconds=1),
            )

        results = await asyncio.gather(*(claim(user_id) for user_id in range(1, 51)))
        winners = [result for result in results if result.status is ClaimStatus.WON]
        assert len(winners) == 3
        assert (
            sum(result.status is ClaimStatus.ALREADY_RESOLVED for result in results)
            == 47
        )

        assert sorted(result.claims for result in winners) == [1, 2, 3]
        for winner in winners:
            holdings = await service.get_agents(winner.winner_user_id)
            assert [(item.agent_type, item.amount) for item in holdings] == [
                ("informant", 1)
            ]
        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT status FROM game_events WHERE id = ?",
                    (event_id,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                    (event_id,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_participants WHERE event_id = ?",
                    (event_id,),
                ).fetchone()[0],
            )
        )
        assert state == ("resolved", 3, 3)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_recruitment_counts_each_user_only_once_and_closes_on_third(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (await service.manual_spawn(CHAT_ID, now=NOW)).event

        async def claim(user_id, second):
            return await service.claim_event(
                event_id=event.event_id,
                action="claim",
                chat_id=CHAT_ID,
                user_id=user_id,
                username=f"u{user_id}",
                display_name=f"User {user_id}",
                now=NOW + timedelta(seconds=second),
            )

        first = await claim(1, 1)
        duplicate = await claim(1, 2)
        second = await claim(2, 3)
        assert (first.claims, second.claims) == (1, 2)
        assert duplicate.status is ClaimStatus.ALREADY_CLAIMED
        assert (
            await service.get_chat_status(CHAT_ID)
        ).active_event_id == event.event_id

        third = await claim(3, 4)
        assert (third.status, third.claims, third.required_claims) == (
            ClaimStatus.WON,
            3,
            3,
        )
        assert (await service.get_chat_status(CHAT_ID)).active_event_id is None
        assert [
            (holding.agent_type, holding.amount)
            for holding in await service.get_agents(1)
        ] == [("informant", 1)]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_reward_failure_rolls_back_claim_and_user(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        spawned = await service.manual_spawn(CHAT_ID, now=NOW)
        event_id = spawned.event.event_id
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_spy_reward
                BEFORE INSERT ON user_agents
                BEGIN
                    SELECT RAISE(ABORT, 'test reward failure');
                END
                """
            ),
            immediate=True,
        )

        with pytest.raises(Exception, match="test reward failure"):
            await service.claim_event(
                event_id=event_id,
                action="claim",
                chat_id=CHAT_ID,
                user_id=7,
                username="rollback",
                display_name="Rollback",
                now=NOW + timedelta(seconds=1),
            )

        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT status FROM game_events WHERE id = ?", (event_id,)
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM users WHERE user_id = 7"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                    (event_id,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_participants WHERE event_id = ?",
                    (event_id,),
                ).fetchone()[0],
            )
        )
        assert state == ("active", 0, 0, 0)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_handler_exchange_is_atomic_and_idempotent(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (await spawn_event(service, "handler")).event

        insufficient = await service.exchange_with_handler(
            event_id=event.event_id,
            recipe_id="tier2",
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="James",
            now=NOW + timedelta(seconds=1),
        )
        assert insufficient.status is EconomyStatus.INSUFFICIENT_RESOURCES
        assert [(item.agent_type, item.amount) for item in insufficient.required] == [
            ("informant", 10)
        ]
        assert (
            await service.get_chat_status(CHAT_ID)
        ).active_event_id == event.event_id

        await grant_agents(service, 1, {"informant": 10})
        exchanged = await service.exchange_with_handler(
            event_id=event.event_id,
            recipe_id="tier2",
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="James",
            now=NOW + timedelta(seconds=2),
        )
        duplicate = await service.exchange_with_handler(
            event_id=event.event_id,
            recipe_id="tier2",
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="James",
            now=NOW + timedelta(seconds=3),
        )

        assert exchanged.status is EconomyStatus.SUCCESS
        assert (exchanged.reward.agent_type, exchanged.reward.amount) == (
            "operative",
            2,
        )
        assert duplicate.status is EconomyStatus.ALREADY_RESOLVED
        assert [
            (item.agent_type, item.amount) for item in await service.get_agents(1)
        ] == [("operative", 2)]
        history = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT outcome FROM event_history WHERE event_id = ?",
                    (event.event_id,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM economy_history WHERE source_event_id = ?",
                    (event.event_id,),
                ).fetchone()[0],
            )
        )
        assert history == ("exchanged", 1)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_handler_can_create_tier_three_agent(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(
            service,
            1,
            {"operative": 2, "observer": 2, "courier": 2},
        )
        event = (await spawn_event(service, "handler")).event
        result = await service.exchange_with_handler(
            event_id=event.event_id,
            recipe_id="tier3",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=1),
        )
        assert result.status is EconomyStatus.SUCCESS
        assert result.reward.agent_type == "analyst"
        assert [
            (item.agent_type, item.amount) for item in await service.get_agents(1)
        ] == [("analyst", 2)]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_handler_failure_rolls_back_event_cost_and_reward(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(service, 1, {"informant": 10})
        event = (await spawn_event(service, "handler")).event
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_economy_history
                BEFORE INSERT ON economy_history
                BEGIN
                    SELECT RAISE(ABORT, 'test economy failure');
                END
                """
            ),
            immediate=True,
        )

        with pytest.raises(Exception, match="test economy failure"):
            await service.exchange_with_handler(
                event_id=event.event_id,
                recipe_id="tier2",
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Agent",
                now=NOW + timedelta(seconds=1),
            )

        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT status FROM game_events WHERE id = ?", (event.event_id,)
                ).fetchone()[0],
                connection.execute(
                    "SELECT amount FROM user_agents WHERE user_id = 1 AND agent_type = 'informant'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM user_agents WHERE user_id = 1 AND agent_type = 'operative'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                    (event.event_id,),
                ).fetchone()[0],
            )
        )
        assert state == ("active", 10, 0, 0)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_concurrent_dead_drop_has_one_winner_and_persists_item(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (
            await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)
        ).event

        async def search(user_id):
            return await service.search_dead_drop(
                event_id=event.event_id,
                chat_id=CHAT_ID,
                user_id=user_id,
                username=f"u{user_id}",
                display_name=f"User {user_id}",
                now=NOW + timedelta(seconds=1),
            )

        results = await asyncio.gather(*(search(user_id) for user_id in range(1, 21)))
        winners = [result for result in results if result.status is ClaimStatus.WON]
        assert len(winners) == 1
        assert (
            sum(result.status is ClaimStatus.ALREADY_RESOLVED for result in results)
            == 19
        )
        winner_id = winners[0].winner_user_id
        assert (
            winners[0].reward.reward_type,
            winners[0].reward.reward_id,
            winners[0].reward.amount,
        ) == ("item", "intel_file", 1)
        inventory = await service.get_inventory(winner_id)
        assert [(item.item_type, item.amount) for item in inventory.items] == [
            ("intel_file", 1)
        ]
        history_count = await service.database.read(
            lambda connection: connection.execute(
                "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()[0]
        )
        assert history_count == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_dead_drop_item_failure_rolls_back_event_and_user(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (
            await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)
        ).event
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_dead_drop_item
                BEFORE INSERT ON user_items
                BEGIN
                    SELECT RAISE(ABORT, 'test item failure');
                END
                """
            ),
            immediate=True,
        )
        with pytest.raises(Exception, match="test item failure"):
            await service.search_dead_drop(
                event_id=event.event_id,
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Agent",
                now=NOW + timedelta(seconds=1),
            )
        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT status FROM game_events WHERE id = ?", (event.event_id,)
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM users WHERE user_id = 1"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                    (event.event_id,),
                ).fetchone()[0],
            )
        )
        assert state == ("active", 0, 0)
    finally:
        await service.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("lost_alert", [False, True])
async def test_death_operation_needs_separate_telegram_button(tmp_path, lost_alert):
    service = SpyGameService(settings(tmp_path), rng=FixedRandom(100))
    await service.initialize()
    try:
        await service.enable_chat(CHAT_ID)
        await grant_agents(service, 1, {"informant": 10})
        event = (
            await service.manual_spawn(CHAT_ID, event_type="death_operation")
        ).event
        await service.attach_message(event.event_id, 900)
        bot = SimpleNamespace(
            send_message=AsyncMock(return_value=SimpleNamespace(message_id=901)),
            edit_message_text=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        context = SimpleNamespace(bot_data={"spy_game": service}, bot=bot)
        query = SimpleNamespace(
            data=f"spy:death:{event.event_id}",
            id="preview",
            answer=AsyncMock(),
            message=SimpleNamespace(message_id=900),
            edit_message_text=AsyncMock(),
            edit_message_reply_markup=AsyncMock(),
        )
        update = SimpleNamespace(
            callback_query=query,
            effective_chat=SimpleNamespace(id=CHAT_ID),
            effective_user=SimpleNamespace(
                id=1, username="u1", full_name="Private Name"
            ),
        )
        if lost_alert:
            query.answer.side_effect = TimedOut()
            await spy_handlers.spy_callback(update, context)
            bot.send_message.assert_not_awaited()
            query.id, query.answer = "retry", AsyncMock()
        else:
            await spy_handlers.spy_callback(update, context)
        await spy_handlers.spy_callback(update, context)
        assert sum(a.amount for a in await service.get_agents(1)) == 10
        bot.send_message.assert_awaited_once()
        warning = bot.send_message.await_args.kwargs
        assert "Private Name" not in warning["text"]
        button = warning["reply_markup"].inline_keyboard[0][0]
        assert button.callback_data.startswith(f"spy:deathconfirm:{event.event_id}.")
        assert len(button.callback_data.encode()) <= 64
        query.id, query.data, query.message.message_id = (
            "confirm",
            button.callback_data,
            901,
        )
        query.answer.side_effect = [TimedOut(), None]
        await spy_handlers.spy_callback(update, context)
        await spy_handlers.spy_callback(update, context)
        assert await service.get_agents(1) == ()
        bot.edit_message_text.assert_awaited_once()
        assert bot.edit_message_text.await_args.kwargs["message_id"] == 900
        query.edit_message_text.assert_awaited_once()
        bot.send_message.assert_awaited_once()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_death_operation_rejects_stale_and_foreign_confirmations(tmp_path):
    service = await initialized_service(tmp_path, lifetime=180)
    try:
        event = (
            await service.manual_spawn(CHAT_ID, event_type="death_operation", now=NOW)
        ).event
        for uid in (1, 2):
            await grant_agents(service, uid, {"informant": 10})

        async def click(request_id, token=None, *, user=1, seconds=0):
            return await service.run_death_operation(
                event_id=event.event_id,
                chat_id=CHAT_ID,
                user_id=user,
                username=None,
                display_name="Agent",
                request_id=request_id,
                action="deathconfirm" if token else "death",
                confirmation_token=token,
                now=NOW + timedelta(seconds=seconds),
            )

        first = await click("first")
        # A pre-upgrade row contains a stake and deadline but no token.
        await service.database.transaction(
            lambda c: c.execute(
                "UPDATE event_participants SET payload_json="
                "json_remove(payload_json, '$.confirmation_token')"
            ),
            immediate=True,
        )
        stale = DeathOperationStatus.STALE_CONFIRMATION
        assert (await click("legacy", first.confirmation_token)).status is stale
        preview = await click("preview")
        assert preview.status is DeathOperationStatus.CONFIRMATION_REQUIRED
        token = preview.confirmation_token
        assert (await click("preview", token)).status is stale
        await click("second-player", user=2)
        assert (await click("other", token, user=2)).status is stale
        newer = await click("newer")
        assert (await click("superseded", token)).status is stale
        assert (
            await click("late", newer.confirmation_token, seconds=60)
        ).status is stale
        renewed = await click("renew", seconds=61)
        await grant_agents(service, 1, {"informant": 9, "courier": 1})
        assert (
            await click("changed", renewed.confirmation_token, seconds=62)
        ).status is stale
        for uid in (1, 2):
            assert sum(a.amount for a in await service.get_agents(uid)) == 10
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_death_operation_requires_confirmation_and_doubles_stake_on_success(
    tmp_path,
):
    config = settings(tmp_path)
    service = SpyGameService(config, rng=SequenceRandom(1, 0))
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        await grant_agents(service, 1, {"informant": 3, "operative": 1})
        event = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="death_operation",
                now=NOW,
            )
        ).event

        confirmation = await service.run_death_operation(
            event_id=event.event_id,
            action="death",
            chat_id=CHAT_ID,
            user_id=1,
            username="agent",
            display_name="Agent",
            now=NOW + timedelta(seconds=1),
        )
        assert confirmation.status is DeathOperationStatus.CONFIRMATION_REQUIRED
        assert [(item.agent_type, item.amount) for item in confirmation.staked] == [
            ("informant", 3),
            ("operative", 1),
        ]
        assert [
            (item.agent_type, item.amount) for item in await service.get_agents(1)
        ] == [
            ("informant", 3),
            ("operative", 1),
        ]

        result = await service.run_death_operation(
            event_id=event.event_id,
            action="deathconfirm",
            request_id="confirm",
            confirmation_token=confirmation.confirmation_token,
            chat_id=CHAT_ID,
            user_id=1,
            username="agent",
            display_name="Agent",
            now=NOW + timedelta(seconds=2),
        )
        assert result.status is DeathOperationStatus.WON
        assert [(item.agent_type, item.amount) for item in result.rewards] == [
            ("informant", 6),
            ("operative", 2),
            ("analyst", 1),
        ]
        assert [
            (item.agent_type, item.amount) for item in await service.get_agents(1)
        ] == [
            ("analyst", 1),
            ("informant", 6),
            ("operative", 2),
        ]

        duplicate = await service.run_death_operation(
            event_id=event.event_id,
            action="deathconfirm",
            request_id="confirm",
            confirmation_token=confirmation.confirmation_token,
            chat_id=CHAT_ID,
            user_id=1,
            username="agent",
            display_name="Agent",
            now=NOW + timedelta(seconds=3),
        )
        assert duplicate == replace(result, replayed=True)
        history_count = await service.database.read(
            lambda connection: connection.execute(
                "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()[0]
        )
        assert history_count == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_death_operation_failure_loses_all_agents(tmp_path):
    config = settings(tmp_path)
    service = SpyGameService(config, rng=FixedRandom(100))
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        await grant_agents(service, 1, {"informant": 4, "courier": 2})
        event = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="death_operation",
                now=NOW,
            )
        ).event
        player = dict(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
        )
        preview = await service.run_death_operation(
            **player,
            action="death",
            request_id="preview",
            now=NOW,
        )
        result = await service.run_death_operation(
            **player,
            action="deathconfirm",
            request_id="confirm",
            confirmation_token=preview.confirmation_token,
            now=NOW + timedelta(seconds=2),
        )
        assert result.status is DeathOperationStatus.LOST
        assert result.rewards == ()
        assert await service.get_agents(1) == ()
        history = await service.database.read(
            lambda connection: connection.execute(
                "SELECT outcome, reward_type FROM event_history WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()
        )
        assert tuple(history) == ("lost", None)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_death_operation_confirmation_survives_restart(tmp_path):
    config = settings(tmp_path)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    await grant_agents(first, 1, {"informant": 2})
    event = (
        await first.manual_spawn(
            CHAT_ID,
            event_type="death_operation",
            now=NOW,
        )
    ).event
    await first.attach_message(event.event_id, 99, now=NOW)
    pending = await first.run_death_operation(
        event_id=event.event_id,
        action="death",
        chat_id=CHAT_ID,
        user_id=1,
        username=None,
        display_name="Agent",
        now=NOW + timedelta(seconds=1),
    )
    assert pending.status is DeathOperationStatus.CONFIRMATION_REQUIRED
    await first.close()

    second = SpyGameService(config, rng=SequenceRandom(1, 0))
    await second.initialize(now=NOW + timedelta(seconds=2))
    try:
        result = await second.run_death_operation(
            event_id=event.event_id,
            action="deathconfirm",
            request_id="confirm",
            confirmation_token=pending.confirmation_token,
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=2),
        )
        assert result.status is DeathOperationStatus.WON
        assert [
            (item.agent_type, item.amount) for item in await second.get_agents(1)
        ] == [
            ("analyst", 1),
            ("informant", 4),
        ]
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_death_operation_needs_agents_and_rolls_back_failed_resolution(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="death_operation",
                now=NOW,
            )
        ).event
        empty = await service.run_death_operation(
            event_id=event.event_id,
            action="death",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=1),
        )
        assert empty.status is DeathOperationStatus.INSUFFICIENT_AGENTS

        await grant_agents(service, 1, {"informant": 2})
        confirmation = await service.run_death_operation(
            event_id=event.event_id,
            action="death",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=2),
        )
        assert confirmation.status is DeathOperationStatus.CONFIRMATION_REQUIRED
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_death_operation
                BEFORE UPDATE OF amount ON user_agents
                WHEN NEW.amount = 0
                BEGIN
                    SELECT RAISE(ABORT, 'test death operation failure');
                END
                """
            ),
            immediate=True,
        )
        with pytest.raises(Exception, match="test death operation failure"):
            await service.run_death_operation(
                event_id=event.event_id,
                action="deathconfirm",
                request_id="confirm",
                confirmation_token=confirmation.confirmation_token,
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Agent",
                now=NOW + timedelta(seconds=3),
            )
        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT status FROM game_events WHERE id = ?",
                    (event.event_id,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT amount FROM user_agents WHERE user_id = 1 AND agent_type = 'informant'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                    (event.event_id,),
                ).fetchone()[0],
            )
        )
        assert state == ("active", 2, 0)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_intercept_first_answer_resolves_and_correct_choice_rewards_item(
    tmp_path,
):
    service = await initialized_service(tmp_path)
    try:
        event = (
            await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)
        ).event
        assert event.config_id == "midnight_frequency"
        result = await service.answer_intercept(
            event_id=event.event_id,
            choice_id="bravo",
            chat_id=CHAT_ID,
            user_id=1,
            username="agent",
            display_name="Agent",
            now=NOW + timedelta(seconds=1),
        )
        assert result.status is InterceptStatus.CORRECT
        assert (result.reward.reward_id, result.reward.amount) == ("access_code", 1)
        inventory = await service.get_inventory(1)
        assert [(item.item_type, item.amount) for item in inventory.items] == [
            ("access_code", 1)
        ]
        duplicate = await service.answer_intercept(
            event_id=event.event_id,
            choice_id="alpha",
            chat_id=CHAT_ID,
            user_id=2,
            username=None,
            display_name="Late",
            now=NOW + timedelta(seconds=2),
        )
        assert duplicate.status is InterceptStatus.ALREADY_RESOLVED
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_intercept_wrong_choice_closes_event_without_reward(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (
            await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)
        ).event
        result = await service.answer_intercept(
            event_id=event.event_id,
            choice_id="alpha",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=1),
        )
        assert result.status is InterceptStatus.INCORRECT
        assert result.reward is None
        assert (await service.get_inventory(1)).items == ()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_cooperative_operation_rewards_each_distinct_participant_once(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        event = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="cooperative_operation",
                now=NOW,
            )
        ).event
        first = await service.contribute_cooperative(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="One",
            now=NOW + timedelta(seconds=1),
        )
        duplicate = await service.contribute_cooperative(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="One",
            now=NOW + timedelta(seconds=2),
        )
        second = await service.contribute_cooperative(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=2,
            username=None,
            display_name="Two",
            now=NOW + timedelta(seconds=3),
        )
        completed = await service.contribute_cooperative(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=3,
            username=None,
            display_name="Three",
            now=NOW + timedelta(seconds=4),
        )
        assert first.status is CooperativeStatus.CONTRIBUTED
        assert duplicate.status is CooperativeStatus.ALREADY_CONTRIBUTED
        assert second.status is CooperativeStatus.CONTRIBUTED
        assert completed.status is CooperativeStatus.COMPLETED
        assert completed.participant_user_ids == (1, 2, 3)
        for user_id in (1, 2, 3):
            assert [
                (item.agent_type, item.amount)
                for item in await service.get_agents(user_id)
            ] == [("informant", 2)]
        history_count = await service.database.read(
            lambda connection: connection.execute(
                "SELECT COUNT(*) FROM event_history WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()[0]
        )
        assert history_count == 6
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_significant_events_advance_persisted_story_arc(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        intercept = (
            await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)
        ).event
        await service.answer_intercept(
            event_id=intercept.event_id,
            choice_id="bravo",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="One",
            now=NOW + timedelta(seconds=1),
        )
        stage_one = await service.get_chat_status(CHAT_ID)
        assert (stage_one.story_arc, stage_one.story_stage) == ("mole_hunt", 1)
        assert "Секции 7" in stage_one.story_summary

        cooperative = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="cooperative_operation",
                now=NOW + timedelta(seconds=2),
            )
        ).event
        for user_id in (1, 2, 3):
            await service.contribute_cooperative(
                event_id=cooperative.event_id,
                chat_id=CHAT_ID,
                user_id=user_id,
                username=None,
                display_name=str(user_id),
                now=NOW + timedelta(seconds=2 + user_id),
            )
        assert (await service.get_chat_status(CHAT_ID)).story_stage == 2

        await grant_agents(service, 1, {"informant": 10})
        handler = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="handler",
                now=NOW + timedelta(seconds=6),
            )
        ).event
        exchange = await service.exchange_with_handler(
            event_id=handler.event_id,
            recipe_id="tier2",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="One",
            now=NOW + timedelta(seconds=7),
        )
        assert exchange.status is EconomyStatus.SUCCESS
        final = await service.get_chat_status(CHAT_ID)
        assert final.story_stage == 3
        assert "Ячейка крота раскрыта" in final.story_summary

        await grant_agents(service, 1, {"informant": 20})
        npc = (
            await service.manual_spawn(
                CHAT_ID,
                event_type="npc",
                now=NOW + timedelta(seconds=8),
            )
        ).event
        await service.interact_with_npc(
            event_id=npc.event_id,
            recipe_id="recruiter_network",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="One",
            now=NOW + timedelta(seconds=9),
        )
        epilogue = await service.get_chat_status(CHAT_ID)
        assert epilogue.story_stage == 4
        assert "Поиск крота завершён" in epilogue.story_summary
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_recruiter_npc_atomically_spends_cost_and_applies_agency_bonus(tmp_path):
    config = settings(tmp_path)
    base_reward = RewardResolver(config).resolve_npc(
        config.npc_recipe("recruiter_network"),
        agency_level=0,
        rng=FixedRandom(91),
    )
    boosted_reward = RewardResolver(config).resolve_npc(
        config.npc_recipe("recruiter_network"),
        agency_level=1,
        rng=FixedRandom(91),
    )
    assert config.agent_tier(base_reward.reward_id) == 3
    assert config.agent_tier(boosted_reward.reward_id) == 4

    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        await grant_agents(service, 1, {"informant": 20})
        event = (await service.manual_spawn(CHAT_ID, event_type="npc", now=NOW)).event
        assert event.config_id == "recruiter"
        result = await service.interact_with_npc(
            event_id=event.event_id,
            recipe_id="recruiter_network",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Recruit",
            now=NOW + timedelta(seconds=1),
        )
        assert result.status is NpcStatus.SUCCESS
        assert (result.reward.reward_type, result.reward.reward_id) == (
            "agent",
            "operative",
        )
        assert result.reward.amount == 2
        assert [
            (holding.agent_type, holding.amount)
            for holding in await service.get_agents(1)
        ] == [("operative", 2)]
        duplicate = await service.interact_with_npc(
            event_id=event.event_id,
            recipe_id="recruiter_network",
            chat_id=CHAT_ID,
            user_id=2,
            username=None,
            display_name="Late",
            now=NOW + timedelta(seconds=2),
        )
        assert duplicate.status is NpcStatus.ALREADY_RESOLVED
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_all_permanent_contacts_can_also_spawn_as_bonus_npc_events(tmp_path):
    config = settings(tmp_path)
    assert config.event_npc_ids == (
        "recruiter",
        "operations_chief",
        "counterintelligence",
    )
    service = SpyGameService(config, rng=EndRandom())
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        event = (await service.manual_spawn(CHAT_ID, event_type="npc", now=NOW)).event
        assert event.config_id == "counterintelligence"
        payload = await service.database.read(
            lambda connection: connection.execute(
                "SELECT payload_json FROM game_events WHERE id = ?",
                (event.event_id,),
            ).fetchone()[0]
        )
        assert '"config_id":"counterintelligence"' in payload
        assert (
            '"counter_double","counter_ghost","counter_cache","counter_passport","counter_surveillance"'
            in payload
        )
        assert '"reward_multiplier":2' in payload

        await grant_agents(service, 1, {"operative": 1})
        await grant_items(service, 1, {"intel_file": 1})
        result = await service.interact_with_npc(
            event_id=event.event_id,
            recipe_id="counter_double",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Counter",
            now=NOW + timedelta(seconds=1),
        )
        assert result.status is NpcStatus.SUCCESS
        assert (
            result.reward.reward_type,
            result.reward.reward_id,
            result.reward.amount,
        ) == ("agent", "double_agent", 2)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_legacy_npc_event_without_bonus_field_survives_restart(tmp_path):
    config = settings(tmp_path)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    event = (await first.manual_spawn(CHAT_ID, event_type="npc", now=NOW)).event
    await first.attach_message(event.event_id, 901, now=NOW)
    await grant_agents(first, 1, {"informant": 20})
    try:
        payload = await first.database.read(
            lambda connection: json.loads(
                connection.execute(
                    "SELECT payload_json FROM game_events WHERE id = ?",
                    (event.event_id,),
                ).fetchone()[0]
            )
        )
        payload.pop("reward_multiplier")
        await first.database.transaction(
            lambda connection: connection.execute(
                "UPDATE game_events SET payload_json = ? WHERE id = ?",
                (
                    json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                    event.event_id,
                ),
            ),
            immediate=True,
        )
    finally:
        await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=1))
    try:
        assert (await second.get_chat_status(CHAT_ID)).active_event_id == event.event_id
        result = await second.interact_with_npc(
            event_id=event.event_id,
            recipe_id="recruiter_network",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Legacy",
            now=NOW + timedelta(seconds=2),
        )
        assert result.status is NpcStatus.SUCCESS
        assert result.reward.amount == 1
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_permanent_contact_exchange_is_atomic_idempotent_and_event_free(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(service, 1, {"operative": 1})
        await grant_items(service, 1, {"fake_passport": 1})

        result = await service.exchange_with_contact(
            operation_id="telegram-callback-1",
            recipe_id="chief_illegal",
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="Private Bond",
            now=NOW + timedelta(seconds=1),
        )
        assert result.status is NpcStatus.SUCCESS
        assert (result.reward.reward_type, result.reward.reward_id) == (
            "agent",
            "illegal_agent",
        )
        assert [
            (holding.agent_type, holding.amount)
            for holding in await service.get_agents(1)
        ] == [("illegal_agent", 1)]
        assert (await service.get_inventory(1)).items == ()
        assert (await service.get_chat_status(CHAT_ID)).active_event_id is None

        duplicate = await service.exchange_with_contact(
            operation_id="telegram-callback-1",
            recipe_id="chief_illegal",
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="Private Bond",
            now=NOW + timedelta(seconds=2),
        )
        assert duplicate == result
        history = await service.database.read(
            lambda connection: connection.execute(
                """
                SELECT action, source_event_id, recipe_id, metadata_json
                FROM economy_history
                WHERE idempotency_key = ?
                """,
                ("contact:1:telegram-callback-1",),
            ).fetchall()
        )
        assert len(history) == 1
        assert (history[0]["action"], history[0]["source_event_id"]) == (
            "exchange",
            None,
        )
        assert history[0]["recipe_id"] == "chief_illegal"
        assert '"source":"operational_center"' in history[0]["metadata_json"]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_permanent_recruiter_uses_regular_reward_and_failed_audit_rolls_back(
    tmp_path,
):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(service, 1, {"informant": 20, "operative": 1})
        await grant_items(service, 1, {"fake_passport": 1})
        recruiter = await service.exchange_with_contact(
            operation_id="recruiter-is-event-only",
            recipe_id="recruiter_network",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Recruit",
            now=NOW,
        )
        assert recruiter.status is NpcStatus.SUCCESS
        assert (
            recruiter.reward.reward_type,
            recruiter.reward.reward_id,
            recruiter.reward.amount,
        ) == ("agent", "operative", 1)

        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_contact_history
                BEFORE INSERT ON economy_history
                WHEN NEW.source_event_id IS NULL
                BEGIN
                    SELECT RAISE(ABORT, 'test contact failure');
                END
                """
            ),
            immediate=True,
        )
        with pytest.raises(Exception, match="test contact failure"):
            await service.exchange_with_contact(
                operation_id="failed-operation",
                recipe_id="chief_illegal",
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Chief",
                now=NOW,
            )
        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT amount FROM user_agents WHERE user_id = 1 AND agent_type = 'operative'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT amount FROM user_items WHERE user_id = 1 AND item_type = 'fake_passport'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM user_agents WHERE user_id = 1 AND agent_type = 'illegal_agent'"
                ).fetchone()[0],
            )
        )
        assert state == (2, 1, 0)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_npc_failure_rolls_back_event_cost_and_reward(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(service, 1, {"informant": 20})
        event = (await service.manual_spawn(CHAT_ID, event_type="npc", now=NOW)).event
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_npc_history
                BEFORE INSERT ON event_history
                WHEN NEW.event_type = 'npc'
                BEGIN
                    SELECT RAISE(ABORT, 'test NPC failure');
                END
                """
            ),
            immediate=True,
        )
        with pytest.raises(Exception, match="test NPC failure"):
            await service.interact_with_npc(
                event_id=event.event_id,
                recipe_id="recruiter_network",
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Recruit",
                now=NOW + timedelta(seconds=1),
            )
        state = await service.database.read(
            lambda connection: (
                connection.execute(
                    "SELECT status FROM game_events WHERE id = ?",
                    (event.event_id,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT amount FROM user_agents WHERE user_id = 1 AND agent_type = 'informant'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT COUNT(*) FROM user_agents WHERE user_id = 1 AND agent_type = 'operative'"
                ).fetchone()[0],
            )
        )
        assert state == ("active", 20, 0)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_endgame_founds_agency_and_resets_only_required_progress(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        blocked = await service.found_agency(
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Director",
            expected_agency_level=0,
            now=NOW,
        )
        assert blocked.status is AgencyStatus.INSUFFICIENT_RESOURCES
        await grant_agents(
            service,
            1,
            {
                "intelligence_director": 1,
                "resident": 2,
                "illegal_agent": 2,
                "ghost_agent": 1,
            },
        )
        await service.database.transaction(
            lambda connection: connection.execute(
                "UPDATE users SET reputation = 3 WHERE user_id = 1"
            ),
            immediate=True,
        )
        founded = await service.found_agency(
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Director",
            expected_agency_level=0,
            now=NOW + timedelta(seconds=1),
        )
        assert (founded.status, founded.agency_level) == (AgencyStatus.SUCCESS, 1)
        profile = await service.get_profile(
            user_id=1,
            username=None,
            display_name="Director",
            now=NOW + timedelta(seconds=2),
        )
        assert (profile.reputation, profile.agency_level) == (0, 1)
        assert [
            (holding.agent_type, holding.amount)
            for holding in await service.get_agents(1)
        ] == [("ghost_agent", 1)]
        stale = await service.found_agency(
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Director",
            expected_agency_level=0,
            now=NOW + timedelta(seconds=3),
        )
        assert stale.status is AgencyStatus.STALE
        history = await service.database.read(
            lambda connection: connection.execute(
                "SELECT from_level, to_level FROM agency_history WHERE user_id = 1"
            ).fetchall()
        )
        assert [tuple(row) for row in history] == [(0, 1)]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_endgame_audit_failure_rolls_back_complete_transition(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        requirements = {
            "intelligence_director": 1,
            "resident": 2,
            "illegal_agent": 2,
        }
        await grant_agents(service, 1, requirements)
        await service.database.transaction(
            lambda connection: connection.execute(
                "UPDATE users SET reputation = 3 WHERE user_id = 1"
            ),
            immediate=True,
        )
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_agency_history
                BEFORE INSERT ON agency_history
                BEGIN
                    SELECT RAISE(ABORT, 'test agency failure');
                END
                """
            ),
            immediate=True,
        )
        with pytest.raises(Exception, match="test agency failure"):
            await service.found_agency(
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Director",
                expected_agency_level=0,
                now=NOW + timedelta(seconds=1),
            )
        profile = await service.get_profile(
            user_id=1,
            username=None,
            display_name="Director",
            now=NOW + timedelta(seconds=2),
        )
        assert (profile.reputation, profile.agency_level) == (3, 0)
        assert {
            holding.agent_type: holding.amount
            for holding in await service.get_agents(1)
        } == requirements
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_leaderboard_has_deterministic_progress_order(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(service, 1, {"informant": 20})
        await grant_agents(service, 2, {"analyst": 2})
        await service.database.transaction(
            lambda connection: connection.execute(
                "UPDATE users SET reputation = 1 WHERE user_id = 2"
            ),
            immediate=True,
        )
        entries = await service.get_leaderboard()
        assert [(entry.user_id, entry.rank) for entry in entries] == [(2, 1), (1, 2)]
        assert [entry.display_name for entry in entries] == ["@u2", "@u1"]
        assert (entries[0].rare_agents, entries[0].total_agents) == (2, 2)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_equipment_slots_and_wiretap_modify_recruitment_reward(tmp_path):
    config = settings(tmp_path, equipment_slots=2)
    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    await service.enable_chat(CHAT_ID, now=NOW)
    try:
        await grant_items(
            service,
            1,
            {
                "fake_passport": 1,
                "radio": 1,
                "wiretap": 1,
                "intel_file": 1,
            },
        )
        consumable = await service.equip_item(
            chat_id=CHAT_ID, user_id=1, item_type="unknown_item"
        )
        passport = await service.equip_item(
            chat_id=CHAT_ID, user_id=1, item_type="fake_passport"
        )
        radio = await service.equip_item(chat_id=CHAT_ID, user_id=1, item_type="radio")
        full = await service.equip_item(chat_id=CHAT_ID, user_id=1, item_type="wiretap")
        assert consumable.status is EquipmentStatus.NOT_EQUIPMENT
        assert (passport.status, passport.slot) == (EquipmentStatus.SUCCESS, 1)
        assert (radio.status, radio.slot) == (EquipmentStatus.SUCCESS, 2)
        assert full.status is EquipmentStatus.NO_FREE_SLOT

        removed = await service.unequip_item(
            chat_id=CHAT_ID, user_id=1, slot=1, expected_item_type="fake_passport"
        )
        wiretap = await service.equip_item(
            chat_id=CHAT_ID, user_id=1, item_type="wiretap"
        )
        assert removed.item_type == "fake_passport"
        assert (wiretap.status, wiretap.slot) == (EquipmentStatus.SUCCESS, 1)

        event = (await service.manual_spawn(CHAT_ID, now=NOW)).event
        claim = await service.claim_event(
            event_id=event.event_id,
            action="claim",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=1),
        )
        assert claim.reward.amount == 2
        inventory = await service.get_inventory(1)
        assert [(item.slot, item.item_type) for item in inventory.equipped] == [
            (1, "wiretap"),
            (2, "radio"),
        ]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_prestige_spends_agents_once_and_increases_future_rewards(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(
            service,
            1,
            {"operative": 1, "observer": 1, "courier": 1},
        )
        result = await service.increase_reputation(
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="James",
            expected_reputation=0,
            now=NOW + timedelta(seconds=1),
        )
        duplicate = await service.increase_reputation(
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="James",
            expected_reputation=0,
            now=NOW + timedelta(seconds=2),
        )
        assert result.status is EconomyStatus.SUCCESS
        assert result.reputation == 1
        assert duplicate.status is EconomyStatus.STALE
        assert await service.get_agents(1) == ()

        event = (
            await service.manual_spawn(CHAT_ID, now=NOW + timedelta(seconds=3))
        ).event
        claim = await service.claim_event(
            event_id=event.event_id,
            action="claim",
            chat_id=CHAT_ID,
            user_id=1,
            username="bond",
            display_name="James",
            now=NOW + timedelta(seconds=4),
        )
        assert claim.reward.amount == 2
        profile = await service.get_profile(
            user_id=1,
            username="bond",
            display_name="James",
            now=NOW + timedelta(seconds=5),
        )
        assert profile.reputation == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_prestige_failure_rolls_back_cost_and_reputation(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await grant_agents(
            service,
            1,
            {"operative": 1, "observer": 1, "courier": 1},
        )
        await service.database.transaction(
            lambda connection: connection.execute(
                """
                CREATE TRIGGER reject_prestige_history
                BEFORE INSERT ON economy_history
                WHEN NEW.action = 'prestige'
                BEGIN
                    SELECT RAISE(ABORT, 'test prestige failure');
                END
                """
            ),
            immediate=True,
        )
        with pytest.raises(Exception, match="test prestige failure"):
            await service.increase_reputation(
                chat_id=CHAT_ID,
                user_id=1,
                username=None,
                display_name="Agent",
                expected_reputation=0,
                now=NOW + timedelta(seconds=1),
            )
        profile = await service.get_profile(
            user_id=1,
            username=None,
            display_name="Agent",
            now=NOW + timedelta(seconds=2),
        )
        assert profile.reputation == 0
        assert sorted(
            (item.agent_type, item.amount) for item in await service.get_agents(1)
        ) == [("courier", 1), ("observer", 1), ("operative", 1)]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_expired_event_cannot_be_claimed(tmp_path):
    service = await initialized_service(tmp_path, lifetime=5)
    try:
        spawned = await service.manual_spawn(CHAT_ID, now=NOW)
        result = await service.claim_event(
            event_id=spawned.event.event_id,
            action="claim",
            chat_id=CHAT_ID,
            user_id=1,
            username=None,
            display_name="Late",
            now=NOW + timedelta(seconds=5),
        )
        assert result.status is ClaimStatus.EXPIRED
        assert await service.get_agents(1) == ()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_migrations_are_idempotent_and_progress_survives_restart(tmp_path):
    config = settings(tmp_path)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    spawned = await first.manual_spawn(CHAT_ID, now=NOW)
    await first.claim_event(
        event_id=spawned.event.event_id,
        action="claim",
        chat_id=CHAT_ID,
        user_id=1,
        username="agent",
        display_name="Agent",
        now=NOW + timedelta(seconds=1),
    )
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=2))
    try:
        assert [
            (item.agent_type, item.amount) for item in await second.get_agents(1)
        ] == [("informant", 1)]
        migration_count = await second.database.read(
            lambda connection: connection.execute(
                "SELECT COUNT(*) FROM schema_migrations"
            ).fetchone()[0]
        )
        assert migration_count == len(list((Path(__file__).parents[1] / "spy_game/migrations").glob("[0-9][0-9][0-9]_*.sql")))
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_existing_version_one_database_upgrades_to_current_schema(tmp_path):
    config = settings(tmp_path)
    migration = (
        Path(__file__).parents[1] / "spy_game" / "migrations" / "001_initial.sql"
    ).read_text(encoding="utf-8")
    with sqlite3.connect(config.database_path) as connection:
        connection.execute(
            """
            CREATE TABLE schema_migrations (
                version INTEGER PRIMARY KEY,
                applied_at TEXT NOT NULL
            )
            """
        )
        connection.executescript(migration)
        connection.execute(
            "INSERT INTO schema_migrations(version, applied_at) VALUES (1, ?)",
            (NOW.isoformat(),),
        )
        connection.execute(
            """
            INSERT INTO chat_state(
                chat_id, enabled, activity_score, activity_updated_at,
                next_event_at, updated_at
            ) VALUES (?, 1, 10, ?, ?, ?)
            """,
            (
                CHAT_ID,
                NOW.isoformat(),
                (NOW + timedelta(hours=1)).isoformat(),
                NOW.isoformat(),
            ),
        )

    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    try:
        state = await service.database.read(
            lambda connection: (
                [
                    row[0]
                    for row in connection.execute(
                        "SELECT version FROM schema_migrations ORDER BY version"
                    ).fetchall()
                ],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'economy_history'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'user_items'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'equipped_items'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'event_participants'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'story_summary'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'lore'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'event_templates'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'agency_history'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'intercept_game_runs'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'dead_drop_game_runs'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'spy_duels'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'spy_duel_history'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'find_mole_cases'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'find_mole_game_runs'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name = 'chat_members'"
                ).fetchone()[0],
                connection.execute(
                    "SELECT next_event_at FROM chat_state WHERE chat_id = ?",
                    (CHAT_ID,),
                ).fetchone()[0],
                connection.execute(
                    "SELECT activity_profile FROM chat_state WHERE chat_id = ?",
                    (CHAT_ID,),
                ).fetchone()[0],
            )
        )
        assert state == (
            sorted(int(item.name[:3]) for item in (Path(__file__).parents[1] / "spy_game/migrations").glob("[0-9][0-9][0-9]_*.sql")),
            "economy_history",
            "user_items",
            "equipped_items",
            "event_participants",
            "story_summary",
            "lore",
            "event_templates",
            "agency_history",
            "intercept_game_runs",
            "dead_drop_game_runs",
            "spy_duels",
            "spy_duel_history",
            "find_mole_cases",
            "find_mole_game_runs",
            "chat_members",
            None,
            "balanced",
        )
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_group_activity_persists_chat_membership_on_tick(tmp_path):
    service = await initialized_service(tmp_path, debounce=600)
    other_chat = CHAT_ID - 1
    try:
        # Two quick messages: the second is debounced for activity scoring
        # but still refreshes membership with the newer timestamp and title.
        assert await service.record_activity(
            CHAT_ID, 1, now=NOW, title="Beta Network"
        )
        assert not await service.record_activity(
            CHAT_ID, 1, now=NOW + timedelta(seconds=5), title="Beta Network v2"
        )
        # Button presses only touch membership; they never count as activity.
        await service.touch_member(CHAT_ID, 2, now=NOW + timedelta(seconds=1))
        # Chats outside the allowlist are ignored entirely.
        await service.touch_member(other_chat, 1, now=NOW)
        assert await service.member_chats(1) == ()

        await service.tick(now=NOW + timedelta(seconds=30))

        rows = await service.database.read(
            lambda connection: connection.execute(
                "SELECT chat_id, user_id, last_seen_at FROM chat_members "
                "ORDER BY user_id"
            ).fetchall()
        )
        assert [(row[0], row[1]) for row in rows] == [(CHAT_ID, 1), (CHAT_ID, 2)]
        assert rows[0][2] == (NOW + timedelta(seconds=5)).isoformat(
            timespec="microseconds"
        )
        chats = await service.member_chats(1)
        assert [(chat.chat_id, chat.title) for chat in chats] == [
            (CHAT_ID, "Beta Network v2")
        ]
        status = await service.get_chat_status(CHAT_ID)
        assert status.activity_score > 0

        # Older touches never move last_seen_at backwards.
        await service.touch_member_now(CHAT_ID, 1, now=NOW - timedelta(days=1))
        chats = await service.member_chats(1)
        assert chats[0].last_seen_at == NOW + timedelta(seconds=5)

        # A disabled chat disappears from the resolvable list but keeps rows.
        await service.disable_chat(CHAT_ID, now=NOW)
        assert await service.member_chats(1) == ()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_tick_keeps_committed_results_after_one_chat_fails(tmp_path):
    config = replace(settings(tmp_path), allowed_chat_ids=frozenset({-4, -3, -2, -1}))
    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    try:
        await service.enable_chat(-4, now=NOW)
        old = (await service.manual_spawn(-4, event_type="recruitment", now=NOW)).event
        await service.attach_message(old.event_id, 900, now=NOW)
        later = NOW + timedelta(minutes=2)
        for chat in (-3, -2, -1):
            await service.enable_chat(chat, now=later)
            for user in range(1, 7):
                await service.record_activity(chat, user, now=later)
        await service.database.transaction(
            lambda c: c.execute(
                """
                CREATE TRIGGER reject_second BEFORE INSERT ON game_events
                WHEN NEW.chat_id=-2 BEGIN SELECT RAISE(ABORT, 'second chat'); END
            """
            ),
            immediate=True,
        )
        result = await service.tick(now=later)
        assert [e.chat_id for e in result.spawned] == [-3, -1]
        assert [e.event_id for e in result.expired] == [old.event_id]
        assert await service.activity.drain_touches() == {}
        score = (await service.get_chat_status(-3)).activity_score
        await service.tick(now=later + timedelta(seconds=30))
        assert (await service.get_chat_status(-3)).activity_score <= score
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_membership_touches_are_restored_when_tick_fails(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        await service.record_activity(CHAT_ID, 1, now=NOW, title="Beta")
        original = service.repository.scheduling.prepare_tick

        def explode(*args, **kwargs):
            raise RuntimeError("boom")

        service.repository.scheduling.prepare_tick = explode
        with pytest.raises(RuntimeError):
            await service.tick(now=NOW + timedelta(seconds=30))
        service.repository.scheduling.prepare_tick = original
        assert await service.member_chats(1) == ()

        await service.tick(now=NOW + timedelta(seconds=60))
        chats = await service.member_chats(1)
        assert [(chat.chat_id, chat.title) for chat in chats] == [(CHAT_ID, "Beta")]
        assert (await service.get_chat_status(CHAT_ID)).activity_score == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_telegram_handlers_touch_membership(tmp_path):
    service = await initialized_service(tmp_path)
    context = SimpleNamespace(bot_data={"spy_game": service, "paused": False})
    chat = SimpleNamespace(id=CHAT_ID, type="supergroup", title="Beta Network")
    try:
        await spy_handlers.track_spy_activity(
            SimpleNamespace(
                effective_user=SimpleNamespace(id=1, is_bot=False),
                effective_chat=chat,
            ),
            context,
        )
        query = SimpleNamespace(data="spy:menu:nope", answer=AsyncMock())
        await spy_handlers.spy_callback(
            SimpleNamespace(
                callback_query=query,
                effective_user=SimpleNamespace(id=2, is_bot=False),
                effective_chat=chat,
            ),
            context,
        )
        # Private chats never become a group context.
        await spy_handlers.track_spy_activity(
            SimpleNamespace(
                effective_user=SimpleNamespace(id=3, is_bot=False),
                effective_chat=SimpleNamespace(id=3, type="private", title=None),
            ),
            context,
        )
        await service.tick(now=NOW + timedelta(seconds=30))
        for user_id in (1, 2):
            chats = await service.member_chats(user_id)
            assert [(chat.chat_id, chat.title) for chat in chats] == [
                (CHAT_ID, "Beta Network")
            ]
        assert await service.member_chats(3) == ()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_chat_members_migration_backfills_from_history(tmp_path):
    config = settings(tmp_path)
    migrations_dir = Path(__file__).parents[1] / "spy_game" / "migrations"
    with sqlite3.connect(config.database_path) as connection:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, "
            "applied_at TEXT NOT NULL)"
        )
        for path in sorted(migrations_dir.glob("[0-9][0-9][0-9]_*.sql")):
            version = int(path.name[:3])
            if version >= 19:
                break
            connection.executescript(path.read_text(encoding="utf-8"))
            connection.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, ?)",
                (version, NOW.isoformat()),
            )
        stamp = NOW.isoformat(timespec="microseconds")
        later = (NOW + timedelta(hours=1)).isoformat(timespec="microseconds")
        connection.execute(
            "INSERT INTO chat_state(chat_id, enabled, activity_score, "
            "activity_updated_at, updated_at) VALUES (?, 1, 0, ?, ?)",
            (CHAT_ID, stamp, stamp),
        )
        connection.executemany(
            "INSERT INTO users(user_id, username, display_name, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?)",
            [(1, "a", "A", stamp, stamp), (2, "b", "B", stamp, stamp)],
        )
        connection.execute(
            "INSERT INTO game_events(id, chat_id, event_type, status, "
            "payload_json, created_at, expires_at) VALUES "
            "('ev1', ?, 'recruitment', 'resolved', '{}', ?, ?)",
            (CHAT_ID, stamp, later),
        )
        connection.executemany(
            "INSERT INTO event_history(idempotency_key, event_id, chat_id, "
            "user_id, event_type, outcome, created_at) "
            "VALUES (?, 'ev1', ?, ?, 'recruitment', 'won', ?)",
            [("k1", CHAT_ID, 1, stamp), ("k2", CHAT_ID, 1, later)],
        )
        connection.execute(
            "INSERT INTO event_participants(event_id, user_id, status, "
            "created_at, updated_at) VALUES ('ev1', 2, 'resolved', ?, ?)",
            (stamp, stamp),
        )

    service = SpyGameService(config, rng=FixedRandom())
    await service.initialize(now=NOW)
    try:
        first = await service.member_chats(1)
        second = await service.member_chats(2)
        assert [(chat.chat_id, chat.last_seen_at) for chat in first] == [
            (CHAT_ID, NOW + timedelta(hours=1))
        ]
        assert [(chat.chat_id, chat.last_seen_at) for chat in second] == [
            (CHAT_ID, NOW)
        ]
        assert await service.member_chats(3) == ()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_restart_reports_expired_message_for_keyboard_cleanup(tmp_path):
    config = settings(tmp_path, lifetime=5)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    spawned = await first.manual_spawn(CHAT_ID, now=NOW)
    await first.attach_message(spawned.event.event_id, 777, now=NOW)
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=10))
    try:
        tick = await second.tick(now=NOW + timedelta(seconds=10))
        assert [(event.event_id, event.message_id) for event in tick.expired] == [
            (spawned.event.event_id, 777)
        ]
        assert tick.expired[0].event_type == "recruitment"
        assert not tick.expired[0].result_managed
        assert not tick.expired[0].cancelled
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_restart_cancels_legacy_unpublished_event_without_a_queue_record(tmp_path):
    config = settings(tmp_path)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    spawned = await first.manual_spawn(CHAT_ID, now=NOW)
    await first.database.transaction(
        lambda c: c.execute(
            "DELETE FROM event_delivery WHERE event_id=?", (spawned.event.event_id,)
        ),
        immediate=True,
    )
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=1))
    try:
        status = await second.get_chat_status(CHAT_ID)
        assert status.active_event_id is None
        outcome = await second.database.read(
            lambda connection: connection.execute(
                "SELECT outcome FROM event_history WHERE event_id = ?",
                (spawned.event.event_id,),
            ).fetchone()[0]
        )
        assert outcome == "startup_reconciliation"
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_restart_cancels_invalid_persisted_event_payload(tmp_path):
    config = settings(tmp_path)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    spawned = await first.manual_spawn(CHAT_ID, now=NOW)
    await first.attach_message(spawned.event.event_id, 778, now=NOW)
    await first.database.transaction(
        lambda connection: connection.execute(
            "UPDATE game_events SET payload_json = '{}' WHERE id = ?",
            (spawned.event.event_id,),
        ),
        immediate=True,
    )
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=1))
    try:
        tick = await second.tick(now=NOW + timedelta(seconds=1))
        assert [(event.event_id, event.message_id) for event in tick.expired] == [
            (spawned.event.event_id, 778)
        ]
        outcome = await second.database.read(
            lambda connection: connection.execute(
                "SELECT outcome FROM event_history WHERE event_id = ?",
                (spawned.event.event_id,),
            ).fetchone()[0]
        )
        assert outcome == "invalid_payload"
    finally:
        await second.close()


def test_rich_menu_explains_composite_trigger():
    profile = SimpleNamespace(total_agents=3, reputation=1, agency_level=0)
    status = SimpleNamespace(
        active_event_id=None,
        enabled=True,
        activity_score=7.5,
        next_event_at=NOW + timedelta(minutes=12),
    )
    blocks = spy_handlers.build_menu_blocks(profile, status, NOW)
    assert blocks[0]["text"] == "🕵️ SPY CLICKER · ОПЕРАТИВНЫЙ ЦЕНТР"
    assert "на пике, по инерции или случайно" in blocks[2]["text"]
    assert blocks[-1]["type"] == "footer"


def test_profile_header_uses_only_username():
    profile = SimpleNamespace(
        user_id=1,
        username="bond",
        display_name="James Bond",
        reputation=1,
        agency_level=0,
        total_agents=3,
    )
    blocks = spy_handlers.build_profile_blocks(profile)
    assert blocks[0]["text"] == "🪪 ДОСЬЕ · @bond"
    assert "James Bond" not in str(blocks)

    profile.username = None
    hidden_blocks = spy_handlers.build_profile_blocks(profile)
    assert hidden_blocks[0]["text"] == "🪪 ДОСЬЕ · СКРЫТЫЙ АГЕНТ"
    assert "James Bond" not in str(hidden_blocks)


@pytest.mark.asyncio
async def test_player_has_one_menu_command_with_inline_navigation(
    tmp_path, monkeypatch
):
    service = await initialized_service(tmp_path)
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 44}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    user = SimpleNamespace(id=1, username="bond", full_name="James", is_bot=False)
    update = SimpleNamespace(
        effective_user=user,
        effective_chat=SimpleNamespace(id=CHAT_ID, type="supergroup"),
    )
    context = SimpleNamespace(
        bot_data={"spy_game": service, "paused": False},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        await spy_handlers.spy_menu(update, context)
        kwargs = send_rich.await_args.kwargs
        buttons = kwargs["reply_markup"]["inline_keyboard"]
        callback_data = [button["callback_data"] for row in buttons for button in row]
        assert callback_data == [
            "spy:menu:profile",
            "spy:menu:agents",
            "spy:menu:inventory",
            "spy:menu:leaderboard",
            "spy:menu:status",
            "spy:menu:refresh",
            "spy:prestige:0",
            "spy:agency:status",
            "spy:menu:achievements",
            "spy:menu:contacts",
        ]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_spy_menu_adds_webapp_launch_and_keeps_telegram_fallback(
    tmp_path, monkeypatch
):
    service = await initialized_service(tmp_path)
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 44}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    user = SimpleNamespace(id=1, username="bond", full_name="James", is_bot=False)
    update = SimpleNamespace(
        effective_user=user,
        effective_chat=SimpleNamespace(
            id=CHAT_ID, type="supergroup", title="Beta Network"
        ),
    )
    webapp = SimpleNamespace(
        launch_url=lambda chat_id: f"https://t.me/bot/app?startapp=hint-{chat_id}"
    )
    context = SimpleNamespace(
        bot_data={"spy_game": service, "spy_webapp": webapp, "paused": False},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        await spy_handlers.spy_menu(update, context)
        buttons = send_rich.await_args.kwargs["reply_markup"]["inline_keyboard"]
        assert buttons[0][0] == {
            "text": "🗄 Открыть оперативный центр",
            "url": f"https://t.me/bot/app?startapp=hint-{CHAT_ID}",
        }
        assert buttons[1][0]["callback_data"] == "spy:menu:profile"
        # /spy persists membership immediately so the bot-menu launch of the
        # Mini App gets the full cabinet without waiting for the next tick.
        chats = await service.member_chats(1)
        assert [(chat.chat_id, chat.title) for chat in chats] == [
            (CHAT_ID, "Beta Network")
        ]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_telegram_fallback_lists_and_executes_permanent_contact_exchange(
    tmp_path,
    monkeypatch,
):
    service = await initialized_service(tmp_path)
    await grant_agents(service, 1, {"operative": 1})
    await grant_items(service, 1, {"fake_passport": 1})
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 49}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    user = SimpleNamespace(id=1, username="bond", full_name="Private Bond")
    context = SimpleNamespace(
        bot_data={"spy_game": service, "paused": False},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        menu_query = SimpleNamespace(
            id="menu-query",
            data="spy:menu:contacts",
            answer=AsyncMock(),
        )
        await spy_handlers.spy_callback(
            SimpleNamespace(
                callback_query=menu_query,
                effective_user=user,
                effective_chat=SimpleNamespace(id=CHAT_ID, type="supergroup"),
            ),
            context,
        )
        buttons = send_rich.await_args.kwargs["reply_markup"]["inline_keyboard"]
        callback_data = [row[0]["callback_data"] for row in buttons]
        assert len(callback_data) == 14
        assert "spy:contact_handler_tier2:0" in callback_data
        assert "spy:contact_recruiter_network:0" in callback_data
        assert "spy:contact_chief_illegal:0" in callback_data

        exchange_query = SimpleNamespace(
            id="exchange-query",
            data="spy:contact_chief_illegal:0",
            answer=AsyncMock(),
        )
        await spy_handlers.spy_callback(
            SimpleNamespace(
                callback_query=exchange_query,
                effective_user=user,
                effective_chat=SimpleNamespace(id=CHAT_ID, type="supergroup"),
            ),
            context,
        )
        exchange_query.answer.assert_awaited_once_with(
            "Сделка завершена: 🪪 Агент-нелегал ×1",
            show_alert=True,
        )
        assert [
            (holding.agent_type, holding.amount)
            for holding in await service.get_agents(1)
        ] == [("illegal_agent", 1)]
        assert (await service.get_inventory(1)).items == ()
        assert send_rich.await_count == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_recruitment_clicks_edit_original_message_without_public_names(
    tmp_path,
    monkeypatch,
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, now=datetime.now(MOSCOW))).event
    assert await service.attach_message(event.event_id, 42)
    send_rich = AsyncMock()
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    send_message = AsyncMock()
    context = SimpleNamespace(
        bot_data={"spy_game": service, "paused": False},
        bot=SimpleNamespace(
            token="TOKEN", send_message=send_message,
            edit_message_text=AsyncMock(), edit_message_reply_markup=AsyncMock(),
        ),
    )
    progress = RecruitmentProgress(event.event_id, 0, 3)
    current_text = spy_handlers._recruitment_message_text("Завязка.", progress)

    users = (
        SimpleNamespace(id=1, username="bond", full_name="James Bond", is_bot=False),
        SimpleNamespace(id=2, username=None, full_name="Real Name", is_bot=False),
        SimpleNamespace(id=3, username="moneypenny", full_name="Eve", is_bot=False),
    )
    try:
        edited_texts = []
        for user in users:
            edit_message_text = AsyncMock()
            query = SimpleNamespace(
                data=f"spy:claim:{event.event_id}",
                answer=AsyncMock(),
                edit_message_text=edit_message_text,
                edit_message_reply_markup=AsyncMock(),
                message=SimpleNamespace(message_id=42, text=current_text),
            )
            update = SimpleNamespace(
                callback_query=query,
                effective_user=user,
                effective_chat=SimpleNamespace(id=CHAT_ID, type="supergroup"),
            )
            await spy_handlers.spy_callback(update, context)
            if user.id == 3:
                edit_message_text = context.bot.edit_message_text
                assert edit_message_text.await_args.kwargs["message_id"] == 42
            edit_message_text.assert_awaited_once()
            current_text = edit_message_text.await_args.kwargs["text"]
            edited_texts.append(current_text)

        assert "Контакты: 1/3" in edited_texts[0]
        assert "Подтверждены: @bond" in edited_texts[0]
        assert "Контакты: 2/3" in edited_texts[1]
        assert "Real Name" not in edited_texts[1]
        assert "Контакты: 3/3" in edited_texts[2]
        assert "Подтверждены: @bond, @moneypenny" in edited_texts[2]
        assert "James Bond" not in edited_texts[2]
        assert "Eve" not in edited_texts[2]
        assert "✅ Набор завершён." in edited_texts[2]
        assert "🚨 СИГНАЛ РАЗВЕДСЕТИ" not in edited_texts[2]
        assert "Первые 3 разных пользователя" not in edited_texts[2]
        assert "📡 ПРОГРЕСС НАБОРА" not in edited_texts[2]
        assert "Завязка." not in edited_texts[2]
        assert all("Завязка." in text for text in edited_texts[:2])
        assert "Контакты: 0/3" not in edited_texts[2]
        assert "Контакты: 1/3" not in edited_texts[2]
        assert "Контакты: 2/3" not in edited_texts[2]
        assert edit_message_text.await_args.kwargs["reply_markup"] is None
        send_rich.assert_not_awaited()
        send_message.assert_not_awaited()
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_handler_event_publishes_server_side_exchange_recipes(
    tmp_path, monkeypatch
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="handler", now=NOW)).event
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 45}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    context = SimpleNamespace(
        bot_data={"spy_game": service},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        await spy_handlers.publish_spy_event(context, event)
        kwargs = send_rich.await_args.kwargs
        buttons = kwargs["reply_markup"]["inline_keyboard"]
        assert [row[0]["callback_data"] for row in buttons] == [
            f"spy:exchange_tier2:{event.event_id}",
            f"spy:exchange_operative:{event.event_id}",
            f"spy:exchange_observer:{event.event_id}",
            f"spy:exchange_courier:{event.event_id}",
            f"spy:exchange_tier3:{event.event_id}",
        ]
        assert all(row[0]["text"].endswith("· ×2") for row in buttons)
        assert all("10" not in row[0]["callback_data"].split(":")[1] for row in buttons)
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_npc_event_publishes_only_selected_server_side_recipes(
    tmp_path, monkeypatch
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="npc", now=NOW)).event
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 48}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    context = SimpleNamespace(
        bot_data={"spy_game": service},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        await spy_handlers.publish_spy_event(context, event)
        kwargs = send_rich.await_args.kwargs
        buttons = kwargs["reply_markup"]["inline_keyboard"]
        assert [row[0]["callback_data"] for row in buttons] == [
            f"spy:npc_recruiter_network:{event.event_id}"
        ]
        assert buttons[0][0]["text"].endswith("· ×2")
        assert "20" not in buttons[0][0]["callback_data"].split(":")[1]
        assert "РЕКРУТЕР" in send_rich.await_args.args[2][0]["text"]
        assert "результат ×2" in send_rich.await_args.args[2][-1]["text"]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_dead_drop_event_publishes_only_opaque_search_action(
    tmp_path, monkeypatch
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 46}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    context = SimpleNamespace(
        bot_data={"spy_game": service},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        await spy_handlers.publish_spy_event(context, event)
        kwargs = send_rich.await_args.kwargs
        button = kwargs["reply_markup"]["inline_keyboard"][0][0]
        assert button["callback_data"] == f"spy:search:{event.event_id}"
        assert "intel_file" not in button["callback_data"]
        assert "ТАЙНИК" in send_rich.await_args.args[2][0]["text"]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_death_operation_publishes_opaque_all_in_action(tmp_path, monkeypatch):
    service = await initialized_service(tmp_path)
    event = (
        await service.manual_spawn(
            CHAT_ID,
            event_type="death_operation",
            now=NOW,
        )
    ).event
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 47}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    context = SimpleNamespace(
        bot_data={"spy_game": service},
        bot=SimpleNamespace(token="TOKEN", send_message=AsyncMock()),
    )
    try:
        await spy_handlers.publish_spy_event(context, event)
        kwargs = send_rich.await_args.kwargs
        button = kwargs["reply_markup"]["inline_keyboard"][0][0]
        assert button["callback_data"] == f"spy:death:{event.event_id}"
        assert "СМЕРТЕЛЬНАЯ ОПЕРАЦИЯ" in send_rich.await_args.args[2][0]["text"]
    finally:
        await service.close()


def test_enabled_settings_require_explicit_allowlist(tmp_path):
    with pytest.raises(ValueError, match="allowlist"):
        SpySettings(
            llm_mole_enabled=False,
            mode="prod",
            enabled=True,
            database_path=tmp_path / "spy.sqlite3",
            allowed_chat_ids=frozenset(),
        )


@pytest.mark.asyncio
async def test_spy_admin_rejects_non_master_without_touching_service():
    reply_text = AsyncMock()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=1),
        effective_chat=SimpleNamespace(id=CHAT_ID, type="supergroup"),
        effective_message=SimpleNamespace(reply_text=reply_text),
    )
    context = SimpleNamespace(bot_data={"master": 999}, args=["enable"])

    await spy_handlers.spy_admin(update, context)

    reply_text.assert_awaited_once_with("Команда доступна только master.")


@pytest.mark.asyncio
async def test_spy_admin_activity_switches_profile_and_reports_settings(tmp_path):
    service = await initialized_service(tmp_path)
    reply_text = AsyncMock()
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=999),
        effective_chat=SimpleNamespace(id=CHAT_ID, type="supergroup"),
        effective_message=SimpleNamespace(reply_text=reply_text),
    )
    context = SimpleNamespace(
        bot_data={"master": 999, "spy_game": service},
        args=["activity", "aggressive"],
    )
    try:
        await spy_handlers.spy_admin(update, context)

        status = await service.get_chat_status(CHAT_ID)
        assert status.activity_profile == "aggressive"
        message = reply_text.await_args.args[0]
        assert "агрессивный (aggressive)" in message
        assert "Peak: score ≥ 1" in message
        assert "Cooldown: 1 мин." in message
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_html5_intercept_failed_run_leaves_event_for_next_agent(tmp_path):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)).event
    await service.attach_message(event.event_id, 701, now=NOW)
    try:
        first = await service.start_intercept_game(
            chat_id=CHAT_ID,
            message_id=701,
            user_id=1,
            username="first",
            display_name="Private First",
            now=NOW + timedelta(seconds=1),
        )
        assert first.status is InterceptGameStatus.READY
        assert first.targets == (15, 15, 15, 15, 15)
        assert first.launch_token
        stored_hash = await service.database.read(
            lambda connection: connection.execute(
                "SELECT token_hash FROM intercept_game_runs WHERE id = ?",
                (first.run_id,),
            ).fetchone()[0]
        )
        assert stored_hash != first.launch_token

        failed = await service.finish_intercept_game(
            first.launch_token,
            (100, 100, 100, 100, 100),
            now=NOW + timedelta(seconds=2),
        )
        assert failed.status is InterceptGameStatus.FAILED
        assert failed.score == 0
        assert (
            await service.get_chat_status(CHAT_ID)
        ).active_event_id == event.event_id

        replay = await service.start_intercept_game(
            chat_id=CHAT_ID,
            message_id=701,
            user_id=1,
            username="first",
            display_name="Private First",
            now=NOW + timedelta(seconds=3),
        )
        assert replay.status is InterceptGameStatus.ALREADY_PLAYED

        second = await service.start_intercept_game(
            chat_id=CHAT_ID,
            message_id=701,
            user_id=2,
            username="second",
            display_name="Private Second",
            now=NOW + timedelta(seconds=3),
        )
        won = await service.finish_intercept_game(
            second.launch_token,
            second.targets,
            now=NOW + timedelta(seconds=4),
        )
        assert won.status is InterceptGameStatus.WON
        assert won.score == 5000
        assert won.public_name == "@second"
        assert won.reward.reward_id == "access_code"
        assert (await service.get_chat_status(CHAT_ID)).active_event_id is None

        retry = await service.finish_intercept_game(
            second.launch_token,
            second.targets,
            now=NOW + timedelta(seconds=5),
        )
        assert retry.status is InterceptGameStatus.WON
        inventory = await service.get_inventory(2)
        assert [(item.item_type, item.amount) for item in inventory.items] == [
            ("access_code", 1)
        ]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_html5_intercept_concurrent_winners_credit_only_one_agent(tmp_path):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)).event
    await service.attach_message(event.event_id, 704, now=NOW)
    try:
        runs = []
        for user_id in (11, 12):
            runs.append(
                await service.start_intercept_game(
                    chat_id=CHAT_ID,
                    message_id=704,
                    user_id=user_id,
                    username=f"agent{user_id}",
                    display_name=f"Private {user_id}",
                    now=NOW + timedelta(seconds=1),
                )
            )
        results = await asyncio.gather(
            *(
                service.finish_intercept_game(
                    run.launch_token,
                    run.targets,
                    now=NOW + timedelta(seconds=2),
                )
                for run in runs
            )
        )
        assert {result.status for result in results} == {
            InterceptGameStatus.WON,
            InterceptGameStatus.ALREADY_RESOLVED,
        }
        rewarded = []
        for user_id in (11, 12):
            inventory = await service.get_inventory(user_id)
            if inventory.items:
                rewarded.append(user_id)
        assert len(rewarded) == 1
        run_statuses = await service.database.read(
            lambda connection: {
                row[0]
                for row in connection.execute(
                    "SELECT status FROM intercept_game_runs"
                ).fetchall()
            }
        )
        assert run_statuses == {"won", "lost_race"}
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_html5_intercept_launch_token_survives_restart(tmp_path):
    config = settings(tmp_path)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    event = (await first.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)).event
    await first.attach_message(event.event_id, 705, now=NOW)
    run = await first.start_intercept_game(
        chat_id=CHAT_ID,
        message_id=705,
        user_id=21,
        username="restart_agent",
        display_name="Private Restart",
        now=NOW + timedelta(seconds=1),
    )
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=2))
    try:
        restored = await second.get_intercept_game(
            run.launch_token,
            now=NOW + timedelta(seconds=3),
        )
        assert restored.status is InterceptGameStatus.READY
        assert restored.targets == run.targets
        result = await second.finish_intercept_game(
            run.launch_token,
            run.targets,
            now=NOW + timedelta(seconds=4),
        )
        assert result.status is InterceptGameStatus.WON
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_html5_dead_drop_feedback_is_persisted_and_win_is_idempotent(tmp_path):
    service = await initialized_service(tmp_path, lifetime=120)
    event = (await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    await service.attach_message(event.event_id, 710, now=NOW)
    try:
        run = await service.start_dead_drop_game(
            chat_id=CHAT_ID,
            message_id=710,
            user_id=1,
            username="safecracker",
            display_name="Private Name",
            now=NOW,
        )
        assert run.status is DeadDropGameStatus.READY
        assert run.code_length == 3
        assert run.expires_at == NOW + timedelta(minutes=5)

        token_hash, code_json = await service.database.read(
            lambda connection: connection.execute(
                "SELECT token_hash, code_json FROM dead_drop_game_runs WHERE id = ?",
                (run.run_id,),
            ).fetchone()
        )
        assert run.launch_token not in token_hash
        assert code_json == "[0,0,0]"

        feedback = await service.guess_dead_drop_game(
            run.launch_token,
            (0, 1, 0),
            now=NOW + timedelta(seconds=1),
        )
        assert feedback.status is DeadDropGameStatus.READY
        assert feedback.attempts[0].exact == 2
        assert feedback.attempts[0].misplaced == 0

        duplicate = await service.guess_dead_drop_game(
            run.launch_token,
            (0, 1, 0),
            now=NOW + timedelta(seconds=2),
        )
        assert len(duplicate.attempts) == 1

        won = await service.guess_dead_drop_game(
            run.launch_token,
            (0, 0, 0),
            now=NOW + timedelta(seconds=3),
        )
        assert won.status is DeadDropGameStatus.WON
        assert won.public_name == "@safecracker"
        assert won.reward.reward_id == "intel_file"

        repeated = await service.guess_dead_drop_game(
            run.launch_token,
            (0, 0, 0),
            now=NOW + timedelta(seconds=4),
        )
        assert repeated.status is DeadDropGameStatus.WON
        inventory = await service.get_inventory(1)
        assert [(item.item_type, item.amount) for item in inventory.items] == [
            ("intel_file", 1)
        ]
        history_count = await service.database.read(
            lambda connection: connection.execute(
                "SELECT COUNT(*) FROM event_history " "WHERE idempotency_key = ?",
                (f"dead-drop-game:{run.run_id}",),
            ).fetchone()[0]
        )
        assert history_count == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_html5_dead_drop_has_unlimited_attempts_until_five_minute_timeout(
    tmp_path,
):
    service = await initialized_service(tmp_path, lifetime=120)
    event = (await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    await service.attach_message(event.event_id, 711, now=NOW)
    try:
        run = await service.start_dead_drop_game(
            chat_id=CHAT_ID,
            message_id=711,
            user_id=1,
            username="first",
            display_name="First",
            now=NOW,
        )
        for offset, guess in enumerate(
            (
                (1, 1, 1),
                (2, 2, 2),
                (3, 3, 3),
                (4, 4, 4),
                (5, 5, 5),
                (6, 6, 6),
                (7, 7, 7),
            ),
            start=1,
        ):
            active = await service.guess_dead_drop_game(
                run.launch_token,
                guess,
                now=NOW + timedelta(seconds=offset),
            )
            assert active.status is DeadDropGameStatus.READY
        assert len(active.attempts) == 7
        event_expiry = await service.database.read(
            lambda connection: connection.execute(
                "SELECT expires_at FROM game_events WHERE id = ?",
                (event.event_id,),
            ).fetchone()[0]
        )
        assert datetime.fromisoformat(event_expiry) == NOW + timedelta(minutes=5)

        expired = await service.guess_dead_drop_game(
            run.launch_token,
            (8, 8, 8),
            now=NOW + timedelta(minutes=5, seconds=1),
        )
        assert expired.status is DeadDropGameStatus.EXPIRED
        assert len(expired.attempts) == 7
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_html5_dead_drop_concurrent_solutions_credit_one_agent(tmp_path):
    service = await initialized_service(tmp_path, lifetime=120)
    event = (await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    await service.attach_message(event.event_id, 712, now=NOW)
    try:
        runs = [
            await service.start_dead_drop_game(
                chat_id=CHAT_ID,
                message_id=712,
                user_id=user_id,
                username=f"agent{user_id}",
                display_name=f"Agent {user_id}",
                now=NOW,
            )
            for user_id in (1, 2)
        ]
        results = await asyncio.gather(
            *(
                service.guess_dead_drop_game(
                    run.launch_token,
                    (0, 0, 0),
                    now=NOW + timedelta(seconds=1),
                )
                for run in runs
            )
        )
        assert {result.status for result in results} == {
            DeadDropGameStatus.WON,
            DeadDropGameStatus.ALREADY_RESOLVED,
        }
        total_items = await service.database.read(
            lambda connection: connection.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM user_items "
                "WHERE item_type = 'intel_file'"
            ).fetchone()[0]
        )
        assert total_items == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_html5_dead_drop_run_survives_service_restart(tmp_path):
    config = settings(tmp_path, lifetime=120)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    event = (await first.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    await first.attach_message(event.event_id, 716, now=NOW)
    run = await first.start_dead_drop_game(
        chat_id=CHAT_ID,
        message_id=716,
        user_id=1,
        username="persistent",
        display_name="Persistent",
        now=NOW,
    )
    await first.guess_dead_drop_game(
        run.launch_token,
        (1, 2, 3),
        now=NOW + timedelta(seconds=1),
    )
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=2))
    try:
        restored = await second.get_dead_drop_game(
            run.launch_token,
            now=NOW + timedelta(seconds=2),
        )
        assert restored.status is DeadDropGameStatus.READY
        assert restored.attempts[0].digits == (1, 2, 3)
        won = await second.guess_dead_drop_game(
            run.launch_token,
            (0, 0, 0),
            now=NOW + timedelta(seconds=3),
        )
        assert won.status is DeadDropGameStatus.WON
    finally:
        await second.close()


def test_find_mole_templates_have_four_suspects_and_one_solution(tmp_path):
    config = settings(tmp_path)

    assert config.mole_cases
    for case in config.mole_cases:
        assert len(case.suspects) == 4
        assert len(case.solution_candidates) == 1
        assert case.correct_suspect_id in {suspect.id for suspect in case.suspects}


@pytest.mark.asyncio
async def test_find_mole_wrong_answer_is_personal_and_win_is_atomic(tmp_path):
    service = await initialized_service(tmp_path, html5_mole=True)
    await service.database.transaction(
        lambda connection: connection.execute(
            "UPDATE chat_state SET story_arc = 'mole_hunt', story_stage = 3 "
            "WHERE chat_id = ?",
            (CHAT_ID,),
        ),
        immediate=True,
    )
    event = (await service.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    await service.attach_message(event.event_id, 720, now=NOW)
    try:
        public_case, solution = await service.database.read(
            lambda connection: connection.execute(
                "SELECT public_case_json, solution_suspect_id "
                "FROM find_mole_cases WHERE event_id = ?",
                (event.event_id,),
            ).fetchone()
        )
        public_payload = json.loads(public_case)
        assert "solution" not in public_case
        wrong_suspect = next(
            suspect["id"]
            for suspect in public_payload["suspects"]
            if suspect["id"] != solution
        )

        first = await service.start_find_mole_game(
            chat_id=CHAT_ID,
            message_id=720,
            user_id=1,
            username="wrong_agent",
            display_name="Private Wrong",
            now=NOW + timedelta(seconds=1),
        )
        assert first.status is FindMoleGameStatus.READY
        assert first.expires_at == NOW + timedelta(minutes=5)
        assert len(first.suspects) == 4

        stale = await service.accuse_find_mole_game(
            first.launch_token,
            wrong_suspect,
            first.revision + 1,
            "stale-attempt-1",
            now=NOW + timedelta(seconds=1),
        )
        assert stale.status is FindMoleGameStatus.STALE
        assert (
            await service.get_find_mole_game(
                first.launch_token,
                now=NOW + timedelta(seconds=1),
            )
        ).status is FindMoleGameStatus.READY

        failed = await service.accuse_find_mole_game(
            first.launch_token,
            wrong_suspect,
            first.revision,
            "wrong-attempt-1",
            now=NOW + timedelta(seconds=2),
        )
        assert failed.status is FindMoleGameStatus.FAILED
        assert (
            await service.get_chat_status(CHAT_ID)
        ).active_event_id == event.event_id

        repeated = await service.accuse_find_mole_game(
            first.launch_token,
            solution,
            first.revision,
            "different-attempt",
            now=NOW + timedelta(seconds=3),
        )
        assert repeated.status is FindMoleGameStatus.FAILED

        second = await service.start_find_mole_game(
            chat_id=CHAT_ID,
            message_id=720,
            user_id=2,
            username="winner",
            display_name="Private Winner",
            now=NOW + timedelta(seconds=3),
        )
        won = await service.accuse_find_mole_game(
            second.launch_token,
            solution,
            second.revision,
            "winning-attempt",
            now=NOW + timedelta(seconds=4),
        )
        assert won.status is FindMoleGameStatus.WON
        assert won.newly_won
        assert won.public_name == "@winner"
        assert (won.item_reward.reward_id, won.item_reward.amount) == (
            "fake_passport",
            1,
        )
        assert (won.agent_reward.agent_type, won.agent_reward.amount) == (
            "informant",
            3,
        )
        assert (await service.get_chat_status(CHAT_ID)).story_stage == 4

        retry = await service.accuse_find_mole_game(
            second.launch_token,
            solution,
            second.revision,
            "winning-attempt",
            now=NOW + timedelta(seconds=5),
        )
        assert retry.status is FindMoleGameStatus.WON
        assert not retry.newly_won
        inventory = await service.get_inventory(2)
        assert [(item.item_type, item.amount) for item in inventory.items] == [
            ("fake_passport", 1)
        ]
        assert [
            (agent.agent_type, agent.amount) for agent in await service.get_agents(2)
        ] == [("informant", 3)]
        histories = await service.database.read(
            lambda connection: connection.execute(
                "SELECT outcome FROM event_history WHERE event_type = 'find_mole' "
                "ORDER BY id"
            ).fetchall()
        )
        assert [row[0] for row in histories] == ["failed", "won"]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_find_mole_win_after_stage_three_keeps_story_progress(tmp_path):
    service = await initialized_service(tmp_path, html5_mole=True)
    await service.database.transaction(
        lambda connection: connection.execute(
            "UPDATE chat_state SET story_arc = 'mole_hunt', story_stage = 4 "
            "WHERE chat_id = ?",
            (CHAT_ID,),
        ),
        immediate=True,
    )
    event = (await service.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    await service.attach_message(event.event_id, 727, now=NOW)
    solution = await service.database.read(
        lambda connection: connection.execute(
            "SELECT solution_suspect_id FROM find_mole_cases WHERE event_id = ?",
            (event.event_id,),
        ).fetchone()[0]
    )
    try:
        run = await service.start_find_mole_game(
            chat_id=CHAT_ID,
            message_id=727,
            user_id=3,
            username="later_winner",
            display_name="Private Later",
            now=NOW + timedelta(seconds=1),
        )
        won = await service.accuse_find_mole_game(
            run.launch_token,
            solution,
            run.revision,
            "later-winning-attempt",
            now=NOW + timedelta(seconds=2),
        )

        assert won.status is FindMoleGameStatus.WON
        assert (await service.get_chat_status(CHAT_ID)).story_stage == 4
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_find_mole_concurrent_correct_answers_reward_one_winner(tmp_path):
    service = await initialized_service(tmp_path, html5_mole=True)
    event = (await service.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    await service.attach_message(event.event_id, 721, now=NOW)
    solution = await service.database.read(
        lambda connection: connection.execute(
            "SELECT solution_suspect_id FROM find_mole_cases WHERE event_id = ?",
            (event.event_id,),
        ).fetchone()[0]
    )
    try:
        runs = [
            await service.start_find_mole_game(
                chat_id=CHAT_ID,
                message_id=721,
                user_id=user_id,
                username=f"agent{user_id}",
                display_name=f"Private {user_id}",
                now=NOW + timedelta(seconds=1),
            )
            for user_id in (11, 12)
        ]
        results = await asyncio.gather(
            *(
                service.accuse_find_mole_game(
                    run.launch_token,
                    solution,
                    run.revision,
                    f"correct-{index}-attempt",
                    now=NOW + timedelta(seconds=2),
                )
                for index, run in enumerate(runs)
            )
        )
        assert {result.status for result in results} == {
            FindMoleGameStatus.WON,
            FindMoleGameStatus.ALREADY_RESOLVED,
        }
        rewarded = []
        for user_id in (11, 12):
            agents = await service.get_agents(user_id)
            inventory = await service.get_inventory(user_id)
            if agents or inventory.items:
                rewarded.append(user_id)
        assert len(rewarded) == 1
        assert [
            (agent.agent_type, agent.amount)
            for agent in await service.get_agents(rewarded[0])
        ] == [("informant", 3)]
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_find_mole_reward_failure_rolls_back_event_and_inventory(tmp_path):
    service = await initialized_service(tmp_path, html5_mole=True)
    event = (await service.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    await service.attach_message(event.event_id, 722, now=NOW)
    solution = await service.database.read(
        lambda connection: connection.execute(
            "SELECT solution_suspect_id FROM find_mole_cases WHERE event_id = ?",
            (event.event_id,),
        ).fetchone()[0]
    )
    run = await service.start_find_mole_game(
        chat_id=CHAT_ID,
        message_id=722,
        user_id=21,
        username="rollback",
        display_name="Private Rollback",
        now=NOW + timedelta(seconds=1),
    )
    await service.database.transaction(
        lambda connection: connection.execute(
            """
            CREATE TRIGGER fail_mole_agent_reward
            BEFORE INSERT ON user_agents
            WHEN NEW.agent_type = 'informant'
            BEGIN
                SELECT RAISE(ABORT, 'forced mole reward failure');
            END
            """
        ),
        immediate=True,
    )
    try:
        with pytest.raises(sqlite3.IntegrityError, match="forced mole reward failure"):
            await service.accuse_find_mole_game(
                run.launch_token,
                solution,
                run.revision,
                "rollback-attempt",
                now=NOW + timedelta(seconds=2),
            )
        assert (
            await service.get_chat_status(CHAT_ID)
        ).active_event_id == event.event_id
        assert (await service.get_inventory(21)).items == ()
        restored = await service.get_find_mole_game(
            run.launch_token,
            now=NOW + timedelta(seconds=3),
        )
        assert restored.status is FindMoleGameStatus.READY
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_find_mole_session_survives_service_restart(tmp_path):
    config = settings(tmp_path, html5_mole=True)
    first = SpyGameService(config, rng=FixedRandom())
    await first.initialize(now=NOW)
    await first.enable_chat(CHAT_ID, now=NOW)
    event = (await first.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    await first.attach_message(event.event_id, 725, now=NOW)
    run = await first.start_find_mole_game(
        chat_id=CHAT_ID,
        message_id=725,
        user_id=31,
        username="persistent_mole",
        display_name="Private Persistent",
        now=NOW + timedelta(seconds=1),
    )
    await first.close()

    second = SpyGameService(config, rng=FixedRandom())
    await second.initialize(now=NOW + timedelta(seconds=2))
    try:
        restored = await second.get_find_mole_game(
            run.launch_token,
            now=NOW + timedelta(seconds=3),
        )
        assert restored.status is FindMoleGameStatus.READY
        assert restored.event_id == event.event_id
        assert restored.suspects == run.suspects
        assert restored.expires_at == run.expires_at
    finally:
        await second.close()


@pytest.mark.asyncio
async def test_find_mole_inline_fallback_uses_same_resolver_when_html5_is_off(
    tmp_path,
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    await service.attach_message(event.event_id, 726, now=NOW)
    public_case, solution = await service.database.read(
        lambda connection: connection.execute(
            "SELECT public_case_json, solution_suspect_id "
            "FROM find_mole_cases WHERE event_id = ?",
            (event.event_id,),
        ).fetchone()
    )
    wrong = next(
        suspect["id"]
        for suspect in json.loads(public_case)["suspects"]
        if suspect["id"] != solution
    )
    try:
        failed = await service.accuse_find_mole_event(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=41,
            username="fallback_wrong",
            display_name="Private Wrong",
            suspect_id=wrong,
            idempotency_key="telegram-query-wrong",
            now=NOW + timedelta(seconds=1),
        )
        assert failed.status is FindMoleGameStatus.FAILED

        won = await service.accuse_find_mole_event(
            event_id=event.event_id,
            chat_id=CHAT_ID,
            user_id=42,
            username="fallback_winner",
            display_name="Private Winner",
            suspect_id=solution,
            idempotency_key="telegram-query-winner",
            now=NOW + timedelta(seconds=2),
        )
        assert won.status is FindMoleGameStatus.WON
        assert won.item_reward.amount == 1
        assert won.agent_reward.amount == 3
        for user_id in (42, 43):
            inventory = await service.get_inventory(user_id)
            agents = await service.get_agents(user_id)
            repeated = await service.accuse_find_mole_event(
                event_id=event.event_id,
                chat_id=CHAT_ID,
                user_id=user_id,
                username=None,
                display_name=None,
                suspect_id=solution,
                idempotency_key=f"telegram-query-late-{user_id}",
                now=event.expires_at + timedelta(seconds=1),
            )
            assert repeated.status is FindMoleGameStatus.ALREADY_RESOLVED
            assert await service.get_inventory(user_id) == inventory
            assert await service.get_agents(user_id) == agents
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_intercept_event_uses_spies_game_and_keeps_text_fallback(tmp_path):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)).event
    bot = SimpleNamespace(
        send_game=AsyncMock(return_value=SimpleNamespace(message_id=702)),
        token="TOKEN",
    )
    webapp = SimpleNamespace(
        game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={"spy_game": service, "spy_webapp": webapp},
    )
    try:
        message_id = await spy_handlers.publish_spy_event(context, event)
        assert message_id == 702
        kwargs = bot.send_game.await_args.kwargs
        assert kwargs["game_short_name"] == "spies"
        buttons = kwargs["reply_markup"].inline_keyboard
        assert buttons[0][0].callback_game is not None
        assert len(buttons) == 1
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_find_mole_publication_uses_feature_gate_and_keeps_inline_fallback(
    tmp_path,
    monkeypatch,
):
    service = await initialized_service(tmp_path, html5_mole=True)
    event = (await service.manual_spawn(CHAT_ID, event_type="find_mole", now=NOW)).event
    bot = SimpleNamespace(
        send_game=AsyncMock(return_value=SimpleNamespace(message_id=723)),
        token="TOKEN",
    )
    webapp = SimpleNamespace(
        game_enabled=True,
        mole_game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={"spy_game": service, "spy_webapp": webapp},
    )
    try:
        assert await spy_handlers.publish_spy_event(context, event) == 723
        keyboard = bot.send_game.await_args.kwargs["reply_markup"]
        assert keyboard.inline_keyboard[0][0].text == "🔎 Изучить досье"

        send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 724}})
        monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
        context.bot_data["spy_webapp"] = SimpleNamespace(
            game_enabled=True,
            mole_game_enabled=False,
            settings=SimpleNamespace(game_short_name="spies"),
        )
        assert await spy_handlers.publish_spy_event(context, event) == 724
        buttons = send_rich.await_args.kwargs["reply_markup"]["inline_keyboard"]
        assert len(buttons) == 4
        assert all(
            button[0]["callback_data"].startswith("spy:mole_") for button in buttons
        )
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_dead_drop_event_uses_spies_game(tmp_path):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    bot = SimpleNamespace(
        send_game=AsyncMock(return_value=SimpleNamespace(message_id=713)),
        token="TOKEN",
    )
    webapp = SimpleNamespace(
        game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={"spy_game": service, "spy_webapp": webapp},
    )
    try:
        assert await spy_handlers.publish_spy_event(context, event) == 713
        assert bot.send_game.await_args.kwargs["game_short_name"] == "spies"
        buttons = bot.send_game.await_args.kwargs["reply_markup"].inline_keyboard
        assert buttons[0][0].callback_game is not None
        assert buttons[0][0].text == "📦 Вскрыть тайник"
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_dead_drop_publication_falls_back_when_send_game_fails(
    tmp_path,
    monkeypatch,
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=NOW)).event
    bot = SimpleNamespace(
        send_game=AsyncMock(side_effect=RuntimeError("BotFather rejected game")),
        token="TOKEN",
    )
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 714}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    webapp = SimpleNamespace(
        game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={"spy_game": service, "spy_webapp": webapp},
    )
    try:
        assert await spy_handlers.publish_spy_event(context, event) == 714
        buttons = send_rich.await_args.kwargs["reply_markup"]["inline_keyboard"]
        assert buttons[0][0]["callback_data"] == f"spy:search:{event.event_id}"
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_intercept_publication_falls_back_when_send_game_fails(
    tmp_path,
    monkeypatch,
):
    service = await initialized_service(tmp_path)
    event = (await service.manual_spawn(CHAT_ID, event_type="intercept", now=NOW)).event
    bot = SimpleNamespace(
        send_game=AsyncMock(side_effect=RuntimeError("BotFather rejected game")),
        token="TOKEN",
    )
    send_rich = AsyncMock(return_value={"ok": True, "result": {"message_id": 706}})
    monkeypatch.setattr(spy_transport, "send_rich_message", send_rich)
    webapp = SimpleNamespace(
        game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
    )
    context = SimpleNamespace(
        bot=bot,
        bot_data={"spy_game": service, "spy_webapp": webapp},
    )
    try:
        message_id = await spy_handlers.publish_spy_event(context, event)
        assert message_id == 706
        buttons = send_rich.await_args.kwargs["reply_markup"]["inline_keyboard"]
        assert buttons[0][0]["callback_data"].startswith("spy:intercept_")
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_spies_game_callback_returns_user_bound_launch_url(tmp_path):
    service = await initialized_service(tmp_path)
    current = datetime.now(MOSCOW)
    event = (
        await service.manual_spawn(CHAT_ID, event_type="intercept", now=current)
    ).event
    await service.attach_message(event.event_id, 703, now=NOW)
    answer = AsyncMock()
    query = SimpleNamespace(
        message=SimpleNamespace(message_id=703),
        game_short_name="spies",
        answer=answer,
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(
            id=7,
            username="bond",
            full_name="Private Bond",
        ),
        effective_chat=SimpleNamespace(id=CHAT_ID),
    )
    webapp = SimpleNamespace(
        game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
        game_launch_url=lambda token: f"https://spy.example/spy-app/game/#run={token}",
    )
    context = SimpleNamespace(bot_data={"spy_game": service, "spy_webapp": webapp})
    try:
        await spy_handlers.spy_html5_game_launch(update, context)
        launch_url = answer.await_args.kwargs["url"]
        assert launch_url.startswith("https://spy.example/spy-app/game/#run=")
        assert str(CHAT_ID) not in launch_url
        assert "Private Bond" not in launch_url
    finally:
        await service.close()


@pytest.mark.asyncio
async def test_spies_game_callback_launches_dead_drop_from_telegram_message(tmp_path):
    service = await initialized_service(tmp_path)
    current = datetime.now(MOSCOW)
    event = (
        await service.manual_spawn(CHAT_ID, event_type="dead_drop", now=current)
    ).event
    await service.attach_message(event.event_id, 715, now=NOW)
    answer = AsyncMock()
    query = SimpleNamespace(
        message=SimpleNamespace(message_id=715),
        game_short_name="spies",
        answer=answer,
    )
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(
            id=8,
            username="cracker",
            full_name="Private Cracker",
        ),
        effective_chat=SimpleNamespace(id=CHAT_ID),
    )
    webapp = SimpleNamespace(
        game_enabled=True,
        settings=SimpleNamespace(game_short_name="spies"),
        game_launch_url=lambda token: f"https://spy.example/spy-app/game/#run={token}",
    )
    context = SimpleNamespace(bot_data={"spy_game": service, "spy_webapp": webapp})
    try:
        await spy_handlers.spy_html5_game_launch(update, context)
        launch_url = answer.await_args.kwargs["url"]
        assert launch_url.startswith("https://spy.example/spy-app/game/#run=")
        assert str(CHAT_ID) not in launch_url
        run_count = await service.database.read(
            lambda connection: connection.execute(
                "SELECT COUNT(*) FROM dead_drop_game_runs WHERE user_id = 8"
            ).fetchone()[0]
        )
        assert run_count == 1
    finally:
        await service.close()
