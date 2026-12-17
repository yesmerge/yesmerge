-- The human's yes and hold on an issue, which cover each PR under the issue. A yes
-- names the items of the tier-human list that it covers, joined by commas, and a hold names none.
-- A yes typed in a session carries the human's words and the session; a row from the dashboard and a
-- hold without a quote may carry neither.
CREATE TABLE issue_approvals (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    issue_number INTEGER NOT NULL CHECK (issue_number > 0),
    decision TEXT NOT NULL CHECK (decision IN ('yes', 'hold')),
    items TEXT NOT NULL,
    said_at TEXT NOT NULL,
    words TEXT NOT NULL CHECK (length(words) <= 200),
    said_in_session TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('command', 'dashboard')),
    recorded_at TEXT NOT NULL,
    CHECK (decision = 'yes' OR items = ''),
    CHECK (source = 'dashboard' OR decision = 'hold' OR (words != '' AND said_in_session != ''))
) STRICT;

CREATE INDEX issue_approvals_of_issue ON issue_approvals (project_id, issue_number, said_at, id);
