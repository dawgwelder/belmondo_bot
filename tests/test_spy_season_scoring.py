"""Season 2 development, automatic contracts and the five-week ceiling."""

import asyncio
from datetime import timedelta, timezone

import pytest
import pytest_asyncio

from spy_game import seasons
from spy_game.models import AgencyStatus, ClaimStatus, EconomyStatus, NpcStatus
from test_spy_game import CHAT_ID, grant_agents, initialized_service
from test_spy_season_events import player, rows, spawn
from test_spy_seasons import END, START, history

pytestmark = pytest.mark.asyncio


async def exchange(game, key, now=START):
    return await game.exchange_with_contact(
        operation_id=key, recipe_id="handler_tier2", **player(1, now)
    )


@pytest_asyncio.fixture
async def game(tmp_path):
    service = await initialized_service(tmp_path)
    try:
        before = START - timedelta(minutes=5)
        await grant_agents(service, 1, {"informant": 50})
        assert (await exchange(service, "old", before)).status == NpcStatus.SUCCESS
        await service.database.transaction(lambda c: seasons.prepare(c, START, before))
        await service.database.transaction(lambda c: seasons.freeze(c, before, reset_economy=True))
        yield service
    finally:
        await service.close()


async def test_four_exchanges_from_empty_network_even_after_recruitment_cap(game):
    assert not await game.get_agents(1)
    assert (await exchange(game, "old")).status == NpcStatus.DISABLED
    assert (await exchange(game, "empty")).status == NpcStatus.INSUFFICIENT_RESOURCES
    assert not (await game.season.view(1, now=START))["history"]

    def recruit(c):
        for i in range(40):
            now = START + timedelta(minutes=10 * i)
            event = game.repository.scheduling._insert_event(
                c, CHAT_ID, now, event_type="recruitment", manual=False
            )
            assert game.repository.lifecycle.attach_message(c, event.event_id, i + 1, now)
            for uid in (1, 2, 3):
                result = game.repository.recruitment.claim(
                    c, event.event_id, CHAT_ID, uid, None, None, now
                )
                assert result.status == ClaimStatus.WON and result.reward.amount == 1

    await game.database.transaction(recruit, immediate=True)
    later = START + timedelta(hours=7)
    assert (await game.season.view(1, now=later))["score"] == 4
    for i, score in enumerate((7, 10, 13, 18)):
        results = await asyncio.gather(*(exchange(game, f"buy-{i}", later) for _ in range(2)))
        assert all(r.status == NpcStatus.SUCCESS for r in results)
        assert (await game.season.view(1, now=later))["score"] == score
    assert (await exchange(game, "empty", later)).status == NpcStatus.INSUFFICIENT_RESOURCES
    assert await rows(
        game, "SELECT points FROM season_scores WHERE source_kind='economy' ORDER BY id"
    ) == [(3,), (3,), (3,), (5,)]


async def test_promotion_and_agency_share_one_bonus_with_fourth_exchange(game):
    await grant_agents(game, 1, {"operative": 6, "observer": 6, "courier": 6, "informant": 50})
    for level in range(3):
        promote = await game.increase_reputation(expected_reputation=level, **player(1, START))
        assert promote.status == EconomyStatus.SUCCESS
    stale = await game.increase_reputation(expected_reputation=0, **player(1, START))
    assert stale.status == EconomyStatus.STALE
    for i in range(5):
        assert (await exchange(game, f"deal-{i}")).status == NpcStatus.SUCCESS
    data = await game.season.view(1, now=START)
    assert data["score"] == 14 and len(data["history"]) == 8
    assert sum(entry["reason"] == "limit" for entry in data["history"]) == 4
    assert data["contract"]["count"] == 1
    await grant_agents(game, 1, {"intelligence_director": 1, "resident": 2, "illegal_agent": 2})
    next_week = START + seasons.WEEK
    result = await game.found_agency(expected_agency_level=0, **player(1, next_week))
    assert result.status == AgencyStatus.SUCCESS
    assert (await game.season.view(1, now=next_week))["weeks"] == [14, 5, 0, 0, 0, 0]


async def test_handler_and_npc_require_automatic_publication_and_count_only_once(game):
    await grant_agents(game, 1, {"informant": 60})
    for manual in (True, False):
        event = await spawn(game, "handler", START, manual=manual)
        result = await game.exchange_with_handler(
            event_id=event.event_id, recipe_id="tier2", **player(1, START)
        )
        assert result.status == EconomyStatus.SUCCESS
        assert (await game.season.view(1, now=START))["score"] == (0 if manual else 3)
    boundary = START + seasons.WEEK
    before = boundary - timedelta(seconds=1)
    event = await spawn(game, "npc", before, attach=False)
    result = await game.interact_with_npc(
        event_id=event.event_id, recipe_id="recruiter_network", **player(1, before)
    )
    assert result.status == NpcStatus.SUCCESS
    assert (await game.season.view(1, now=before))["score"] == 3
    await game.attach_message(event.event_id, 999, now=boundary)
    await game.database.transaction(
        lambda c: c.execute("INSERT INTO season_pending SELECT id FROM game_events")
    )
    data = await game.season.view(1, now=boundary)
    assert data["weeks"] == [6, 0, 0, 0, 0, 0] and len(data["history"]) == 2
    assert data["contract"]["count"] == 0


