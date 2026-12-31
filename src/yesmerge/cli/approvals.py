"""`yesmerge approve`, `hold` and `approval show`: the human's yes and hold of PRs. Each command
acts on the project whose repository holds the current folder. `approve` and `hold` find the work
item of a PR through `work_item_of_pr` of `yesmerge.cli.work_items`, and `approval show` through
`numbered_work_item_of_pr`. `approve` also takes a PR of another registered project. The quote check
finds the human's message in the calling session, or in a checkout of the command's projects: the
current folder's project, and the project of each PR or issue that the command names."""

import os
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime

from pydantic import TypeAdapter

from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.cli.note import project_database
from yesmerge.cli.work_items import numbered_work_item_of_pr, work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.approvals import (
    QUOTE_WINDOW,
    IssueRead,
    Quote,
    approval_resolution,
    approval_state,
    approval_states,
    interactive_messages,
    issue_yes_items,
    items_text,
    listed_text,
    matching_messages,
    split_by_place,
    the_quoted_message,
    walked_issues,
)
from yesmerge.domain.backlog import HOLD_LABEL
from yesmerge.domain.display import local_time
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.models import Project, YesMergeError
from yesmerge.models.approvals import (
    Approval,
    ApprovalResolution,
    ApprovalState,
    ApprovedHead,
    HumanMessage,
    HumanWords,
    IssueApproval,
    NewHold,
    NewIssueDecision,
    NewYes,
    QuotedMessages,
)
from yesmerge.models.deliveries import DeliveryFacts
from yesmerge.models.github import IssueReference, PullReference
from yesmerge.models.work import WorkItem
from yesmerge.origins import git, github, transcripts
from yesmerge.store.approvals import (
    add_holds,
    add_issue_decisions,
    add_yes,
    approvals_of,
    approvals_of_open_work_items,
    newest_issue_row,
)
from yesmerge.store.connection import Connection
from yesmerge.store.deliveries import deliveries_of_project
from yesmerge.store.projects import list_projects, project_of_repo

_STATES = TypeAdapter(list[ApprovalState])
_CLOCK = "%H:%M"


def approve(prs: Sequence[PullReference], quote: Quote) -> int:
    """Record the yes of the quoted message on each PR, with the PR's head read live from GitHub.
    The PRs may belong to several registered projects. The quote check takes the current folder's
    project and each PR's project as the command's projects. The command checks every PR before it
    writes any."""
    timeout = load_machine_config().call_timeout_seconds
    now = datetime.now(UTC)
    with project_database() as (connection, current):
        pulls = dict.fromkeys(
            (current if pr.repo is None else project_of_repo(connection, pr.repo), pr.number) for pr in prs
        )
        items = {(project, number): work_item_of_pr(connection, project, number, timeout) for project, number in pulls}
        projects = dict.fromkeys([current, *(project for project, _ in pulls)])
        message = _checked_words(projects, quote, now, timeout)
        heads = {
            _pull_name(current, project, number): ApprovedHead(
                work_item_id=item.id,
                repo=project.repo,
                pr=number,
                head_sha=github.pull_request(project.repo, number, timeout).head_sha,
            )
            for (project, number), item in items.items()
        }
        yes = NewYes(message=message, heads=tuple(heads.values()), recorded_at=now)
        written = {row.work_item_id for row in add_yes(connection, yes)}
    recorded = [name for name, head in heads.items() if head.work_item_id in written]
    before = [name for name, head in heads.items() if head.work_item_id not in written]
    said = f"from your message at {_clock(message.said_at)}"
    if recorded:
        print(f"recorded your yes on {listed_text(recorded)}, {said}")
    if before:
        print(f"your yes on {listed_text(before)}, {said}, was recorded before")
    return 0


