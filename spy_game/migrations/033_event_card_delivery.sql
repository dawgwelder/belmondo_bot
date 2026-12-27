-- Keep pending sends and closures while extending the kind constraint.
DROP TRIGGER spy_event_delivery_closed;
ALTER TABLE event_delivery RENAME TO old_event_delivery;
CREATE TABLE event_delivery (
    event_id TEXT PRIMARY KEY REFERENCES game_events(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('publish', 'close', 'result', 'progress')),
    next_attempt_at TEXT NOT NULL,
    payload_json TEXT
);
INSERT INTO event_delivery SELECT * FROM old_event_delivery;
DROP TABLE old_event_delivery;
CREATE INDEX event_delivery_due_idx ON event_delivery(kind, next_attempt_at);

-- Queue the final edit in the settlement transaction, even if the bot stops
-- before the callback can format the result. Chases and committed missions
-- already persist their own notifications.
CREATE TRIGGER spy_event_delivery_closed
AFTER UPDATE OF status, message_id ON game_events
WHEN NEW.status != 'active' AND (
    OLD.status = 'active' OR (OLD.message_id IS NULL AND NEW.message_id IS NOT NULL)
)
BEGIN
    DELETE FROM event_delivery WHERE event_id = NEW.id;
    INSERT INTO event_delivery(event_id, kind, next_attempt_at)
    SELECT NEW.id, CASE WHEN NEW.status='resolved' THEN 'result' ELSE 'close' END,
           COALESCE(NEW.resolved_at, NEW.expires_at)
    WHERE NEW.message_id IS NOT NULL AND (
        NEW.status IN ('expired', 'cancelled') OR (
            NEW.event_type != 'chase' AND NOT EXISTS (
                SELECT 1 FROM death_mission_runs
                WHERE event_id=NEW.id AND committed_at IS NOT NULL
            )
        )
    );
END;

ALTER TABLE spy_duels ADD COLUMN card_due_at TEXT;
CREATE INDEX spy_duel_card_due ON spy_duels(card_due_at)
    WHERE card_due_at IS NOT NULL AND message_id IS NOT NULL;
