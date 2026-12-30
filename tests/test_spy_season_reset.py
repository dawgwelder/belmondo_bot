"""One-off economy reset, always against an isolated temporary database."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
import pytest_asyncio

from spy_game import seasons
from spy_game.season_reset import reset_economy
from spy_game.service import SpyGameService
from spy_game.settings import AGENT_TYPES, ITEM_TYPES
from test_spy_game import CHAT_ID, FixedRandom, grant_agents, grant_items, settings
from time_utils import MOSCOW, moscow_iso


pytestmark = pytest.mark.asyncio
START = datetime(2026, 12, 21, tzinfo=MOSCOW)
FREEZE = START - timedelta(minutes=5)
DRAIN = START - timedelta(minutes=45)
OLD = DRAIN - timedelta(seconds=30)
LAST = START - timedelta(microseconds=1)
PLAYER = dict(chat_id=CHAT_ID, user_id=1, username=None, display_name=None)
GEAR = dict(chat_id=CHAT_ID, user_id=1)


@pytest_asyncio.fixture
async def game(tmp_path):
    cfg = replace(settings(tmp_path), death_mission_enabled=True)
    service = SpyGameService(cfg, rng=FixedRandom())
    await service.initialize(now=OLD)
    try:
        await service.enable_chat(CHAT_ID, now=OLD)
        await grant_agents(service, 1, {key: 20 for key in AGENT_TYPES})
        await grant_items(service, 1, {key: 2 for key in ITEM_TYPES})
        await service.touch_member_now(CHAT_ID, 1, now=OLD)
        yield service
    finally:
        await service.close()


async def rows(game, query):
    return await game.database.read(lambda c: [tuple(r) for r in c.execute(query)])


async def prepare(game):
    await game.database.transaction(lambda c: seasons.prepare(c, START, DRAIN), immediate=True)


async def freeze(game, *, wipe=True):
    return await game.database.transaction(
        lambda c: seasons.freeze(c, FREEZE, reset_economy=wipe), immediate=True
    )


async def event(game, kind, message=101):
    result = await game.manual_spawn(CHAT_ID, event_type=kind, now=OLD)
    assert await game.attach_message(result.event.event_id, message, now=OLD)
    return result.event.event_id


async def develop(game, when):
    for level in range(3):
        result = await game.increase_reputation(**PLAYER, expected_reputation=level, now=when)
        assert result.status.value == "success"
    result = await game.found_agency(**PLAYER, expected_agency_level=0, now=when)
    assert result.status.value == "success"


async def test_all_resources_reset_once_archives_achievements_and_settings_survive(game):
    await develop(game, OLD)
    await game.increase_reputation(**PLAYER, expected_reputation=0, now=OLD)
    await grant_agents(game, 2, {"informant": 3})
    await grant_items(game, 3, {"wiretap": 1})
    await game.equip_item(**GEAR, item_type="wiretap", now=OLD)
    await game.equip_item(**GEAR, item_type="radio", now=OLD)
    assert await game.select_achievement_title(1, "first")
    await game.database.transaction(lambda c: c.execute("UPDATE item_durability SET remaining=1"))
    before = await game.get_leaderboard()
    retained = [
        "chat_state",
        "chat_members",
        "agency_history",
        "economy_history",
        "achievement_titles",
        "achievement_members",
    ]
    snapshots = {t: await rows(game, f"SELECT * FROM {t}") for t in retained}
    metrics = await rows(game, "SELECT * FROM achievement_metrics ORDER BY 1,2")
    old_awards = await rows(game, "SELECT * FROM user_achievements")
    await prepare(game)
    assert await freeze(game)
    assert (await game.season.view(1, now=FREEZE))["economy_reset"] is True
    assert await rows(game, "SELECT economy_reset_at FROM spy_seasons") == [(moscow_iso(FREEZE),)]
    assert await rows(
        game,
        "SELECT user_id, rank, agency_level, reputation, rare_agents, total_agents "
        "FROM season_standings WHERE season_id=1 ORDER BY rank",
    ) == [
        (r.user_id, r.rank, r.agency_level, r.reputation, r.rare_agents, r.total_agents)
        for r in before
    ]
    for table in (
        "user_agents",
        "equipped_items",
        "item_durability",
        "user_items",
        "achievement_queue",
        "season_scores",
    ):
        assert not await rows(game, f"SELECT * FROM {table}")
    assert await rows(game, "SELECT reputation, agency_level FROM users") == [(0, 0)] * 3
    for table in retained:
        assert await rows(game, f"SELECT * FROM {table}") == snapshots[table]
    assert set(metrics) <= set(await rows(game, "SELECT * FROM achievement_metrics"))
    assert set(old_awards) <= set(await rows(game, "SELECT * FROM user_achievements"))
    assert (await game.get_achievements(1))["title_id"] == "first"
    assert await rows(
        game, "SELECT user_id FROM user_achievements WHERE achievement_id='s1gold'"
    ) == [(1,)]
    assert not await rows(game, "PRAGMA foreign_key_check")
    await grant_agents(game, 1, {"informant": 1})
    assert not await freeze(game)
    with pytest.raises(ValueError):
        await game.database.transaction(lambda c: reset_economy(c, FREEZE))
    assert await rows(game, "SELECT amount FROM user_agents") == [(1,)]


async def test_growth_can_repeat_same_level_after_reset_without_rewriting_history(game):
    await develop(game, OLD)
    await prepare(game)
    await freeze(game)
    await grant_agents(game, 1, {key: 6 for key in AGENT_TYPES})
    await develop(game, START)
    assert await rows(game, "SELECT idempotency_key FROM agency_history ORDER BY id") == [
        ("agency:1:0",),
        ("agency:s2:1:0",),
    ]
    assert await rows(game, "SELECT idempotency_key FROM economy_history ORDER BY id") == [
        (f"prestige:{prefix}1:0:{n}",) for prefix in ("", "s2:") for n in range(3)
    ]
    assert await rows(game, "SELECT agency_level,reputation FROM users") == [(1, 0)]


async def test_pause_even_with_funds_and_start_exactly_at_midnight(game):
    await prepare(game)
    await freeze(game)
    # A nonempty test balance makes disabled status distinguishable from insufficient funds.
    await grant_agents(game, 1, {key: 20 for key in AGENT_TYPES})
    await grant_items(game, 1, {"radio": 1})
    before = await game.get_agents(1)
    for when in (FREEZE, LAST):
        actions = [
            await game.exchange_with_contact(
                **PLAYER, operation_id="paused", recipe_id="handler_tier2", now=when
            ),
            await game.increase_reputation(**PLAYER, expected_reputation=0, now=when),
            await game.found_agency(**PLAYER, expected_agency_level=0, now=when),
            await game.equip_item(**GEAR, item_type="radio", now=when),
            await game.unequip_item(**GEAR, slot=1, expected_item_type="radio", now=when),
        ]
        assert all(result.status.value == "disabled" for result in actions)
        spin = await game.spin_slots(**PLAYER, stake=1, operation_id="paused", now=when)
        assert spin["status"] == "disabled"
        assert (await game.missions.start_death_practice(**PLAYER, now=when)).status == "disabled"
        assert not (await game.manual_spawn(CHAT_ID, event_type="recruitment", now=when)).event
    assert await game.get_agents(1) == before
    assert not await rows(game, "SELECT * FROM economy_history")
    assert not await rows(game, "SELECT * FROM slot_spins")
    assert (await game.equip_item(**GEAR, item_type="radio", now=START)).status.value == "success"
    assert (
        await game.unequip_item(**GEAR, slot=1, expected_item_type="radio", now=START)
    ).status.value == "success"
    assert (await game.missions.start_death_practice(**PLAYER, now=START)).status == "in_run"


async def test_old_receipts_do_not_charge_pay_or_report_an_s1_prize_again(game):
    async def contact(op, now):
        return await game.exchange_with_contact(
            **PLAYER, operation_id=op, recipe_id="handler_tier2", now=now
        )

    async def spin(op, now):
        return await game.spin_slots(**PLAYER, operation_id=op, stake=1, now=now)

    assert (await contact("old", OLD)).status.value == "success"
    assert (await spin("old", OLD))["ok"]
    previous = await game.slot_state(1, CHAT_ID)
    await prepare(game)
    await freeze(game)
    state = await game.slot_state(1, CHAT_ID)
    assert state["storage_key"] != previous["storage_key"]
    assert state["history"] == []
    await grant_agents(game, 1, {"informant": 20})
    assert (await contact("old", START)).status.value == "disabled"
    assert (await spin("old", START))["status"] == "conflict"
    assert await rows(game, "SELECT amount FROM user_agents") == [(20,)]
    assert (await contact("new", START)).status.value == "success"
    assert (await spin("new", START))["ok"]
    after = await game.get_agents(1)
    assert (await contact("new", START)).status.value == "success"
    assert (await spin("new", START))["ok"]
    assert after == await game.get_agents(1)
    assert await rows(game, "SELECT operation_id FROM slot_spins ORDER BY id") == [
        ("old",),
        ("new",),
    ]
    assert len((await game.slot_state(1, CHAT_ID))["history"]) == 1


async def test_armed_preview_practice_and_cached_actions_expire(game):
    await event(game, "death_operation")
    preview = await game.start_death_mission(**PLAYER, message_id=101, now=OLD)
    action = dict(action="arm", revision=0, operation_id="old", choice={"mode": "all_in"})
    armed = await game.mutate_death_mission(preview.launch_token, **action, now=OLD)
    assert armed.status == "armed"
    await prepare(game)
    await game.tick(now=FREEZE)
    practice = await game.missions.start_death_practice(**PLAYER, now=FREEZE)
    assert practice.status == "in_run"
    move = dict(action="action", revision=0, operation_id="practice", choice={"id": "archive"})
    assert (
        await game.mutate_death_mission(practice.launch_token, **move, now=FREEZE)
    ).status == "in_run"
    await freeze(game)
    assert (await game.get_death_mission(practice.launch_token, now=START)).status == "timed_out"
    old_move = await game.mutate_death_mission(practice.launch_token, **move, now=START)
    assert old_move.status == "timed_out" and old_move.payload["error"] == "ALREADY_FINISHED"
    replay = await game.mutate_death_mission(preview.launch_token, **action, now=START)
    assert replay.status == "expired"
    assert replay.payload["error"] == "ALREADY_FINISHED"
    assert not await rows(game, "SELECT * FROM death_mission_ledger")
    assert not await game.get_agents(1)


async def test_drain_finishes_mission_and_preserves_receipts_but_resets_tactics(game):
    await event(game, "death_operation")
    preview = await game.start_death_mission(**PLAYER, message_id=101, now=OLD)
    token = preview.launch_token
    await game.mutate_death_mission(
        token, action="arm", revision=0, operation_id="a", choice={"mode": "mission"}, now=OLD
    )
    started = await game.mutate_death_mission(
        token, action="commit", revision=1, operation_id="b", choice={}, now=OLD
    )
    assert started.status == "in_run"
    await prepare(game)
    with pytest.raises(ValueError, match="обязательства"):
        await freeze(game)
    assert await game.reserved_mission_agents(1)
    done = await game.mutate_death_mission(
        token, action="abandon", revision=2, operation_id="c", choice={}, now=DRAIN
    )
    assert done.status == "lost"
    assert not await game.reserved_mission_agents(1)
    # Seed a historical unlock, independently of the random route.
    await game.database.transaction(
        lambda c: c.execute(
            "INSERT INTO death_mission_achievements VALUES(1,?,'raid')", (preview.run_id,)
        )
    )
    tactics = game.repository.death_mission.tactics
    assert "assault" in (await game.database.read(lambda c: tactics(c, 1)))[0]
    stake = await rows(game, "SELECT * FROM death_mission_stakes")
    ledger = await rows(game, "SELECT * FROM death_mission_ledger")
    assert stake and len(ledger) == 2
    await freeze(game)
    assert await game.database.read(lambda c: tactics(c, 1)) == (["balanced"], {})
    assert await rows(game, "SELECT * FROM death_mission_stakes") == stake
    assert await rows(game, "SELECT * FROM death_mission_ledger") == ledger
    assert await rows(game, "SELECT achievement FROM death_mission_achievements") == [("raid",)]


async def test_partial_wipe_rolls_back_archive_medals_and_all_balances(game):
    await prepare(game)
    previous = await game.get_agents(1)
    awards = await game.get_achievements(1)
    await game.database.transaction(
        lambda c: c.execute(
            """CREATE TRIGGER keep_items BEFORE DELETE ON user_items
           BEGIN SELECT RAISE(IGNORE); END"""
        )
    )
    with pytest.raises(ValueError, match="ресурсы S1"):
        await freeze(game)
    assert await game.get_agents(1) == previous
    assert await game.get_achievements(1) == awards
    assert not await rows(game, "SELECT * FROM season_standings")
    assert await rows(game, "SELECT economy_reset_at, frozen_at FROM spy_seasons") == [(None, None)]


async def test_no_opt_in_preserves_existing_career_and_slots(game):
    assert (await game.spin_slots(**PLAYER, stake=1, operation_id="old", now=OLD))["ok"]
    state = await game.slot_state(1, CHAT_ID)
    before = await game.get_agents(1)
    await prepare(game)
    assert await freeze(game, wipe=False)
    assert await game.get_agents(1) == before
    assert (await game.slot_state(1, CHAT_ID)) == state
    assert (await game.season.view(1, now=START))["economy_reset"] is False


@pytest.mark.parametrize("kind", ["intercept", "dead_drop", "find_mole"])
async def test_abandoned_browser_attempt_cannot_award_anything_after_reset(tmp_path, kind):
    service = SpyGameService(settings(tmp_path, html5_mole=True), rng=FixedRandom())
    await service.initialize(now=OLD)
    try:
        await service.enable_chat(CHAT_ID, now=OLD)
        await service.database.transaction(
            lambda c: c.execute("UPDATE chat_state SET story_arc='mole_hunt', story_stage=3")
        )
        await event(service, kind)
        run = await getattr(service, f"start_{kind}_game")(**PLAYER, message_id=101, now=OLD)
        assert run.status.value == "ready"
        await prepare(service)
        await service.tick(now=FREEZE)
        await freeze(service)
        if kind == "intercept":
            result = await service.finish_intercept_game(run.launch_token, (15,) * 5, now=START)
        elif kind == "dead_drop":
            result = await service.guess_dead_drop_game(run.launch_token, (0, 0, 0), now=START)
        else:
            solution = await rows(service, "SELECT solution_suspect_id FROM find_mole_cases")
            result = await service.accuse_find_mole_game(
                run.launch_token, solution[0][0], 0, "S1-attempt", now=START
            )
        assert result.status.value == "expired"
        assert not await rows(service, "SELECT * FROM user_items")
        assert not await rows(service, "SELECT * FROM user_agents")
        assert not await rows(service, "SELECT * FROM season_scores")
    finally:
        await service.close()


async def test_legacy_all_in_pending_confirmation_is_retired_at_reset(tmp_path):
    service = SpyGameService(settings(tmp_path), rng=FixedRandom())
    await service.initialize(now=OLD)
    try:
        await service.enable_chat(CHAT_ID, now=OLD)
        await grant_agents(service, 1, {"informant": 3})
        event_id = await event(service, "death_operation")
        terms = await service.run_death_operation(
            **PLAYER, event_id=event_id, request_id="first", action="death", now=OLD
        )
        assert terms.confirmation_token
        await prepare(service)
        await service.tick(now=FREEZE)
        await freeze(service)
        assert await rows(
            service,
            "SELECT status, json_extract(payload_json, '$.confirmation_token') "
            "FROM event_participants",
        ) == [("resolved", None)]
        await grant_agents(service, 1, {"informant": 3})
        result = await service.run_death_operation(
            **PLAYER,
            event_id=event_id,
            request_id="second",
            action="deathconfirm",
            confirmation_token=terms.confirmation_token,
            now=START,
        )
        assert result.status.value == "expired"
        assert await rows(service, "SELECT amount FROM user_agents") == [(3,)]
    finally:
        await service.close()


async def test_drain_blocks_new_duels_refunds_old_wager_once_before_freeze(game):
    async def duel(when, key):
        return await game.create_duel_wager(
            duel_id=key,
            chat_id=CHAT_ID,
            challenger_user_id=1,
            challenger_username=None,
            challenger_display_name=None,
            opponent_user_id=2,
            opponent_username=None,
            opponent_display_name=None,
            stake_amount=1,
            scenario={},
            now=when,
        )

    await grant_agents(game, 2, {"informant": 4})
    assert (await duel(OLD, "game1")).status.value == "pending"
    await prepare(game)
    assert (await duel(DRAIN, "game2")).status.value == "disabled"
    with pytest.raises(ValueError, match="обязательства"):
        await freeze(game)
    await game.expire_duel_wager("game1", now=FREEZE)
    assert await rows(
        game, "SELECT amount FROM user_agents WHERE user_id=1 " "AND agent_type='informant'"
    ) == [(20,)]
    await freeze(game)
    assert (await duel(LAST, "game3")).status.value == "disabled"
    await game.expire_duel_wager("game1", now=START)
    assert not await game.get_agents(1)
    assert await rows(game, "SELECT duel_id FROM spy_duel_history") == [("game1",)]


async def test_old_html5_win_replay_displays_only_the_receipt_and_first_new_reward_is_base(game):
    await game.equip_item(**GEAR, item_type="wiretap", now=OLD)
    await game.equip_item(**GEAR, item_type="satellite_image", now=OLD)
    await game.increase_reputation(**PLAYER, expected_reputation=0, now=OLD)
    await event(game, "dead_drop")
    run = await game.start_dead_drop_game(**PLAYER, message_id=101, now=OLD)
    await prepare(game)
    won = await game.guess_dead_drop_game(run.launch_token, (0, 0, 0), now=DRAIN)
    assert won.newly_won
    history = await rows(game, "SELECT * FROM event_history")
    gear = await rows(game, "SELECT * FROM equipment_uses")
    assert history and gear
    await freeze(game)
    replayed = await game.guess_dead_drop_game(run.launch_token, (0, 0, 0), now=START)
    assert replayed.reward == won.reward and not replayed.newly_won
    assert await rows(game, "SELECT * FROM event_history") == history
    assert await rows(game, "SELECT * FROM equipment_uses") == gear
    assert not (await game.get_inventory(1)).items
    assert not await game.get_agents(1)
    assert not await rows(game, "SELECT * FROM season_scores")
    first = await game.manual_spawn(CHAT_ID, event_type="recruitment", now=START)
    claim = await game.claim_event(
        **PLAYER, event_id=first.event.event_id, action="claim", now=START
    )
    assert claim.reward.amount == 1
    assert await rows(game, "SELECT amount FROM user_agents") == [(1,)]


async def test_preexisting_queue_and_incomplete_archive_cannot_be_silently_discarded(game):
    await prepare(game)
    with pytest.raises(ValueError, match="состава S1"):
        await game.database.transaction(lambda c: reset_economy(c, FREEZE))

    def close(c):
        c.execute("UPDATE user_agents SET amount=999 WHERE agent_type='informant'")
        before = list(c.execute("SELECT * FROM achievement_queue"))
        assert before
        seasons.freeze(c, FREEZE, reset_economy=True)
        assert before == list(c.execute("SELECT * FROM achievement_queue"))

    await game.database.transaction(close, immediate=True)
    assert await rows(game, "SELECT value FROM achievement_metrics WHERE metric='network'") == [
        (1219,)
    ]
    assert not await rows(game, "SELECT * FROM user_agents")
