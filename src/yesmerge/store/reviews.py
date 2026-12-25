"""The `review_runs` and `review_findings` tables: the reviews of a work item and their findings."""

import json
import sqlite3
from collections.abc import Sequence
from datetime import datetime

from yesmerge.models.reviews import (
    REUSE_ROLE,
    SERIOUS_SCORE,
    FindingPlace,
    NewReviewFinding,
    NewReviewRun,
    PriorRound,
    ReviewFinding,
    ReviewRun,
    ReviewRunFacts,
    ReviewRunRecordedError,
    ReviewStatus,
    ReviewSummary,
    StoredReviewRun,
    Vendor,
)
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning, usage_text
from yesmerge.store.transaction import write_transaction

_RUN_COLUMNS = tuple(NewReviewRun.model_fields)
_FINDING_COLUMNS = ("run_id", *NewReviewFinding.model_fields)
_FINISHED = "status = 'ok'"
#: A run of stage E. The rows of the removed page review hold `page = 1`, and no read counts them.
_STAGE_E = "page = 0"
#: A reviewer run, not a run of the reuse reviewer.
_ARM = f"role <> '{REUSE_ROLE}'"
#: A run that started before the first parameter and was recorded at or after the second.
RUN_IN_WINDOW = "started_at < ? AND recorded_at >= ?"
#: A finding that scored the named parameter `score` or more and passed every gate.
_ACCEPTED_FROM_SCORE = "review_findings.score >= :score AND review_findings.gate_failed = 'none'"
#: The fields of a finding that a second record of its run writes over the stored finding. The
#: finding's artifact is part of its dedup key, so a second record cannot change the artifact.
_TRIAGE_FIELDS = (
    "comment_url",
    "path",
    "line",
    "principle",
    "severity_claimed",
    "gate_failed",
    "score",
    "fix_disposition",
    "note",
    "smells",
    "same_defect_as",
    "escalation_reason",
)
#: The fields of a run that a second record of the run must repeat. A second record neither
#: compares nor writes the effort and the skip reason, so it refuses no run that YesMerge recorded
#: before it stored them.
_UNCOMPARED_RUN_FIELDS = frozenset({"effort", "skip_reason"})
_COMPARED_RUN_FIELDS = (
    *(field for field in ReviewRunFacts.model_fields if field not in _UNCOMPARED_RUN_FIELDS),
    "reviewer_session_id",
)


def review_runs_between(connection: sqlite3.Connection, start: datetime, end: datetime) -> list[ReviewRun]:
    """Every review run that started before `end` and was recorded at or after `start`, oldest first."""
    return fetch_all(
        connection,
        ReviewRun,
        f"SELECT * FROM review_runs WHERE {RUN_IN_WINDOW} ORDER BY started_at, id",
        (end, start),
    )


def review_runs_of(connection: sqlite3.Connection, work_item_id: int) -> list[ReviewRun]:
    """Every review run of a work item, oldest first."""
    return fetch_all(
        connection,
        ReviewRun,
        "SELECT * FROM review_runs WHERE work_item_id = ? ORDER BY started_at, id",
        (work_item_id,),
    )


def stage_e_runs_of(connection: sqlite3.Connection, work_item_id: int) -> list[ReviewRun]:
    """Every review run of stage E of a work item, oldest first."""
    return fetch_all(
        connection,
        ReviewRun,
        f"SELECT * FROM review_runs WHERE work_item_id = ? AND {_STAGE_E} ORDER BY started_at, id",
        (work_item_id,),
    )


def claude_reviewed_items(connection: sqlite3.Connection) -> dict[str, int]:
    """The work item of each session that a review run of vendor `claude` names as its reviewer.
    A session that reviewed two items keeps the item of its newest run."""
    rows: list[tuple[str, int]] = connection.execute(
        "SELECT reviewer_session_id, work_item_id FROM review_runs "
        "WHERE vendor = 'claude' AND reviewer_session_id IS NOT NULL ORDER BY started_at, id"
    ).fetchall()
    return dict(rows)


def findings_of(connection: sqlite3.Connection, run_id: int) -> list[ReviewFinding]:
    """Every finding of one review run, in the order they were recorded."""
    return fetch_all(connection, ReviewFinding, "SELECT * FROM review_findings WHERE run_id = ? ORDER BY id", (run_id,))


def stage_e_findings_of_work_item(connection: sqlite3.Connection, work_item_id: int) -> list[ReviewFinding]:
    """Every finding of the work item's runs of stage E, in the order they were recorded."""
    return fetch_all(
        connection,
        ReviewFinding,
        "SELECT review_findings.* FROM review_findings JOIN review_runs ON review_runs.id = review_findings.run_id "
        f"WHERE review_runs.work_item_id = ? AND review_runs.{_STAGE_E} ORDER BY review_findings.id",
        (work_item_id,),
    )


