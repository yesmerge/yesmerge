-- Three more kinds of cached GitHub answer, section 4.4 of the phase 4 spec: `closed_prs`, the PRs
-- closed since a day, for the history tab, and `merge_base` and `compare`, for the board's gate
-- checks. SQLite cannot change a check, so the table goes and comes back empty. The table holds
-- only copies that GitHub gives again, base spec section 4.3.
DROP TABLE obs_github;
CREATE TABLE obs_github (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL CHECK (kind IN (
        'open_prs', 'pr', 'files', 'diff', 'threads', 'mergeable', 'branches', 'issues',
        'closed_prs', 'merge_base', 'compare'
    )),
    "key" TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    observed_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, "key")
) STRICT;
