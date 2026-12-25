"""The events of the direction check's signals on one pull request, read from the records of its
work item, from git and from GitHub, and the events that hold no answer, on which
`yesmerge complexity checkpoint` and `yesmerge review record` run the challenger."""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property, partial
from pathlib import Path
from typing import get_args

from yesmerge.cli.work_items import project_human_list
from yesmerge.domain.backlog import parse_body
from yesmerge.domain.complexity import Ladder, current_tier, ladders_at_each_checkpoint
from yesmerge.domain.direction import (
    PROTECTED_CHANGE,
    FindingPlace,
    ProtectedMeasure,
    SecondReviewFindings,
    SignalEvent,
    changed_lines,
    complexity_events,
    escalation_events,
    forecast_events,
    is_answered,
    newest_cycle,
    protected_change_events,
    review_fix_events,
    second_review_events,
    second_review_findings,
)
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.protected_paths import (
    FileTexts,
    OwnPaths,
    ProtectedChanges,
    ProtectedPathFacts,
    protected_changes,
)
from yesmerge.domain.review_transcript import comment_ref
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import PullRequestSignal
from yesmerge.models.complexity import AlarmNumbers
from yesmerge.models.github import DiffComment, Issue
from yesmerge.models.reviews import ReviewFinding, ReviewRun
from yesmerge.models.work import WorkItem
from yesmerge.origins import git, github
from yesmerge.project import ProjectConfig, default_branch_of, load_project_config
from yesmerge.store.challenges import challenges_of_work_item
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.connection import Connection
from yesmerge.store.reviews import review_runs_of, stage_e_findings_of_work_item
from yesmerge.store.tier_changes import tiers_of

#: Every signal on a pull request, which `yesmerge complexity checkpoint` prints.
PULL_REQUEST_SIGNALS: tuple[PullRequestSignal, ...] = get_args(PullRequestSignal)
#: The signals that `yesmerge review record` prints. The checkpoint that follows a review round
#: measures the protected changes at the round's head and prints the signal `protected-change`.
REVIEW_RECORD_SIGNALS: tuple[PullRequestSignal, ...] = tuple(
    signal for signal in PULL_REQUEST_SIGNALS if signal != PROTECTED_CHANGE
)


@dataclass(frozen=True)
class PullRequestRecords:
    """Where the events of one work item come from: the database, the project, the work item, the
    checkout whose git holds the heads of its review rounds, and the time limit of a call."""

    connection: Connection
    project: Project
    item: WorkItem
    checkout: Path
    timeout: float
    #: The project's config. None loads the config from the primary checkout at its first use.
    project_config: ProjectConfig | None = None
    #: The read of an issue by its number, such as a read through the cache. None reads GitHub live.
    read_issue: Callable[[int], Issue] | None = None
    #: The read of the review comments on a PR's diff by the PR's number, such as a read through the
    #: cache. None reads GitHub live.
    read_diff_comments: Callable[[int], list[DiffComment]] | None = None

    @cached_property
    def config(self) -> ProjectConfig:
        if self.project_config is None:
            return load_project_config(self.project.primary_checkout)
        return self.project_config

    @cached_property
    def protected_changes(self) -> ProtectedChanges | None:
        """The protected changes of the work item's pull request at its head, as
        `protected_changes_at_head` measures them, read once for the event and for the material of
        the challenger. None when the work item has no pull request."""
        pr = self.item.pr_number
        return None if pr is None else protected_changes_at_head(self, pr)

    def issue(self, number: int) -> Issue:
        if self.read_issue is None:
            return github.issue(self.project.repo, number, self.timeout)
        return self.read_issue(number)

    def diff_comments(self, pr: int) -> list[DiffComment]:
        if self.read_diff_comments is None:
            return github.diff_comments(self.project.repo, pr, self.timeout)
        return self.read_diff_comments(pr)


