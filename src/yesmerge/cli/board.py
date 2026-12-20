"""`yesmerge board` and `yesmerge inbox`, for the project whose repository holds the current folder:
the board of each parent issue's plan and of the rows on no plan, and the inbox, which lists the
items that ask the human. Every GitHub fact comes through `cached` at the board's maximum age."""

from collections.abc import Sequence
from datetime import datetime
from textwrap import shorten

from yesmerge.cli.blocking import print_awaiting
from yesmerge.cli.board_facts import SeenProcesses, board_facts
from yesmerge.cli.gate import GateRun, new_run
from yesmerge.cli.list_of_keeps import keeps_line
from yesmerge.cli.note import project_database
from yesmerge.domain import board as board_rules
from yesmerge.domain import inbox as inbox_rules
from yesmerge.domain.display import local_clock, span_text
from yesmerge.models import YesMergeError
from yesmerge.models.board import (
    BoardFacts,
    BoardRow,
    InboxRow,
    NeedsYouRow,
    PlanBoard,
)
from yesmerge.models.guard import REPORT_WINDOW, REPORT_WINDOW_TEXT
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.guard_confirmations import confirmed_count

#: How much of a task's title a board row shows.
_BOARD_TITLE_WIDTH = 50
#: How much of a PR's title an inbox row shows.
_INBOX_TITLE_WIDTH = 72
#: A row's detail starts under the row's title.
_DETAIL_INDENT = " " * 7


def board(plan: str | None) -> int:
    """Print the board of the plan of parent issue `plan`, given with or without `#`, or of every plan."""
    facts, _ = _gathered()
    print(_board_text(facts, plan))
    return 0


def inbox() -> int:
    """Print the items that ask the human and the approved PRs not yet delivered, then what `yesmerge
    awaiting` prints, then the line of the guard's confirmations and the line of the list of keeps, and
    exit with the exit code of `yesmerge awaiting`."""
    facts, run = _gathered()
    whole = board_rules.board(facts)
    listed = inbox_rules.inbox(facts, whole)
    asks = inbox_rules.needs_you(facts, whole, listed)
    print(_inbox_text(run.project.repo, asks, listed.approved_undelivered, facts.now))
    exit_code = print_awaiting(facts.deliveries, run.config.deliver.time_limit())
    with open_database() as connection:
        confirmations = confirmations_line(connection, run.project.id, facts.now)
        keeps = keeps_line(connection, run.project.id, facts.now)
    for line in (confirmations, keeps):
        if line is not None:
            print(line)
    return exit_code


def confirmations_line(connection: Connection, project_id: int, now: datetime) -> str | None:
    """The line of the inbox that counts the project's confirmations of the guard in the report window,
    or None while the window holds none."""
    count = confirmed_count(connection, project_id, now - REPORT_WINDOW)
    if count == 0:
        return None
    rows = "1 guard confirmation" if count == 1 else f"{count} guard confirmations"
    return f"{rows} {REPORT_WINDOW_TEXT}: `yesmerge confirmations` lists them"


def _gathered() -> tuple[BoardFacts, GateRun]:
    """The facts of the project whose repository holds the current folder, and the run that read them,
    whose connection is closed by then."""
    with project_database() as (connection, project):
        run = new_run(connection, project, cached=True)
        return board_facts(run, SeenProcesses.read(run.timeout), with_issue_plans=True), run


def _board_text(facts: BoardFacts, plan: str | None) -> str:
    """The named plan's board, or the board of each parent issue's plan with an unfinished sub-issue, and
    then the rows on no plan."""
    if plan is not None:
        return _plan_text(_named_plan_board(facts, plan), facts.now)
    whole = board_rules.board(facts)
    sections = [_plan_text(one, facts.now) for one in whole.issue_plans] or ["no plan has an unfinished task"]
    if whole.unplanned:
        sections += ["On no plan:", *(line for row in whole.unplanned for line in _row_lines(row, facts.now))]
    return "\n".join(sections)


