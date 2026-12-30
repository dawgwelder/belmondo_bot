"""Atomic ownership, escrow and replayable actions for both Death modes."""

from __future__ import annotations

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from time_utils import moscow_iso as iso, moscow_now

from . import death_mission as engine
from .death_mission_rewards import bonus_options, bonus_spec, payout, returned_stake
from .models import Reward
from .persistence.economy import EconomyRepository
from .season_reset import economy_start
from .settings import AGENT_TYPES


TERMINAL = {
    "won",
    "lost",
    "extracted",
    "timed_out",
    "cancelled_refunded",
    "expired",
    "lost_race",
}


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class DeathMissionRun:
    payload: dict
    launch_token: str | None = None
    run_id: str | None = None

    @property
    def status(self):
        return self.payload["status"]


class DeathMissionRepository:
    def __init__(self, economy: EconomyRepository) -> None:
        self.economy = economy

    @staticmethod
    def row(connection, *, token_hash=None, run_id=None):
        return connection.execute(
            "SELECT r.*, e.chat_id, e.message_id, e.season_id, e.status AS event_status, "
            "e.expires_at AS event_expires_at FROM death_mission_runs r "
            "JOIN game_events e ON e.id = r.event_id WHERE " + ("r.token_hash = ?" if token_hash else "r.id = ?"),
            (token_hash or run_id,),
        ).fetchone()

    def stake(self, connection, user_id):
        return {a.agent_type: a.amount for a in self.economy.get_agents(connection, user_id)}

    def reserved_agents(self, connection, user_id):
        rows = connection.execute(
            "SELECT s.agent_type, SUM(s.amount) FROM death_mission_stakes s "
            "JOIN death_mission_runs r ON r.id=s.run_id "
            "WHERE r.user_id=? AND r.status='in_run' GROUP BY s.agent_type",
            (user_id,),
        )
        return self.bundle(dict(rows))

    def available(self, connection, row):
        settings = self.economy.settings
        chat = connection.execute("SELECT enabled FROM chat_state WHERE chat_id=?", (row["chat_id"],)).fetchone()
        return settings.enabled and settings.chat_is_allowed(row["chat_id"]) and bool(chat and chat["enabled"])

    @staticmethod
    def tactics(connection, user_id):
        counts = dict(
            connection.execute(
                """SELECT a.achievement, COUNT(*) FROM death_mission_achievements a
                   JOIN death_mission_runs r ON r.id=a.run_id
                   JOIN game_events e ON e.id=r.event_id
                   WHERE a.user_id=? AND (? IS NULL OR e.season_id=2)
                   GROUP BY a.achievement""",
                (user_id, economy_start(connection)),
            ).fetchall()
        )
        unlocked = ["balanced"]
        if counts.get("checkpoint", 0) >= 3:
            unlocked.append("stealth")
        if counts.get("raid", 0):
            unlocked.append("assault")
        return unlocked, counts

    def view(self, connection, row, error=None):
        if row is None:
            return DeathMissionRun({"game_type": "death_operation", "status": "not_found"})
        unlocked, progress = self.tactics(connection, row["user_id"])
        state = json.loads(row["state_json"])
        stake = json.loads(row["stake_json"])
        rules = json.loads(row["rules_json"])
        ruleset = engine.rules(rules.get("version", engine.VERSION))
        payload = {
            "game_type": "death_operation",
            "status": row["status"],
            "revision": row["revision"],
            "mode": row["mode"],
            "tactic": row["tactic"],
            "bonus": row["bonus"],
            "expires_at": row["expires_at"],
            "stake": self.bundle(stake),
            "extraction": self.bundle({k: v // 2 for k, v in stake.items() if v // 2}),
            "victory": self.bundle(
                returned_stake(
                    stake,
                    "won",
                    rules["multiplier"],
                    ratio=ruleset.mission_return if row["mode"] != "all_in" or row["status"] == "preview" else None,
                )
            ),
            "specialists": [
                dict(id=key, **info)
                for key, info in engine.SPECIALISTS.items()
                if ruleset.specialists and stake.get(key)
            ],
            "rules": rules,
            "bonuses": bonus_options(ruleset.version, stake),
            "mission": engine.public_state(state),
            "result": json.loads(row["result_json"]),
            "tactics": [
                dict(
                    id=k,
                    name=t.name,
                    hp=t.hp,
                    intel=t.intel,
                    risk_modifier=t.risk_modifier,
                    shield=t.shield,
                    locked=k not in unlocked,
                    unlock=t.unlock,
                )
                for k, t in ruleset.tactics.items()
            ],
            "progress": progress,
        }
        if error:
            payload["error"] = error
        return DeathMissionRun(payload, run_id=row["id"])

    @staticmethod
    def bundle(holdings):
        return [
            dict(
                id=k,
                name=AGENT_TYPES[k].display_name,
                emoji=AGENT_TYPES[k].emoji,
                amount=v,
            )
            for k, v in sorted(holdings.items())
            if v > 0
        ]

    def start(
        self,
        connection,
        *,
        chat_id,
        message_id,
        user_id,
        username,
        display_name,
        token_hash,
        now,
        text_event_id=None,
    ):
        event = connection.execute(
            "SELECT * FROM game_events WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        ).fetchone()
        if (
            not event
            or event["event_type"] != "death_operation"
            or (text_event_id is not None and text_event_id != event["id"])
        ):
            return self.view(connection, None)
        if not self.available(connection, event):
            return DeathMissionRun({"game_type": "death_operation", "status": "disabled"})
        existing = connection.execute(
            "SELECT id FROM death_mission_runs WHERE event_id = ? AND user_id = ?",
            (event["id"], user_id),
        ).fetchone()
        if existing:
            row = self.refresh(connection, self.row(connection, run_id=existing["id"]), now)
            if token_hash is not None:
                connection.execute(
                    "UPDATE death_mission_runs SET token_hash = ? WHERE id = ?",
                    (token_hash, row["id"]),
                )
            return self.view(connection, row)
        if (
            event["status"] != "active"
            or event["expires_at"] <= iso(now)
            or json.loads(event["payload_json"]).get("config_id") != "death_choice_v1"
        ):
            return DeathMissionRun({"game_type": "death_operation", "status": "expired"})
        owner = connection.execute(
            "SELECT 1 FROM death_mission_runs WHERE event_id = ? AND committed_at IS NOT NULL",
            (event["id"],),
        ).fetchone()
        if owner:
            return DeathMissionRun({"game_type": "death_operation", "status": "lost_race"})
        self.economy.ensure_user(connection, user_id, username, display_name, iso(now))
        settings = self.economy.settings
        rules = dict(
            version=engine.DEFAULT_VERSION,
            all_in_percent=settings.death_operation_success_percent,
            multiplier=settings.death_operation_reward_multiplier,
            seconds=settings.death_mission_seconds,
            tier3=list(settings.death_operation_bonus_pool),
            tier4=list(settings.death_mission_tier4_pool),
            confirm_seconds=settings.death_operation_confirmation_seconds,
            mission_return=list(
                engine.rules(engine.DEFAULT_VERSION).mission_return or (settings.death_operation_reward_multiplier, 1)
            ),
        )
        run_id = secrets.token_hex(12)
        connection.execute(
            "INSERT INTO death_mission_runs(id,event_id,user_id,token_hash,status,stake_json,"
            "rules_json,expires_at) VALUES(?,?,?,?,'preview',?,?,?)",
            (
                run_id,
                event["id"],
                user_id,
                # Text-only runs have no launch token until the first HTML5 launch.
                token_hash or secrets.token_hex(32),
                dump(self.stake(connection, user_id)),
                dump(rules),
                event["expires_at"],
            ),
        )
        return self.view(connection, self.row(connection, run_id=run_id))

    def refresh(self, connection, row, now):
        if row is None or row["status"] in TERMINAL:
            return row
        if not self.available(connection, row):
            if row["status"] == "in_run":
                self.settle(connection, row, "cancelled_refunded", now)
            else:
                connection.execute(
                    "UPDATE death_mission_runs SET status='expired', revision=revision+1 WHERE id=?", (row["id"],)
                )
            return self.row(connection, run_id=row["id"])
        if row["status"] == "in_run":
            try:
                if row["mode"] == "mission":
                    engine.validate(json.loads(row["state_json"]))
            except (ValueError, TypeError, KeyError, IndexError):
                self.settle(connection, row, "cancelled_refunded", now)
                return self.row(connection, run_id=row["id"])
            if row["event_status"] != "active":
                self.settle(connection, row, "cancelled_refunded", now)
            elif row["expires_at"] <= iso(now):
                self.settle(connection, row, "timed_out", now)
        elif row["event_status"] != "active" or row["expires_at"] <= iso(now):
            status = "expired" if row["expires_at"] <= iso(now) else "lost_race"
            connection.execute(
                "UPDATE death_mission_runs SET status=?, revision=revision+1 WHERE id=?",
                (status, row["id"]),
            )
        return self.row(connection, run_id=row["id"])

    def get(self, connection, token_hash, now):
        return self.view(
            connection,
            self.refresh(connection, self.row(connection, token_hash=token_hash), now),
        )

    def mutate(self, connection, *, token_hash, action, revision, operation_id, choice, now):
        row = self.row(connection, token_hash=token_hash)
        if row is None:
            return self.view(connection, None)
        if row["season_id"] != 2 and economy_start(connection):
            # A cached arm/commit response may predate the final S1 status.
            return self.view(connection, row, "ALREADY_FINISHED")
        if not self.available(connection, row):
            return self.view(connection, self.refresh(connection, row, now), "DISABLED")
        request_hash = hashlib.sha256(dump([action, revision, choice]).encode()).hexdigest()
        previous = connection.execute(
            "SELECT * FROM death_mission_actions WHERE run_id=? AND operation_id=?",
            (row["id"], operation_id),
        ).fetchone()
        if previous:
            if previous["request_hash"] != request_hash:
                return self.view(connection, row, "IDEMPOTENCY_CONFLICT")
            return DeathMissionRun(json.loads(previous["response_json"]), run_id=row["id"])
        row = self.refresh(connection, row, now)
        error = None
        if row["status"] in TERMINAL:
            error = "ALREADY_FINISHED"
        elif row["revision"] != revision:
            error = "STALE_REVISION"
        else:
            error = self.apply(connection, row, action, choice, now)
        result = self.view(connection, self.row(connection, run_id=row["id"]), error)
        connection.execute(
            "INSERT INTO death_mission_actions VALUES(?,?,?,?,?)",
            (row["id"], operation_id, request_hash, dump(result.payload), iso(now)),
        )
        return result

    def apply(self, connection, row, action, choice, now):
        status = row["status"]
        if action == "arm" and status in {"preview", "armed"}:
            if choice.get("mode") not in {"all_in", "mission"}:
                return "INVALID_ACTION"
            tactic = choice.get("tactic", "balanced")
            version = json.loads(row["rules_json"]).get("version", engine.VERSION)
            default_bonus = (
                "none" if choice["mode"] == "mission" and engine.rules(version).bonus_min_agents else "tier3"
            )
            bonus = choice.get("bonus", default_bonus)
            if tactic not in self.tactics(connection, row["user_id"])[0]:
                return "INVALID_ACTION"
            stake = self.stake(connection, row["user_id"])
            if not stake:
                return "INSUFFICIENT_AGENTS"
            if stake != json.loads(row["stake_json"]):
                connection.execute(
                    "UPDATE death_mission_runs SET status='preview', stake_json=?, revision=revision+1 WHERE id=?",
                    (dump(stake), row["id"]),
                )
                return "STALE_STAKE"
            try:
                bonus_spec(json.loads(row["rules_json"]), stake, choice["mode"], bonus)
            except ValueError:
                return "INVALID_ACTION"
            connection.execute(
                "UPDATE death_mission_runs SET status='armed', mode=?, tactic=?, bonus=?, armed_at=?, "
                "revision=revision+1 WHERE id=?",
                (choice["mode"], tactic, bonus, iso(now), row["id"]),
            )
            return None
        if action == "back" and status == "armed":
            connection.execute(
                "UPDATE death_mission_runs SET status='preview', armed_at=NULL, " "revision=revision+1 WHERE id=?",
                (row["id"],),
            )
            return None
        if action == "commit" and status == "armed":
            return self.commit(connection, row, now)
        if status != "in_run":
            return "INVALID_ACTION"
        state = json.loads(row["state_json"])
        if action == "extract":
            if not state["checkpoint"]:
                return "EXTRACTION_LOCKED"
            self.settle(connection, row, "extracted", now)
            return None
        if action == "abandon":
            self.settle(connection, row, "lost", now)
            return None
        if action != "action" or not isinstance(choice.get("id"), str):
            return "INVALID_ACTION"
        try:
            state, _events = engine.advance(state, choice["id"], row["seed"])
        except ValueError:
            return "INVALID_ACTION"
        connection.execute(
            "UPDATE death_mission_runs SET state_json=?, revision=revision+1 WHERE id=?",
            (dump(state), row["id"]),
        )
        if state["outcome"]:
            self.settle(
                connection,
                self.row(connection, run_id=row["id"]),
                state["outcome"],
                now,
            )
        return None

    def commit(self, connection, row, now):
        rules = json.loads(row["rules_json"])
        if datetime.fromisoformat(row["armed_at"]) + timedelta(seconds=rules["confirm_seconds"]) <= now:
            connection.execute(
                "UPDATE death_mission_runs SET status='preview', revision=revision+1 WHERE id=?",
                (row["id"],),
            )
            return "CONFIRMATION_EXPIRED"
        if connection.execute(
            "SELECT 1 FROM death_mission_runs WHERE user_id=? AND status='in_run'",
            (row["user_id"],),
        ).fetchone():
            return "RUN_IN_PROGRESS"
        if connection.execute(
            "SELECT 1 FROM death_mission_runs WHERE event_id=? AND committed_at IS NOT NULL",
            (row["event_id"],),
        ).fetchone():
            return "LOST_RACE"
        stake = self.stake(connection, row["user_id"])
        if not stake or stake != json.loads(row["stake_json"]):
            connection.execute(
                "UPDATE death_mission_runs SET status='preview', stake_json=?, " "revision=revision+1 WHERE id=?",
                (dump(stake), row["id"]),
            )
            return "STALE_STAKE"
        seed = secrets.token_hex(32)
        version = rules.get("version", engine.VERSION)
        state = engine.initial(seed, row["tactic"], version, specialists=stake) if row["mode"] == "mission" else {}
        expires = iso(now + timedelta(seconds=rules["seconds"]))
        connection.execute(
            "UPDATE death_mission_runs SET status='in_run', seed=?, state_json=?, committed_at=?, "
            "expires_at=?, revision=revision+1 WHERE id=?",
            (seed, dump(state), iso(now), expires, row["id"]),
        )
        connection.execute(
            "UPDATE game_events SET expires_at=? WHERE id=? AND status='active'",
            (expires, row["event_id"]),
        )
        for agent_type, amount in stake.items():
            connection.execute(
                "UPDATE user_agents SET amount=amount-? WHERE user_id=? AND agent_type=?",
                (amount, row["user_id"], agent_type),
            )
            connection.execute(
                "INSERT INTO death_mission_stakes VALUES(?,?,?)",
                (row["id"], agent_type, amount),
            )
        connection.execute(
            "INSERT INTO death_mission_ledger VALUES(?,'reserve',?,?)",
            (row["id"], dump(stake), iso(now)),
        )
        connection.execute(
            "UPDATE death_mission_runs SET status='lost_race', revision=revision+1 "
            "WHERE event_id=? AND id!=? AND status IN ('preview','armed')",
            (row["event_id"], row["id"]),
        )
        connection.execute(
            "INSERT INTO event_participants(event_id,user_id,status,payload_json,created_at,updated_at) "
            "VALUES(?,?,'pending','{}',?,?) ON CONFLICT(event_id,user_id) DO UPDATE SET status='pending'",
            (row["event_id"], row["user_id"], iso(now), iso(now)),
        )
        if row["mode"] == "all_in":
            outcome = "won" if engine.roll(seed, "all_in", version=version) < rules["all_in_percent"] else "lost"
            self.settle(connection, self.row(connection, run_id=row["id"]), outcome, now)
        return None

    def settle(self, connection, row, outcome, now):
        if row["status"] != "in_run":
            return
        rules = json.loads(row["rules_json"])
        state = {} if outcome == "cancelled_refunded" else json.loads(row["state_json"])
        stake = dict(
            connection.execute(
                "SELECT agent_type,amount FROM death_mission_stakes WHERE run_id=?",
                (row["id"],),
            ).fetchall()
        )
        returned, bonus = payout(
            stake,
            outcome,
            rules,
            row["mode"],
            row["bonus"],
            row["seed"],
            checkpoint=state.get("checkpoint", False),
        )
        for bundle in (returned, bonus):
            for agent, amount in bundle.items():
                self.economy.add_reward(connection, row["user_id"], Reward(agent, amount))
        if row["mode"] == "mission" and outcome != "cancelled_refunded":
            achievements = []
            if state.get("node", 0) >= 3:
                achievements.append("checkpoint")
                if state.get("survived_raid"):
                    achievements.append("raid")
            if outcome == "won":
                achievements.append("won")
            for achievement in achievements:
                connection.execute(
                    "INSERT INTO death_mission_achievements VALUES(?,?,?)",
                    (row["user_id"], row["id"], achievement),
                )
        result = dict(outcome=outcome, returned=self.bundle(returned), bonus=self.bundle(bonus))
        if row["mode"] == "all_in" and outcome in {"won", "lost"}:
            # All-in originally wins on low values. Reflect the SAME saved
            # draw so both modes present high values as success on a 1..100 scale.
            result["check"] = dict(
                kind="all_in",
                label="All-in",
                risk=100 - rules["all_in_percent"],
                roll=100 - engine.roll(row["seed"], "all_in", version=rules.get("version", engine.VERSION)),
                failed=outcome == "lost",
            )
        if state:
            state.update(outcome=outcome, phase="done")
        connection.execute(
            "UPDATE death_mission_runs SET status=?, result_json=?, state_json=?, "
            "completed_at=?, revision=revision+1 WHERE id=?",
            (outcome, dump(result), dump(state), iso(now), row["id"]),
        )
        connection.execute(
            "INSERT INTO death_mission_ledger VALUES(?,'settle',?,?)",
            (row["id"], dump(result), iso(now)),
        )
        connection.execute(
            "UPDATE game_events SET status='resolved', winner_user_id=?, resolved_at=? WHERE id=?",
            (row["user_id"], iso(now), row["event_id"]),
        )
        connection.execute(
            "UPDATE event_participants SET status='resolved', payload_json=?, updated_at=? "
            "WHERE event_id=? AND user_id=?",
            (dump(result), iso(now), row["event_id"], row["user_id"]),
        )
        metadata = dict(mode=row["mode"], rules=rules, stake=stake, result=result)
        connection.execute(
            "INSERT INTO event_history(idempotency_key,event_id,chat_id,user_id,event_type,outcome,metadata_json,created_at) "
            "VALUES(?,?,?,?,'death_operation',?,?,?)",
            (
                f"death-operation:{row['event_id']}",
                row["event_id"],
                row["chat_id"],
                row["user_id"],
                outcome,
                dump(metadata),
                iso(now),
            ),
        )
        connection.execute("INSERT INTO death_mission_outbox(run_id) VALUES(?)", (row["id"],))

    def finish_event(self, connection, event_id, now, *, refund=False):
        found = connection.execute(
            "SELECT id FROM death_mission_runs WHERE event_id=? AND status='in_run'",
            (event_id,),
        ).fetchone()
        if not found:
            return False
        row = self.row(connection, run_id=found["id"])
        if not refund:
            row = self.refresh(connection, row, now)
        if row["status"] == "in_run":
            self.settle(connection, row, "cancelled_refunded" if refund else "timed_out", now)
        return True

    def reconcile(self, connection, now):
        rows = connection.execute("SELECT id FROM death_mission_runs WHERE status='in_run'").fetchall()
        for row in rows:
            self.refresh(connection, self.row(connection, run_id=row["id"]), now)

    def pending_results(self, connection, now=None):
        now = now or moscow_now()
        rows = connection.execute(
            "SELECT r.id, r.user_id, e.chat_id, e.message_id, u.username "
            "FROM death_mission_outbox o JOIN death_mission_runs r ON r.id=o.run_id "
            "JOIN game_events e ON e.id=r.event_id JOIN users u ON u.user_id=r.user_id "
            "WHERE o.delivered_at IS NULL AND o.unavailable_at IS NULL "
            "AND e.message_id IS NOT NULL AND (o.next_attempt_at IS NULL OR o.next_attempt_at <= ?) "
            "ORDER BY o.attempts, o.run_id LIMIT 20",
            (iso(now),),
        ).fetchall()
        return [
            dict(
                run_id=r["id"],
                chat_id=r["chat_id"],
                message_id=r["message_id"],
                username=r["username"],
                payload=self.view(connection, self.row(connection, run_id=r["id"])).payload,
            )
            for r in rows
        ]
