-- Installation alone never closes S1. An operator drains outstanding games
-- and freezes S1 in a separate transaction before S2 can accept scores.
CREATE TABLE spy_seasons (
    id INTEGER PRIMARY KEY CHECK(id = 2),
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    frozen_at TEXT,
    closed_at TEXT,
    rules_version INTEGER NOT NULL DEFAULT 1,
    CHECK(start_at < end_at)
);

-- Historical rows intentionally have no foreign key to the mutable profile.
CREATE TABLE season_standings (
    season_id INTEGER NOT NULL CHECK(season_id IN (1, 2)),
    user_id INTEGER NOT NULL,
    rank INTEGER NOT NULL CHECK(rank > 0),
    public_name TEXT NOT NULL,
    agency_level INTEGER,
    reputation INTEGER,
    rare_agents INTEGER,
    total_agents INTEGER,
    score INTEGER,
    PRIMARY KEY (season_id, user_id)
);
CREATE UNIQUE INDEX season_one_place ON season_standings(rank) WHERE season_id=1;
CREATE TRIGGER season_standings_fixed BEFORE UPDATE ON season_standings
BEGIN
    SELECT RAISE(ABORT, 'frozen standings');
END;
CREATE TRIGGER season_standings_kept BEFORE DELETE ON season_standings
BEGIN
    SELECT RAISE(ABORT, 'frozen standings');
END;

CREATE TABLE season_scores (
    id INTEGER PRIMARY KEY,
    season_id INTEGER NOT NULL REFERENCES spy_seasons(id),
    user_id INTEGER NOT NULL,
    week INTEGER NOT NULL CHECK(week BETWEEN 1 AND 6),
    lane TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('event','case')),
    source_id TEXT NOT NULL,
    points INTEGER NOT NULL CHECK(points BETWEEN 0 AND 5),
    delta INTEGER NOT NULL CHECK(delta BETWEEN 0 AND points),
    reason TEXT NOT NULL CHECK(reason IN ('earned','limit','incorrect')),
    created_at TEXT NOT NULL,
    UNIQUE(season_id, user_id, source_kind, source_id)
);
CREATE INDEX season_user_week ON season_scores(user_id,week,lane);

ALTER TABLE game_events ADD COLUMN season_id INTEGER;
ALTER TABLE game_events ADD COLUMN season_week INTEGER;
ALTER TABLE game_events ADD COLUMN entry_deadline TEXT;
ALTER TABLE game_events ADD COLUMN published_at TEXT;
ALTER TABLE death_mission_runs ADD COLUMN preview_seen INTEGER NOT NULL DEFAULT 0;
CREATE INDEX published_kind ON game_events(chat_id,event_type,published_at)
    WHERE published_at IS NOT NULL;

-- Keep the newer mechanics after the competition. A NULL week is unranked.
-- Use Moscow calendar dates, avoiding UTC conversion and fractional-day rounding.
CREATE TRIGGER season_stamp AFTER INSERT ON game_events
BEGIN
    UPDATE game_events SET entry_deadline=NEW.expires_at WHERE id=NEW.id;
    UPDATE game_events SET season_id=2, season_week=(
        SELECT CASE WHEN NEW.created_at < end_at THEN
            1 + CAST((julianday(substr(NEW.created_at,1,10)) -
                      julianday(substr(start_at,1,10))) / 7 AS INTEGER) END
        FROM spy_seasons
    ) WHERE id=NEW.id AND EXISTS(
        SELECT 1 FROM spy_seasons WHERE frozen_at IS NOT NULL AND NEW.created_at>=start_at
    );
END;

-- Enqueue once per affected event, including results that preceded attach.
CREATE TABLE season_pending (event_id TEXT PRIMARY KEY);
CREATE TRIGGER season_history AFTER INSERT ON event_history
WHEN NEW.user_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM game_events WHERE id=NEW.event_id AND season_week IS NOT NULL
    AND message_id IS NOT NULL
)
BEGIN
    INSERT OR IGNORE INTO season_pending VALUES(NEW.event_id);
END;
CREATE TRIGGER season_attached AFTER UPDATE OF message_id ON game_events
WHEN NEW.message_id IS NOT NULL AND OLD.message_id IS NULL AND NEW.season_week IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO season_pending VALUES(NEW.id);
END;

CREATE TABLE season_posts (
    chat_id INTEGER NOT NULL,
    week INTEGER NOT NULL CHECK(week BETWEEN 1 AND 7),
    message_id INTEGER,
    published_text TEXT,
    sending INTEGER NOT NULL DEFAULT 0 CHECK(sending IN (0,1)),
    next_attempt_at TEXT NOT NULL,
    PRIMARY KEY(chat_id, week)
);
