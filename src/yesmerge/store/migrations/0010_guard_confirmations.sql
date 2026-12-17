-- The warnings of the guard and the session's confirmation of each, section 3.4 of the warn-first guard
-- spec. A row is written unconfirmed with its warning, gains a reason when the session confirms it,
-- and is used by the one repeat of the call that it lets run.
CREATE TABLE guard_confirmations (
    id INTEGER PRIMARY KEY,
    code TEXT NOT NULL,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    session_id TEXT NOT NULL,
    rules TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    excerpt TEXT NOT NULL,
    warned_at TEXT NOT NULL,
    reason TEXT,
    confirmed_at TEXT,
    used_at TEXT,
    CHECK ((reason IS NULL) = (confirmed_at IS NULL)),
    CHECK (used_at IS NULL OR confirmed_at IS NOT NULL)
) STRICT;

CREATE INDEX guard_confirmations_code ON guard_confirmations (code, warned_at);
CREATE INDEX guard_confirmations_call ON guard_confirmations (session_id, fingerprint, warned_at);