def approve_issues(issues: Sequence[PullReference], quote: Quote, named: Sequence[int]) -> int:
    """Record the yes of the quoted message on each issue, which covers each PR of the issue and of
    every issue below it, except in a project whose `approve_every_pr` is true. The yes covers the
    default items and the items `named`. The quote check takes the current folder's project and
    each issue's project as the command's projects. After each row, remove the label `hold` from the
    issue and post the comment that mirrors the row."""
    timeout = load_machine_config().call_timeout_seconds
    now = datetime.now(UTC)
    covered = issue_yes_items(named)
    with project_database() as (connection, current):
        by_project = _issues_by_project(connection, current, issues)
        message = _checked_words([current, *by_project], quote, now, timeout)
        decision = NewIssueDecision(
            message=message,
            project_id=current.id,
            issue_numbers=(),
            decision="yes",
            items=covered,
            source="command",
            recorded_at=now,
        )
        written = _write_issue_decision(connection, by_project, decision)
    said = f"from your message at {_clock(message.said_at)}"
    _print_and_mirror(
        written, lambda issue, row: f"recorded your yes on issue {issue}, {items_text(row.items)}, {said}", timeout
    )
    if not written:
        print(f"your yes on these issues, {said}, was recorded before")
    return 0


def hold_issues(issues: Sequence[PullReference], quote: Quote | None) -> int:
    """Record a hold on each issue whose newest row is not a hold. The hold stops each PR of the issue
    and of every issue below it until a newer yes on the issue. The hold carries the human's words as
    `hold` carries them for a PR."""
    timeout = load_machine_config().call_timeout_seconds
    now = datetime.now(UTC)
    with project_database() as (connection, current):
        by_project = _issues_by_project(connection, current, issues)
        typed = (
            [] if quote is None else interactive_messages(_quoted([current, *by_project], quote, now, timeout).counted)
        )
        caller = os.environ.get(CALLER_SESSION_VARIABLE, "")
        message = _words(typed[0]) if len(typed) == 1 else HumanWords(said_at=now, words="", said_in_session=caller)
        decision = NewIssueDecision(
            message=message,
            project_id=current.id,
            issue_numbers=(),
            decision="hold",
            items=(),
            source="command",
            recorded_at=now,
        )
        written = _write_issue_decision(connection, by_project, decision)
    _print_and_mirror(written, lambda issue, _row: f"held issue {issue} and each PR under it", timeout)
    if not written:
        print("the issues are held already")
    return 0


def mirror_issue_row(repo: str, row: IssueApproval, timeout: float) -> list[str]:
    """After a yes remove the label `hold` from the issue, then post the comment that mirrors the yes or
    the hold. A failed write keeps the row, which decides: the function returns one line per failure."""
    failures = [lift_hold_label(repo, row.issue_number, timeout)] if row.decision == "yes" else []
    failures.append(mirror_comment(repo, row, timeout))
    return [failure for failure in failures if failure is not None]


def lift_hold_label(repo: str, number: int, timeout: float) -> str | None:
    """Remove the label `hold` from the issue after a yes, or say that the label stays when the write
    failed. The yes stands either way."""
    try:
        if HOLD_LABEL in github.issue(repo, number, timeout).labels:
            github.remove_label(repo, number, HOLD_LABEL, timeout)
    except YesMergeError as error:
        return f"the yes stands, and the label {HOLD_LABEL} of {repo}#{number} stays: {error}"
    return None


def mirror_comment(repo: str, row: IssueApproval, timeout: float) -> str | None:
    """Post the comment that mirrors the row on its issue, or say that the issue got none when the post
    failed. The row stands either way."""
    try:
        github.add_comment(repo, row.issue_number, _mirror_text(row), timeout)
    except YesMergeError as error:
        return f"the {row.decision} stands, and {repo}#{row.issue_number} got no comment: {error}"
    return None


def _mirror_text(row: IssueApproval) -> str:
    """The comment that tells the readers of the issue what the row decided."""
    when = row.said_at.astimezone().strftime("%Y-%m-%d %H:%M")
    source = {"dashboard": " on the dashboard", "command": " in their words" if row.words else ""}[row.source]
    if row.decision == "hold":
        return (
            f"The human held this issue{source} at {when}. Each PR of this issue and of every issue below it "
            "waits until a newer yes on this issue."
        )
    if not row.items:
        return (
            f"The human said yes on this issue{source} at {when}, covering no item of the tier-human list. The yes "
            "lifts a hold on this issue and approves no PR."
        )
    return (
        f"The human said yes on this issue{source} at {when}, covering {items_text(row.items)} of the "
        "tier-human list. The yes covers each PR of this issue and of every issue below it. In a project "
        "whose `approve_every_pr` is true, the yes covers no PR."
    )


