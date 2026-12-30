"""Telegram-independent domain models for Spy Clicker."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum


class ClaimStatus(str, Enum):
    WON = "won"
    ALREADY_CLAIMED = "already_claimed"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    INVALID_ACTION = "invalid_action"
    DISABLED = "disabled"


class EconomyStatus(str, Enum):
    SUCCESS = "success"
    INSUFFICIENT_RESOURCES = "insufficient_resources"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    INVALID_RECIPE = "invalid_recipe"
    STALE = "stale"
    DISABLED = "disabled"


class EquipmentStatus(str, Enum):
    SUCCESS = "success"
    NOT_OWNED = "not_owned"
    NOT_EQUIPMENT = "not_equipment"
    ALREADY_EQUIPPED = "already_equipped"
    NO_FREE_SLOT = "no_free_slot"
    INVALID_SLOT = "invalid_slot"
    NOT_EQUIPPED = "not_equipped"
    STALE = "stale"
    DISABLED = "disabled"


class DeathOperationStatus(str, Enum):
    CONFIRMATION_REQUIRED = "confirmation_required"
    STALE_CONFIRMATION = "stale_confirmation"
    WON = "won"
    LOST = "lost"
    INSUFFICIENT_AGENTS = "insufficient_agents"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    INVALID_ACTION = "invalid_action"
    DISABLED = "disabled"


class InterceptStatus(str, Enum):
    CORRECT = "correct"
    INCORRECT = "incorrect"
    ALREADY_PLAYED = "already_played"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    INVALID_CHOICE = "invalid_choice"
    DISABLED = "disabled"


class InterceptGameStatus(str, Enum):
    READY = "ready"
    WON = "won"
    FAILED = "failed"
    ALREADY_PLAYED = "already_played"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    DISABLED = "disabled"


class DeadDropGameStatus(str, Enum):
    READY = "ready"
    WON = "won"
    FAILED = "failed"
    ALREADY_PLAYED = "already_played"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    DISABLED = "disabled"


class FindMoleGameStatus(str, Enum):
    READY = "ready"
    WON = "won"
    FAILED = "failed"
    ALREADY_PLAYED = "already_played"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    INVALID_SUSPECT = "invalid_suspect"
    STALE = "stale"
    DISABLED = "disabled"


class DuelWagerStatus(str, Enum):
    PENDING = "pending"
    CHOOSING = "choosing"
    WON = "won"
    REFUNDED = "refunded"
    INSUFFICIENT_AGENTS = "insufficient_agents"
    ACTIVE_DUEL_EXISTS = "active_duel_exists"
    INVALID_PARTICIPANT = "invalid_participant"
    ALREADY_MOVED = "already_moved"
    NOT_FOUND = "not_found"
    DISABLED = "disabled"


class CooperativeStatus(str, Enum):
    CONTRIBUTED = "contributed"
    COMPLETED = "completed"
    EXIT_UNAVAILABLE = "exit_unavailable"
    EXIT_EARLY = "exit_early"
    EXIT_VOTED = "exit_voted"
    ALREADY_VOTED = "already_voted"
    PAIR_EXIT = "pair_exit"
    ALREADY_CONTRIBUTED = "already_contributed"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    DISABLED = "disabled"


class ChaseStatus(str, Enum):
    ALREADY_LEADING = "already_leading"
    LIMIT_REACHED = "limit_reached"
    STARTED = "started"
    COMPLETED = "completed"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    DISABLED = "disabled"


class NpcStatus(str, Enum):
    SUCCESS = "success"
    INSUFFICIENT_RESOURCES = "insufficient_resources"
    ALREADY_RESOLVED = "already_resolved"
    EXPIRED = "expired"
    NOT_FOUND = "not_found"
    WRONG_CHAT = "wrong_chat"
    INVALID_RECIPE = "invalid_recipe"
    DISABLED = "disabled"


class AgencyStatus(str, Enum):
    SUCCESS = "success"
    INSUFFICIENT_RESOURCES = "insufficient_resources"
    STALE = "stale"
    MAX_LEVEL = "max_level"
    DISABLED = "disabled"


class ItemCategory(str, Enum):
    CONSUMABLE = "consumable"
    EQUIPMENT = "equipment"


@dataclass(frozen=True)
class AgentType:
    id: str
    tier: int
    display_name: str
    emoji: str


@dataclass(frozen=True)
class ItemType:
    id: str
    display_name: str
    emoji: str
    category: ItemCategory


@dataclass(frozen=True)
class Reward:
    agent_type: str
    amount: int


@dataclass(frozen=True)
class AgentCost:
    agent_type: str
    amount: int


@dataclass(frozen=True)
class ItemCost:
    item_type: str
    amount: int


@dataclass(frozen=True)
class ExchangeRecipe:
    id: str
    display_name: str
    costs: tuple[AgentCost, ...]
    reward_pool: tuple[str, ...]
    reward_amount: int = 1


@dataclass(frozen=True)
class EventWeight:
    event_type: str
    weight: int


@dataclass(frozen=True)
class InterceptOption:
    id: str
    display_name: str


@dataclass(frozen=True)
class InterceptScenario:
    id: str
    prompt: str
    options: tuple[InterceptOption, ...]
    correct_option_id: str
    reward_item: str
    reward_amount: int = 1


@dataclass(frozen=True)
class MoleSuspect:
    id: str
    codename: str
    role: str
    dossier: str
    evidence_tags: tuple[str, ...]


@dataclass(frozen=True)
class MoleCaseTemplate:
    id: str
    version: int
    title: str
    briefing: str
    clues: tuple[str, ...]
    suspects: tuple[MoleSuspect, ...]
    solution_tags: tuple[str, ...]

    @property
    def solution_candidates(self) -> tuple[MoleSuspect, ...]:
        required = set(self.solution_tags)
        return tuple(
            suspect
            for suspect in self.suspects
            if required.issubset(suspect.evidence_tags)
        )

    @property
    def correct_suspect_id(self) -> str:
        candidates = self.solution_candidates
        if len(candidates) != 1:
            raise ValueError("mole case must have exactly one solution")
        return candidates[0].id


@dataclass(frozen=True)
class DropEntry:
    reward_type: str
    reward_id: str | None
    amount: int
    weight: int


@dataclass(frozen=True)
class NpcRecipe:
    id: str
    npc_id: str
    display_name: str
    agent_costs: tuple[AgentCost, ...]
    item_costs: tuple[ItemCost, ...]
    rewards: tuple[DropEntry, ...]


@dataclass(frozen=True)
class DropReward:
    reward_type: str
    reward_id: str | None
    amount: int


@dataclass(frozen=True)
class SpawnEvent:
    event_id: str
    chat_id: int
    event_type: str
    expires_at: datetime
    config_id: str | None = None
    tone: str = "bureaucratic"
    story_hook: str | None = None
    lore_context: tuple[str, ...] = ()
    trigger_reason: str = "manual"
    mole_case: MoleCaseTemplate | None = None
    recent_narratives: tuple[str, ...] = ()
    season_id: int | None = None


@dataclass(frozen=True)
class ExpiredEvent:
    event_id: str
    chat_id: int
    message_id: int | None
    event_type: str = ""
    result_managed: bool = False
    cancelled: bool = False


@dataclass(frozen=True)
class TickResult:
    spawned: tuple[SpawnEvent, ...] = ()
    expired: tuple[ExpiredEvent, ...] = ()


@dataclass(frozen=True)
class DirectorState:
    chat_id: int
    activity_score: float
    active_players: int
    minutes_since_last_event: int | None
    recent_events: tuple[str, ...]
    story_arc: str | None
    story_stage: int
    allowed_events: tuple[str, ...]
    trigger_reason: str = "peak"


@dataclass(frozen=True)
class PreparedTick:
    due: tuple[DirectorState, ...] = ()
    expired: tuple[ExpiredEvent, ...] = ()
    pending: tuple[SpawnEvent, ...] = ()


@dataclass(frozen=True)
class ClaimResult:
    status: ClaimStatus
    event_id: str
    reward: Reward | None = None
    winner_user_id: int | None = None
    claims: int = 0
    required_claims: int = 0


@dataclass(frozen=True)
class RecruitmentProgress:
    event_id: str
    claims: int
    required_claims: int
    usernames: tuple[str, ...] = ()
    completed: bool = False


@dataclass(frozen=True)
class DeadDropResult:
    status: ClaimStatus
    event_id: str
    reward: DropReward | None = None
    winner_user_id: int | None = None


@dataclass(frozen=True)
class DeathOperationResult:
    status: DeathOperationStatus
    event_id: str
    staked: tuple[AgentHolding, ...] = ()
    rewards: tuple[Reward, ...] = ()
    winner_user_id: int | None = None
    confirmation_expires_at: datetime | None = None
    confirmation_token: str | None = None
    event_message_id: int | None = None
    replayed: bool = False


@dataclass(frozen=True)
class InterceptResult:
    status: InterceptStatus
    event_id: str
    reward: DropReward | None = None
    winner_user_id: int | None = None
    channel_open: bool = False


@dataclass(frozen=True)
class InterceptGameRun:
    status: InterceptGameStatus
    run_id: str | None = None
    launch_token: str | None = None
    event_id: str | None = None
    chat_id: int | None = None
    message_id: int | None = None
    public_name: str | None = None
    prompt: str | None = None
    targets: tuple[int, ...] = ()
    expires_at: datetime | None = None
    success_score: int = 0
    score: int | None = None
    reward: DropReward | None = None
    newly_won: bool = False


@dataclass(frozen=True)
class DeadDropGuess:
    digits: tuple[int, ...]
    exact: int
    misplaced: int


@dataclass(frozen=True)
class DeadDropGameRun:
    status: DeadDropGameStatus
    run_id: str | None = None
    launch_token: str | None = None
    event_id: str | None = None
    chat_id: int | None = None
    message_id: int | None = None
    public_name: str | None = None
    code_length: int = 0
    attempts: tuple[DeadDropGuess, ...] = ()
    expires_at: datetime | None = None
    reward: DropReward | None = None
    newly_won: bool = False


@dataclass(frozen=True)
class MoleSuspectCard:
    id: str
    codename: str
    role: str
    dossier: str


@dataclass(frozen=True)
class FindMoleGameRun:
    status: FindMoleGameStatus
    newly_won: bool = False
    run_id: str | None = None
    launch_token: str | None = None
    event_id: str | None = None
    chat_id: int | None = None
    message_id: int | None = None
    public_name: str | None = None
    title: str | None = None
    briefing: str | None = None
    clues: tuple[str, ...] = ()
    suspects: tuple[MoleSuspectCard, ...] = ()
    revision: int = 0
    selected_suspect_id: str | None = None
    expires_at: datetime | None = None
    item_reward: DropReward | None = None
    agent_reward: Reward | None = None


@dataclass(frozen=True)
class DuelWager:
    status: DuelWagerStatus
    duel_id: str
    chat_id: int | None = None
    message_id: int | None = None
    challenger_user_id: int | None = None
    opponent_user_id: int | None = None
    challenger_name: str | None = None
    opponent_name: str | None = None
    opponent_username: str | None = None
    agent_type: str = "informant"
    stake_amount: int = 0
    challenger_action: str | None = None
    opponent_action: str | None = None
    winner_user_id: int | None = None
    winner_name: str | None = None
    resolution: str | None = None
    scenario: dict | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class CooperativeResult:
    status: CooperativeStatus
    event_id: str
    contributions: int = 0
    required_contributions: int = 0
    participant_user_ids: tuple[int, ...] = ()
    reward: Reward | None = None
    radio_bonus_user_ids: tuple[int, ...] = ()
    expires_at: datetime | None = None
    exit_votes: int = 0
    ranked: bool = False

    @property
    def exit_opens_at(self) -> datetime | None:
        if self.expires_at and self.required_contributions == 3:
            return self.expires_at - timedelta(seconds=45)
        return None


@dataclass(frozen=True)
class ChaseResult:
    status: ChaseStatus
    event_id: str
    starter_user_id: int | None = None
    interceptor_user_id: int | None = None
    starter_reward: Reward | None = None
    interceptor_reward: Reward | None = None
    starter_name: str | None = None
    interceptor_name: str | None = None
    hold_seconds: int = 0
    leader_user_id: int | None = None
    leader_name: str | None = None
    turn: int = 0
    deadline: datetime | None = None
    rewards: tuple[DropReward, ...] = ()
    chat_id: int | None = None
    message_id: int | None = None


@dataclass(frozen=True)
class NpcResult:
    status: NpcStatus
    event_id: str
    recipe_id: str
    reward: DropReward | None = None
    required_agents: tuple[AgentCost, ...] = ()
    required_items: tuple[ItemCost, ...] = ()


@dataclass(frozen=True)
class ContactExchangeResult:
    status: NpcStatus
    operation_id: str
    recipe_id: str
    reward: DropReward | None = None
    required_agents: tuple[AgentCost, ...] = ()
    required_items: tuple[ItemCost, ...] = ()


@dataclass(frozen=True)
class ExchangeResult:
    status: EconomyStatus
    event_id: str
    recipe_id: str
    reward: Reward | None = None
    required: tuple[AgentCost, ...] = ()


@dataclass(frozen=True)
class PrestigeResult:
    status: EconomyStatus
    reputation: int
    required: tuple[AgentCost, ...] = ()


@dataclass(frozen=True)
class AgencyResult:
    status: AgencyStatus
    agency_level: int
    required_reputation: int
    required_agents: tuple[AgentCost, ...] = ()


@dataclass(frozen=True)
class AgentHolding:
    agent_type: str
    amount: int


@dataclass(frozen=True)
class ItemHolding:
    item_type: str
    amount: int
    exchangeable_amount: int = 0
    uses_remaining: int | None = None
    max_uses: int = 0
    effect: str = ""


@dataclass(frozen=True)
class EquippedItem:
    slot: int
    item_type: str
    uses_remaining: int = 0
    max_uses: int = 0


@dataclass(frozen=True)
class Inventory:
    items: tuple[ItemHolding, ...] = ()
    equipped: tuple[EquippedItem, ...] = ()
    slot_count: int = 0


@dataclass(frozen=True)
class EquipmentResult:
    status: EquipmentStatus
    item_type: str | None = None
    slot: int | None = None


@dataclass(frozen=True)
class Profile:
    user_id: int
    username: str | None
    display_name: str | None
    reputation: int
    agency_level: int
    total_agents: int


@dataclass(frozen=True)
class LeaderboardEntry:
    rank: int
    user_id: int
    display_name: str
    total_agents: int
    rare_agents: int
    reputation: int
    agency_level: int


@dataclass(frozen=True)
class ChatStatus:
    chat_id: int
    enabled: bool
    activity_score: float
    next_event_at: datetime | None
    active_event_id: str | None
    active_event_expires_at: datetime | None
    activity_profile: str = "balanced"
    story_arc: str | None = None
    story_stage: int = 0
    story_summary: str | None = None
    active_event_type: str | None = None


@dataclass(frozen=True)
class DashboardSnapshot:
    profile: Profile
    agents: tuple[AgentHolding, ...]
    inventory: Inventory
    achievements: dict
    leaderboard: tuple[LeaderboardEntry, ...]
    chat_status: ChatStatus | None
    slots: dict
    reserved_agents: list[dict]
    season: dict | None = None


@dataclass(frozen=True)
class ChatMembership:
    """An enabled allowlisted chat the user has been seen in."""

    chat_id: int
    title: str | None
    last_seen_at: datetime


@dataclass(frozen=True)
class AdminResult:
    ok: bool
    message: str
    event: SpawnEvent | None = None
    message_id_to_close: int | None = None
