-- SQLite requires a table rebuild to extend the source_kind constraint.
ALTER TABLE season_scores RENAME TO season_scores_v1;
CREATE TABLE season_scores (
    id INTEGER PRIMARY KEY,
    season_id INTEGER NOT NULL REFERENCES spy_seasons(id),
    user_id INTEGER NOT NULL,
    week INTEGER NOT NULL CHECK(week BETWEEN 1 AND 6),
    lane TEXT NOT NULL,
    source_kind TEXT NOT NULL CHECK(source_kind IN ('event','case','economy','agency','contract')),
    source_id TEXT NOT NULL,
    points INTEGER NOT NULL CHECK(points BETWEEN 0 AND 5),
    delta INTEGER NOT NULL CHECK(delta BETWEEN 0 AND points),
    reason TEXT NOT NULL CHECK(reason IN ('earned','limit','incorrect')),
    created_at TEXT NOT NULL,
    UNIQUE(season_id, user_id, source_kind, source_id)
);
INSERT INTO season_scores SELECT * FROM season_scores_v1;
DROP TABLE season_scores_v1;
CREATE INDEX season_user_week ON season_scores(user_id,week,lane);

-- Only completed, charged operations insert into these journals. Event-based
-- exchanges go through season_pending instead, including late Telegram receipts.
CREATE TABLE season_development_pending (
    source_kind TEXT NOT NULL CHECK(source_kind IN ('economy','agency')),
    source_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    lane TEXT NOT NULL CHECK(lane IN ('exchange','growth')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (source_kind,source_id)
);
CREATE TRIGGER season_economy AFTER INSERT ON economy_history
WHEN NEW.source_event_id IS NULL AND (
    (NEW.action='prestige' AND NEW.recipe_id='reputation') OR
    (NEW.action='exchange' AND json_valid(NEW.metadata_json)
        AND json_extract(NEW.metadata_json,'$.source')='operational_center')
)
BEGIN
    INSERT INTO season_development_pending
    SELECT 'economy', NEW.id, NEW.user_id,
        CASE WHEN NEW.action='exchange' THEN 'exchange' ELSE 'growth' END, NEW.created_at
    FROM spy_seasons WHERE frozen_at IS NOT NULL AND closed_at IS NULL
        AND start_at<=NEW.created_at AND NEW.created_at<end_at;
END;
CREATE TRIGGER season_agency AFTER INSERT ON agency_history
BEGIN
    INSERT INTO season_development_pending
    SELECT 'agency', NEW.id, NEW.user_id, 'growth', NEW.created_at
    FROM spy_seasons WHERE frozen_at IS NOT NULL AND closed_at IS NULL
        AND start_at<=NEW.created_at AND NEW.created_at<end_at;
END;