def events_of_signal(records: PullRequestRecords, signal: PullRequestSignal) -> list[SignalEvent]:
    """The events of the signal on the work item's pull request. The signals `failed-fixes` and `contradiction` have
    none. A finding of the stored runs of the page review raises no event."""
    connection, item, config = records.connection, records.item, records.config
    match signal:
        case "escalation":
            return escalation_events(stage_e_findings_of_work_item(connection, item.id))
        case "failed-fixes" | "contradiction":
            return []
        case "second-review":
            return _second_review_events(records)
        case "forecast":
            forecast = forecast_of_branch(item.branch, records.issue)
            if forecast is None:
                return []
            return forecast_events(_ladders(records), forecast, config.tiers.forecast_overrun_multiple)
        case "complexity":
            tier = current_tier(tiers_of(connection, item.id))
            return complexity_events(_ladders(records), tier, config.tiers.auto_max_cognitive_delta)
        case "review-fixes":
            return review_fix_events(_ladders(records), config.complexity or AlarmNumbers())
        case "protected-change":
            tier = current_tier(tiers_of(connection, item.id))
            return protected_change_events(tier, _protected_change_measure(records) if tier == "auto" else None)


def _ladders(records: PullRequestRecords) -> list[Ladder]:
    """The ladder at each feature or review_round checkpoint of the work item."""
    return ladders_at_each_checkpoint(checkpoints_of(records.connection, records.item.id), records.config.test_paths)


def forecast_of_branch(branch: str, read_issue: Callable[[int], Issue]) -> int | None:
    """The forecast of the work on `branch`, in net code lines: the Forecast line of issue n, which
    `read_issue` reads, for a branch `backlog/<n>`. None for any other branch and for an issue without
    a Forecast line. A failed GitHub read prints the error and reads as no forecast."""
    number = backlog_issue(branch)
    if number is None:
        return None
    try:
        return parse_body(read_issue(number).body).forecast
    except YesMergeError as error:
        print(f"no forecast: reading issue #{number} failed: {error}", file=sys.stderr)
        return None


@dataclass(frozen=True)
class PullRequestCommits:
    """Where the texts of a PR's files and its diff come from: a checkout of the repository, the PR,
    the merge base that the caller gives, and the PR's head."""

    checkout: Path
    pr: int
    base: str
    head: str
    timeout: float

    def texts_of(self, path: str) -> FileTexts:
        """The file's text at the merge base and at the head, from the checkout after a fetch of the
        head. A git read that fails raises with the PR and the file."""
        try:
            git.fetch_commit(self.checkout, self.head, self.timeout)
            return FileTexts(
                before=git.file_at_ref(self.checkout, self.base, path, self.timeout),
                after=git.file_at_ref(self.checkout, self.head, path, self.timeout),
            )
        except YesMergeError as error:
            raise YesMergeError(f"yesmerge cannot measure the change to {path} in #{self.pr}: {error}") from error

    def diff(self) -> str:
        """The PR's diff from the merge base to the head, from the checkout after a fetch of the head,
        for a PR whose diff GitHub refuses as too large. A git read that fails raises with both
        causes."""
        try:
            git.fetch_commit(self.checkout, self.head, self.timeout)
            return git.diff(self.checkout, self.base, self.head, self.timeout)
        except YesMergeError as error:
            raise YesMergeError(
                f"GitHub refuses the diff of #{self.pr} as too large, and local git cannot read it: {error}"
            ) from error


def _protected_change_measure(records: PullRequestRecords) -> ProtectedMeasure | None:
    """The gate's measure of the work item's pull request at its head, between the merge base with the
    default branch and the head, in the records' checkout, when a small change may cover each
    protected change. None when the work item has no pull request, and when no
    protected change needs the small-change check. A file list that GitHub may have cut raises."""
    changes = records.protected_changes
    return None if changes is None else changes.measure