def _write_issue_decision(
    connection: Connection, by_project: Mapping[Project, tuple[int, ...]], decision: NewIssueDecision
) -> list[tuple[Project, IssueApproval]]:
    """Write `decision` on the issues of each project in one transaction, and return each written row
    with the project of its issue."""
    rows = add_issue_decisions(
        connection,
        [
            decision.model_copy(update={"project_id": project.id, "issue_numbers": numbers})
            for project, numbers in by_project.items()
        ],
    )
    projects = {project.id: project for project in by_project}
    return [(projects[row.project_id], row) for row in rows]


def _print_and_mirror(
    written: Sequence[tuple[Project, IssueApproval]], line_of: Callable[[str, IssueApproval], str], timeout: float
) -> None:
    """Print the line of each written row, from the issue's reference and the row, then mirror the row on
    its issue and print each failure of the mirror."""
    for project, row in written:
        print(line_of(f"{project.repo}#{row.issue_number}", row))
        for line in mirror_issue_row(project.repo, row, timeout):
            print(line)


def _issues_by_project(
    connection: Connection, current: Project, issues: Sequence[PullReference]
) -> dict[Project, tuple[int, ...]]:
    """The issue numbers of each project, in the order given, once each."""
    grouped: dict[Project, list[int]] = {}
    for issue in issues:
        project = current if issue.repo is None else project_of_repo(connection, issue.repo)
        numbers = grouped.setdefault(project, [])
        if issue.number not in numbers:
            numbers.append(issue.number)
    return {project: tuple(numbers) for project, numbers in grouped.items()}


def hold(prs: Sequence[int], quote: Quote | None) -> int:
    """Record a hold of each PR whose newest row is not a hold. The hold carries the human's words
    when the quote matches exactly one message of an interactive session. Otherwise it carries the
    session that ran the command and the time of the command. Once the project has a delivery row,
    the command says what each new hold does to the PR's delivery."""
    timeout = load_machine_config().call_timeout_seconds
    now = datetime.now(UTC)
    with project_database() as (connection, project):
        items = {pr: work_item_of_pr(connection, project, pr, timeout) for pr in dict.fromkeys(prs)}
        typed = [] if quote is None else interactive_messages(_quoted([project], quote, now, timeout).counted)
        request = NewHold(
            message=_words(typed[0]) if len(typed) == 1 else None,
            caller_session=os.environ.get(CALLER_SESSION_VARIABLE, ""),
            work_item_ids=tuple(item.id for item in items.values()),
            recorded_at=now,
        )
        held = add_holds(connection, request)
        deliveries = deliveries_of_project(connection, project.id)
    for (pr, item), (row, written) in zip(items.items(), held, strict=True):
        print(f"held PR #{pr}." if written else f"PR #{pr} is already held since {local_time(row.said_at)}")
        if written and deliveries:
            print(_delivery_line(pr, [delivery for delivery in deliveries if delivery.work_item_id == item.id]))
    for line in dict.fromkeys(_hold_origin(row) for row, written in held if written):
        print(line)
    return 0


def show(pr: int | None) -> int:
    """Print as JSON the approval state of the PR with its resolution, from a live walk of the issues
    above it, or without a PR the state of every open work item of the project that holds a row, read
    at once."""
    with project_database() as (connection, project):
        if pr is None:
            print(_STATES.dump_json(approval_states(approvals_of_open_work_items(connection, project.id))).decode())
            return 0
        item = numbered_work_item_of_pr(connection, project, pr)
        timeout = load_machine_config().call_timeout_seconds
        state = approval_state(pr, approvals_of(connection, item.id))
        resolution = resolution_of(connection, item, live_issue_read(timeout))
    print(state.model_copy(update={"resolution": resolution}).model_dump_json())
    return 0


def human_words(quote: Quote | None) -> HumanWords | None:
    """The message of the human that the quote names, checked as `approve` checks it, for a command
    that only the human runs. Inside a session the command refuses to run without a quote. Outside a
    session a command without a quote carries no words."""
    if quote is None:
        if os.environ.get(SESSION_MARKER_VARIABLE):
            raise YesMergeError("inside a Claude session this command runs only with --quote of the human's message")
        return None
    return checked_human_words(quote)


def checked_human_words(quote: Quote) -> HumanWords:
    """The message of the human that the quote names for the current folder's project, checked as
    `approve` checks it."""
    with project_database() as (_, project):
        return checked_words_of_project(project, quote)


def checked_words_of_project(project: Project, quote: Quote) -> HumanWords:
    """The message of the human that the quote names for `project`, checked as `approve` checks it."""
    return _words(quoted_message_of_project(project, quote))


