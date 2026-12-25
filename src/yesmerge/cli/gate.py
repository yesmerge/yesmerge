"""`yesmerge gate check`: the merge gate over PRs of the project whose repository holds the current
folder. A live gate writes nothing. Each check reads its facts live, and a read that fails fails the
check that made it. With `--cached`, every GitHub fact comes from `cached` with the board's maximum
age, which stores a copy of each answer. The review comments on a PR's diff, which the check
`direction` reads for the signal `second-review`, come from `cached` too. Two reads stay live: the
conversation comments that the check `protected_paths` reads for an own item with paths and words,
because the cache table holds no kind for them, and an issue of another registered project in the walk
of the check `approval`, as `issue_read` says. A run of saved copies, the dashboard's first board, reads
that issue from the saved copies too. In every run, git fetches a PR's head commit that the primary
checkout lacks."""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cached_property, partial
from pathlib import Path
from typing import cast

from pydantic import TypeAdapter

from yesmerge.cli import remote_default_branch
from yesmerge.cli.approvals import live_issue_read, resolution_of
from yesmerge.cli.direction_events import PullRequestCommits, PullRequestRecords, events_of_signal
from yesmerge.cli.tier import tier_state_of
from yesmerge.cli.work_items import project_human_list, work_item_of_pr_or_branch
from yesmerge.config import load_machine_config
from yesmerge.domain import gate
from yesmerge.domain.approvals import IssueRead
from yesmerge.domain.direction import DIRECTION_CHECK_SIGNALS, SignalEvent, pull_requests_of_subjects
from yesmerge.domain.escapes import EscapeFacts, RepairFacts, escape_line_check, repair_reason
from yesmerge.domain.human_list import EffectiveList
from yesmerge.domain.intake import first_line
from yesmerge.domain.protected_paths import FileTexts, OwnPaths, ProtectedPathFacts, protected_paths_under
from yesmerge.domain.tiers import tier_label, tier_reason
from yesmerge.models import Project, YesMergeError
from yesmerge.models.approvals import ApprovalResolution
from yesmerge.models.challenges import Challenge
from yesmerge.models.deliveries import DeliveryFacts
from yesmerge.models.gate import CheckOutcome, GateCheck, GateResult
from yesmerge.models.github import (
    BACKLOG_LABEL,
    ChangedFile,
    CheckRun,
    Comparison,
    Issue,
    IssueReference,
    ListedIssue,
    OpenItem,
    PullRequest,
    PullRequestState,
    ReviewThread,
)
from yesmerge.models.tier_changes import Tier, TierState
from yesmerge.models.work import WorkItem
from yesmerge.origins import git, github
from yesmerge.project import ProjectConfig, default_branch_of, load_project_config
from yesmerge.services.github_cache import (
    BACKLOG_ISSUES,
    CHECK_RUNS,
    COMPARE,
    DIFF,
    DIFF_COMMENTS,
    FILES,
    ISSUE,
    ISSUE_KEY,
    MERGEABILITY,
    OPEN_ITEMS,
    OPEN_PULL_REQUESTS,
    REVIEW_THREADS,
    CachedKind,
    GithubCache,
    cached,
    comparison_kind,
)
from yesmerge.store.challenges import challenges_of_work_item
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.deliveries import deliveries_of_project
from yesmerge.store.evidence import evidence_at
from yesmerge.store.projects import project_of_repo, registered_project
from yesmerge.store.tier_changes import tier_changes_of

#: The exit code of a folder outside every registered project, and of an open PR list that GitHub
#: cannot give.
REFUSED = 2
_RESULTS = TypeAdapter(list[GateResult])


@dataclass(frozen=True)
class GateRequest:
    """The PRs to check, or every open PR, and how to print and read."""

    prs: tuple[int, ...]
    every_open: bool
    as_json: bool
    cached: bool