def protected_changes_at_head(records: PullRequestRecords, pr: int) -> ProtectedChanges:
    """The protected changes of pull request `pr` at its head, between the merge base with the default
    branch and the head, in the records' checkout, as the gate measures them. A file list that GitHub
    may have cut raises."""
    repo, checkout, timeout, config = records.project.repo, records.checkout, records.timeout, records.config
    head = github.pull_request(repo, pr, timeout).head_sha
    git.fetch_commit(checkout, head, timeout)
    default_branch = default_branch_of(config.project, checkout, timeout)
    git.fetch(checkout, default_branch, timeout)
    commits = PullRequestCommits(
        checkout, pr, git.merge_base(checkout, f"origin/{default_branch}", head, timeout), head, timeout
    )
    files = github.whole_file_list(github.files(repo, pr, timeout), pr)
    own = OwnPaths(project_human_list(config).path_items(), partial(github.conversation_comments, repo, pr, timeout))
    facts = ProtectedPathFacts(files, config, commits.texts_of, own)
    return protected_changes(facts)


def unanswered_events(records: PullRequestRecords, signals: Sequence[PullRequestSignal]) -> list[SignalEvent]:
    """Each event of the `signals` on the work item's pull request that holds no answer, in the order
    of `signals`."""
    answers = challenges_of_work_item(records.connection, records.item.id)
    return [
        event for signal in signals for event in events_of_signal(records, signal) if not is_answered(event, answers)
    ]


def reads_diff_comments(connection: Connection, item: WorkItem) -> bool:
    """Whether the signal `second-review` reads the review comments on the diff of the item's PR: the
    item has a PR, and round 2 of its newest cycle of stage E has a serious accepted finding."""
    return item.pr_number is not None and bool(_second_review(connection, item)[1].serious)


def _second_review(connection: Connection, item: WorkItem) -> tuple[Sequence[ReviewRun], SecondReviewFindings]:
    """The review runs of the item's newest cycle of stage E, and the findings of that cycle that
    `second_review_findings` gives."""
    cycle = newest_cycle(review_runs_of(connection, item.id))
    return cycle, second_review_findings(cycle, stage_e_findings_of_work_item(connection, item.id))


def _second_review_events(records: PullRequestRecords) -> list[SignalEvent]:
    """The event of the signal `second-review` of the newest cycle of stage E, which reads the findings of that
    cycle that `second_review_findings` gives. Only a serious finding of round 2 reads git and GitHub, for the place
    of the finding."""
    cycle, findings = _second_review(records.connection, records.item)
    pr = records.item.pr_number
    if pr is None or not (findings.serious or findings.smelled):
        return []
    base = cycle[0].head_sha
    head_of_run = {run.id: run.head_sha for run in cycle}
    on_diff = comments_by_id(records.diff_comments(pr)) if findings.serious else {}
    places = [finding_place(finding, head_of_run[finding.run_id], on_diff) for finding in findings.serious]
    changed = {head: _changed_since(records, base, head) for head in {place.head_sha for place in places}}
    return second_review_events(places, findings.smelled, changed, base)


def _changed_since(records: PullRequestRecords, base: str, head: str) -> dict[str, set[int]]:
    """The lines of each file that the commits from `base` to `head` changed. The checkout first
    fetches a commit that its git lacks, such as a head of the PR in the primary checkout."""
    for commit in (base, head):
        git.fetch_commit(records.checkout, commit, records.timeout)
    return changed_lines(git.diff(records.checkout, base, head, records.timeout))


def comments_by_id(comments: Sequence[DiffComment]) -> dict[int, DiffComment]:
    """The review comments on a PR's diff, by their ids."""
    return {comment.id: comment for comment in comments}


def finding_place(finding: ReviewFinding, head_sha: str, on_diff: dict[int, DiffComment]) -> FindingPlace:
    """The file and the line that the finding's comment names, at the head the comment was posted on.
    A comment on the conversation names neither. A recorded comment that GitHub no longer holds is
    refused."""
    if finding.comment_url is None:
        return FindingPlace(finding=finding, head_sha=head_sha, path=None, line=None)
    kind, comment_id = comment_ref(finding.comment_url)
    if kind == "conversation":
        return FindingPlace(finding=finding, head_sha=head_sha, path=None, line=None)
    comment = on_diff.get(comment_id)
    if comment is None:
        raise YesMergeError(f"GitHub holds no comment {finding.comment_url} of finding {finding.id}")
    return FindingPlace(finding=finding, head_sha=head_sha, path=comment.path, line=comment.original_line)
