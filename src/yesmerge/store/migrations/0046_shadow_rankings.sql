-- The shadow run of `yesmerge challenge designs --challenge` does the jobs of the inventor and of
-- the judge in one run, beside them, for the first cases that `SHADOW_CASES` counts. One row holds
-- one shadow run that answered: the judge's row of the same case, the shadow run's model, session
-- and tokens, its whole report, and the title and the kind of the first entry of its ranked list.
-- No command shows a row to the human, so the human rules on the judge's list without it. A later
-- session compares the first entry with the judge's first entry and with the human's choice in
-- `ranked_choices`.
CREATE TABLE shadow_rankings (
    id INTEGER PRIMARY KEY,
    judge_id INTEGER NOT NULL UNIQUE REFERENCES challenges (id),
    model TEXT NOT NULL,
    session_id TEXT,
    report TEXT NOT NULL,
    first_title TEXT NOT NULL CHECK (first_title <> ''),
    first_kind TEXT NOT NULL CHECK (first_kind IN ('symptom', 'cause')),
    usage TEXT CHECK (json_valid(usage)),
    started_at TEXT NOT NULL,
    ended_at TEXT NOT NULL
) STRICT;