@dataclass(frozen=True)
class GateRun:
    """The facts that every PR of one run of the gate shares, each read at its first use."""

    connection: Connection
    project: Project
    config: ProjectConfig
    timeout: float
    now: datetime
    #: None reads GitHub live.
    cache: GithubCache | None
    max_age: timedelta

    def read[Answer](self, kind: CachedKind[Answer], key: str) -> Answer:
        """GitHub's answer of `kind` and `key`, through the cache when the run has one. Without a cache,
        the run asks GitHub at most once for each name of a kind and each key, the pair by which the
        cache keys its copies."""
        if self.cache is not None:
            return cached(self.cache, kind, key, self.max_age).answer
        answers = self._live_answers
        if (kind.name, key) not in answers:
            answers[kind.name, key] = kind.ask(self.project.repo, key, self.timeout)
        # The kind's name and the key name one type of answer, as they name one type of stored copy.
        return cast("Answer", answers[kind.name, key])

    @cached_property
    def _live_answers(self) -> dict[tuple[str, str], object]:
        """The live answer of each kind's name and key that `read` asked in the run."""
        return {}

    @cached_property
    def open_items(self) -> list[OpenItem]:
        """Every open issue and every open PR of the project, read once in the run."""
        return self.read(OPEN_ITEMS, "open")

    @cached_property
    def _backlog_issues(self) -> list[ListedIssue]:
        """Every issue of the project with the label `backlog`, open or closed, read live once in the
        run, with the retries of `github.issues_with_label`, so that a filing in an earlier run is
        never missed."""
        return github.issues_with_label(self.project.repo, BACKLOG_LABEL, "all", self.timeout)

    @cached_property
    def backlog_titles(self) -> frozenset[str]:
        """The title of every issue of `_backlog_issues`."""
        return frozenset(issue.title for issue in self._backlog_issues)

    @cached_property
    def open_backlog_titles(self) -> frozenset[str]:
        """The title of every open issue of `_backlog_issues`."""
        return frozenset(issue.title for issue in self._backlog_issues if issue.closed_at is None)

    @cached_property
    def default_branch(self) -> str:
        """The default branch. A run of saved copies takes the one that the saved list of open PRs names,
        since git asks the remote."""
        section, checkout = self.config.project, self.project.primary_checkout
        if self.cache is None:
            return default_branch_of(section, checkout, self.timeout)
        if self.cache.saved_only:
            return section.default_branch or self.read(OPEN_PULL_REQUESTS, "").default_branch
        return remote_default_branch.default_branch(section, checkout, self.timeout, self.max_age)

    @cached_property
    def deliveries(self) -> list[DeliveryFacts]:
        return deliveries_of_project(self.connection, self.project.id)

    @cached_property
    def human_list(self) -> EffectiveList:
        """The project's effective tier-human list, read once in the run."""
        return project_human_list(self.config)