def quoted_message_of_project(project: Project, quote: Quote) -> HumanMessage:
    """The whole message of the human that the quote names for `project`, refused as
    `the_quoted_message` refuses."""
    return quoted_message_of_projects([project], quote)


def quoted_message_of_projects(projects: Iterable[Project], quote: Quote) -> HumanMessage:
    """The whole message of the human that the quote names in the calling session or in a checkout of
    one of `projects`, refused as `the_quoted_message` refuses."""
    return the_quoted_message(_quoted(projects, quote, datetime.now(UTC), load_machine_config().call_timeout_seconds))


def _checked_words(projects: Iterable[Project], quote: Quote, now: datetime, timeout: float) -> HumanWords:  # noqa: PLR0913
    """The one interactive message of the human that the quote names, refused as `the_quoted_message`
    refuses."""
    return _words(the_quoted_message(_quoted(projects, quote, now, timeout)))


def _quoted(projects: Iterable[Project], quote: Quote, now: datetime, timeout: float) -> QuotedMessages:  # noqa: PLR0913
    """The messages of the window that the quote matches, split by whether they lie in the calling
    session or in a checkout of the projects."""
    checkouts = [folder for project in projects for folder in git.worktree_folders(project.primary_checkout, timeout)]
    matching = matching_messages(transcripts.human_messages(now - QUOTE_WINDOW), quote, now)
    return split_by_place(matching, checkouts, os.environ.get(CALLER_SESSION_VARIABLE))


def _pull_name(current: Project, project: Project, number: int) -> str:
    """The PR as the command's output names it: `PR #7` in the current project, and
    `<owner>/<repo>#7` in another."""
    return f"PR #{number}" if project == current else f"{project.repo}#{number}"


def _words(message: HumanMessage) -> HumanWords:
    return HumanWords(said_at=message.at, words=message.words, said_in_session=message.session_id)


def _delivery_line(pr: int, deliveries: Sequence[DeliveryFacts]) -> str:
    """What a new hold does to the PR's delivery."""
    merged = [delivery.merged_at for delivery in deliveries if delivery.merged_at is not None]
    if merged:
        return f"PR #{pr} merged at {local_time(max(merged))}, and a hold cannot undo a merge"
    if any(delivery.closed_at is None for delivery in deliveries):
        return f"PR #{pr} has an open delivery, which reads the approval right before its merge call"
    return f"PR #{pr} has no open delivery, and no delivery merged it"


def _hold_origin(hold: Approval) -> str:
    """The line that says what a new hold carries."""
    if hold.words:
        return f"the hold carries your message at {_clock(hold.said_at)}"
    runner = f"session {hold.said_in_session}" if hold.said_in_session else "a terminal outside any Claude session"
    return f"the hold carries no words of yours; {runner} ran the command at {_clock(hold.said_at)}"


def _clock(moment: datetime) -> str:
    return moment.astimezone().strftime(_CLOCK)


def live_issue_read(timeout: float) -> IssueRead:
    """The read of an issue that asks GitHub each time, as a merge decision reads it."""
    return lambda reference: github.issue(reference.repo, reference.number, timeout)


def resolution_of(connection: Connection, item: WorkItem, read_issue: IssueRead) -> ApprovalResolution:
    """What decides the approval of the work item's PR: the PR's own rows, and the newest row of each
    issue that the walk reaches from issue n of a branch `backlog/<n>`. A PR held by its own row reads
    no issue."""
    own = approvals_of(connection, item.id)
    number = backlog_issue(item.branch)
    if number is None or (own and own[-1].decision == "hold"):
        return approval_resolution(own, [])
    projects = {project.repo: project.id for project in list_projects(connection)}
    by_id = {project_id: repo for repo, project_id in projects.items()}
    start = IssueReference(repo=by_id[item.project_id], number=number)
    walked = walked_issues(start, read_issue, projects.keys())
    rows = [
        (reference, newest_issue_row(connection, projects[reference.repo], reference.number)) for reference in walked
    ]
    return approval_resolution(own, rows)


def is_held_now(connection: Connection, item: WorkItem, timeout: float) -> bool:
    """Whether a hold of the work item's PR or of an issue above it stands, from a live walk."""
    return resolution_of(connection, item, live_issue_read(timeout)).kind == "hold"
