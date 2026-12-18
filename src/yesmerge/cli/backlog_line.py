"""The backlog line, the backlog issues that a pass may start in order, and the daily cap of the
runner's starts. The pass, the launch, the supervisor step, the direction check of a file and the
dashboard read them."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from yesmerge.cli.gate import GateRun
from yesmerge.domain.backlog import backlog_line, backlog_wait, parse_body
from yesmerge.domain.clock import local_day_start, next_local_day_start
from yesmerge.domain.direction import open_checks, pause_of
from yesmerge.domain.display import local_time
from yesmerge.domain.kinds import backlog_branch
from yesmerge.domain.runner import DAILY_CAP_REACHED
from yesmerge.models.github import BacklogIssue
from yesmerge.services.github_cache import BRANCHES
from yesmerge.store.connection import Connection
from yesmerge.store.launch_notes import capped_branches
from yesmerge.store.projects import chosen_daily_cap
from yesmerge.store.work import count_runner_starts, open_work_items


@dataclass(frozen=True)
class BacklogLine:
    """The backlog issues that a pass may start, in order, the reason of each backlog branch that the
    pause of an open direction issue holds back, and that direction issue by the held issue's number."""

    issues: list[BacklogIssue]
    waiting: dict[str, str]
    held_by: dict[int, int] = field(default_factory=dict[int, int])


def backlog_line_of(run: GateRun, every_issue: Sequence[BacklogIssue]) -> BacklogLine:
    """The backlog line of `startable_line` over `every_issue`, the project's open issues that carry
    the label `backlog`, without the issues that the pause of the direction issues holds. An issue
    that names the file of an open direction issue waits. A direction issue whose file has an open
    direction issue with a lower number is skipped."""
    line = startable_line(run, every_issue)
    pause = pause_of(line, open_checks(every_issue))
    return BacklogLine(
        issues=[issue for issue in line if issue.number not in pause.skipped and issue.number not in pause.waiting],
        waiting={backlog_branch(number): hold.reason for number, hold in pause.waiting.items()},
        held_by={number: hold.issue for number, hold in pause.waiting.items()},
    )


def startable_line(run: GateRun, every_issue: Sequence[BacklogIssue]) -> list[BacklogIssue]:
    """The issues of `every_issue`, the project's open backlog, that a pass may start before the
    pause, in order. A branch with a PR, an open work item or a capped note is taken. A branch whose
    PR merged or closed is taken too, because its launch is refused."""
    blocking = blocking_named_items(run, every_issue)
    issues = [issue for issue in every_issue if backlog_wait(issue, parse_body(issue.body), blocking, run.now) is None]
    if not issues:
        return []
    branches = run.read(BRANCHES, " ".join(backlog_branch(issue.number) for issue in issues))
    with_a_pr = {branch for branch, facts in branches.items() if facts.pull_requests}
    working = {item.branch for item in open_work_items(run.connection, run.project.id)}
    return backlog_line(issues, with_a_pr | working | capped_branches(run.connection, run.project.id))


def blocking_named_items(run: GateRun, issues: Sequence[BacklogIssue]) -> frozenset[int]:
    """The items that the `after` lines of `issues` name and that hold the issues back: the items that
    are still open. GitHub is read only when an issue has an `after` line."""
    return blocking_items(run, {item for issue in issues for item in parse_body(issue.body).after})


def blocking_items(run: GateRun, named: Collection[int]) -> frozenset[int]:
    """The items of `named` that hold back an issue whose `after` line names them: the open items. An
    item that closed without being done releases the issue too, and the worker judges the item."""
    if not named:
        return frozenset()
    open_numbers = {item.number for item in run.open_items}
    return frozenset(number for number in named if number in open_numbers)


def capped_starts_today(connection: Connection, project_id: int, now: datetime) -> int:
    """How many backlog and tier-auto work items the runner started in the local day of `now` that
    opened a PR or still run."""
    return count_runner_starts(connection, project_id, local_day_start(now))


def daily_cap_of(connection: Connection, project_id: int, default_cap: int) -> int:
    """The project's daily cap: the cap that the human chose on the dashboard, else `default_cap`, the
    `[tiers] auto_daily_cap` of the project's `yesmerge.toml`."""
    chosen = chosen_daily_cap(connection, project_id)
    return default_cap if chosen is None else chosen


def daily_cap_reason(  # noqa: PLR0913 -- a pass, a launch and the board share no one model that holds the four
    connection: Connection, project_id: int, default_cap: int, now: datetime
) -> str | None:
    """The reason that refuses a new backlog work item once the runner's starts in the local day of
    `now` that opened a PR or still run reach the cap of `daily_cap_of`, naming the next local midnight.
    None while the cap allows a start."""
    cap = daily_cap_of(connection, project_id, default_cap)
    counted = capped_starts_today(connection, project_id, now)
    if counted < cap:
        return None
    return (
        f"{DAILY_CAP_REACHED}: {counted} of {cap} starts today opened a PR or still run, "
        f"next after {local_time(next_local_day_start(now))}"
    )
