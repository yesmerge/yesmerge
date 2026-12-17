-- The entry of a judge's ranked list that the human chose. One row per judge holds the
-- human's choice, written by `yesmerge challenge close` or `yesmerge challenge choice`. `rank` is
-- the rank of the chosen entry, or NULL when the human chose no entry, such as a design of their
-- own. The foreign key on the judge and the rank refuses a rank that the judge's list does not
-- hold, and SQLite skips the key when `rank` is NULL.
CREATE TABLE ranked_choices (
    judge_id INTEGER PRIMARY KEY REFERENCES challenges (id),
    rank INTEGER CHECK (rank >= 1),
    chosen_at TEXT NOT NULL,
    FOREIGN KEY (judge_id, rank) REFERENCES ranked_entries (judge_id, rank)
) STRICT;
