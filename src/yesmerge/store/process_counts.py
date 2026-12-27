"""The events of the YesMerge mechanisms that the weekly health report counts per week, read from the
tables of the work items, the reviews, the direction checks, the tiers and the approvals. Each query
gives the time of each event of one project in a period, and the name of the row that counts the
event."""

import sqlite3

from yesmerge.models.process_counts import (
    DatedName,
    FindingFact,
    KeepAnswerFact,
    ProcessCount,
    ProjectPeriod,
    ReviewerRunFact,
)
from yesmerge.models.reviews import REUSE_ROLE
from yesmerge.models.tier_changes import UNKNOWN_TIER
from yesmerge.store.challenges import KEEP_ANSWER
from yesmerge.store.rows import fetch_all
from yesmerge.store.tier_changes import NEWEST_TIER


def _in_period(column: str) -> str:
    return f"{column} >= :since AND {column} < :until"


_OF_PROJECT = "work_items.project_id = :project_id"
_PROJECT_RUNS = f"JOIN work_items ON work_items.id = review_runs.work_item_id WHERE {_OF_PROJECT}"
#: A run of a stage-E review. The review of a proposal page is left out.
_STAGE_E_RUN = "review_runs.page = 0"
#: A run of `_STAGE_E_RUN` that succeeded.
_OK_RUN = f"{_STAGE_E_RUN} AND review_runs.status = 'ok'"
#: A run of `_OK_RUN` that makes a round, which a run of the reuse reviewer does not.
ROUND_RUN = f"{_OK_RUN} AND review_runs.role <> '{REUSE_ROLE}'"
_STAGE_E_RUNS = f"{_PROJECT_RUNS} AND {_STAGE_E_RUN}"
_OK_RUNS = f"{_PROJECT_RUNS} AND {_OK_RUN}"
#: A round is one review number of one work item that holds a `ROUND_RUN`. Its time is the time of
#: its first such run.
_ROUNDS = (
    f"SELECT min(review_runs.recorded_at) AS at, '' AS name FROM review_runs {_PROJECT_RUNS} "
    f"AND {ROUND_RUN} AND {{condition}} "
    f"GROUP BY review_runs.work_item_id, review_runs.review_number HAVING {_in_period('at')}"
)
_CHALLENGES = (
    "SELECT ended_at AS at, {name} AS name FROM challenges "
    f"WHERE project_id = :project_id AND kind = '{{kind}}' AND {_in_period('ended_at')}"
)
#: The moves of a tier after the work item's intake, the work item's first row.
_TIER_MOVES = (
    "SELECT moves.at, moves.cause AS name FROM tier_changes AS moves "
    f"JOIN work_items ON work_items.id = moves.work_item_id WHERE {_OF_PROJECT} AND moves.tier = '{{tier}}' "
    f"AND {_in_period('moves.at')} AND EXISTS (SELECT 1 FROM tier_changes AS earlier "
    "WHERE earlier.work_item_id = moves.work_item_id AND (earlier.at, earlier.id) < (moves.at, moves.id))"
)

_QUERIES: dict[ProcessCount, str] = {
    ProcessCount.PRS_MERGED: (
        f"SELECT deliveries.merged_at AS at, coalesce(({NEWEST_TIER}), '{UNKNOWN_TIER}') AS name FROM deliveries "
        f"JOIN work_items ON work_items.id = deliveries.work_item_id WHERE {_OF_PROJECT} AND "
        + _in_period("deliveries.merged_at")
    ),
    ProcessCount.REVIEW_ROUNDS: _ROUNDS.format(condition="1"),
    ProcessCount.SECOND_ROUNDS: _ROUNDS.format(condition="review_runs.review_number = 2"),
    ProcessCount.CHALLENGER_RUNS: _CHALLENGES.format(name="signal || ': ' || answer", kind="pr"),
    ProcessCount.FILE_SIGNALS: _CHALLENGES.format(name="answer", kind="file"),
    ProcessCount.INVENTOR_RUNS: _CHALLENGES.format(name="''", kind="inventor"),
    ProcessCount.JUDGE_RUNS: _CHALLENGES.format(name="''", kind="judge"),
    ProcessCount.DEMOTIONS: _TIER_MOVES.format(tier="human"),
    ProcessCount.PROMOTIONS: _TIER_MOVES.format(tier="auto"),
    ProcessCount.APPROVALS: (
        "SELECT approvals.said_at AS at, '' AS name FROM approvals "
        f"JOIN work_items ON work_items.id = approvals.work_item_id WHERE {_OF_PROJECT} "
        f"AND approvals.decision = 'yes' AND {_in_period('approvals.said_at')}"
    ),
}


def process_events(connection: sqlite3.Connection, count: ProcessCount, period: ProjectPeriod) -> list[DatedName]:
    """The events of the kind `count` of the project in the period."""
    return fetch_all(connection, DatedName, _QUERIES[count], _parameters(period))


def reviewer_runs_in(connection: sqlite3.Connection, period: ProjectPeriod) -> list[ReviewerRunFact]:
    """The runs of the project's stage-E reviews that the run recorded in the period, a failed run
    among them. The query leaves out a run that round 1 skipped, because that run never ran."""
    return fetch_all(
        connection,
        ReviewerRunFact,
        "SELECT review_runs.recorded_at AS at, review_runs.vendor, review_runs.model, review_runs.status, "
        f"review_runs.duration_s FROM review_runs {_STAGE_E_RUNS} AND review_runs.status <> 'skipped' "
        f"AND {_in_period('review_runs.recorded_at')}",
        _parameters(period),
    )


def findings_in(connection: sqlite3.Connection, period: ProjectPeriod) -> list[FindingFact]:
    """The findings of the runs of the project's stage-E reviews that succeeded in the period."""
    return fetch_all(
        connection,
        FindingFact,
        "SELECT review_runs.recorded_at AS at, review_runs.vendor, review_runs.model, review_runs.work_item_id, "
        "review_findings.dedup_key, review_findings.same_defect_as, review_findings.path, "
        "review_findings.gate_failed, review_findings.score, review_findings.fix_disposition FROM review_findings "
        f"JOIN review_runs ON review_runs.id = review_findings.run_id {_OK_RUNS} "
        f"AND {_in_period('review_runs.recorded_at')}",
        _parameters(period),
    )


def keep_answers_in(connection: sqlite3.Connection, period: ProjectPeriod) -> list[KeepAnswerFact]:
    """The "keep" answers of the challenger on the project's PRs that ended in the period, each with
    the repair PRs whose escape line names its PR and whose delivery merged after the answer, up to
    the read."""
    return fetch_all(
        connection,
        KeepAnswerFact,
        "SELECT challenges.signal, work_items.pr_number AS pr, "
        "(SELECT json_group_array(repairs.pr_number) FROM escapes "
        "JOIN work_items AS repairs ON repairs.id = escapes.work_item_id "
        "JOIN deliveries ON deliveries.work_item_id = escapes.work_item_id "
        "WHERE repairs.project_id = work_items.project_id AND escapes.introduced_pr = work_items.pr_number "
        "AND deliveries.merged_at > challenges.ended_at) AS later_repairs FROM challenges "
        f"JOIN work_items ON work_items.id = challenges.work_item_id WHERE {_OF_PROJECT} "
        f"AND challenges.kind = 'pr' AND {KEEP_ANSWER} AND {_in_period('challenges.ended_at')}",
        _parameters(period),
    )


def _parameters(period: ProjectPeriod) -> dict[str, object]:
    return {"project_id": period.project_id, "since": period.since, "until": period.until}