def add_review_run(
    connection: sqlite3.Connection, run: NewReviewRun, findings: Sequence[NewReviewFinding]
) -> StoredReviewRun:
    """Write one review run and its findings in one write transaction. The unique key of
    `review_runs` marks a second record of one run, which `_retriage` writes instead."""
    row = run.model_dump() | {"usage": usage_text(run.usage)}
    with write_transaction(connection):
        try:
            stored = insert_returning(connection, ReviewRun, f"{_insert('review_runs', _RUN_COLUMNS)} RETURNING *", row)
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
                raise
            return StoredReviewRun(run=_retriage(connection, run, findings), retriaged=True)
        connection.executemany(
            _insert("review_findings", _FINDING_COLUMNS),
            [_finding_row(finding) | {"run_id": stored.id} for finding in findings],
        )
    return StoredReviewRun(run=stored, retriaged=False)


def review_summary(connection: sqlite3.Connection, work_item_id: int) -> ReviewSummary:
    """The rounds, the findings and the serious findings of the work item's runs of stage E. A serious
    finding scored `SERIOUS_SCORE` or more and passed every gate, as the weekly report counts it. A
    run of the reuse reviewer adds its findings and no round."""
    rounds, findings, serious = connection.execute(
        "SELECT (SELECT count(DISTINCT review_number) FROM review_runs "
        f"WHERE work_item_id = :item AND {_FINISHED} AND {_STAGE_E} AND {_ARM}), "
        f"count(review_findings.id), coalesce(sum({_ACCEPTED_FROM_SCORE}), 0) FROM review_findings "
        "JOIN review_runs ON review_runs.id = review_findings.run_id "
        f"WHERE review_runs.work_item_id = :item AND review_runs.{_STAGE_E}",
        {"item": work_item_id, "score": SERIOUS_SCORE},
    ).fetchone()
    return ReviewSummary(rounds=rounds, findings=findings, serious=serious)


def review_status(connection: sqlite3.Connection, work_item_id: int, head_sha: str) -> ReviewStatus:
    """Whether a reviewer run of stage E that finished and was not contaminated reviewed the head, and
    the head of each vendor's newest reviewer run of stage E that finished."""
    clean = connection.execute(
        f"SELECT 1 FROM review_runs WHERE work_item_id = ? AND head_sha = ? AND {_FINISHED} AND {_ARM} "
        f"AND independence <> 'contaminated' AND {_STAGE_E}",
        (work_item_id, head_sha),
    ).fetchone()
    finished: list[tuple[Vendor, str]] = connection.execute(
        f"SELECT vendor, head_sha FROM review_runs WHERE work_item_id = ? AND {_FINISHED} AND {_ARM} AND {_STAGE_E} "
        "ORDER BY started_at, id",
        (work_item_id,),
    ).fetchall()
    return ReviewStatus(clean_review=clean is not None, newest_heads=dict(finished))


def has_review_number(connection: sqlite3.Connection, work_item_id: int, review_number: int) -> bool:
    """Whether the work item holds a run of stage E of the review number, from any vendor."""
    return (
        connection.execute(
            f"SELECT 1 FROM review_runs WHERE work_item_id = ? AND review_number = ? AND {_STAGE_E}",
            (work_item_id, review_number),
        ).fetchone()
        is not None
    )


def newest_review_1_holds_accepted_finding(
    connection: sqlite3.Connection, work_item_id: int, minimum_score: int
) -> bool:
    """Whether a run of review 1 of stage E at the head of the newest such run holds a finding that
    scored `minimum_score` or more and passed every gate. A finding that passed every gate holds a fix,
    as `ReviewFinding` enforces."""
    return (
        connection.execute(
            "SELECT 1 FROM review_findings JOIN review_runs ON review_runs.id = review_findings.run_id "
            f"WHERE review_runs.work_item_id = :item AND review_runs.review_number = 1 AND review_runs.{_STAGE_E} "
            "AND review_runs.head_sha = (SELECT head_sha FROM review_runs WHERE work_item_id = :item "
            f"AND review_number = 1 AND {_STAGE_E} ORDER BY started_at DESC, id DESC LIMIT 1) "
            f"AND {_ACCEPTED_FROM_SCORE}",
            {"item": work_item_id, "score": minimum_score},
        ).fetchone()
        is not None
    )


