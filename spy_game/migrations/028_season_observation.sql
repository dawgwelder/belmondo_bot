-- One opening snapshot per Moscow date during S2, including dates on
-- which nobody matches. No names, chat membership or inventory copies.
CREATE TABLE season_observation_days (
    day TEXT PRIMARY KEY,
    sampled_at TEXT NOT NULL
);

CREATE TABLE season_observation_profiles (
    day TEXT NOT NULL REFERENCES season_observation_days(day),
    user_id INTEGER NOT NULL,
    agency_level INTEGER NOT NULL,
    PRIMARY KEY(day, user_id)
);
