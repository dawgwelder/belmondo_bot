ALTER TABLE chat_state ADD COLUMN publication_retry_at TEXT;

CREATE TABLE event_delivery (
    event_id TEXT PRIMARY KEY REFERENCES game_events(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('publish', 'close')),
    next_attempt_at TEXT NOT NULL,
    payload_json TEXT
);
CREATE INDEX event_delivery_due_idx ON event_delivery(kind, next_attempt_at);

-- A personal attempt only updates its run. Close the shared keyboard when
-- the event itself ends. Resolved missions and chases own their result edits.
CREATE TRIGGER spy_event_delivery_closed
AFTER UPDATE OF status ON game_events
WHEN OLD.status = 'active' AND NEW.status != 'active'
BEGIN
    DELETE FROM event_delivery WHERE event_id = NEW.id;
    INSERT INTO event_delivery(event_id, kind, next_attempt_at)
    SELECT NEW.id, 'close', COALESCE(NEW.resolved_at, NEW.expires_at)
    WHERE NEW.status IN ('expired', 'cancelled') AND NEW.message_id IS NOT NULL;
END;
