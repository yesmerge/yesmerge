"""The events of the YesMerge mechanisms that the weekly health report counts per week: the query that
reads one kind of event, the project and the times it reads, and one event read."""

from enum import StrEnum

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel
from yesmerge.models.challenges import PullRequestSignal
from yesmerge.models.reviews import FixDisposition, GateFailed, RunStatus, Vendor


class ProcessCount(StrEnum):
    """A kind of event that `yesmerge weekly-report numbers` counts per week. The value names the kind's row
    in the tables."""

    PRS_MERGED = "PRs merged"
    REVIEW_ROUNDS = "review rounds"
    SECOND_ROUNDS = "PRs that needed a second round"
    CHALLENGER_RUNS = "challenger runs"
    FILE_SIGNALS = "file signals"
    INVENTOR_RUNS = "inventor runs"
    JUDGE_RUNS = "judge runs"
    DEMOTIONS = "demotions"
    PROMOTIONS = "promotions"
    APPROVALS = "approvals"


class ProjectPeriod(FrozenModel):
    """The project whose events a query reads, and the times from `since`, included, to `until`,
    excluded."""

    project_id: int
    since: AwareDatetime
    until: AwareDatetime


class DatedName(FrozenModel):
    """One counted event: its time, and the name of the row under its kind that counts the event, or
    the empty name when only the kind's own row counts the event."""

    at: AwareDatetime
    name: str


class ReviewerRunFact(FrozenModel):
    """One run of a reviewer at stage E of the project, as the review rows of the weekly health report
    count it: its time, its vendor, its model, its status, and its seconds when the run recorded
    them."""

    at: AwareDatetime
    vendor: Vendor
    model: str
    status: RunStatus
    duration_s: float | None


class FindingFact(FrozenModel):
    """One finding of a reviewer run at stage E of the project, as the review rows count it. Its run
    gives the time, the vendor, the model and the work item. The finding gives its dedup key, its file,
    the gate that declined it, its score and what the implementer did with its fix. `same_defect_as`
    holds the dedup key of the first finding of the finding's defect, or None. A finding recorded before
    migration 0025 lacks its file."""

    at: AwareDatetime
    vendor: Vendor
    model: str
    work_item_id: int
    dedup_key: str
    same_defect_as: str | None
    path: str | None
    gate_failed: GateFailed
    score: int
    fix_disposition: FixDisposition


class KeepAnswerFact(FrozenModel):
    """One "keep" answer of the challenger on a PR of the project, as the table of the keep answers
    that later escaped counts it: its signal, the number of its PR, and the number of each repair PR
    whose escape line names the PR and that merged after the answer."""

    signal: PullRequestSignal
    pr: int
    later_repairs: tuple[int, ...]
