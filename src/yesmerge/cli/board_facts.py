"""The facts of the dashboard's board, gathered for one project at one moment:
the plans of parent issues when the caller asks, GitHub through the run's cache, the gate of each open
PR, the local worktrees, the rows of the database, the session list with the process table, and the
transcripts.
The gathering writes only the cached GitHub copies."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from yesmerge.cli.gate import GateRun, PullRequestFacts, evaluate
from yesmerge.domain.after_the_merge import after_the_merge_commands, lines_above_the_commands
from yesmerge.domain.backlog import parse_body
from yesmerge.domain.board import asks_before_a_pull_request, runs_as_a_worker
from yesmerge.domain.deliveries import OBSERVATION_SOURCE, open_after_the_merge, production_check_title
from yesmerge.domain.intake import first_line
from yesmerge.domain.kinds import backlog_branch, backlog_issue, issue_plan_name
from yesmerge.domain.runner import relaunches_today
from yesmerge.domain.tiers import moving_answer, tier_state
from yesmerge.domain.turn_end import standing_turn_end_line
from yesmerge.domain.wedge import activity_at_open, in_turn, wedge_verdict, worker_activity
from yesmerge.models import ClaudeSession, ProcessRow
from yesmerge.models.answers import HumanAnswer
from yesmerge.models.board import (
    BoardFacts,
    BranchFacts,
    Holder,
    IssuePlanFacts,
    LastTurn,
    MergedTaskFacts,
    WorkerActivity,
)
from yesmerge.models.challenges import Signal
from yesmerge.models.deliveries import DeliveryFacts
from yesmerge.models.gate import GateResult
from yesmerge.models.github import Branch, IssueSummary, OpenPullRequest
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.tier_changes import TierState
from yesmerge.models.work import Lease, WorkItem
from yesmerge.origins import claude, git, github, processes, transcripts
from yesmerge.services.github_cache import (
    BACKLOG_ISSUES,
    BRANCHES,
    CHECK_RUNS,
    DIFF,
    FILES,
    ISSUE,
    ISSUE_KEY,
    MERGEABILITY,
    OPEN_PULL_REQUESTS,
    PULL_REQUEST,
    REVIEW_THREADS,
    SUB_ISSUES,
    SUB_ISSUES_KEY,
    calls_for_stale_copies,
    refresh_copies,
)
from yesmerge.store.approvals import approvals_of
from yesmerge.store.challenges import challenge_of_id
from yesmerge.store.connection import Connection
from yesmerge.store.human_answers import newest_answer
from yesmerge.store.launch_notes import launch_notes_of_project
from yesmerge.store.reviews import review_status
from yesmerge.store.tier_changes import tier_changes_of
from yesmerge.store.work import leases_of, open_work_items, work_items_of_branch


@dataclass(frozen=True)
class SeenProcesses:
    """The session list and the process table, as one read of each saw them."""

    sessions: Sequence[ClaudeSession]
    table: Sequence[ProcessRow]

    @classmethod
    def read(cls, timeout: float) -> SeenProcesses:
        return cls(sessions=claude.session_list(timeout), table=processes.process_table(timeout))


@dataclass(frozen=True)
class _Reads:
    """What the facts of every branch share, each read once."""

    run: GateRun
    open_pull_requests: Mapping[str, OpenPullRequest]
    worktrees: Mapping[str, Path]
    sessions: Mapping[str, ClaudeSession]
    process_table: Sequence[ProcessRow]
    launch_notes: Mapping[str, LaunchNote]
    transcript_scan: transcripts.TranscriptScan
    #: The open delivery of each branch after its merge. Empty without the plans of parent issues.
    merged_tasks: Mapping[str, MergedTaskFacts]


def board_facts(run: GateRun, seen: SeenProcesses, *, with_issue_plans: bool = False) -> BoardFacts:
    """Every fact the board reads of the run's project, with the sessions and the processes as `seen`
    saw them. `with_issue_plans` reads the plans of parent issues too, with the facts of their
    sub-issues' branches, and the open deliveries after the merge. An unreadable worktree list or
    open PR list refuses the board."""
    connection, project = run.connection, run.project
    open_pull_requests = run.read(OPEN_PULL_REQUESTS, "").pull_requests
    _refresh_pull_request_copies(run, open_pull_requests)
    reads = _Reads(
        run=run,
        open_pull_requests={pull.head_branch: pull for pull in open_pull_requests},
        worktrees=git.worktrees(project.primary_checkout, run.timeout),
        sessions={session.session_id: session for session in seen.sessions},
        process_table=seen.table,
        launch_notes={note.branch: note for note in launch_notes_of_project(connection, project.id)},
        transcript_scan=transcripts.scan_transcripts(),
        merged_tasks=_merged_tasks(run, seen.table) if with_issue_plans else {},
    )
    issue_plans = _issue_plans(run) if with_issue_plans else ()
    sub_issue_branches = [backlog_branch(issue.number) for plan in issue_plans for issue in plan.sub_issues]
    task_branches = run.read(BRANCHES, " ".join(sub_issue_branches)) if sub_issue_branches else {}
    branches = {name: _branch_facts(reads, name, branch) for name, branch in task_branches.items()}
    for name in (*reads.open_pull_requests, *reads.merged_tasks):
        branches.setdefault(name, _branch_facts(reads, name, None))
    other_work_branches: dict[str, BranchFacts] = {}
    for item in open_work_items(connection, project.id):
        if item.branch not in branches:
            facts = _branch_facts(reads, item.branch, None)
            listed = branches if asks_before_a_pull_request(facts) else other_work_branches
            listed[item.branch] = facts
    return BoardFacts(
        now=run.now,
        issue_plans=issue_plans,
        open_pull_requests=open_pull_requests,
        branches=branches,
        other_work_branches=other_work_branches,
        deliveries=tuple(run.deliveries),
    )


def _merged_tasks(run: GateRun, table: Sequence[ProcessRow]) -> dict[str, MergedTaskFacts]:
    """The facts of each open delivery after its merge, by branch. The production-check issue of the
    supervisor step does not count, because the step files one also while a command still waits for the
    human."""
    live = {(process.pid, process.started_at) for process in table}
    checks = {
        issue.title for issue in run.read(BACKLOG_ISSUES, "") if parse_body(issue.body).source != OBSERVATION_SOURCE
    }
    tasks: dict[str, MergedTaskFacts] = {}
    for row in open_after_the_merge(run.deliveries):
        title, body = _title_and_body(run, row)
        tasks[row.branch] = MergedTaskFacts(
            row=row,
            owner_lives=(row.owner_pid, row.owner_started_at) in live,
            pr_title=title,
            commands=after_the_merge_commands(body),
            lines_above=lines_above_the_commands(body),
            production_check=production_check_title(row.pr_number) in checks,
        )
    return tasks


def _title_and_body(run: GateRun, row: DeliveryFacts) -> tuple[str, str]:
    """The title and the body of the delivered PR. A PR that is gone from GitHub gives the branch's name
    and no body."""
    try:
        pull = run.read(PULL_REQUEST, str(row.pr_number))
    except github.PullRequestGoneError:
        return row.branch, ""
    return pull.title, pull.body


def _refresh_pull_request_copies(run: GateRun, pulls: Sequence[OpenPullRequest]) -> None:
    """Ask GitHub in parallel for each stale copy that the gate reads of each open PR: the PR, its files,
    its diff, its review threads, the issue of its backlog branch, and the check runs at its head when
    the project names a CI job. The gate of each PR then finds them young. A run without a cache keeps
    no copy, and asks nothing ahead."""
    cache = run.cache
    if cache is None:
        return
    numbers = [str(pull.number) for pull in pulls]
    issues = [f"{ISSUE_KEY}{issue}" for pull in pulls if (issue := backlog_issue(pull.head_branch)) is not None]
    checks = run.config.checks
    heads = [pull.head_sha for pull in pulls] if checks is not None and checks.ci_jobs else []
    refresh_copies(
        cache,
        [
            *calls_for_stale_copies(cache, MERGEABILITY, numbers, run.max_age),
            *calls_for_stale_copies(cache, FILES, numbers, run.max_age),
            *calls_for_stale_copies(cache, DIFF, numbers, run.max_age),
            *calls_for_stale_copies(cache, REVIEW_THREADS, numbers, run.max_age),
            *calls_for_stale_copies(cache, ISSUE, issues, run.max_age),
            *calls_for_stale_copies(cache, CHECK_RUNS, heads, run.max_age),
        ],
    )


def _issue_plans(run: GateRun) -> tuple[IssuePlanFacts, ...]:
    """The plan of each open issue that has a sub-issue, and of each ancestor of an open backlog issue at
    every level of sub-issues, in the order of their numbers, with every sub-issue of the parent."""
    names = issue_plan_names(run, run.read(BACKLOG_ISSUES, ""))
    return tuple(
        IssuePlanFacts(parent=parent, name=name, sub_issues=tuple(run.read(SUB_ISSUES, f"{SUB_ISSUES_KEY}{parent}")))
        for parent, name in names.items()
    )


def issue_plan_names(run: GateRun, issues: Iterable[IssueSummary]) -> dict[int, str]:
    """The plan name of each open issue that has a sub-issue, and of each ancestor of the issues of `issues`,
    its parent, the parent's parent and so on, by the parent's number, in the order of the numbers. A
    parent may lack the label `backlog`, so the list of the open items gives the parent's title. GitHub
    is also read for the parent of each ancestor that `issues` does not hold."""
    ancestors = _ancestors(run, {issue.number: issue.parent for issue in issues})
    open_parents = {item.number for item in run.open_items if item.sub_issues is not None and item.sub_issues.total > 0}
    titles = {item.number: item.title for item in run.open_items}
    return {number: issue_plan_name(number, titles.get(number)) for number in sorted(ancestors | open_parents)}


def _ancestors(run: GateRun, parents: Mapping[int, int | None]) -> set[int]:
    """Every ancestor of the issues of `parents`, which holds the parent of each issue, or None. The parent
    of an ancestor that `parents` lacks comes from GitHub."""
    found: set[int] = set()
    unread = [parent for parent in parents.values() if parent is not None]
    while unread:
        number = unread.pop()
        if number in found:
            continue
        found.add(number)
        above = parents[number] if number in parents else run.read(ISSUE, f"{ISSUE_KEY}{number}").parent
        if above is not None:
            unread.append(above)
    return found


def newest_lease_with_transcript(
    leases: Sequence[Lease], lookup: transcripts.TranscriptLookup = transcripts
) -> Lease | None:
    """The newest lease whose session has a transcript in `lookup`. A session whose launch failed before
    its first turn has none."""
    return next(
        (
            lease
            for lease in reversed(leases)
            if lease.session_id is not None and lookup.transcript_files(lease.session_id)
        ),
        None,
    )


def newest_session(leases: Sequence[Lease], lookup: transcripts.TranscriptLookup = transcripts) -> str | None:
    """The session of the newest lease whose session has a transcript in `lookup`, which holds the work's
    last turn."""
    lease = newest_lease_with_transcript(leases, lookup)
    return None if lease is None else lease.session_id


def _branch_facts(reads: _Reads, name: str, task_branch: Branch | None) -> BranchFacts:
    """The facts of one branch: the branch of a sub-issue as GitHub lists it, or with `task_branch` None
    a branch on no plan."""
    connection = reads.run.connection
    items = work_items_of_branch(connection, reads.run.project.id, name)
    item = items[-1] if items else None
    leases = [] if item is None else leases_of(connection, item.id)
    open_lease = next((lease for lease in leases if lease.ended_at is None), None)
    session = newest_session(leases, reads.transcript_scan)
    turn = _turn_of(session, reads.transcript_scan)
    answer = None if item is None else newer_answer(connection, item, leases, turn)
    opened = session if answer is None else answer.said_in_session
    opened_turn = turn if answer is None else _turn_of(opened, reads.transcript_scan)
    holder_turn = turn if open_lease is not None and open_lease.session_id == session else None
    pull = reads.open_pull_requests.get(name)
    facts = None if pull is None else PullRequestFacts(reads.run, pull.number)
    result = None if facts is None else evaluate(facts)
    tier = None if item is None else _tier(connection, item)
    return BranchFacts(
        branch=name,
        pull_requests=() if task_branch is None else task_branch.pull_requests,
        worktree=name in reads.worktrees,
        pushed=task_branch is None or task_branch.exists,
        work_item=item,
        tier=tier,
        tier_signal=_tier_signal(connection, reads.run.project.id, tier),
        intake_line=_intake_line(facts, result),
        approvals=() if item is None else tuple(approvals_of(connection, item.id)),
        gate=result,
        clean_review=_clean_review(connection, item, result),
        holder=_holder(reads, open_lease, holder_turn),
        held_since=None if open_lease is None else open_lease.started_at,
        session=session,
        worker_activity=_worker_activity(reads, session),
        open_activity=_open_activity(reads, opened, opened_turn),
        acted_at=_acted_at(reads, session),
        last_turn=turn,
        newer_answer=answer,
        relaunches_today=len(relaunches_today(leases, reads.run.now)),
        launch_note=reads.launch_notes.get(name),
        delivery=reads.merged_tasks.get(name),
    )


def newer_answer(  # noqa: PLR0913 -- one model of the leases and the turn would serve only the two callers
    connection: Connection, item: WorkItem, leases: Sequence[Lease], turn: LastTurn | None
) -> HumanAnswer | None:
    """The newest answer of `yesmerge answer` on the issue of the item's `backlog/<n>` branch or on
    the item's PR, when the human said it after the item started, after the start of each lease of
    `leases` that a session took, and after `turn`, the item's last turn. A worker that a lease started
    after the answer reads the answer in its prompt. A launch that failed before its worker started
    leaves a lease that no session took. None otherwise."""
    numbers = [number for number in (backlog_issue(item.branch), item.pr_number) if number is not None]
    answer = newest_answer(connection, item.project_id, numbers) if numbers else None
    moments = [item.started_at, *(lease.started_at for lease in leases if lease.session_id is not None)]
    if turn is not None:
        moments.append(turn.at)
    return answer if answer is not None and answer.said_at > max(moments) else None


def _tier(connection: Connection, item: WorkItem) -> TierState | None:
    rows = tier_changes_of(connection, item.id)
    return tier_state(item.pr_number, item.branch, rows) if rows else None


def _tier_signal(connection: Connection, project_id: int, tier: TierState | None) -> Signal | None:
    """The signal of the challenger's answer that made the newest move of `tier`, or None when no
    stored answer made the move."""
    answer_id = None if tier is None else moving_answer(tier.reason)
    return None if answer_id is None else challenge_of_id(connection, project_id, answer_id).signal


def _clean_review(connection: Connection, item: WorkItem | None, result: GateResult | None) -> bool:
    """Whether a clean review covers the head of the open PR. A PR that GitHub could not give has no head."""
    if item is None or result is None or not result.head:
        return False
    return review_status(connection, item.id, result.head).clean_review


def _intake_line(facts: PullRequestFacts | None, result: GateResult | None) -> str:
    """The intake line of the open PR, or empty when the gate found no head because GitHub could not
    give the PR."""
    if facts is None or result is None or not result.head:
        return ""
    return first_line(facts.pull_request.body)


def _holder(reads: _Reads, lease: Lease | None, turn: LastTurn | None) -> Holder | None:
    """The session of the open lease, when the session list lists it. A claim that no session took has none.
    `turn` is the standing turn-end line of the lease's session, by `standing_turn_end_line`."""
    session = None if lease is None or lease.session_id is None else reads.sessions.get(lease.session_id)
    if session is None:
        return None
    now, table = reads.run.now, reads.process_table
    markers = reads.run.config.runner.job_command_markers
    progress = claude.last_progress_of(session)
    alive = claude.has_live_process(session)
    return Holder(
        # A background command that the worker left keeps the CLI from reading a worker at its gate as idle.
        # A new turn reads as not running until the model's first response of that turn.
        runs_as_worker=(turn is None or not turn.last_response)
        and runs_as_a_worker(session, progress, table, now, project_markers=markers),
        interactive=alive and session.kind == "interactive",
        in_turn=alive and in_turn(session),
        wedge=wedge_verdict(session, progress, table, now, project_markers=markers),
    )


