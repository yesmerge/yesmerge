-- The tiers move from the four letters to `auto` and `human`, section 3.4 of the two-tiers spec.
-- SQLite cannot change a table's check in place, so the table and its index are rebuilt. No other
-- table points at `tier_changes`.
CREATE TABLE tier_changes_rebuilt (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    tier TEXT NOT NULL CHECK (tier IN ('auto', 'human')),
    cause TEXT NOT NULL,
    reason TEXT NOT NULL,
    at TEXT NOT NULL
) STRICT;

INSERT INTO tier_changes_rebuilt
SELECT id, work_item_id, CASE tier WHEN 'A' THEN 'auto' ELSE 'human' END, cause, reason, at FROM tier_changes;
DROP TABLE tier_changes;
ALTER TABLE tier_changes_rebuilt RENAME TO tier_changes;

CREATE UNIQUE INDEX tier_changes_one_per_moment ON tier_changes (work_item_id, tier, at);
