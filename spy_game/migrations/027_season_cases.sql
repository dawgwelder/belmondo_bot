-- Second Channel (season 2). A personal file is shared by all of the player's
-- chats. Keep the assigned content so a restart or text revision cannot change
-- the solution or the explanation for an existing file.
CREATE TABLE season_cases (
    week INTEGER NOT NULL CHECK(week BETWEEN 1 AND 6),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    variant INTEGER NOT NULL CHECK(variant BETWEEN 1 AND 3),
    content_version INTEGER NOT NULL,
    puzzle_json TEXT NOT NULL CHECK(json_valid(puzzle_json)),
    unlocked_at TEXT,
    answer TEXT,
    correct INTEGER CHECK(correct IN (0, 1)),
    answered_at TEXT,
    answered_chat_id INTEGER REFERENCES chat_state(chat_id),
    PRIMARY KEY (week, user_id),
    CHECK (
        (answer IS NULL AND correct IS NULL AND answered_at IS NULL AND answered_chat_id IS NULL)
        OR
        (answer IS NOT NULL AND correct IS NOT NULL AND answered_at IS NOT NULL
         AND answered_chat_id IS NOT NULL AND unlocked_at IS NOT NULL)
    )
);
CREATE INDEX season_case_completed ON season_cases(week, answered_chat_id);

CREATE TABLE season_case_roles (
    week INTEGER NOT NULL CHECK(week BETWEEN 1 AND 6),
    chat_id INTEGER NOT NULL REFERENCES chat_state(chat_id),
    role TEXT NOT NULL CHECK(role IN ('signal', 'noise')),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    joined_at TEXT NOT NULL,
    PRIMARY KEY (week, chat_id, role),
    UNIQUE (week, chat_id, user_id)
);

CREATE TABLE season_case_votes (
    chat_id INTEGER NOT NULL REFERENCES chat_state(chat_id),
    user_id INTEGER NOT NULL REFERENCES users(user_id),
    choice TEXT NOT NULL CHECK(choice IN ('rescue', 'listen')),
    voted_at TEXT NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);