@dataclass(frozen=True)
class PullRequestFacts:
    """The facts of one PR, each read at its first use."""

    run: GateRun
    number: int

    @cached_property
    def pull_request(self) -> PullRequest:
        return self.run.read(MERGEABILITY, str(self.number))

    @property
    def head(self) -> str:
        return self.pull_request.head_sha

    @cached_property
    def work_item(self) -> WorkItem:
        """The work item of the PR. The gate writes no PR number."""
        return work_item_of_pr_or_branch(
            self.run.connection, self.run.project, self.number, lambda: self.pull_request.head_branch
        )

    @cached_property
    def tier_state(self) -> TierState:
        return tier_state_of(self.run.connection, self.work_item)

    @property
    def tier(self) -> Tier:
        return self.tier_state.tier

    @cached_property
    def resolution(self) -> ApprovalResolution:
        """What decides the PR's approval, read once per run for the tier at which three checks read
        the PR."""
        return self.resolution_now()

    def resolution_now(self) -> ApprovalResolution:
        """What decides the PR's approval, read again at each call, as the delivery reads it right before
        its merge. In a merge decision the walk of the issues above the PR reads GitHub live."""
        return resolution_of(self.run.connection, self.work_item, issue_read(self.run))

    @property
    def checked_tier(self) -> Tier:
        """The tier at which `checkpoint`, `escalations_answered` and `direction` read the PR: tier auto
        for a PR whose items an issue's yes covers, since no human read it, and the PR's tier
        otherwise. While `approve_every_pr` is true, no issue's yes covers the PR. A walk that fails
        leaves the PR's tier, and the check `approval` fails on it."""
        if self.tier == "auto" or self.run.config.tiers.approve_every_pr:
            return self.tier
        try:
            resolution = self.resolution
            items = self._approval_items() if resolution.kind == "issue yes" else None
        except YesMergeError:
            return self.tier
        return "auto" if items is not None and items <= set(resolution.items) else self.tier

    @cached_property
    def files(self) -> list[ChangedFile]:
        """The PR's changed files. A list that GitHub may have cut raises."""
        return github.whole_file_list(self.run.read(FILES, str(self.number)), self.number)

    @cached_property
    def diff(self) -> str:
        """The PR's diff from GitHub, or from local git between the merge base and the head when
        GitHub refuses a diff this large."""
        try:
            return self.run.read(DIFF, str(self.number))
        except github.DiffTooLargeError:
            return self._local_diff()

    @cached_property
    def _comparison(self) -> Comparison:
        """The default branch compared with the PR's head."""
        return self.run.read(comparison_kind(self.run.default_branch), self.head)

    @property
    def merge_base(self) -> str:
        """The merge base of the PR's head and the default branch."""
        return self._comparison.merge_base

    @property
    def merge_text(self) -> str:
        """The PR's title, its body and the message of each of its commits, the texts whose closing words,
        such as `Closes #12`, GitHub follows at the merge. The message of the merge commit holds the title."""
        return "\n\n".join([self.pull_request.title, self.pull_request.body, *self._comparison.messages])

    def check_runs(self) -> list[CheckRun]:
        """The newest run of each check of each check suite at the PR's head, as `github.check_runs`
        gives them."""
        return self.run.read(CHECK_RUNS, self.head)

    @cached_property
    def threads(self) -> list[ReviewThread]:
        return self.run.read(REVIEW_THREADS, str(self.number))

    @cached_property
    def answers(self) -> list[Challenge]:
        """The answers of the challenger on the PR, read once per run."""
        return self.answers_now()

    def answers_now(self) -> list[Challenge]:
        """The answers of the challenger on the PR, read again at each call, as the delivery reads
        them right before its merge."""
        return challenges_of_work_item(self.run.connection, self.work_item.id)

    @cached_property
    def records(self) -> PullRequestRecords:
        """The records of the PR's events, with the primary checkout's git."""
        run = self.run
        return PullRequestRecords(
            run.connection,
            run.project,
            self.work_item,
            run.project.primary_checkout,
            run.timeout,
            project_config=run.config,
            read_issue=lambda number: run.read(ISSUE, f"{ISSUE_KEY}{number}"),
            read_diff_comments=lambda pr: run.read(DIFF_COMMENTS, str(pr)),
        )

    def escalation_events(self) -> list[SignalEvent]:
        """The events of the signal `escalation` on the PR."""
        return events_of_signal(self.records, "escalation")

    def direction_events(self) -> list[SignalEvent]:
        """The events of the signals of `DIRECTION_CHECK_SIGNALS` on the PR."""
        return [event for signal in DIRECTION_CHECK_SIGNALS for event in events_of_signal(self.records, signal)]

    @cached_property
    def other_deliveries(self) -> list[DeliveryFacts]:
        return [row for row in self.run.deliveries if row.work_item_id != self.work_item.id]

    @property
    def checkpoint_facts(self) -> gate.CheckpointFacts:
        return gate.CheckpointFacts(
            files=self.files,
            diff=self.diff,
            checkpoints=checkpoints_of(self.run.connection, self.work_item.id),
            test_paths=self.run.config.test_paths,
            head=self.head,
            merge_base=lambda: self.merge_base,
            binary_files_at_human=self.run.human_list.at_human("binary_files"),
            measures_complexity=self.run.config.complexity is not None,
        )

    @property
    def protected_path_facts(self) -> ProtectedPathFacts:
        run = self.run
        config = run.config
        comments = partial(github.conversation_comments, run.project.repo, self.number, run.timeout)
        return ProtectedPathFacts(
            files=self.files,
            config=config,
            texts_of=self._texts_of,
            own=OwnPaths(run.human_list.path_items(), comments),
        )

    def _texts_of(self, path: str) -> FileTexts:
        """The file's text at the merge base and at the head, from the primary checkout."""
        run = self.run
        commits = PullRequestCommits(run.project.primary_checkout, self.number, self.merge_base, self.head, run.timeout)
        return commits.texts_of(path)

    @property
    def escape_facts(self) -> EscapeFacts:
        """The facts of the check `escape_line`. `_state_of` reads the named PR's state."""
        run = self.run
        repair = RepairFacts(
            branch=self.pull_request.head_branch,
            read_issues=lambda: run.read(BACKLOG_ISSUES, ""),
        )
        return EscapeFacts(
            repo=run.project.repo,
            pr=self.number,
            body=self.pull_request.body,
            repair_reason=lambda: repair_reason(repair),
            state_of=self._state_of,
        )

    def _state_of(self, number: int) -> PullRequestState:
        """The state of the PR `number` on GitHub. When GitHub gives no answer, such as for a PR whose
        author's account GitHub hides, a merge of the PR in the history of the default branch proves the
        state. Without such a merge, the failed read raises."""
        try:
            return self.run.read(MERGEABILITY, str(number)).state
        except YesMergeError:
            if self._merged_in_history(number):
                return "MERGED"
            raise

    def _merged_in_history(self, number: int) -> bool:
        run = self.run
        ref = f"origin/{run.default_branch}"
        subjects = git.subjects_naming(run.project.primary_checkout, ref, f"#{number}", run.timeout)
        return number in pull_requests_of_subjects(subjects)

    @property
    def approval_facts(self) -> gate.ApprovalFacts:
        return gate.ApprovalFacts(
            pr=self.number,
            resolution=self.resolution_now,
            head=self.head,
            carried_migrations=self.carried_migrations,
            paths_changed_since=self._paths_changed_since,
            items=self._approval_items,
            answers=self.answers_now,
            approve_every_pr=self.run.config.tiers.approve_every_pr,
        )

    def _approval_items(self) -> frozenset[int] | None:
        """The PR's items of the tier-human list, as `gate.approval_items` gives them."""
        newest = tier_changes_of(self.run.connection, self.work_item.id)[-1]
        body = self.pull_request.body
        prefixes = self.run.config.process_document_paths
        human_list = self.run.human_list
        return gate.approval_items(
            gate.ItemFacts(
                human_list=human_list,
                quoted_item=tier_reason(newest, first_line(body), human_list).item,
                carried_migrations=self.carried_migrations,
                body=body,
                changes_a_protected_path=any(protected_paths_under(file, prefixes) for file in self.files),
                carries_a_binary_file=bool(gate.binary_paths(self.diff)),
            )
        )

    @property
    def manifest_facts(self) -> gate.ManifestFacts:
        return gate.ManifestFacts(
            repo=self.run.project.repo,
            merge_text=lambda: self.merge_text,
            files=self.files,
            text_at_head=self._text_at_head,
        )

    def _text_at_head(self, path: str) -> str:
        """The file's text at the head, from the primary checkout after a fetch of the head."""
        checkout, timeout = self.run.project.primary_checkout, self.run.timeout
        git.fetch_commit(checkout, self.head, timeout)
        return git.file_at_ref(checkout, self.head, path, timeout)

    @property
    def carried_migrations(self) -> tuple[str, ...]:
        return gate.carried_migrations(self.files, self.run.config.deliver.migrations)

    def _paths_changed_since(self, commit: str) -> tuple[str, ...]:
        """The paths changed between `commit` and the head. A list that GitHub may have cut raises, so
        no changed file goes unseen."""
        paths = self.run.read(COMPARE, f"{commit}..{self.head}")
        if len(paths) >= github.COMPARE_FILE_LIMIT:
            raise YesMergeError(
                f"GitHub lists only the first {github.COMPARE_FILE_LIMIT} files changed since {commit[:8]}, "
                "so a changed migration file may be missing"
            )
        return paths

    def _local_diff(self) -> str:
        """The PR's diff from the primary checkout."""
        run = self.run
        return PullRequestCommits(
            run.project.primary_checkout, self.number, self.merge_base, self.head, run.timeout
        ).diff()


