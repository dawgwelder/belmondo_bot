-- Scheduling S2 must leave S1 playable until the announced drain.
CREATE TABLE spy_season_transition (
    id INTEGER PRIMARY KEY CHECK(id=2),
    db_path TEXT NOT NULL,
    drain_at TEXT NOT NULL,
    freeze_at TEXT NOT NULL,
    start_at TEXT NOT NULL,
    backup_dir TEXT NOT NULL,
    backup_path TEXT,
    first_seen_at TEXT,
    CHECK(drain_at < freeze_at AND freeze_at < start_at)
);
