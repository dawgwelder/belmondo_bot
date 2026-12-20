ALTER TABLE death_mission_outbox ADD COLUMN unavailable_at TEXT;
CREATE INDEX death_mission_pending_delivery
ON death_mission_outbox(next_attempt_at)
WHERE delivered_at IS NULL AND unavailable_at IS NULL;