def issue_read(run: GateRun) -> IssueRead:
    """The read of an issue in the gate's walk of `resolution_of`. A run without a cache, as the gate's
    merge decision and the delivery run, asks GitHub at each read, so that the delivery's last read of
    the approval sees a parent that moved during the delivery. A run with a cache, the board's, reads
    an issue of its project through the cache, and an issue of another registered project live. A run of
    saved copies reads each issue from the saved copies of the issue's project."""
    if run.cache is None:
        return live_issue_read(run.timeout)

    if run.cache.saved_only:
        return cached_issue_read(run)

    def read(reference: IssueReference) -> Issue:
        if reference.repo == run.project.repo:
            return run.read(ISSUE, f"{ISSUE_KEY}{reference.number}")
        return github.issue(reference.repo, reference.number, run.timeout)

    return read


def cached_issue_read(run: GateRun) -> IssueRead:
    """The read of an issue through the board's cache of the issue's registered repository, which reads
    GitHub at most once in the board's maximum age, for a reader that decides no merge."""

    def read(reference: IssueReference) -> Issue:
        same = reference.repo == run.project.repo
        project = run.project if same else project_of_repo(run.connection, reference.repo)
        saved_only = run.cache is not None and run.cache.saved_only
        cache = GithubCache(run.connection, project, run.timeout, saved_only=saved_only)
        return cached(cache, ISSUE, f"{ISSUE_KEY}{reference.number}", run.max_age).answer

    return read


