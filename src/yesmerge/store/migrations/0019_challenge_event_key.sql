-- The key of the event that an answer of the kind `pr` answers, when the event names no finding and
-- no checkpoint. At the signal `protected-change` the key is the fingerprint of the
-- protected texts that the challenger read, so that a later change to those texts is a new event.
ALTER TABLE challenges ADD COLUMN event_key TEXT;
