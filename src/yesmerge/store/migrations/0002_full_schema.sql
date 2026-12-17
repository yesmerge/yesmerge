-- The thirteen tables of spec section 4.3 after `projects`. Every time column holds ISO-8601
-- text in UTC with its offset. An empty value is NULL, except `complexity_checkpoints.label`,
-- which is '' so that its unique key treats two unlabelled rows as the same.

CREATE TABLE work_items (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    branch TEXT NOT NULL,
    pr_number INTEGER CHECK (pr_number >= 1),
    started_at TEXT NOT NULL,
    closed_at TEXT,
    outcome TEXT CHECK (outcome IN ('completed', 'resolved', 'abandoned', 'dropped')),
    usage TEXT CHECK (json_valid(usage)),
    UNIQUE (project_id, pr_number),
    CHECK ((closed_at IS NULL) = (outcome IS NULL)),
    CHECK (usage IS NULL OR closed_at IS NOT NULL)
) STRICT;

CREATE UNIQUE INDEX work_items_one_open_per_branch ON work_items (project_id, branch) WHERE closed_at IS NULL;

CREATE TABLE leases (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    session_id TEXT,
    acquired_by TEXT NOT NULL CHECK (acquired_by IN ('runner', 'human', 'takeover', 'resume')),
    started_at TEXT NOT NULL,
    ended_at TEXT,
    end_reason TEXT CHECK (
        end_reason IN ('gate-done', 'complete', 'session-end', 'session-gone', 'released')
        OR end_reason GLOB 'takeover by ?*: ?*'
        OR end_reason GLOB 'wedged: ?*'
        OR end_reason GLOB 'launch-failed: ?*'
    ),
    CHECK (session_id IS NOT NULL OR acquired_by IN ('runner', 'resume')),
    CHECK ((ended_at IS NULL) = (end_reason IS NULL))
) STRICT;

CREATE UNIQUE INDEX leases_one_open_per_work_item ON leases (work_item_id) WHERE ended_at IS NULL;
CREATE UNIQUE INDEX leases_one_open_per_session ON leases (session_id)
    WHERE ended_at IS NULL AND session_id IS NOT NULL;

CREATE TABLE approvals (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    decision TEXT NOT NULL CHECK (decision IN ('yes', 'hold')),
    said_at TEXT NOT NULL,
    words TEXT NOT NULL CHECK (length(words) BETWEEN 1 AND 200),
    said_in_session TEXT NOT NULL,
    head_sha TEXT,
    recorded_at TEXT NOT NULL,
    UNIQUE (work_item_id, said_at, words),
    CHECK (head_sha IS NULL OR decision = 'yes')
) STRICT;

CREATE TABLE grants (
    id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES projects (id),
    command TEXT NOT NULL,
    said_at TEXT NOT NULL,
    words TEXT NOT NULL CHECK (length(words) BETWEEN 1 AND 200),
    said_in_session TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    UNIQUE (project_id, said_at, words),
    CHECK (coalesce(unixepoch(expires_at, 'subsec') - unixepoch(granted_at, 'subsec'), 0) BETWEEN 1 AND 8 * 3600)
) STRICT;

CREATE TABLE launch_notes (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    branch TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('throttled', 'failed', 'capped')),
    reason TEXT NOT NULL,
    since TEXT NOT NULL,
    retry_after TEXT,
    PRIMARY KEY (project_id, branch),
    CHECK (retry_after IS NULL OR kind != 'capped')
) STRICT;

CREATE TABLE tier_changes (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    tier TEXT NOT NULL CHECK (tier IN ('A', 'B', 'C', 'D')),
    cause TEXT NOT NULL,
    reason TEXT NOT NULL,
    at TEXT NOT NULL
) STRICT;

CREATE TABLE evidence_checks (
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    head_sha TEXT NOT NULL,
    "check" TEXT NOT NULL CHECK ("check" IN ('precommit', 'tests', 'stage_d')),
    passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
    detail TEXT NOT NULL,
    at TEXT NOT NULL,
    master_sha TEXT,
    test_command TEXT,
    changed_line_coverage REAL CHECK (changed_line_coverage BETWEEN 0 AND 100),
    exercised TEXT,
    PRIMARY KEY (work_item_id, head_sha, "check"),
    CHECK (master_sha IS NULL OR "check" IN ('precommit', 'tests')),
    CHECK (test_command IS NULL OR "check" = 'tests'),
    CHECK (changed_line_coverage IS NULL OR "check" = 'tests'),
    CHECK (("check" = 'stage_d') = (coalesce(exercised, '') != ''))
) STRICT;