_Rule = Callable[[PullRequestFacts], CheckOutcome]
#: The checks after `tier_history`, in the order of the old gate's table.
_CHECKS: tuple[tuple[str, _Rule], ...] = (
    ("intake_line", lambda pr: gate.intake_line(pr.pull_request.body, pr.tier_state.intake, pr.run.human_list)),
    (
        "issue_stays_open",
        lambda pr: gate.issue_stays_open(pr.run.project.repo, pr.pull_request.head_branch, lambda: pr.merge_text),
    ),
    ("escape_line", lambda pr: escape_line_check(pr.escape_facts)),
    ("checkpoint", lambda pr: gate.checkpoint(pr.tier, pr.checked_tier, lambda: pr.checkpoint_facts)),
    (
        "protected_paths",
        lambda pr: gate.answered_protected_paths(pr.tier, pr.number, pr.protected_path_facts, pr.answers),
    ),
    ("review_clean", lambda pr: gate.review_clean(pr.threads)),
    (
        "escalations_answered",
        lambda pr: gate.escalations_answered(pr.checked_tier, pr.number, pr.escalation_events, pr.answers),
    ),
    ("direction", lambda pr: gate.direction(pr.checked_tier, pr.number, pr.direction_events, pr.answers)),
    ("approval", lambda pr: gate.approval(pr.tier, pr.approval_facts)),
    (
        "evidence",
        lambda pr: gate.evidence(
            pr.files,
            evidence_at(pr.run.connection, pr.work_item.id, pr.head),
            pr.run.config.checks,
        ),
    ),
    ("ci_jobs", lambda pr: gate.ci_jobs(pr.number, pr.run.config.checks, pr.check_runs)),
    ("manifest", lambda pr: gate.manifest(pr.run.config.project.plans_dir, lambda: pr.manifest_facts)),
    (
        "migrations",
        lambda pr: gate.migrations(pr.run.config.deliver.migrations, pr.carried_migrations, pr.other_deliveries),
    ),
    (
        "mergeable",
        lambda pr: gate.mergeable(pr.pull_request, pr.run.default_branch, unsettled_passes=pr.run.cache is not None),
    ),
    ("previous_delivery", lambda pr: gate.previous_delivery(pr.other_deliveries)),
)


