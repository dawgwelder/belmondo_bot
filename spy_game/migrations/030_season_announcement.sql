-- The launch note is sent once. The existing message_id always identifies
-- the interactive card, which Telegram edits as the chapter progresses.
ALTER TABLE season_posts ADD COLUMN announcement_id INTEGER;
