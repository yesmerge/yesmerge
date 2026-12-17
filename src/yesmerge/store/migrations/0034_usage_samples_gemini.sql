-- The readings of the Gemini subscription. One reading of `agy` gives a week of its own
-- to each group of models, such as "Gemini 4 Argon", so a Gemini sample names its group in the
-- column `model_group`. A row of another vendor and a failed row hold the empty group. A run of
-- `agy` that fails takes the kind `command_failed`. SQLite cannot change a CHECK in place, so this
-- migration rebuilds the table with the same ids, as migration 0029 did. No other table refers to
-- `usage_samples`.
CREATE TABLE usage_samples_copy AS SELECT * FROM usage_samples;
DROP TABLE usage_samples;

CREATE TABLE usage_samples (
    id INTEGER PRIMARY KEY,
    vendor TEXT NOT NULL CHECK (vendor IN ('claude', 'codex', 'gemini')),
    "at" TEXT NOT NULL,
    failed INTEGER NOT NULL CHECK (failed IN (0, 1)),
    kind TEXT CHECK (kind IN ('keychain', 'token_expired', 'rate_limited', 'network', 'invalid_answer', 'command_failed')),
    five_hour_percent REAL,
    five_hour_resets_at TEXT,
    seven_day_percent REAL,
    seven_day_resets_at TEXT,
    window_started_at TEXT,
    fable_percent REAL,
    model_group TEXT NOT NULL DEFAULT '',
    CHECK ((kind IS NULL) = (failed = 0)),
    CHECK (failed = 0 OR (
        five_hour_percent IS NULL AND five_hour_resets_at IS NULL AND seven_day_percent IS NULL
        AND seven_day_resets_at IS NULL AND window_started_at IS NULL AND fable_percent IS NULL
    )),
    CHECK (failed = 1 OR (
        seven_day_percent IS NOT NULL AND seven_day_resets_at IS NOT NULL AND window_started_at IS NOT NULL
    )),
    CHECK (vendor = 'claude' OR fable_percent IS NULL),
    CHECK (vendor <> 'codex' OR coalesce(kind, 'invalid_answer') = 'invalid_answer'),
    CHECK (vendor <> 'gemini' OR coalesce(kind, 'invalid_answer') IN ('invalid_answer', 'command_failed')),
    CHECK (vendor = 'gemini' OR coalesce(kind, '') <> 'command_failed'),
    CHECK ((model_group <> '') = (vendor = 'gemini' AND failed = 0)),
    UNIQUE (vendor, model_group, "at")
) STRICT;

INSERT INTO usage_samples (
    id, vendor, "at", failed, kind, five_hour_percent, five_hour_resets_at, seven_day_percent,
    seven_day_resets_at, window_started_at, fable_percent
)
SELECT
    id, vendor, "at", failed, kind, five_hour_percent, five_hour_resets_at, seven_day_percent,
    seven_day_resets_at, window_started_at, fable_percent
FROM usage_samples_copy;
DROP TABLE usage_samples_copy;