def check(request: GateRequest) -> int:
    """Print the gate of each PR. The table exits 1 when a PR fails, and the JSON exits 0 whenever
    the gate ran."""
    timeout = load_machine_config().call_timeout_seconds
    with open_database() as connection:
        try:
            project = registered_project(connection, git.primary_checkout(Path.cwd(), timeout))
        except YesMergeError as error:
            return _refuse(error)
        run = new_run(connection, project, cached=request.cached)
        try:
            results = _results(run, None if request.every_open else request.prs)
        except YesMergeError as error:
            return _refuse(error)
    if request.as_json:
        print(_RESULTS.dump_json(results).decode())
        return 0
    print(
        "\n\n".join(
            f"#{result.pr}\n{gate_table(result)}" if len(results) > 1 else gate_table(result) for result in results
        )
    )
    return 0 if all(result.passed for result in results) else 1


def new_run(connection: Connection, project: Project, *, cached: bool) -> GateRun:
    """One run of the gate over the project. With `cached`, GitHub is read through the board's
    cache, which a merge decision never does."""
    machine = load_machine_config()
    timeout = machine.call_timeout_seconds
    return GateRun(
        connection=connection,
        project=project,
        config=load_project_config(project.primary_checkout),
        timeout=timeout,
        now=datetime.now(UTC),
        cache=GithubCache(connection, project, timeout) if cached else None,
        max_age=timedelta(minutes=machine.board_max_age_minutes),
    )


def _results(run: GateRun, prs: Sequence[int] | None) -> list[GateResult]:
    """The gate of each PR of `prs`, or of every open PR from one read of the open PR list."""
    if prs is None:
        prs = [pull.number for pull in run.read(OPEN_PULL_REQUESTS, "").pull_requests]
    return [evaluate(PullRequestFacts(run, pr)) for pr in prs]


def evaluate(pr: PullRequestFacts) -> GateResult:
    """Every check of the gate at the PR's head. A PR without a tier runs no check after `tier_history`."""
    first = _outcome(lambda: gate.tier_history(pr.tier_state))
    checks = [GateCheck(name="tier_history", **first.model_dump())]
    if first.passed:
        checks += [GateCheck(name=name, **_outcome(partial(rule, pr)).model_dump()) for name, rule in _CHECKS]
    return GateResult(
        pr=pr.number,
        head=_outcome_or_empty(lambda: pr.head),
        tier=pr.tier if first.passed else None,
        passed=all(check.passed for check in checks),
        checks=tuple(checks),
    )


def gate_table(result: GateResult) -> str:
    """The old gate's table: one line per check, then the verdict at the head."""
    width = max(len(check.name) for check in result.checks)
    lines = [
        f"{check.name.ljust(width)}  {'PASS' if check.passed else 'FAIL'}  {check.detail}" for check in result.checks
    ]
    tier = "no tier" if result.tier is None else tier_label(result.tier)
    verdict = "PASS — mergeable" if result.passed else "FAIL — not mergeable"
    return "\n".join([*lines, f"{tier} @ {result.head[:8]}: {verdict}"])


def _outcome(rule: Callable[[], CheckOutcome]) -> CheckOutcome:
    """The check's outcome, or its failure when a read it made failed. The error names the read."""
    try:
        return rule()
    except YesMergeError as error:
        return CheckOutcome(passed=False, detail=str(error))


def _outcome_or_empty(read: Callable[[], str]) -> str:
    try:
        return read()
    except YesMergeError:
        return ""


def _refuse(error: YesMergeError) -> int:
    print(f"yesmerge: {error}", file=sys.stderr)
    return REFUSED