async def test_contacts_follow_moscow_weeks_and_stop_exactly_at_end(game):
    await grant_agents(game, 1, {"informant": 80})
    earlier = START - timedelta(microseconds=1)
    assert (await exchange(game, "early", earlier)).status == NpcStatus.DISABLED
    boundary = (START + seasons.WEEK).astimezone(timezone.utc)
    delta = timedelta(microseconds=1)
    assert (await exchange(game, "last", boundary - delta)).status == NpcStatus.SUCCESS
    assert (await exchange(game, "last", boundary)).status == NpcStatus.SUCCESS
    assert (await exchange(game, "new", boundary)).status == NpcStatus.SUCCESS
    assert (await exchange(game, "final", END - delta)).status == NpcStatus.SUCCESS
    assert (await exchange(game, "late", END)).status == NpcStatus.SUCCESS
    await game.tick(now=END)
    assert (await exchange(game, "backdated", END - delta)).status == NpcStatus.SUCCESS
    data = await game.season.view(1, now=END)
    assert data["status"] == "closed" and data["weeks"] == [3, 3, 0, 0, 0, 3]
    assert data["score"] == 9 and len(data["history"]) == 3


async def test_contract_uses_distinct_earned_steps_and_never_grants_event_badge(game):
    assert seasons.contract_brief(1) == "Новые связи · обмен + набор + разведка"

    def outcomes(c):
        history(c, "one", "recruitment", "won")
        history(c, "two", "recruitment", "won")
        history(c, "team", "cooperative_operation", "rewarded")
        history(c, "training", "intercept", "correct", manual=True)
        history(c, "quick", "dead_drop", "searched")
        history(c, "pending", "find_mole", "won", message=None)

    await game.database.transaction(outcomes)
    assert (await game.season.view(1, now=START))["contract"]["count"] == 1
    await grant_agents(game, 1, {"informant": 10})
    await exchange(game, "trade")
    partial = (await game.season.view(1, now=START))["contract"]
    assert partial["description"] == "✓ Обмен · ✓ Набор · Разведка"
    assert partial["count"] == 2 and not partial["completed"]
    await game.attach_message("pending", 222, now=START)
    await game.database.transaction(
        lambda c: c.execute("INSERT INTO season_pending SELECT id FROM game_events")
    )
    data = await game.season.view(1, now=START)
    assert data["contract"]["count"] == data["contract"]["limit"] == 3
    assert data["contract"]["completed"] and data["score"] == 12
    assert not await rows(game, "SELECT 1 FROM user_achievements WHERE achievement_id='s2range'")
    assert await rows(game, "SELECT points FROM season_scores WHERE source_kind='contract'") == [
        (4,)
    ]


async def test_failed_commit_rolls_back_trade_and_contract_together(game, monkeypatch):
    def outcomes(c):
        history(c, "one", "recruitment", "won")
        history(c, "intel", "dead_drop", "won")

    await game.database.transaction(outcomes)
    await grant_agents(game, 1, {"informant": 10})
    before_commit = game.database.before_commit

    def fail(c):
        before_commit(c)
        assert c.execute("SELECT SUM(points) FROM season_scores").fetchone()[0] == 9
        raise InterruptedError

    with monkeypatch.context() as patch:
        patch.setattr(game.database, "before_commit", fail)
        with pytest.raises(InterruptedError):
            await exchange(game, "last-step")
    data = await game.season.view(1, now=START)
    assert data["score"] == 2 and not data["contract"]["completed"]
    assert (await exchange(game, "last-step")).status == NpcStatus.SUCCESS
    data = await game.season.view(1, now=START)
    assert data["score"] == 9 and data["contract"]["completed"]


async def test_all_six_routes_and_five_best_week_ceiling(game):
    await grant_agents(game, 1, {"informant": 240})
    routes = [
        "обмен + набор + разведка",
        "обмен + группа + разведка",
        "обмен + набор + погоня",
        "обмен + погоня + разведка",
        "обмен + набор + группа",
        "обмен + группа + погоня",
    ]

    def outcomes(c, week, when):
        for kind, outcome, limit in (
            ("recruitment", "won", 4),
            ("cooperative_operation", "rewarded", 2),
            ("chase", "rewarded", 2),
            ("dead_drop", "won", 5),
        ):
            for i in range(limit + 1):
                history(c, f"{week}-{kind}-{i}", kind, outcome, when=when)
        seasons.score_case(c, 1, week, True, when)

    for week, route in enumerate(routes, 1):
        when = START + (week - 1) * seasons.WEEK + timedelta(days=1)
        assert seasons.contract_brief(week).endswith(route)
        await game.database.transaction(lambda c: outcomes(c, week, when))
        assert (await game.season.view(1, now=when))["contract"]["count"] == 2
        for i in range(4):
            assert (await exchange(game, f"{week}-{i}", when)).status == NpcStatus.SUCCESS
        data = await game.season.view(1, now=when)
        assert data["weeks"] == [40] * week + [0] * (6 - week)
        assert data["score"] == 40 * min(5, week)
        assert data["contract"]["completed"]
        groups = {}
        for item in data["progress"]:
            assert item["count"] == item["limit"]
            groups[item["group"]] = groups.get(item["group"], 0) + item["count"] * item["points"]
        assert groups == {"development": 14, "events": 12, "investigations": 10, "contract": 4}
    assert await rows(game, "SELECT SUM(delta),SUM(points) FROM season_scores") == [(200, 240)]
    assert await rows(game, "SELECT COUNT(*) FROM season_scores WHERE lane='contract'") == [(6,)]
    await game.tick(now=END)
    assert (await game.season.view(1, now=END))["score"] == 200
