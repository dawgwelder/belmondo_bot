-- NULL means ready immediately. Keep the due prefix in the delivery order.
CREATE INDEX chase_unseen_due_idx
    ON chase_rounds(COALESCE(next_attempt_at, ''), event_id)
    WHERE notified_at IS NULL;
DROP INDEX IF EXISTS chase_rounds_pending_idx;