def _named_plan_board(facts: BoardFacts, name: str) -> PlanBoard:
    """The board of the parent issue whose number `name` gives, with or without `#`."""
    number = name.removeprefix("#")
    if not number.isdecimal():
        raise YesMergeError(f"{name} is no issue number; name a plan by its parent issue, such as #740")
    parents = {plan.parent: plan for plan in facts.issue_plans}
    if int(number) not in parents:
        raise YesMergeError(
            f"issue #{number} is no open issue with a sub-issue, and holds no open backlog issue at any level"
        )
    return board_rules.issue_plan_board(parents[int(number)], facts)


def _plan_text(plan: PlanBoard, now: datetime) -> str:
    rows = [line for row in plan.rows for line in _row_lines(row, now)]
    path = " -> ".join(plan.critical_path) or "—"
    return "\n".join([f"{plan.plan}:", *rows, f"critical path: {path}", plan.bottleneck])


def _row_lines(row: BoardRow, now: datetime) -> list[str]:
    """The row's line, then the row's detail on a line of its own."""
    since = "—" if row.since is None else span_text(now - row.since, 1)
    pr = "—" if row.pr is None else f"#{row.pr}"
    note = row.launch_note
    state = row.state if row.delivery_wait is None else f"{row.state} · {row.delivery_wait}"
    if note is not None:
        state = f"{state} ({board_rules.launch_note_text(note, now)})"
    title = f"{row.title:<{_BOARD_TITLE_WIDTH}.{_BOARD_TITLE_WIDTH}}"
    line = f"  {row.task_id:<4} {title} {row.tier:<5} {state:<20} {pr:<7} since {since:<6} blocks={row.blocks}"
    return [line, f"{_DETAIL_INDENT}{row.detail}"] if row.detail else [line]


def _needs_you_line(row: NeedsYouRow, now: datetime) -> str:
    subject = row.branch if row.pr is None else f"#{row.pr}  tier {row.tier or '-'}"
    since = local_clock(row.waiting_since, now)
    flags = _flags(row.waiting_since, row.held, now) + _blocks_text(row.blocks)
    return f"  {subject}  {inbox_rules.WAIT_PHRASES[row.kind]} since {since}{flags}  {row.ask}"


def _inbox_text(repo: str, asks: Sequence[NeedsYouRow], undelivered: Sequence[InboxRow], now: datetime) -> str:  # noqa: PLR0913
    """The items of `asks`, then the approved PRs not yet delivered, each list under a line that says
    what its rows wait for."""
    lines: list[str] = []
    if asks:
        lines += [f"{repo}: {len(asks)} item(s) wait for you", *(_needs_you_line(row, now) for row in asks)]
    if undelivered:
        what = "approved and not yet delivered — the agent's, not yours"
        lines += [f"{repo}: {len(undelivered)} PR(s) {what}", *(_inbox_line(row, now) for row in undelivered)]
    return "\n".join(lines) or f"{repo}: nothing waits for you"


def _inbox_line(row: InboxRow, now: datetime) -> str:
    age = span_text(now - row.waiting_since, 1)
    title = shorten(row.title, _INBOX_TITLE_WIDTH, placeholder="…")
    flags = _flags(row.waiting_since, row.on_hold, now) + _blocks_text(row.blocks)
    return f"  #{row.pr:<5} {row.tier or '-':<5} {age:>6}{flags}  {title}"


def _blocks_text(blocks: int) -> str:
    """The mark of a row that open sub-issues wait on."""
    return f"  blocks={blocks}" if blocks else ""


def _flags(waiting_since: datetime, held: bool, now: datetime) -> str:
    """The marks of a row that has waited too long, and of a held one."""
    stale = "  STALE" if inbox_rules.is_stale(waiting_since, now) else ""
    return stale + ("  (on hold)" if held else "")