CREATE TABLE complexity_checkpoints (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    kind TEXT NOT NULL CHECK (kind IN ('baseline', 'feature', 'review_round', 'review_fix')),
    label TEXT NOT NULL DEFAULT '',
    base_sha TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    cognitive_src INTEGER NOT NULL,
    cognitive_tests INTEGER NOT NULL,
    cyclomatic_src INTEGER NOT NULL,
    cyclomatic_tests INTEGER NOT NULL,
    functions_ruff INTEGER NOT NULL,
    functions_complexipy INTEGER NOT NULL,
    worst_function TEXT,
    worst_cognitive INTEGER NOT NULL,
    source_lines INTEGER,
    source_functions INTEGER,
    source_classes INTEGER,
    source_parameters INTEGER,
    per_file TEXT NOT NULL CHECK (json_valid(per_file)),
    UNIQUE (work_item_id, head_sha, kind, label)
) STRICT;

CREATE TABLE review_runs (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    head_sha TEXT NOT NULL,
    review_number INTEGER NOT NULL CHECK (review_number >= 1),
    vendor TEXT NOT NULL CHECK (vendor IN ('codex', 'claude')),
    model TEXT NOT NULL,
    implementer_model TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('scheduled', 'substitute')),
    status TEXT NOT NULL CHECK (status IN ('ok', 'quota', 'auth', 'timeout', 'error')),
    independence TEXT NOT NULL CHECK (independence IN ('clean', 'contaminated', 'unknown')),
    independence_note TEXT,
    started_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    duration_s REAL CHECK (duration_s >= 0),
    reviewer_session_id TEXT,
    UNIQUE (work_item_id, vendor, head_sha, review_number, role)
) STRICT;

CREATE TABLE review_findings (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES review_runs (id),
    artifact TEXT NOT NULL CHECK (artifact IN ('code', 'spec', 'plan')),
    dedup_key TEXT NOT NULL,
    comment_url TEXT,
    severity_claimed TEXT NOT NULL CHECK (severity_claimed IN ('must-fix', 'nit', 'untagged')),
    gate_failed TEXT NOT NULL CHECK (gate_failed IN ('none', '1', '2', '3')),
    score INTEGER NOT NULL CHECK (score BETWEEN 1 AND 10),
    fix_disposition TEXT NOT NULL CHECK (fix_disposition IN ('none', 'as-proposed', 'adapted', 'replaced', 'escalated')),
    triage_minutes REAL CHECK (triage_minutes >= 0),
    note TEXT,
    UNIQUE (run_id, dedup_key)
) STRICT;

CREATE TABLE deliveries (
    id INTEGER PRIMARY KEY,
    work_item_id INTEGER NOT NULL REFERENCES work_items (id),
    evaluated_head TEXT NOT NULL,
    stage INTEGER NOT NULL CHECK (stage BETWEEN 0 AND 4),
    merge_sha TEXT,
    merged_at TEXT,
    deployed_at TEXT,
    verification TEXT CHECK (json_valid(verification)),
    remedy_work_item_id INTEGER REFERENCES work_items (id),
    note TEXT,
    closed_at TEXT,
    owner_pid INTEGER,
    owner_started_at TEXT
) STRICT;

CREATE TABLE attention (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    item_key TEXT NOT NULL,
    notified_at TEXT,
    handled_at TEXT,
    handled_version TEXT,
    PRIMARY KEY (project_id, item_key),
    CHECK ((handled_at IS NULL) = (handled_version IS NULL))
) STRICT;

CREATE TABLE obs_github (
    project_id INTEGER NOT NULL REFERENCES projects (id),
    kind TEXT NOT NULL CHECK (kind IN ('open_prs', 'pr', 'files', 'diff', 'threads', 'mergeable', 'branches', 'issues')),
    "key" TEXT NOT NULL,
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    observed_at TEXT NOT NULL,
    PRIMARY KEY (project_id, kind, "key")
) STRICT;
