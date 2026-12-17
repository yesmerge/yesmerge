-- The judge of `yesmerge challenge designs` gives its ranked list as data beside its
-- report. `judged_reports` holds each report that a judge read, under its letter, with the counts
-- of the claims that the judge marked. `ranked_entries` holds each entry of the judge's list.
-- `ranked_entry_reports` links an entry to each report that proposed it, with the place that the
-- report itself gave the entry, or NULL for a report that gives no order. Its two foreign keys
-- name the judge, so an entry links only to a report that the same judge read.
CREATE TABLE judged_reports (
    judge_id INTEGER NOT NULL REFERENCES challenges (id),
    letter TEXT NOT NULL CHECK (letter GLOB '[A-Z]'),
    report_id INTEGER NOT NULL REFERENCES challenges (id),
    claims_confirmed INTEGER NOT NULL CHECK (claims_confirmed >= 0),
    claims_wrong INTEGER NOT NULL CHECK (claims_wrong >= 0),
    claims_not_checkable INTEGER NOT NULL CHECK (claims_not_checkable >= 0),
    PRIMARY KEY (judge_id, letter),
    UNIQUE (judge_id, report_id)
) STRICT;

CREATE TABLE ranked_entries (
    judge_id INTEGER NOT NULL REFERENCES challenges (id),
    rank INTEGER NOT NULL CHECK (rank >= 1),
    title TEXT NOT NULL CHECK (title <> ''),
    kind TEXT NOT NULL CHECK (kind IN ('symptom', 'cause')),
    untested INTEGER NOT NULL CHECK (untested IN (0, 1)),
    PRIMARY KEY (judge_id, rank)
) STRICT;

CREATE TABLE ranked_entry_reports (
    judge_id INTEGER NOT NULL,
    rank INTEGER NOT NULL,
    letter TEXT NOT NULL,
    place INTEGER CHECK (place >= 1),
    PRIMARY KEY (judge_id, rank, letter),
    FOREIGN KEY (judge_id, rank) REFERENCES ranked_entries (judge_id, rank),
    FOREIGN KEY (judge_id, letter) REFERENCES judged_reports (judge_id, letter)
) STRICT;
