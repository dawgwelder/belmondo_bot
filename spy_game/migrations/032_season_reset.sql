-- Scheduling alone (including a plan created before this migration) never opts in.
ALTER TABLE spy_season_transition ADD COLUMN reset_economy INTEGER NOT NULL
    DEFAULT 0 CHECK(reset_economy IN (0,1));
ALTER TABLE spy_seasons ADD COLUMN economy_reset_at TEXT;