def newest_finished_run(  # noqa: PLR0913
    connection: sqlite3.Connection, work_item_id: int, review_number: int, *, vendor: Vendor | None
) -> ReviewRun | None:
    """The newest reviewer run of stage E of the review number that finished, of `vendor` or of either
    vendor when `vendor` is None, in any role but the reuse reviewer's. A `PriorRound` in place of the
    last two parameters would carry a role that this query does not read."""
    return fetch_one(
        connection,
        ReviewRun,
        f"SELECT * FROM review_runs WHERE work_item_id = ? AND review_number = ? AND {_STAGE_E} AND {_FINISHED} "
        f"AND {_ARM} AND coalesce(?, vendor) = vendor ORDER BY started_at DESC, id DESC LIMIT 1",
        (work_item_id, review_number, vendor),
    )


def comment_urls(connection: sqlite3.Connection, work_item_id: int, prior: PriorRound) -> list[str]:
    """The comment URLs of the findings of the prior round's runs of stage E, at every head of the work item."""
    rows: list[tuple[str]] = connection.execute(
        "SELECT review_findings.comment_url FROM review_findings "
        "JOIN review_runs ON review_runs.id = review_findings.run_id WHERE review_runs.work_item_id = ? "
        f"AND vendor = ? AND review_number = ? AND role = ? AND {_STAGE_E} AND comment_url IS NOT NULL "
        "ORDER BY review_findings.id",
        (work_item_id, prior.vendor, prior.review_number, prior.role),
    ).fetchall()
    return [url for (url,) in rows]


def findings_without_place(connection: sqlite3.Connection) -> list[ReviewFinding]:
    """Every finding of every project that holds a comment URL and no path, in the order they were recorded."""
    return fetch_all(
        connection,
        ReviewFinding,
        "SELECT * FROM review_findings WHERE comment_url IS NOT NULL AND path IS NULL ORDER BY id",
    )


def set_finding_places(connection: sqlite3.Connection, places: Sequence[FindingPlace]) -> None:
    """Write the path and the line of each place over its finding in one write transaction. A finding
    that holds a path keeps it, such as a finding that a second record of its run wrote meanwhile."""
    with write_transaction(connection):
        connection.executemany(
            "UPDATE review_findings SET path = :path, line = :line WHERE id = :finding_id AND path IS NULL",
            [place.model_dump() for place in places],
        )


def _retriage(connection: sqlite3.Connection, run: NewReviewRun, findings: Sequence[NewReviewFinding]) -> ReviewRun:
    """Write the `_TRIAGE_FIELDS` of the findings of a second record of a stored run over the stored
    findings of the same dedup keys, and return the stored run. Each finding keeps its id, which a
    challenge names. A record whose run facts differ from the stored run's, or whose dedup keys
    differ from the stored findings', is refused, and the refusal names the stored run."""
    stored = _stored_run(connection, run)
    changed = sorted(field for field in _COMPARED_RUN_FIELDS if getattr(stored, field) != getattr(run, field))
    if changed:
        raise ReviewRunRecordedError(stored, f"the record changes the run's {', '.join(changed)}")
    stored_keys = sorted(finding.dedup_key for finding in findings_of(connection, stored.id))
    recorded_keys = sorted(finding.dedup_key for finding in findings)
    if stored_keys != recorded_keys:
        raise ReviewRunRecordedError(
            stored, f"the record's dedup keys {recorded_keys} differ from the stored dedup keys {stored_keys}"
        )
    assignments = ", ".join(f"{field} = :{field}" for field in _TRIAGE_FIELDS)
    connection.executemany(
        f"UPDATE review_findings SET {assignments} WHERE run_id = :run_id AND dedup_key = :dedup_key",
        [
            {field: value for field, value in _finding_row(finding).items() if field in {"dedup_key", *_TRIAGE_FIELDS}}
            | {"run_id": stored.id}
            for finding in findings
        ],
    )
    return stored


def _stored_run(connection: sqlite3.Connection, run: NewReviewRun) -> ReviewRun:
    stored = fetch_one(
        connection,
        ReviewRun,
        "SELECT * FROM review_runs WHERE work_item_id = ? AND vendor = ? AND head_sha = ? AND review_number = ? "
        "AND role = ? AND page = ? AND scope = ?",
        (run.work_item_id, run.vendor, run.head_sha, run.review_number, run.role, run.page, run.scope),
    )
    if stored is None:
        raise AssertionError(f"the unique key of review_runs refused a run it cannot find: {run}")
    return stored


def _finding_row(finding: NewReviewFinding) -> dict[str, object]:
    """The columns of a finding's row, with its smells as JSON text."""
    row: dict[str, object] = finding.model_dump()
    return row | {"smells": json.dumps(finding.smells)}


def _insert(table: str, columns: Sequence[str]) -> str:
    return f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(f':{column}' for column in columns)})"