def _worker_activity(reads: _Reads, session_id: str | None) -> WorkerActivity | None:
    """What the live background process of the session does, by the rule of `worker_activity`."""
    listed = None if session_id is None else reads.sessions.get(session_id)
    return worker_activity(listed, reads.process_table, reads.run.config.runner.job_command_markers)


def _open_activity(reads: _Reads, session_id: str | None, turn: LastTurn | None) -> WorkerActivity | None:
    """What a stop of the live background process of the session interrupts, by the rule of
    `activity_at_open`. `turn` is the standing turn-end line of the session, by `standing_turn_end_line`."""
    listed = None if session_id is None else reads.sessions.get(session_id)
    turn_end_line = turn.turn_end_line if turn is not None and turn.last_response else None
    markers = reads.run.config.runner.job_command_markers
    return activity_at_open(listed, reads.process_table, markers, turn_end_line)


def _acted_at(reads: _Reads, session_id: str | None) -> datetime | None:
    """When the session last acted, by `last_activity`. A session that the session list no longer
    lists has only its transcript."""
    if session_id is None:
        return None
    listed = reads.sessions.get(session_id)
    scan = reads.transcript_scan
    return scan.last_record_at(session_id) if listed is None else claude.last_activity(listed, scan)


def last_turn(leases: Sequence[Lease]) -> LastTurn | None:
    """The standing turn-end line of the work item, by `standing_turn_end_line`, of the session of the
    newest lease whose session has a transcript."""
    return _turn_of(newest_session(leases), transcripts)


def last_turn_of_session(session: str) -> LastTurn | None:
    """The standing turn-end line of the session, by `standing_turn_end_line`, as its transcript holds it."""
    return _turn_of(session, transcripts)


def _turn_of(session: str | None, lookup: transcripts.TranscriptLookup) -> LastTurn | None:
    """The standing turn-end line of the session in `lookup`, by `standing_turn_end_line`."""
    found = None if session is None else standing_turn_end_line(lookup.response_texts(session))
    return (
        None
        if found is None
        else LastTurn(turn_end_line=found.line, at=found.at, text=found.text, last_response=found.last_response)
    )
