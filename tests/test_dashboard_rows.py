"""The rows of the dashboard's Tasks tab, its groups, plans, graph, filters, project list, detail pane,
worker log and limit bars, over the project of `widget_board`, with its fakes for GitHub, the Claude CLI
and the process table. The backlog holds four open issues."""

import html
import json
import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import pytest
from conftest import CALL_TIMEOUT, FakeClaude, FakeGithub, MakeRepository, change_settings, git, write_transcript
from dashboard_pages import (
    ACTIVITY_CELL,
    HAND,
    ID_CELL,
    PR_CELL,
    STATUS_CELL,
    TITLE_CELL,
    Row,
    TablePage,
    backlog,
    board_rows,
    browser_tooltips_of,
    build_again,
    by_branch,
    by_number,
    computed_line_of,
    dashboard_client,
    limit_bars_of,
    limit_bars_read_at,
    limit_descriptions_of,
    limit_hints_of,
    limit_switches_of,
    open_session_of,
    project_list_of,
    read_github_again,
    status_detail,
    text_of,
    with_limit_bars,
)
from fastapi.testclient import TestClient
from sample_rows import insert
from widget_board import (
    HEAD,
    REPO,
    THROTTLE,
    add_open_delivery,
    add_other_issue,
    backlog_issue,
    open_lease,
    replace_backlog,
    respond,
    widget_opened,
)

from yesmerge.dashboard import server
from yesmerge.dashboard.board import ProjectBoard, kept_through_refusal, project_board
from yesmerge.dashboard.limits import LimitBar, daily_cap_bar
from yesmerge.dashboard.statuses import AUTO_START_OFF, OUT_OF_LINE, RUNNER_OFF
from yesmerge.domain.backlog import HOLD_LABEL, HUMAN_ACTION_LABEL, URGENT_LABEL, ItemText, item_body
from yesmerge.domain.clock import next_local_day_start
from yesmerge.domain.deliveries import production_check_title
from yesmerge.domain.direction import DIRECTION_LABEL
from yesmerge.domain.display import local_clock, local_time
from yesmerge.domain.runner import DAILY_CAP_REACHED
from yesmerge.models import DEFAULT_DAILY_CAP, MAX_DAILY_CAP, Project, ProjectSettings, ProjectSettingsChange
from yesmerge.models.github import BacklogIssue, Branch, Closing, ListedIssue
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.usage import LaunchBlockScope, LaunchCause
from yesmerge.models.work import Claim
from yesmerge.origins import github
from yesmerge.project.settings import settings_of
from yesmerge.store.connection import open_database
from yesmerge.store.launch_notes import put_launch_note
from yesmerge.store.projects import add_project, change_project_settings, list_projects, project_of_id, project_settings
from yesmerge.store.rows import utc_text
from yesmerge.store.usage import open_launch_block
from yesmerge.store.work import claim, end_lease

pytestmark = pytest.mark.usefixtures("claude_home", "own_process_table", "machine", "midday_time")


def asks(board_client: TestClient, **filters: str) -> list[Row]:
    """The rows of the Needs you group alone."""
    return board_rows(board_client, show="needs-you", **filters)


DECISION = "Pick **A** or [B](javascript:void). <script>x</script> See https://example.com/a.\n\nGATE: decision"


@pytest.fixture
def answered_after_the_turn_end_line(
    board_database: sqlite3.Connection, board_github: FakeGithub, claude_home: Path
) -> None:
    """The holder of T2 answered after its last turn-end line, so a busy holder works on a new turn."""
    respond(claude_home, "session-new", "The tests run.", board_github.now - timedelta(minutes=1))


def groups_of(page: str) -> dict[str, list[str]]:
    """The branches of the rows of each group of the page, by the group's key, in the page's order."""
    return {
        key: [row.attributes["data-branch"] for row in TablePage(body, "task-row").rows]
        for key, body in re.findall(r'<details class="task-group" data-group="([^"]*)"(.*?)</details>', page, re.DOTALL)
    }


def group_attributes(page: str, key: str) -> dict[str, str]:
    """The attributes of the group's <details> after its key, an attribute without a value as empty."""
    return attributes_after(page, rf'<details class="task-group" data-group="{re.escape(key)}"')


def attributes_after(page: str, start: str) -> dict[str, str]:
    """The attributes of the first tag that starts with the pattern `start`, after that start."""
    found = re.search(rf"{start}([^>]*)>", page)
    assert found is not None
    return dict(re.findall(r'([\w-]+)(?:="([^"]*)")?', found[1]))


def summary_of(page: str, key: str) -> str:
    """The words of the group's header, both words of a Show and Hide button among them."""
    found = re.search(rf'data-group="{re.escape(key)}"[^>]*>\s*<summary[^>]*>(.*?)</summary>', page, re.DOTALL)
    assert found is not None
    return text_of(found[1])


def backlog_statuses(board_client: TestClient) -> list[str]:
    return [status_detail(row) for row in backlog(board_client)]


def clock(moment: datetime) -> str:
    return local_clock(moment, datetime.now(UTC))


def test_the_tasks_tab_lists_each_piece_of_work_once_grouped_by_its_next_step(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    page = board_client.get("/board", params={"group_by": "next"}).text
    assert groups_of(page) == {
        "needs-you": ["widget/T2", "fix/typo"],
        "running": [],
        "up-next": ["backlog/40", "backlog/41", "backlog/42", "backlog/43"],
        "waiting": [],
        "done": [],
    }
    rows = by_branch(TablePage(page, "task-row").rows)
    assert rows["widget/T2"].cells[1:8] == [
        "#2",
        "PR 2 PR on no plan of acme/widget",
        "Approve the implementation · 1 check fails",
        "—",
        "—",
        f"#2 {HAND}",
        "idle 2 h",
    ]
    assert open_session_of(rows["widget/T2"]) == ("widget/T2", "Open in Claude Code")
    assert rows["fix/typo"].cells[1:3] == ["#9", "PR 9 PR on no plan of acme/widget"]
    assert rows["backlog/40"].cells[1:3] == ["#40", "Issue 40 backlog of acme/widget"]
    assert [rows[branch].attributes["data-actions"] for branch in ("widget/T2", "backlog/40")] == [
        "",
        "approve start hold drop",
    ]
    assert [rows[branch].attributes["data-plan-url"] for branch in ("widget/T2", "backlog/40")] == ["", ""]
    assert group_attributes(page, "done") == {"data-open-default": "false", "data-merged-default": "false"}
    assert summary_of(page, "done") == "Done 0 the merged and closed sub-issues of the open plans"
    assert "Show" not in summary_of(page, "needs-you")
    # Each test reads a database of its own, which the title marks as a test copy.
    assert "<title>(2) [test copy] YesMerge board</title>" in page
    assert "All 6 Needs you 2 Running 0 Up next 4 Waiting 0 Done 0" in text_of(page)
    assert "wedged workers" not in text_of(page)
    assert "production checks owed" not in text_of(page)


def test_the_backlog_line_reads_its_branches_once_from_the_threads_of_the_refresh(
    board_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The four issues of the backlog are the backlog line. The board reads their branches ahead in a
    thread, and the backlog line of the dashboard then finds the copy young."""
    reads: list[tuple[frozenset[str], str]] = []
    branches = github.branches

    def recorded(repo: str, names: list[str], timeout: float) -> dict[str, Branch]:
        reads.append((frozenset(names), threading.current_thread().name))
        return branches(repo, names, timeout)

    monkeypatch.setattr(github, "branches", recorded)
    assert board_client.get("/board").status_code == 200
    line = frozenset(f"backlog/{number}" for number in (40, 41, 42, 43))
    assert [thread[: len("github")] for names, thread in reads if names == line] == ["github"]


def test_the_header_counts_each_delivery_that_owes_a_production_check(
    board_client: TestClient, board_database: sqlite3.Connection
) -> None:
    """A delivery whose probes passed and that no `yesmerge complete` closed owes a production check."""
    item_id = board_database.execute("SELECT id FROM work_items WHERE branch = 'widget/T2'").fetchone()[0]
    board_database.execute("UPDATE work_items SET pr_number = 2 WHERE id = ?", (item_id,))
    merged_at = utc_text(datetime.now(UTC) - timedelta(hours=1))
    row = {"work_item_id": item_id, "evaluated_head": "abc", "stage": 4, "merge_sha": "fed", "merged_at": merged_at}
    insert(board_database, "deliveries", row)
    assert "production checks owed 1" in text_of(board_client.get("/board").text)


def test_a_backlog_issue_with_an_open_pr_is_one_row_that_carries_both(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_github.add(7, "backlog/40", "OPEN", widget_opened(board_github))
    read_github_again(board_client, board_database, monkeypatch)
    rows = [row for row in board_rows(board_client) if row.attributes["data-branch"] == "backlog/40"]
    assert [(row.cells[ID_CELL], row.cells[PR_CELL], row.attributes["data-number"]) for row in rows] == [
        ("#40", "#7", "40")
    ]
    assert rows[0].cells[2] == "Issue 40 backlog of acme/widget"


@pytest.mark.parametrize(
    ("branch", "status", "actions"),
    [
        pytest.param(
            "backlog/40",
            "Waits its session ended at GATE: reply",
            "approve hold drop",
            id="tier-human-before-its-ask-for-the-yes",
        ),
        pytest.param("backlog/41", "Waits its session ended at GATE: reply", "approve hold drop", id="tier-auto"),
    ],
)
def test_a_backlog_issue_whose_interactive_session_keeps_its_open_pr_between_turns_takes_no_start_now(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    claude_home: Path,
    fake_claude: FakeClaude,
    monkeypatch: pytest.MonkeyPatch,
    branch: str,
    status: str,
    actions: str,
) -> None:
    board_github.add(7, branch, "OPEN", board_github.now - timedelta(hours=1))
    open_lease(board_database, branch, "session-4x", "human", board_github.now - timedelta(hours=1))
    respond(claude_home, "session-4x", "The PR is open.\n\nGATE: reply", board_github.now - timedelta(minutes=5))
    fake_claude.list_session("session-4x", "interactive", os.getpid(), "short-4x")
    fake_claude.sessions[-1]["status"] = "idle"
    read_github_again(board_client, board_database, monkeypatch)
    row = by_branch(board_rows(board_client))[branch]
    assert (row.cells[STATUS_CELL].split(" · ")[0], row.attributes["data-actions"]) == (status, actions)


@pytest.mark.parametrize(
    ("on_plan", "session_status", "reply", "status", "actions"),
    [
        pytest.param(
            False, "idle", "GATE: hold", "Waits its session ended at GATE: hold", "approve hold drop", id="ended"
        ),
        pytest.param(
            True, "idle", "GATE: hold", "Waits its session ended at GATE: hold", "approve hold drop", id="on-a-plan"
        ),
        pytest.param(
            False, "idle", None, "Waits its session holds it between turns", "approve hold drop", id="no-turn"
        ),
        pytest.param(False, "busy", None, "Running lease ", "approve drop", id="in-a-turn"),
    ],
)
def test_a_backlog_issue_with_no_board_row_reads_running_only_while_its_interactive_session_is_in_a_turn(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    claude_home: Path,
    fake_claude: FakeClaude,
    monkeypatch: pytest.MonkeyPatch,
    on_plan: bool,
    session_status: str,
    reply: str | None,
    status: str,
    actions: str,
) -> None:
    """Issue 40 is a sub-issue of issue 50 `on_plan`, and an issue on no plan otherwise."""
    if on_plan:
        board_github.parents |= {40: 50}
        add_other_issue(board_github, 50, "The plan")
    open_lease(board_database, "backlog/40", "session-40", "human", board_github.now - timedelta(hours=1))
    if reply is not None:
        respond(claude_home, "session-40", f"Holding.\n\n{reply}", board_github.now - timedelta(minutes=5))
    fake_claude.list_session("session-40", "interactive", os.getpid(), "short-40")
    fake_claude.sessions[-1]["status"] = session_status
    read_github_again(board_client, board_database, monkeypatch)
    row = by_number(backlog(board_client))[40]
    assert (row.cells[STATUS_CELL].startswith(status), row.attributes["data-actions"]) == (True, actions)


def test_the_plan_grouping_without_a_parent_issue_shows_one_backlog_section_per_project(
    board_client: TestClient,
) -> None:
    page = board_client.get("/board", params={"group_by": "plan"}).text
    sections = re.findall(
        r'<details class="task-group" data-group="([^"]*)"[^>]*>\s*<summary[^>]*>(.*?)</summary>', page, re.DOTALL
    )
    assert [(key, text_of(summary)) for key, summary in sections] == [
        ("backlog:acme/widget", "Backlog of acme/widget 6 the PRs on no plan, then the backlog issues"),
    ]
    assert list(groups_of(page).values()) == [
        ["widget/T2", "fix/typo", "backlog/40", "backlog/41", "backlog/42", "backlog/43"],
    ]


def test_an_open_delivery_on_no_plan_has_a_row_on_the_tasks_tab(  # noqa: PLR0913 -- five fixtures
    board_client: TestClient,
    board_database: sqlite3.Connection,
    board_github: FakeGithub,
    board_checkout: Path,
    tmp_path: Path,
) -> None:
    """PR #1 of `widget/T1` merged, and its body lists no command. Issue #96 holds its production check. The
    row names the worktree of the branch."""
    not_before = datetime(2027, 1, 3, 7, 50).astimezone()
    body = item_body(ItemText(why="why", where="where", source="stage G of #1", not_before=not_before))
    board_github.put_issue(
        backlog_issue(96, (), 1).model_copy(update={"title": production_check_title(1), "body": body})
    )
    worktree = tmp_path / "worktrees" / "T1"
    git(board_checkout, "worktree", "add", "-b", "widget/T1", str(worktree))
    add_open_delivery(board_database, "widget/T1", 1, board_github.now - timedelta(minutes=12))
    board = project_board(board_database, list_projects(board_database)[0])
    assert (board.problem, list(board.other_worktrees)) == (None, [])
    row = by_branch(board_rows(board_client))["widget/T1"]
    assert (row.cells[ID_CELL], row.cells[PR_CELL]) == ("#1", "#1")
    assert row.cells[STATUS_CELL] == (
        "Merged · checking #1 is live, only the production check #96 is left, not before 2027-01-03 07:50"
    )


#: The bottleneck of a plan in which no task waits for the human's yes.
NO_YES_WAITS = "and no task is ready to merge except for the human's yes"


def sub_issue(issue: BacklogIssue, parent: int, closing: Closing | None = None) -> ListedIssue:
    """The issue as the list of its parent's sub-issues reads it, closed a day after it opened when `closing` names how."""
    closed_at = None if closing is None else issue.created_at + timedelta(days=1)
    fields = issue.model_dump() | {"repo": REPO, "parent": parent, "closed_at": closed_at, "closing": closing}
    return ListedIssue.model_validate(fields)


@pytest.fixture
def parent_issues(board_github: FakeGithub) -> None:
    """Issue 50 lacks the label `backlog`. It holds the open issues 41 and 42, issue 48, which closed as
    completed, and issue 49, which closed as not planned. Issue 42 waits for issue 41. Issue 40 holds issue 43."""
    after_41 = item_body(ItemText(why="Why 42.", where="app/42.py:3", source="daily review", after=(41,)))
    board_github.edit_issue_body(REPO, 42, after_41, CALL_TIMEOUT)
    board_github.parents |= {41: 50, 42: 50, 43: 40}
    add_other_issue(board_github, 50, "The plan")
    board_github.put_issue(sub_issue(backlog_issue(48, (), 12), 50, "closed as completed"))
    board_github.put_issue(sub_issue(backlog_issue(49, (), 11), 50, "closed as not planned"))


@pytest.mark.usefixtures("parent_issues")
def test_a_parent_issue_shows_as_a_plan_with_its_count_its_critical_path_and_its_merged_sub_issues(
    board_client: TestClient,
) -> None:
    page = board_client.get("/board", params={"group_by": "plan"}).text
    sections = re.findall(
        r'<details class="task-group" data-group="([^"]*)"[^>]*>\s*<summary[^>]*>(.*?)</summary>', page, re.DOTALL
    )
    assert [(key, text_of(summary)) for key, summary in sections] == [
        (
            "plan:acme/widget:#40",
            f"#40 Issue 40 2 plan of acme/widget · 0 of 1 done · critical path #43 · bottleneck: #43 blocks the most (0) {NO_YES_WAITS} …",
        ),
        (
            "plan:acme/widget:#50",
            f"#50 The plan 4 plan of acme/widget · 2 of 4 done · critical path #41 → #42 · bottleneck: #41 blocks the most (1) {NO_YES_WAITS} … Show 2 merged Hide merged",
        ),
        ("backlog:acme/widget", "Backlog of acme/widget 2 the PRs on no plan, then the backlog issues"),
    ]
    assert list(groups_of(page).values()) == [
        ["backlog/43", "backlog/40"],
        ["backlog/48", "backlog/49", "backlog/41", "backlog/42"],
        ["widget/T2", "fix/typo"],
    ]
    rows = by_branch(board_rows(board_client, group_by="plan"))
    statuses = {branch: rows[branch].cells[STATUS_CELL] for branch in ("backlog/48", "backlog/49", "backlog/42")}
    assert statuses == {
        "backlog/48": "Done the issue closed as completed",
        "backlog/49": "Closed the sub-issue closed as not planned",
        "backlog/42": "Blocked waits for #41",
    }
    merged = [branch for branch, row in rows.items() if "merged-row" in row.attributes["class"].split()]
    assert merged == ["backlog/48", "backlog/49"]
    assert rows["backlog/48"].attributes["data-issue-url"] == "https://github.com/acme/widget/issues/48"
    plans = re.findall(r'<option value="([^"]*)"', page.split('<select name="plan">')[1].split("</select>")[0])
    assert plans == ["", "#40 Issue 40", "#50 The plan", "no plan"]
    filtered = board_rows(board_client, plan="#50 The plan", group_by="next")
    assert [(row.attributes["data-branch"], row.attributes["data-plan-url"]) for row in filtered] == [
        (f"backlog/{number}", "https://github.com/acme/widget/issues/50") for number in (41, 42, 48, 49)
    ]
    assert filtered[0].cells[2] == "Issue 41 plan #50 The plan"


#: The key of the plan of issue 50, and of the plan of issue 40, in Group by Plan.
PLAN_50, PLAN_40 = "plan:acme/widget:#50", "plan:acme/widget:#40"


def nest_plan_50_under_goal_60(board_github: FakeGithub) -> None:
    """Issue 60 lacks the label `backlog` and holds issue 50, the parent of the plan of issues 41 and 42."""
    add_other_issue(board_github, 60, "The goal")
    board_github.parents[50] = 60


def nest_plan_40_under_plan_50(board_github: FakeGithub) -> None:
    """Issue 40 keeps the label `backlog`, holds issue 43, and is a sub-issue of issue 50."""
    board_github.parents[40] = 50


def tree_attributes(row: Row) -> tuple[str | None, str | None, str | None, bool]:
    """The row's nested plan, its default open state, the nested plans above it, and whether it starts
    collapsed."""
    attributes = row.attributes
    return (
        attributes.get("data-tree-node"),
        attributes.get("data-open-default"),
        attributes.get("data-tree-ancestors"),
        "data-collapsed" in attributes,
    )


@pytest.mark.usefixtures("parent_issues")
def test_the_parent_of_a_parent_issue_shows_as_a_plan_with_the_nested_plan_under_its_row(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    nest_plan_50_under_goal_60(board_github)
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert summary_of(page, "plan:acme/widget:#60") == (
        "#60 The goal 5 plan of acme/widget · 2 of 4 done · critical path #41 → #42 · "
        f"bottleneck: #50 blocks the most (0) {NO_YES_WAITS} … Show 2 merged Hide merged"
    )
    heading = attributes_after(page, r'<summary class="plan-heading"(?=[^>]*data-number="60")')
    assert [heading[name] for name in ("data-repository", "data-number", "data-actions")] == [REPO, "60", "approve"]
    found = re.search(r'<summary class="plan-heading"[^>]*data-number="60"[^>]*>(.*?)</summary>', page, re.DOTALL)
    assert found is not None
    assert '<input type="checkbox" class="row-select" aria-label="Select the plan #60 The goal">' in found[1]
    groups = groups_of(page)
    assert groups["plan:acme/widget:#60"] == ["backlog/50", "backlog/48", "backlog/49", "backlog/41", "backlog/42"]
    assert PLAN_50 not in groups
    rows = by_branch(board_rows(board_client, group_by="plan"))
    assert rows["backlog/50"].cells[STATUS_CELL] == "Waits 2 of 4 sub-issues done"
    assert (rows["backlog/50"].cells[2], rows["backlog/41"].cells[2]) == ("The plan 2 of 4 done", "Issue 41")
    assert tree_attributes(rows["backlog/50"]) == (PLAN_50, "true", None, False)
    assert tree_attributes(rows["backlog/41"]) == (None, None, PLAN_50, False)
    assert 'aria-expanded="true"' in page


@pytest.mark.usefixtures("parent_issues")
def test_an_open_parent_issue_whose_spec_pr_merged_stays_in_sight_above_its_nested_plan(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    nest_plan_50_under_goal_60(board_github)
    board_github.add(77, "backlog/50", "MERGED", widget_opened(board_github))
    row = by_branch(board_rows(board_client, group_by="plan"))["backlog/50"]
    assert row.cells[STATUS_CELL] == "Waits 2 of 4 sub-issues done"
    assert "merged-row" not in row.attributes["class"].split()
    assert tree_attributes(row) == (PLAN_50, "true", None, False)


@pytest.mark.usefixtures("parent_issues")
def test_a_sub_issue_branch_with_two_merged_prs_shows_the_title_of_the_newer(
    board_database: sqlite3.Connection, board_github: FakeGithub
) -> None:
    for pr in (71, 72):
        board_github.add(pr, "backlog/41", "MERGED", widget_opened(board_github))
    board = project_board(board_database, list_projects(board_database)[0])
    view = next(view for view in board.rows if view.row.branch == "backlog/41")
    assert (view.row.pr, view.pr_title) == (72, "PR 72")


def test_two_open_prs_of_one_head_branch_show_their_own_titles(
    board_database: sqlite3.Connection, board_github: FakeGithub
) -> None:
    for pr in (81, 82):
        board_github.add(pr, "fix/twin", "OPEN", widget_opened(board_github))
    board = project_board(board_database, list_projects(board_database)[0])
    views = [view for view in board.rows if view.row.branch == "fix/twin"]
    assert sorted((view.row.pr, view.pr_title) for view in views) == [(81, "PR 81"), (82, "PR 82")]


def test_an_open_parent_issue_whose_every_sub_issue_closed_stays_in_sight_after_its_spec_pr_merged(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 60 holds the open issue 43 and issue 50, whose one sub-issue closed."""
    nest_plan_50_under_goal_60(board_github)
    add_other_issue(board_github, 50, "The plan")
    board_github.parents[43] = 60
    board_github.put_issue(sub_issue(backlog_issue(48, (), 12), 50, "closed as completed"))
    board_github.add(77, "backlog/50", "MERGED", widget_opened(board_github))
    row = by_branch(board_rows(board_client, group_by="plan"))["backlog/50"]
    assert row.cells[STATUS_CELL] == "Waits 1 of 1 sub-issues done"


@pytest.mark.usefixtures("parent_issues")
def test_a_merged_task_whose_command_waits_names_its_wait_in_its_row_its_sibling_and_its_parent(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """PR #77 of issue 41 merged, and one command of its body waits. Issue 42 waits for issue 41. The PR
    of issue 48 merged too, and `yesmerge complete` closed its delivery."""
    nest_plan_50_under_goal_60(board_github)
    merged_at = board_github.now - timedelta(minutes=12)
    for pr, branch in ((77, "backlog/41"), (78, "backlog/48")):
        board_github.add(pr, branch, "MERGED", widget_opened(board_github))
        board_github.bodies[pr] = "## After the merge\n\nSet the repository:\n\n```bash\nset-it <repo>\n```\n"
        add_open_delivery(board_database, branch, pr, merged_at)
    complete_the_delivery(board_database, "backlog/48")
    page = board_client.get("/board", params={"group_by": "plan"}).text
    rows = by_branch(TablePage(page, "task-row").rows)
    assert {number: rows[f"backlog/{number}"].cells[STATUS_CELL] for number in (41, 42, 48, 50)} == {
        41: "Merged · your step #77 is merged, run 1 command to finish: set the repository",
        42: "Blocked waits for #41: merged, needs your step",
        48: "Done #78 is merged and checked in production",
        50: "Waits 2 of 4 sub-issues done · #41: merged, needs your step",
    }
    hover = (
        "#77 is merged, run 1 command to finish: set the repository\nset-it <repo>\n"
        f"waits since {local_time(merged_at)}\nholds back #42"
    )
    assert hover in html.unescape(page)
    assert rows["backlog/41"].attributes["data-actions"] == "approve hold drop"
    assert groups_of(board_client.get("/board", params={"group_by": "next"}).text)["needs-you"] == [
        "backlog/41",
        "widget/T2",
        "fix/typo",
    ]
    assert graph_of(board_client).plan_cards == {"#50": "2 of 4 done"}


@pytest.mark.usefixtures("parent_issues")
def test_a_done_row_that_shows_a_later_open_pr_says_that_its_merged_pr_was_checked_in_production(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """`yesmerge complete` closed the delivery of PR #78 of issue 48, and then the worker opened the draft
    #79, which asks the human nothing."""
    nest_plan_50_under_goal_60(board_github)
    board_github.add(78, "backlog/48", "MERGED", widget_opened(board_github))
    add_open_delivery(board_database, "backlog/48", 78, board_github.now - timedelta(minutes=12))
    complete_the_delivery(board_database, "backlog/48")
    board_github.add(79, "backlog/48", "OPEN", widget_opened(board_github))
    board_github.drafts.add(79)
    row = by_branch(board_rows(board_client, group_by="plan"))["backlog/48"]
    assert row.cells[STATUS_CELL] == "Done #78 is merged and checked in production"


@pytest.mark.usefixtures("parent_issues")
def test_a_merged_row_that_carries_the_ask_of_a_later_pr_needs_you(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The delivery of PR #78 of issue 48 waits for its production check, and the later #79 of the
    branch waits for the human's yes."""
    nest_plan_50_under_goal_60(board_github)
    board_github.add(78, "backlog/48", "MERGED", widget_opened(board_github))
    add_open_delivery(board_database, "backlog/48", 78, board_github.now - timedelta(minutes=12))
    board_github.add(79, "backlog/48", "OPEN", widget_opened(board_github))
    page = board_client.get("/board", params={"group_by": "next"}).text
    row = by_branch(TablePage(page, "task-row").rows)["backlog/48"]
    assert row.cells[STATUS_CELL] == "Merged · checking #78 is live, only the production check is left"
    assert "backlog/48" in groups_of(page)["needs-you"]
    assert row.attributes["data-status-url"] == "https://github.com/acme/widget/pull/79"
    assert row.attributes["data-pr-url"] == "https://github.com/acme/widget/pull/78"


@pytest.mark.usefixtures("parent_issues")
def test_a_merged_row_carries_the_mark_approved_of_a_later_pr_that_has_the_human_s_yes(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The delivery of PR #78 of issue 48 waits for its production check, and the later #79 of the
    branch, at tier human, has had the human's yes for two hours."""
    nest_plan_50_under_goal_60(board_github)
    board_github.add(78, "backlog/48", "MERGED", widget_opened(board_github))
    add_open_delivery(board_database, "backlog/48", 78, board_github.now - timedelta(minutes=12))
    board_github.add(79, "backlog/48", "OPEN", widget_opened(board_github))
    [item_id] = board_database.execute("SELECT id FROM work_items WHERE branch = 'backlog/48'").fetchone()
    said_at = utc_text(board_github.now - timedelta(hours=2))
    tier = {"work_item_id": item_id, "tier": "human", "cause": "list-item", "reason": "a UI change", "at": said_at}
    insert(board_database, "tier_changes", tier)
    yes = {"work_item_id": item_id, "decision": "yes", "said_at": said_at, "words": "yes", "head_sha": HEAD}
    insert(board_database, "approvals", yes | {"said_in_session": "session-1", "recorded_at": said_at})
    rows = by_branch(board_rows(board_client, show="approved"))
    assert rows["backlog/48"].cells[STATUS_CELL] == "Merged · checking #78 is live, only the production check is left"


def complete_the_delivery(connection: sqlite3.Connection, branch: str) -> None:
    """Close the branch's work item and its delivery, as `yesmerge complete` closes them."""
    closed_at = utc_text(datetime.now(UTC))
    connection.execute(
        "UPDATE work_items SET closed_at = ?, outcome = 'completed' WHERE branch = ?", (closed_at, branch)
    )
    connection.execute(
        "UPDATE deliveries SET closed_at = ? WHERE work_item_id = (SELECT id FROM work_items WHERE branch = ?)",
        (closed_at, branch),
    )


@pytest.mark.usefixtures("parent_issues")
def test_a_merge_outside_the_delivery_claims_no_production_check(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The delivery of PR #78 closed before the merge, and the supervisor step closed the work item as
    completed after a merge on GitHub."""
    board_github.add(78, "backlog/48", "MERGED", widget_opened(board_github))
    add_open_delivery(board_database, "backlog/48", 78, board_github.now)
    complete_the_delivery(board_database, "backlog/48")
    board_database.execute("UPDATE deliveries SET stage = 0, merge_sha = NULL, merged_at = NULL")
    row = by_branch(board_rows(board_client))["backlog/48"]
    assert row.cells[STATUS_CELL] == "Done #78 is merged"


def test_an_open_parent_issue_shows_its_plan_after_its_every_sub_issue_closed(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 50 lacks the label `backlog`, and no open backlog issue is a sub-issue of it."""
    add_other_issue(board_github, 50, "The plan")
    board_github.put_issue(sub_issue(backlog_issue(48, (), 12), 50, "closed as completed"))
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert groups_of(page)[PLAN_50] == ["backlog/48"]
    assert summary_of(page, PLAN_50).startswith("#50 The plan 1 plan of acme/widget · 1 of 1 done")


@pytest.mark.usefixtures("parent_issues")
def test_the_row_of_a_parent_issue_carries_no_caret_while_its_nested_plan_lists_no_row(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """The Plan filter keeps the row of issue 50 and drops every row of the plan of issue 50."""
    nest_plan_50_under_goal_60(board_github)
    page = board_client.get("/board", params={"group_by": "plan", "plan": "#60 The goal"}).text
    assert groups_of(page) == {"plan:acme/widget:#60": ["backlog/50"]}
    row = by_branch(board_rows(board_client, group_by="plan", plan="#60 The goal"))["backlog/50"]
    assert tree_attributes(row) == (None, None, None, False)
    assert "tree-toggle" not in page


@pytest.mark.usefixtures("parent_issues")
def test_a_plan_nests_at_every_level_under_the_rows_of_its_ancestors(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 60 holds issue 50, which holds issue 40, which holds issue 43."""
    nest_plan_50_under_goal_60(board_github)
    nest_plan_40_under_plan_50(board_github)
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert list(groups_of(page)) == ["plan:acme/widget:#60", "backlog:acme/widget"]
    rows = by_branch(board_rows(board_client, group_by="plan"))
    assert tree_attributes(rows["backlog/40"]) == (PLAN_40, "true", PLAN_50, False)
    assert tree_attributes(rows["backlog/43"]) == (None, None, f"{PLAN_50} {PLAN_40}", False)
    depths = re.findall(r'data-branch="(backlog/\d+)".*?style="--depth: (\d+)"', page, re.DOTALL)
    assert dict(depths) == {
        "backlog/50": "0",
        "backlog/48": "1",
        "backlog/49": "1",
        "backlog/41": "1",
        "backlog/42": "1",
        "backlog/40": "1",
        "backlog/43": "2",
    }


@pytest.mark.usefixtures("parent_issues")
def test_a_backlog_issue_that_is_a_parent_and_a_sub_issue_heads_its_plan_on_its_parents_plan(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    nest_plan_40_under_plan_50(board_github)
    page = board_client.get("/board", params={"group_by": "plan"}).text
    groups = groups_of(page)
    plan_50 = groups[PLAN_50]
    assert plan_50[plan_50.index("backlog/40") + 1] == "backlog/43"
    assert PLAN_40 not in groups
    plan_alone = groups_of(board_client.get("/board", params={"group_by": "plan", "plan": "#40 Issue 40"}).text)
    assert plan_alone == {PLAN_40: ["backlog/43"]}


def close_merged_issue_43_after_the_backlog_copy(board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch) -> None:
    """PR #77 of issue 43 merged and closed the issue, after the server read its copy of the backlog. The
    board shows the plan of a parent only while that copy lists an open issue below the parent."""
    board_github.add(77, "backlog/43", "MERGED", widget_opened(board_github))
    backlog_copy = board_github.open_backlog_issues(REPO, CALL_TIMEOUT)

    def read_before_the_close(_repo: str, _timeout: float) -> list[BacklogIssue]:
        return backlog_copy

    monkeypatch.setattr(github, "open_backlog_issues", read_before_the_close)
    board_github.closed[43] = "completed"


def test_a_nested_plan_whose_every_sub_issue_merged_starts_collapsed(
    board_client: TestClient, board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue 60 holds issue 40, which holds issue 48, closed as completed, and issue 43, closed by its
    merged PR."""
    board_github.parents |= {43: 40, 40: 60}
    add_other_issue(board_github, 60, "The goal")
    close_merged_issue_43_after_the_backlog_copy(board_github, monkeypatch)
    board_github.put_issue(sub_issue(backlog_issue(48, (), 12), 40, "closed as completed"))
    rows = by_branch(board_rows(board_client, group_by="plan"))
    assert tree_attributes(rows["backlog/40"]) == (PLAN_40, "false", None, True)
    assert tree_attributes(rows["backlog/43"]) == (None, None, PLAN_40, False)


@pytest.mark.usefixtures("parent_issues")
def test_the_open_pr_of_a_sub_issue_joins_its_issue_on_the_parents_plan(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    board_github.add(77, "backlog/41", "OPEN", widget_opened(board_github))
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert groups_of(page)["plan:acme/widget:#50"] == ["backlog/41", "backlog/48", "backlog/49", "backlog/42"]
    row = by_branch(board_rows(board_client, group_by="plan"))["backlog/41"]
    assert (row.cells[ID_CELL], row.cells[PR_CELL], row.attributes["data-number"]) == ("#41", "#77", "41")


@pytest.mark.usefixtures("parent_issues")
def test_a_blocked_sub_issue_names_each_item_of_its_after_line_that_holds_it_back(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 42 waits for its sibling 41 and for PR #9, which is on no plan."""
    board_github.edit_issue_body(
        REPO, 42, item_body(ItemText(why="Why.", where="app.py", source="s", after=(41, 9))), CALL_TIMEOUT
    )
    row = by_branch(board_rows(board_client))["backlog/42"]
    assert row.cells[STATUS_CELL] == "Blocked waits for #41, #9"


def test_the_sub_issue_of_a_closed_parent_stays_on_the_parents_plan(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    board_github.parents[43] = 60
    add_other_issue(board_github, 60, "The goal")
    board_github.closed[60] = "completed"
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert summary_of(page, "plan:acme/widget:#60").startswith("#60 1 plan of acme/widget · 0 of 1 done")


def test_a_parent_issue_whose_every_sub_issue_merged_starts_collapsed(
    board_client: TestClient, board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Issue 40 holds issue 48, which closed as completed, and issue 43, closed by its merged PR."""
    board_github.parents[43] = 40
    close_merged_issue_43_after_the_backlog_copy(board_github, monkeypatch)
    board_github.put_issue(sub_issue(backlog_issue(48, (), 12), 40, "closed as completed"))
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert group_attributes(page, "plan:acme/widget:#40") == {
        "data-open-default": "false",
        "data-merged-default": "false",
    }


def test_a_parent_issue_with_an_open_sub_issue_that_cannot_start_starts_expanded(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 40 holds issue 43, which is still open while its PR has merged."""
    board_github.parents[43] = 40
    board_github.add(77, "backlog/43", "MERGED", widget_opened(board_github))
    page = board_client.get("/board", params={"group_by": "plan"}).text
    assert group_attributes(page, "plan:acme/widget:#40") == {
        "data-open-default": "true",
        "data-merged-default": "false",
        "open": "",
    }


@pytest.mark.usefixtures("parent_issues")
def test_the_graph_draws_a_band_per_parent_issue_with_its_critical_path_and_its_merged_sub_issues(
    board_client: TestClient,
) -> None:
    page = board_client.get("/board", params={"view": "graph"}).text
    graph = _GraphPage(page)
    assert graph.bands == {
        "plan:acme/widget:#40": GraphBand(loose=["#43"]),
        "plan:acme/widget:#50": GraphBand(columns=[["#41"], ["#42"]]),
        "backlog:acme/widget": GraphBand(loose=["#2", "#9"]),
    }
    assert ("backlog/41", "backlog/42", "critical") in graph.edges
    assert graph.critical == ["#43", "#41", "#42"]
    assert graph.plan_cards == {}
    assert "1 merged: #48" in text_of(page)
    assert "A bold border and a bold line mark the critical path." in text_of(page)


@pytest.mark.usefixtures("parent_issues")
def test_the_switch_of_merged_and_closed_tasks_draws_their_cards_and_the_arrows_of_their_after_lines(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 41 waits for issue 48, which merged. Issue 49 closed as not planned while its After line still
    named the open issue 41, twice, and the merged issue 48. The switch starts off, and the band then lists
    the merged task in its head, as before."""
    board_github.put_issue(sub_issue(backlog_issue(49, (), 11, after=(41, 41, 48)), 50, "closed as not planned"))
    after_48 = item_body(ItemText(why="Why 41.", where="app/41.py:3", source="daily review", after=(48,)))
    board_github.edit_issue_body(REPO, 41, after_48, CALL_TIMEOUT)
    hidden = board_client.get("/board", params={"view": "graph"}).text
    assert _GraphPage(hidden).bands[PLAN_50] == GraphBand(columns=[["#41"], ["#42"]])
    assert _GraphPage(hidden).edges == [("backlog/41", "backlog/42", "critical")]
    assert "1 merged: #48" in text_of(hidden)
    assert re.findall(r'data-param="done" data-value="(\d?)"\s+aria-pressed="(\w+)"', hidden) == [
        ("", "true"),
        ("1", "false"),
    ]
    assert 'href="/board?view=graph&amp;done=1"' in hidden
    shown = board_client.get("/board", params={"view": "graph", "done": "1"}).text
    graph = _GraphPage(shown)
    assert graph.bands[PLAN_50] == GraphBand(columns=[["#48"], ["#41"], ["#49", "#42"]])
    assert sorted(graph.edges) == [
        ("backlog/41", "backlog/42", "critical"),
        ("backlog/41", "backlog/49", "dependency"),
        ("backlog/48", "backlog/41", "dependency"),
        ("backlog/48", "backlog/49", "dependency"),
    ]
    assert "merged:" not in text_of(shown)
    assert "faded green is merged or closed" in text_of(shown)
    assert re.findall(r'class="graph-card color-green"\s+data-node="acme/widget\|(backlog/\d+)"', shown) == [
        "backlog/48",
        "backlog/49",
    ]


@pytest.mark.usefixtures("parent_issues")
def test_the_graph_draws_a_nested_parent_issue_as_a_stacked_card_in_the_band_of_the_plan_that_holds_it(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    nest_plan_40_under_plan_50(board_github)
    graph = graph_of(board_client)
    assert graph.bands[PLAN_40] == GraphBand(loose=["#43"])
    assert graph.bands[PLAN_50] == GraphBand(columns=[["#41"], ["#42"]], loose=["#40"])
    assert graph.plan_cards == {"#40": "0 of 1 done"}


@pytest.mark.usefixtures("parent_issues")
def test_the_graph_keeps_the_stacked_card_of_a_parent_issue_with_an_after_line_in_the_band_of_its_own_plan(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 40 waits for issue 42, a card on the critical path of plan 50. The arrow from #42 needs the
    card of #40 on the graph."""
    after_42 = item_body(ItemText(why="Why 40.", where="app/40.py:3", source="daily review", after=(42,)))
    board_github.edit_issue_body(REPO, 40, after_42, CALL_TIMEOUT)
    graph = graph_of(board_client)
    assert graph.bands[PLAN_40] == GraphBand(columns=[["#40"]], loose=["#43"])
    assert ("backlog/42", "backlog/40", "dependency") in graph.edges
    assert graph.plan_cards == {"#40": "0 of 1 done"}


@pytest.mark.usefixtures("parent_issues")
def test_the_graph_runs_an_arrow_that_skips_a_column_in_a_lane_and_makes_bold_only_the_steps_of_the_critical_path(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    """Issue 43 moves to plan 50 and waits for issues 41 and 42, as #2853 waits for #2850 and #2851 in the
    plan of #2804. The critical path #41 → #42 → #43 does not run along the arrow #41 → #43."""
    after_41_42 = item_body(ItemText(why="Why 43.", where="app/43.py:3", source="daily review", after=(41, 42)))
    board_github.edit_issue_body(REPO, 43, after_41_42, CALL_TIMEOUT)
    board_github.parents[43] = 50
    page = board_client.get("/board", params={"view": "graph"}).text
    graph = _GraphPage(page)
    assert graph.bands[PLAN_50] == GraphBand(columns=[["#41"], ["#42"], ["#43"]])
    assert sorted(graph.edges) == [
        ("backlog/41", "backlog/42", "critical"),
        ("backlog/41", "backlog/43", "dependency"),
        ("backlog/42", "backlog/43", "critical"),
    ]
    assert graph.lanes == {("backlog/41", "backlog/43"): 0}
    assert '<div class="graph-columns" style="--lanes: 1">' in page


@pytest.mark.usefixtures("parent_issues")
def test_a_filter_that_lists_only_a_parent_issue_of_its_plan_draws_the_band_with_its_stacked_card(
    board_client: TestClient,
) -> None:
    """The chip Waiting lists issue 40, which waits for its sub-issues, and not its one sub-issue, issue 43,
    which waits for the runner in the group Up next."""
    graph = graph_of(board_client, show="waiting")
    assert graph.bands[PLAN_40] == GraphBand(loose=["#40"])
    assert graph.plan_cards == {"#40": "0 of 1 done"}


@pytest.mark.usefixtures("parent_issues")
def test_the_graph_keeps_the_stacked_card_of_a_held_parent_issue_in_the_band_of_its_own_plan(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    board_github.labels[40].append(HOLD_LABEL)
    graph = graph_of(board_client)
    assert graph.bands[PLAN_40] == GraphBand(loose=["#43", "#40"])
    assert graph.plan_cards == {"#40": "Held"}


@pytest.mark.usefixtures("parent_issues")
def test_each_band_of_the_graph_collapses_like_a_section_and_both_views_hold_collapse_all(
    board_client: TestClient,
) -> None:
    graph = board_client.get("/board", params={"view": "graph"}).text
    assert attributes_after(graph, r'<details class="graph-band" data-group="plan:acme/widget:#50"') == {
        "data-open-default": "true",
        "open": "",
    }
    for page in (graph, board_client.get("/board").text):
        assert re.findall(r'data-open-all="(\w+)">([^<]*)<', page) == [
            ("false", "Collapse all"),
            ("true", "Expand all"),
        ]


@dataclass
class GraphBand:
    """The IDs of the cards of a band of the Graph view: each column's, and the box of the cards with no arrow."""

    columns: list[list[str]] = field(default_factory=list[list[str]])
    loose: list[str] = field(default_factory=list[str])


class _GraphPage(HTMLParser):
    """The bands of the Graph view by their key, the arrows as their two branches and their kind, the words
    of each arrow that carries words, the lane of each arrow that has one by its two branches, the IDs of the cards on a critical path, and the status of each
    stacked card of a parent issue by its ID. A card of a not-before time reads `not before`."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.bands: dict[str, GraphBand] = {}
        self.edges: list[tuple[str, str, str]] = []
        self.labels: list[str] = []
        self.lanes: dict[tuple[str, str], int] = {}
        self.critical: list[str] = []
        self.plan_cards: dict[str, str] = {}
        self._place: list[str] = []
        self._plan_card = ""
        self._in_status = False
        self.feed(page)

    def handle_data(self, data: str) -> None:
        if self._in_status and self._plan_card:
            self.plan_cards[self._plan_card] += data

    def handle_endtag(self, tag: str) -> None:
        if self._in_status and tag == "span":
            self._in_status, self._plan_card = False, ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        classes = attributes.get("class", "").split()
        if attributes.get("id") == "task-graph":
            edges = json.loads(attributes["data-edges"])
            self.edges = [
                (edge["source"].split("|", 1)[1], edge["target"].split("|", 1)[1], edge["kind"]) for edge in edges
            ]
            self.labels = [edge["label"] for edge in edges if edge["label"]]
            self.lanes = {
                (edge["source"].split("|", 1)[1], edge["target"].split("|", 1)[1]): edge["lane"]
                for edge in edges
                if edge["lane"] is not None
            }
        if "graph-band" in classes:
            self.bands[attributes["data-group"]] = GraphBand()
        elif "graph-column" in classes:
            self._place = []
            self._band.columns.append(self._place)
        elif "graph-loose" in classes:
            self._place = self._band.loose
        elif "graph-card" in classes:
            self._place.append(attributes.get("data-id", "not before"))
            if "critical" in classes:
                self.critical.append(attributes["data-id"])
            if "plan-card" in classes:
                self._plan_card = attributes["data-id"]
                self.plan_cards[self._plan_card] = ""
        elif "graph-card-status" in classes:
            self._in_status = True

    @property
    def _band(self) -> GraphBand:
        return list(self.bands.values())[-1]


def graph_of(board_client: TestClient, **filters: str) -> _GraphPage:
    return _GraphPage(board_client.get("/board", params={"view": "graph", **filters}).text)


def test_the_graph_draws_one_backlog_band_whose_rows_wait_on_nothing_in_the_box_of_loose_cards(
    board_client: TestClient,
) -> None:
    page = board_client.get("/board", params={"view": "graph"}).text
    graph = _GraphPage(page)
    assert graph.bands == {"backlog:acme/widget": GraphBand(loose=["#2", "#9", "#40", "#41", "#42", "#43"])}
    assert graph.edges == []
    assert '<span class="graph-card-status">Approve #2</span>' in page
    assert "Amber needs you, blue runs, grey waits." in text_of(page)
    assert 'class="task-row' not in page
    assert '<a href="/board" data-param="view" data-value="list"\n         aria-pressed="false">List</a>' in page


def test_the_graph_draws_the_hold_of_a_direction_issue_a_not_before_time_and_an_after_line_on_a_pr(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """Direction issue 44 checks the file of issue 40, issue 45 starts no earlier than 2099, and issue 46
    waits for PR #2. Issue 47 carries the hold label, so its not-before line draws no card. A search for the
    backlog issues leaves PR #2 and its arrow out, and #46 still stands in a column, since it waits on PR #2."""
    direction = backlog_issue(44, (DIRECTION_LABEL,), 2)
    early = backlog_issue(45, ("tier:human",), 8)
    held = backlog_issue(47, ("tier:human", HOLD_LABEL), 6)
    replace_backlog(
        board_github,
        [
            backlog_issue(40, ("tier:human",), 9),
            direction.model_copy(
                update={"body": item_body(ItemText(why="Why 44.", where="app/40.py", source="a signal on a file"))}
            ),
            early.model_copy(update={"body": f"{early.body}\nNot before: 2099-01-01\n"}),
            backlog_issue(46, ("tier:human",), 7, after=(2,)),
            held.model_copy(update={"body": f"{held.body}\nNot before: 2099-01-01\n"}),
        ],
    )
    with dashboard_client(server.create_app()) as board_client:
        graph = graph_of(board_client)
        searched = graph_of(board_client, query="Issue")
    assert graph.bands["backlog:acme/widget"] == GraphBand(
        columns=[["#2", "#44", "not before"], ["#40", "#45", "#46"]], loose=["#9", "#47"]
    )
    assert graph.edges == [
        ("widget/T2", "backlog/46", "dependency"),
        ("backlog/44", "backlog/40", "hold"),
        ("backlog/45|not-before", "backlog/45", "not-before"),
    ]
    assert graph.labels == ["same file"]
    assert list(searched.bands) == ["backlog:acme/widget"]
    assert searched.bands["backlog:acme/widget"] == GraphBand(
        columns=[["#44", "not before", "#46"], ["#40", "#45"]], loose=["#47"]
    )
    assert searched.edges == [
        ("backlog/44", "backlog/40", "hold"),
        ("backlog/45|not-before", "backlog/45", "not-before"),
    ]


def test_a_tier_auto_pr_whose_worker_asks_a_decision_waits_for_the_human(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_github.add(4, "widget/T4", "OPEN", widget_opened(board_github))
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now - timedelta(hours=1))
    respond(claude_home, "worker-4", DECISION, board_github.now - timedelta(minutes=5))
    read_github_again(board_client, board_database, monkeypatch)
    row = by_branch(board_rows(board_client))["widget/T4"]
    assert row.cells[STATUS_CELL].startswith("Decide Pick A or B.")


def test_a_worker_gone_at_a_decision_before_a_pull_request_joins_its_issue_and_waits_for_the_human(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lease = open_lease(board_database, "backlog/40", "worker-40", "runner", board_github.now - timedelta(hours=1))
    respond(claude_home, "worker-40", DECISION, board_github.now - timedelta(minutes=5))
    end_lease(board_database, lease, "session-gone", board_github.now)
    build_again(board_client, monkeypatch)
    rows = [row for row in asks(board_client) if row.attributes["data-branch"] == "backlog/40"]
    assert [row.cells[ID_CELL] for row in rows] == ["#40"]
    assert rows[0].cells[STATUS_CELL].startswith("Decide Pick A or B.")
    assert open_session_of(rows[0]) == ("backlog/40", "Open in Claude Code")


@pytest.mark.parametrize(
    ("filters", "branches"),
    [
        ({"show": "up-next"}, ["backlog/40", "backlog/41", "backlog/42", "backlog/43"]),
        ({"query": "pr 2"}, ["widget/T2"]),
        ({"query": "#41"}, ["backlog/41"]),
        ({"tier": "human"}, ["widget/T2"]),
        ({"plan": "no plan", "show": "needs-you"}, ["widget/T2", "fix/typo"]),
        ({"tier": "human", "query": "9"}, []),
    ],
)
def test_the_filters_and_the_chips_narrow_the_rows(
    board_client: TestClient, filters: dict[str, str], branches: list[str]
) -> None:
    assert [row.attributes["data-branch"] for row in board_rows(board_client, **filters)] == branches


def test_a_chip_of_a_mark_lists_the_board_rows_of_that_mark(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    yes = {
        "work_item_id": 1,
        "decision": "yes",
        "said_at": utc_text(board_github.now - timedelta(hours=2)),
        "words": "yes",
    }
    insert(
        board_database,
        "approvals",
        yes | {"said_in_session": "session-1", "head_sha": HEAD, "recorded_at": utc_text(board_github.now)},
    )
    note = LaunchNote(project_id=1, branch="fix/typo", kind="throttled", reason=THROTTLE, since=board_github.now)
    put_launch_note(board_database, note)
    build_again(board_client, monkeypatch)
    assert [row.attributes["data-branch"] for row in board_rows(board_client, show="approved")] == ["widget/T2"]
    assert [row.attributes["data-branch"] for row in board_rows(board_client, show="throttled")] == ["fix/typo"]


@pytest.mark.usefixtures("fake_claude")
def test_the_urgent_chip_lists_the_urgent_issues_and_each_row_shows_the_badge(
    board_checkout: Path, board_github: FakeGithub
) -> None:
    """Issue 40, whose branch has the open PR #7, and issue 42, whose branch has no PR, carry the label
    urgent. The urgent chip counts and lists both rows, and only their titles show the badge."""
    board_github.add(7, "backlog/40", "OPEN", widget_opened(board_github))
    replace_backlog(
        board_github,
        [
            backlog_issue(40, ("tier:human", URGENT_LABEL), 9),
            backlog_issue(41, ("tier:human",), 5),
            backlog_issue(42, ("tier:human", URGENT_LABEL), 3),
        ],
    )
    with dashboard_client(server.create_app()) as board_client:
        page = board_client.get("/board").text
        rows = by_branch(board_rows(board_client))
        urgent = board_rows(board_client, show="urgent")
    assert re.search(
        r'data-value="urgent"\s+aria-pressed="false"[^>]*>\s*<span class="dot color-red"></span>urgent <b>2</b>', page
    )
    assert sorted(row.attributes["data-branch"] for row in urgent) == ["backlog/40", "backlog/42"]
    assert [rows[branch].cells[TITLE_CELL] for branch in ("backlog/40", "backlog/41", "backlog/42")] == [
        "urgent Issue 40 backlog of acme/widget",
        "Issue 41 backlog of acme/widget",
        "urgent Issue 42 backlog of acme/widget",
    ]


def test_the_urgent_chip_hides_without_an_urgent_issue(board_client: TestClient) -> None:
    assert 'data-value="urgent"' not in board_client.get("/board").text


def test_the_bare_address_groups_by_plan_and_presses_the_plan_switch(board_client: TestClient) -> None:
    page = board_client.get("/board").text
    assert groups_of(page) == groups_of(board_client.get("/board", params={"group_by": "plan"}).text)
    assert re.search(r'href="/board"\s+data-param="group_by"\s+data-value="plan"\s+aria-pressed="true"', page)
    assert re.search(r'href="/board\?group_by=next"\s+data-param="group_by"\s+data-value="next"', page)


def test_a_chip_of_one_group_lists_that_group_alone_and_marks_its_chip(board_client: TestClient) -> None:
    page = board_client.get("/board", params={"show": "done", "group_by": "next"}).text
    assert list(groups_of(page)) == ["done"]
    assert group_attributes(page, "done") == {"data-open-default": "true", "data-merged-default": "false", "open": ""}
    assert re.search(r'data-value="done"\s+aria-pressed="true"', page)


@pytest.fixture
def gadget(board_database: sqlite3.Connection, tmp_path: Path, make_repository: MakeRepository) -> None:
    """A second registered project, `acme/gadget`, with no plan. The fake GitHub gives it the open PRs
    and the backlog of `acme/widget`."""
    board_checkout = make_repository(tmp_path / "gadget", None)
    (board_checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n')
    add_project(board_database, "acme/gadget", board_checkout)


def links(page: str, label: str) -> dict[str, str]:
    """The address of each link of the navigation that `label` names, by its first words."""
    navigation = re.search(rf'<nav [^>]*aria-label="{label}">(.*?)</nav>', page, re.DOTALL)
    assert navigation is not None
    return {
        html.unescape(words).strip(): html.unescape(url)
        for url, words in re.findall(r'href="([^"]*)"[^>]*>([^<]*)<', navigation[1])
    }


@pytest.mark.usefixtures("gadget")
def test_the_project_list_shows_every_project_or_the_one_chosen_with_its_daily_cap_and_the_links_keep_the_choice(
    board_client: TestClient,
) -> None:
    every = board_client.get("/board").text
    assert {row.attributes["data-repository"] for row in TablePage(every, "task-row").rows} == {"acme/gadget", REPO}
    assert project_list_of(every) == (
        {
            "all projects": "/board",
            "acme/gadget": "/board?project=acme%2Fgadget",
            REPO: "/board?project=acme%2Fwidget",
        },
        "all projects",
    )
    assert [label for _, label, _ in limit_bars_of(every)] == [
        "used memory",
        "weekly AI usage",
        "daily start cap acme/gadget",
        "daily start cap acme/widget",
    ]
    chosen = board_client.get("/board", params={"project": "acme/gadget", "query": "9"}).text
    assert project_list_of(chosen)[1] == "acme/gadget"
    assert [label for _, label, _ in limit_bars_of(chosen)] == [
        "used memory",
        "weekly AI usage",
        "daily start cap acme/gadget",
    ]
    assert [(row.attributes["data-repository"], row.cells[PR_CELL]) for row in TablePage(chosen, "task-row").rows] == [
        ("acme/gadget", "#9")
    ]
    assert "All 6 Needs you 2" in text_of(chosen)
    assert links(chosen, "Tabs") == {
        "Tasks": "/board?project=acme%2Fgadget",
        "Usage": "/usage?project=acme%2Fgadget",
        "Reviews": "/reviews?project=acme%2Fgadget",
        "Terms": "/terms?project=acme%2Fgadget",
    }
    assert '<input type="hidden" name="project" value="acme/gadget">' in chosen
    assert {row.attributes["data-repository"] for row in board_rows(board_client, project=REPO)} == {REPO}


def test_one_project_hides_the_project_list_and_an_unregistered_one_is_not_found(board_client: TestClient) -> None:
    assert 'aria-label="Project"' not in board_client.get("/board").text
    assert board_client.get("/board", params={"project": "acme/other"}).status_code == 404


def test_a_filter_that_matches_nothing_says_so(board_client: TestClient) -> None:
    assert "No row matches these filters." in board_client.get("/board", params={"query": "nothing"}).text


@pytest.mark.parametrize(
    ("kind", "status", "shown"),
    [
        (
            "background",
            "busy",
            ("Running a background session in a turn holds the branch · 1 check fails", "active now"),
        ),
        (
            "interactive",
            "idle",
            ("Waits its session ended at GATE: waiting for #9 to merge · 1 check fails", "idle 1 min"),
        ),
    ],
)
@pytest.mark.usefixtures("answered_after_the_turn_end_line")
def test_an_in_review_row_asks_no_yes_while_a_holder_works_on_its_pr(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    board_client: TestClient, fake_claude: FakeClaude, kind: str, status: str, shown: tuple[str, str]
) -> None:
    fake_claude.list_session("session-new", kind, os.getpid(), "short")
    fake_claude.sessions[-1]["status"] = status
    row = by_branch(board_rows(board_client))["widget/T2"]
    assert (row.cells[STATUS_CELL], row.cells[ACTIVITY_CELL]) == shown


def test_needs_you_ranks_the_rows_by_their_wait_and_folds_each_ask_into_its_row(  # noqa: PLR0913
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection, claude_home: Path
) -> None:
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now - timedelta(hours=1))
    decided = board_github.now - timedelta(minutes=5)
    respond(claude_home, "worker-4", DECISION, decided)
    rows = asks(board_client)
    assert [(row.cells[ID_CELL], row.cells[STATUS_CELL]) for row in rows] == [
        ("#2", "Approve the implementation · 1 check fails"),
        ("#9", "Approve the implementation · 1 check fails"),
        ("—", "Decide Pick A or B. <script>x</script> See https://example.com/a. GATE: decision"),
    ]
    assert [open_session_of(row) for row in rows] == [
        ("widget/T2", "Open in Claude Code"),
        ("", ""),
        ("widget/T4", "Open in Claude Code"),
    ]
    assert [row.attributes["data-status-url"] for row in rows] == [
        "https://github.com/acme/widget/pull/2",
        "https://github.com/acme/widget/pull/9",
        "",
    ]


def test_a_human_action_issue_is_your_step_whose_status_starts_a_session(  # noqa: PLR0913 -- four fixtures, which a model of the case would only rename
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_github.put_issue(backlog_issue(44, (HUMAN_ACTION_LABEL,), 3))
    read_github_again(board_client, board_database, monkeypatch)
    (row,) = [row for row in asks(board_client) if row.attributes["data-number"] == "44"]
    assert row.cells[STATUS_CELL] == "Your step a step that only you can do"
    assert row.attributes["data-status-url"] == "https://github.com/acme/widget/issues/44"
    assert row.attributes["data-your-step"] == "1"
    pane = board_client.get("/api/detail/backlog/44", params={"repository": REPO}).text
    assert f'step-session-button" data-repository="{REPO}" data-number="44"' in pane
    assert row.attributes["data-actions"] == "approve step hold drop"
    assert row.cells[ACTIVITY_CELL] == "idle 3 d"
    assert "activity-stale" in board_client.get("/board").text


@pytest.mark.usefixtures("fake_claude")
def test_the_id_links_to_github_and_a_depends_on_number_names_its_row_or_links_to_github(
    board_checkout: Path, board_github: FakeGithub
) -> None:
    """PR #2 is a row of the page. Issue #70 has no label `backlog`, so no row shows it."""
    add_other_issue(board_github, 70, "Outside the backlog")
    replace_backlog(board_github, [backlog_issue(44, (), 3, after=(2, 70))])
    with dashboard_client(server.create_app()) as board_client:
        page = board_client.get("/board").text
    github_page = "https://github.com/acme/widget"
    assert re.search(rf'<td class="row-id whole-value"><a href="{github_page}/issues/44"[^>]*>#44</a></td>', page)
    assert re.search(rf'<td class="row-id whole-value"><a href="{github_page}/pull/2"[^>]*>#2</a></td>', page)
    assert re.search(r'<button type="button" class="dep-chip [^"]*" data-branch="widget/T2"[^>]*>#2</button>', page)
    assert re.search(rf'<a class="dep-chip dep-none" href="{github_page}/issues/70"[^>]*>#70</a>', page)


@pytest.mark.usefixtures("fake_claude")
def test_a_human_action_issue_waits_for_the_open_items_of_its_after_line_before_it_is_your_step(
    board_checkout: Path, board_github: FakeGithub
) -> None:
    """PR #2 is open, and PR #1 merged."""
    replace_backlog(
        board_github,
        [
            backlog_issue(44, (HUMAN_ACTION_LABEL,), 3, after=(1, 2)),
            backlog_issue(45, (HUMAN_ACTION_LABEL,), 3, after=(1,)),
        ],
    )
    with dashboard_client(server.create_app()) as board_client:
        rows = by_number(backlog(board_client))
        asked = [row.attributes["data-number"] for row in asks(board_client)]
    assert [(rows[number].cells[STATUS_CELL], rows[number].attributes["data-actions"]) for number in (44, 45)] == [
        ("Waits for #2", "approve step hold drop"),
        ("Your step a step that only you can do", "approve step hold drop"),
    ]
    assert ("44" in asked, "45" in asked) == (False, True)


def test_the_detail_pane_of_a_row_shows_its_ask_status_times_brief_turn_end_line_and_actions(
    board_client: TestClient, board_checkout: Path
) -> None:
    pane = board_client.get("/api/detail/widget/T2", params={"repository": REPO})
    assert pane.status_code == 200
    assert 'data-hint="Close (Esc)"' in pane.text
    assert browser_tooltips_of(pane.text) == []
    text = text_of(pane.text)
    for expected in [
        "no plan / #2 × PR 2",
        "What you are asked Approve the implementation #2 1 check fails waits for you since",
        "Times PR #2 opened",
        "Brief Waiting. GATE: waiting for #9 to merge",
        "Last turn-end line GATE: waiting for #9 to merge",
        "What the worker did last",
        "Open in Claude Code Open PR #2 on GitHub",
    ]:
        assert expected in text
    assert 'class="link-button open-session-button" data-repository="acme/widget" data-branch="widget/T2"' in pane.text
    assert 'data-part="state"' not in pane.text
    ask = attributes_after(pane.text, '<button type="button" class="status status-button"')
    assert (ask["data-repository"], ask["data-session-branch"], ask["data-open-session"]) == (
        "acme/widget",
        "widget/T2",
        "Open in Claude Code",
    )


def test_the_detail_pane_of_a_reviewed_row_shows_its_review_summary(
    board_client: TestClient, board_database: sqlite3.Connection
) -> None:
    assert 'data-part="reviews"' not in board_client.get("/api/detail/widget/T2", params={"repository": REPO}).text
    item_id = board_database.execute("SELECT id FROM work_items WHERE branch = 'widget/T2'").fetchone()[0]
    run = {"work_item_id": item_id, "head_sha": "a" * 40, "review_number": 1, "vendor": "codex", "model": "gpt-5.6-sol"}
    run |= {"implementer_model": "claude-opus-5-5", "role": "scheduled", "status": "ok", "independence": "clean"}
    started = utc_text(datetime.now(UTC) - timedelta(hours=1))
    insert(
        board_database, "review_runs", run | {"id": 1, "started_at": started, "recorded_at": started, "duration_s": 600}
    )
    finding = {"run_id": 1, "artifact": "code", "dedup_key": "2-code-01", "severity_claimed": "must-fix"}
    insert(
        board_database, "review_findings", finding | {"gate_failed": "none", "score": 8, "fix_disposition": "adapted"}
    )
    pane = board_client.get("/api/detail/widget/T2", params={"repository": REPO}).text
    assert 'class="review-square decision-fixed serious"' in pane
    assert (
        "Review 1 fixed · a ring marks a score of 7 or more round head reviewer model status took findings 1 aaaaaaa codex "
        in (text_of(pane))
    )
    assert "gpt-5.6-sol ok 10 min 1" in text_of(pane)


def test_the_detail_pane_of_an_issue_shows_its_lines_and_its_actions(board_client: TestClient) -> None:
    text = text_of(board_client.get("/api/detail/backlog/40", params={"repository": REPO}).text)
    for expected in [
        "backlog / #40 × Issue 40",
        "From the issue Why Why 40. Where app/40.py Source daily review seen again 2 times, last on 2026-09-24",
        "Open issue #40 on GitHub Start now Hold Reason Drop",
    ]:
        assert expected in text
    assert "Brief" not in text
    assert "depends on" not in text


@pytest.mark.usefixtures("board_database")
def test_the_detail_pane_formats_the_lines_of_an_issue(board_github: FakeGithub) -> None:
    """A Why text of two paragraphs and a numbered list shows as paragraphs and a list, each path of the
    Where line as code, and the Source line with its link, in the style of the brief."""
    why = "The file breaks its rules in `docs/a.md`.\n\n1. Add the terms.\n2. Split the bullet.\n\nStage D: read it."
    body = item_body(ItemText(why=why, where="app/a.py, app/b.py", source="review, https://example.com/r"))
    board_github.edit_issue_body(REPO, 40, body, CALL_TIMEOUT)
    with dashboard_client(server.create_app()) as board_client:
        pane = board_client.get("/api/detail/backlog/40", params={"repository": REPO}).text
    issue_part = pane[pane.index('data-part="issue"') : pane.index("</section>", pane.index('data-part="issue"'))]
    assert "<p>The file breaks its rules in <code>docs/a.md</code>.</p>" in issue_part
    assert "<ol>\n<li>Add the terms.</li>\n<li>Split the bullet.</li>\n</ol>" in issue_part
    assert "<p>Stage D: read it.</p>" in issue_part
    assert "<li><code>app/a.py</code></li><li><code>app/b.py</code></li>" in issue_part
    assert '<a href="https://example.com/r" rel="noopener" target="_blank">' in issue_part
    assert issue_part.count('class="brief-text"') == 3


def test_the_pane_of_a_decision_renders_its_text_as_safe_markdown(  # noqa: PLR0913
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection, claude_home: Path
) -> None:
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now - timedelta(hours=1))
    respond(claude_home, "worker-4", DECISION, board_github.now - timedelta(minutes=5))
    pane = board_client.get("/api/detail/widget/T4", params={"repository": REPO}).text
    assert "What you are asked Decide" in text_of(pane)
    assert "<strong>A</strong>" in pane
    assert "&lt;script&gt;" in pane
    assert "javascript:" not in pane
    assert '<a href="https://example.com/a" rel="noopener" target="_blank">' in pane


def test_a_pane_of_no_row_is_not_found(board_client: TestClient) -> None:
    assert board_client.get("/api/detail/widget/T9", params={"repository": REPO}).status_code == 404


def test_the_worker_log_reads_the_newest_session_of_the_branch(
    board_client: TestClient, board_github: FakeGithub, claude_home: Path
) -> None:
    at = board_github.now - timedelta(minutes=90)
    tool_call = '{"type":"assistant","uuid":"a-tool","timestamp":"%s","message":{"id":"m","model":"m","content":[{"type":"tool_use","name":"Bash","input":{"command":"gh pr view 9"}}],"usage":{"input_tokens":1,"output_tokens":1,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}'
    write_transcript(claude_home, "session-new", [tool_call % at.isoformat()])
    log = board_client.get("/api/worker-log/widget/T2", params={"repository": REPO}).json()
    clock_of = [moment.astimezone().strftime("%H:%M:%S") for moment in (board_github.now - timedelta(hours=2), at)]
    assert log == {
        "lines": [
            f"{clock_of[0]}  claude  Waiting. GATE: waiting for #9 to merge",
            f"{clock_of[1]}  ran     Bash: gh pr view 9",
        ],
        "error": None,
    }
    unknown = board_client.get("/api/worker-log/fix/typo", params={"repository": REPO}).json()
    assert unknown == {"lines": [], "error": "no session of fix/typo is on record"}


def test_the_log_of_a_block_reads_its_session_or_subagent_in_its_window(
    board_client: TestClient, board_github: FakeGithub, claude_home: Path
) -> None:
    said = '{"type":"assistant","uuid":"%s","timestamp":"%s","message":{"id":"%s","model":"m","content":[{"type":"text","text":"%s"}],"usage":{"input_tokens":1,"output_tokens":1,"cache_creation_input_tokens":0,"cache_read_input_tokens":0}}}'
    times = [board_github.now - timedelta(minutes=minutes) for minutes in (30, 20, 10)]
    write_transcript(
        claude_home, "s-block", [said % (f"a{n}", at.isoformat(), f"m{n}", f"step {n}") for n, at in enumerate(times)]
    )
    subagent = claude_home / "projects" / "-src-widget" / "s-block" / "subagents" / "agent-x1.jsonl"
    subagent.parent.mkdir(parents=True)
    subagent.write_text(said % ("x", times[1].isoformat(), "mx", "searched") + "\n")

    def log(**query: str) -> dict[str, object]:
        window = {"start": times[0].isoformat(), "end": times[1].isoformat()}
        return board_client.get("/api/worker-log", params={"session": "s-block", **window, **query}).json()

    clock_of = [at.astimezone().strftime("%H:%M:%S") for at in times]
    assert log() == {"lines": [f"{clock_of[0]}  claude  step 0", f"{clock_of[1]}  claude  step 1"], "error": None}
    assert log(agent="x1") == {"lines": [f"{clock_of[1]}  claude  searched"], "error": None}
    later = {"start": (times[2] + timedelta(minutes=1)).isoformat(), "end": board_github.now.isoformat()}
    assert log(**later)["error"] == "no readable line of session s-block lies in the block's time"
    assert log(agent="x9")["error"] == "no readable line of subagent x9 of session s-block lies in the block's time"
    assert log(session="s-gone")["error"] == "no transcript of session s-gone is found"
    outside = board_client.get(
        "/api/worker-log",
        params={"session": "../s-block", "start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"},
    )
    assert outside.status_code == 422


def test_each_backlog_issue_reads_the_work_on_it_and_the_tier_of_its_work_item(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    lease = open_lease(board_database, "backlog/40", "worker-40", "runner", board_github.now - timedelta(minutes=30))
    failed = LaunchNote(
        project_id=1, branch="backlog/41", kind="failed", reason="stage A failed", since=board_github.now
    )
    put_launch_note(board_database, failed)
    insert(
        board_database,
        "work_items",
        {"project_id": 1, "branch": "backlog/42", "pr_number": 77, "started_at": utc_text(board_github.now)},
    )
    rows = [by_number(backlog(board_client))[number] for number in (40, 41, 42, 43)]
    assert [(row.cells[STATUS_CELL], row.cells[PR_CELL]) for row in rows] == [
        (f"Running lease {lease.id} open since {lease.started_at.astimezone():%Y-%m-%d %H:%M}", f"— {HAND}"),
        ("Waits failed: stage A failed", "—"),
        ("Waits its work opened PR #77", "#77"),
        ("Waits " + RUNNER_OFF.status.detail, "—"),
    ]
    assert rows[0].cells[ACTIVITY_CELL] == "active now"
    assert rows[0].attributes["data-actions"] == "approve drop"


AUTO_START: ProjectSettingsChange = {"runner_enabled": True, "backlog_auto_start": True}


def settings_daily_cap(database: sqlite3.Connection) -> int:
    """The daily cap that the row of project 1 holds."""
    settings = project_settings(database, 1)
    assert settings is not None
    return settings.daily_cap


FIRST_IN_LINE = "queued: first in line, the next runner pass starts it within 5 minutes"


ONE_AHEAD = "queued: 1 issue ahead, the runner starts one every 5 minutes"


TWO_AHEAD = "queued: 2 issues ahead, the runner starts one every 5 minutes"


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        pytest.param(
            AUTO_START,
            [FIRST_IN_LINE, ONE_AHEAD, TWO_AHEAD, "queued: 3 issues ahead, the runner starts one every 5 minutes"],
            id="queued",
        ),
        pytest.param(
            AUTO_START | {"daily_cap": 1},
            [f"throttled: {DAILY_CAP_REACHED}: 1 of 1 starts today opened a PR or still run, next after {{midnight}}"]
            * 4,
            id="capped",
        ),
        pytest.param(
            {"runner_enabled": True},
            [AUTO_START_OFF.status.detail] * 4,
            id="auto-start-off",
        ),
        pytest.param(AUTO_START | {"runner_enabled": False}, [RUNNER_OFF.status.detail] * 4, id="runner-off"),
    ],
)
def test_a_backlog_issue_without_work_reads_what_it_waits_for(  # noqa: PLR0913
    board_checkout: Path,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    settings: ProjectSettingsChange,
    expected: list[str],
) -> None:
    """The runner started tier-auto plan task T4 today. Issues 40, 41 and 42 carry the label of tier
    human, and 43 the label of tier auto, and the daily cap holds every one. `settings` changes the
    project's values, and `expected` names the next local midnight as `{midnight}`."""
    change_settings(REPO, settings)
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now)
    midnight = local_time(next_local_day_start(board_github.now))
    with dashboard_client(server.create_app()) as board_client:
        statuses = backlog_statuses(board_client)
    assert statuses == [status.format(midnight=midnight) for status in expected]


def test_a_backlog_issue_shows_no_hand_while_its_work_item_is_untiered(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The runner started issues 40, 41 and 42 without a tier. The PR of issue 41 gave its work item
    the first tier row. Issue 42 opened PR #77, and no command has named the PR yet."""
    change_settings(REPO, AUTO_START)
    leases = [
        claim(
            board_database,
            Claim(
                project_id=1,
                branch=f"backlog/{number}",
                session_id=None,
                acquired_by="runner",
                at=board_github.now,
                untiered=True,
            ),
        )
        for number in (40, 41, 42)
    ]
    tier_row = {
        "work_item_id": leases[1].work_item_id,
        "tier": "human",
        "cause": "",
        "reason": "",
        "at": utc_text(board_github.now),
    }
    insert(board_database, "tier_changes", tier_row)
    board_database.execute("UPDATE work_items SET pr_number = 77 WHERE id = ?", (leases[2].work_item_id,))
    opened = f"open since {board_github.now.astimezone():%Y-%m-%d %H:%M}"
    with dashboard_client(server.create_app()) as board_client:
        rows = by_number(backlog(board_client))
    assert [(status_detail(rows[number]), rows[number].cells[PR_CELL]) for number in (40, 41, 42, 43)] == [
        (f"lease {leases[0].id} {opened}", "—"),
        (f"lease {leases[1].id} {opened}", f"— {HAND}"),
        ("its work opened PR #77", "#77"),
        (FIRST_IN_LINE, "—"),
    ]


def test_a_held_issue_an_issue_before_its_day_and_a_parent_with_open_sub_issues_wait_at_either_tier(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """Tier-auto issue 80 carries the hold label, tier-human issue 81 starts no earlier than tomorrow,
    and 2 of the 3 sub-issues of tier-auto issue 82 are open. The plan of issue 82 shows the closed one."""
    tomorrow = datetime.now(UTC).astimezone().date() + timedelta(days=1)
    held = backlog_issue(80, ("tier:auto", HOLD_LABEL), 9)
    early = backlog_issue(81, ("tier:human",), 8)
    early = early.model_copy(update={"body": f"{early.body}\nNot before: {tomorrow.isoformat()}\n"})
    replace_backlog(board_github, [held, early, backlog_issue(82, ("tier:auto",), 7)])
    for child in (83, 84, 85):
        add_other_issue(board_github, child, f"Issue {child}")
        board_github.parents[child] = 82
    board_github.closed[85] = "completed"
    change_settings(REPO, AUTO_START)
    with dashboard_client(server.create_app()) as board_client:
        statuses = backlog_statuses(board_client)
    assert statuses == [
        "the issue closed as completed",
        "1 of 3 sub-issues done",
        "the issue carries the label hold",
        f"not before {tomorrow.isoformat()}",
    ]


def test_each_queued_issue_reads_its_place_in_the_backlog_line_below_the_daily_cap(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The runner started tier-auto plan task T4 today, so a cap of 3 allows 2 more starts. Issue 54 has
    an open work item and no worker. Issues 50 to 52 wait in the backlog line, the oldest first, and
    each reads its place, also the issue that the cap will hold later today."""
    ages = {54: 9, 50: 8, 51: 7, 52: 6}
    replace_backlog(
        board_github, [backlog_issue(number, ("tier:auto",), days_ago) for number, days_ago in ages.items()]
    )
    change_settings(REPO, AUTO_START | {"daily_cap": 3})
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now)
    insert(
        board_database,
        "work_items",
        {"project_id": 1, "branch": "backlog/54", "started_at": utc_text(board_github.now)},
    )
    with dashboard_client(server.create_app()) as board_client:
        statuses = backlog_statuses(board_client)
    assert statuses == [FIRST_IN_LINE, ONE_AHEAD, TWO_AHEAD, OUT_OF_LINE.status.detail]


def test_an_open_issue_whose_pr_merged_names_the_way_out_and_takes_no_start_now(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The PR of issue 50 merged and closed its work item, and issue 50 is open again. Issue 51 waits
    for issue 50, and issue 52 is first in the backlog line. The PR of issue 53 merged in a delivery that
    still runs, so its work item is open. A launch of issue 50 or issue 53 is always refused."""
    board_github.add(77, "backlog/50", "MERGED", widget_opened(board_github))
    board_github.add(78, "backlog/53", "MERGED", widget_opened(board_github))
    replace_backlog(
        board_github,
        [
            backlog_issue(50, (), 9),
            backlog_issue(51, (), 8, after=(50,)),
            backlog_issue(52, (), 7),
            backlog_issue(53, (), 6),
        ],
    )
    change_settings(REPO, AUTO_START)
    now = utc_text(board_github.now)
    insert(
        board_database,
        "work_items",
        {
            "project_id": 1,
            "branch": "backlog/50",
            "pr_number": 77,
            "started_at": now,
            "closed_at": now,
            "outcome": "completed",
        },
    )
    insert(
        board_database,
        "work_items",
        {"project_id": 1, "branch": "backlog/53", "pr_number": 78, "started_at": now},
    )
    with dashboard_client(server.create_app()) as board_client:
        rows = by_number(backlog(board_client))
        groups = groups_of(board_client.get("/board", params={"group_by": "next"}).text)
    assert groups["waiting"] == ["backlog/50", "backlog/51", "backlog/53"]
    assert [(rows[number].cells[STATUS_CELL], rows[number].cells[PR_CELL]) for number in (50, 51, 52, 53)] == [
        (
            "Blocked its PR #77 merged, so the issue cannot start. A runner pass that may start the issues of the "
            "backlog files a new issue in its place, once nothing else holds the issue back. When its parent is in "
            "another repository, file the steps that are left as a new issue yourself. Then run "
            '`yesmerge backlog drop 50 --reason "<why>" --replaced-by <the new issue>`',
            "#77",
        ),
        ("Waits for #50", "—"),
        (f"Waits {FIRST_IN_LINE}", "—"),
        ("Waits its work opened PR #78", "#78"),
    ]
    assert [rows[number].attributes["data-actions"] for number in (50, 51, 52, 53)] == [
        "approve hold drop",
        "approve start hold drop",
        "approve start hold drop",
        "approve hold drop",
    ]


def test_an_issue_with_an_after_line_waits_for_its_blocking_named_items_and_then_queues_at_either_tier(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """Issue 60 waits for open PR #2 and open issue 63. Issue 61 waited for merged PR #1. Issue 62
    waits for open PR #9. Issue 65 names PR #7, which closed without a merge, so issue 65 waits for
    nothing. The daily cap of 1 holds, because the runner started tier-auto plan task T4 today. The cap
    holds each issue of the backlog line, and no issue that waits for an open named item."""
    board_github.add(7, "widget/dropped", "CLOSED", widget_opened(board_github))
    replace_backlog(
        board_github,
        [
            backlog_issue(64, ("tier:auto",), 10),
            backlog_issue(60, ("tier:human",), 9, after=(2, 63, 1)),
            backlog_issue(61, ("tier:human",), 8, after=(1,)),
            backlog_issue(62, ("tier:auto",), 7, after=(9,)),
            backlog_issue(63, ("tier:human",), 6),
            backlog_issue(65, ("tier:auto",), 5, after=(7,)),
        ],
    )
    change_settings(REPO, AUTO_START | {"daily_cap": 1})
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now)
    midnight = local_time(next_local_day_start(board_github.now))
    with dashboard_client(server.create_app()) as board_client:
        statuses = backlog_statuses(board_client)
    capped = f"throttled: {DAILY_CAP_REACHED}: 1 of 1 starts today opened a PR or still run, next after {midnight}"
    assert statuses == [capped, capped, capped, capped, "for #2, #63", "for #9"]


@pytest.mark.parametrize(
    ("cause", "first_status"),
    [("worker_cap", "throttled: worker_cap: the reason"), ("stale", FIRST_IN_LINE)],
)
def test_a_machine_block_holds_every_tier_auto_issue_of_the_backlog_line_unless_the_block_refuses_nothing(  # noqa: PLR0913
    board_checkout: Path,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    cause: LaunchCause,
    first_status: str,
) -> None:
    """Issue 43 waits in the backlog line. Issue 44 has an open work item and no worker. The block of a
    stale sample refuses no launch."""
    replace_backlog(board_github, [backlog_issue(43, ("tier:auto",), 1), backlog_issue(44, ("tier:auto",), 2)])
    change_settings(REPO, AUTO_START)
    insert(
        board_database,
        "work_items",
        {"project_id": 1, "branch": "backlog/44", "started_at": utc_text(board_github.now)},
    )
    machine = LaunchBlockScope(cause=cause, project_id=None, branch=None)
    open_launch_block(board_database, machine, f"{cause}: the reason", board_github.now)
    with dashboard_client(server.create_app()) as board_client:
        statuses = backlog_statuses(board_client)
    assert statuses == [first_status, OUT_OF_LINE.status.detail]


def test_the_board_shows_the_reason_of_the_offline_block_before_an_older_machine_block(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The block `sign_in` opened an hour before the block `offline`, and both stay open."""
    replace_backlog(board_github, [backlog_issue(43, ("tier:auto",), 1)])
    change_settings(REPO, AUTO_START)
    sign_in = LaunchBlockScope(cause="sign_in", project_id=None, branch=None)
    open_launch_block(board_database, sign_in, "sign_in: the reason", board_github.now - timedelta(hours=1))
    offline = LaunchBlockScope(cause="offline", project_id=None, branch=None)
    open_launch_block(board_database, offline, "offline: the reason", board_github.now)
    with dashboard_client(server.create_app()) as board_client:
        statuses = backlog_statuses(board_client)
    assert statuses == ["throttled: offline: the reason"]


def test_a_cap_set_on_the_dashboard_holds_the_backlog_at_once(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The runner started one item today against a cap of 2. A cap of 1 holds the backlog."""
    change_settings(REPO, AUTO_START | {"daily_cap": 2})
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now)
    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        for cap, level in [(1, "red"), (2, "green")]:
            passes = board_client.get("/api/passes").json()["passes"]
            answer = board_client.post("/api/daily-cap", json={"repository": REPO, "cap": cap})
            bar = (level, "daily start cap acme/widget", f"1/{cap}")
            assert limit_bars_of(answer.text) == [bar]
            page = board_client.get("/board").text
            assert limit_bars_of(page)[-1] == bar
            assert f"Limit: {cap}, kept for this project on this machine." in limit_hints_of(page)[-1]
            assert settings_daily_cap(board_database) == cap
            assert board_client.get("/api/passes").json()["passes"] > passes
            held = [status.startswith(f"throttled: {DAILY_CAP_REACHED}") for status in backlog_statuses(board_client)]
            assert set(held) == {cap == 1}


@pytest.mark.parametrize(
    ("runner_enabled", "backlog_auto_start", "shown", "status"),
    [
        (False, False, ["runner: off", "backlog auto-start: off"], RUNNER_OFF.status.detail),
        (True, False, ["backlog auto-start: off"], AUTO_START_OFF.status.detail),
        (True, True, [], FIRST_IN_LINE),
    ],
    ids=["a-new-project", "the-runner-on", "both-on"],
)
def test_the_bar_names_each_switch_that_is_off_and_the_backlog_names_the_switch_that_holds_it(  # noqa: PLR0913 -- two fixtures and four parameters, which one model would only rename
    board_checkout: Path,
    board_database: sqlite3.Connection,
    runner_enabled: bool,
    backlog_auto_start: bool,
    shown: list[str],
    status: str,
) -> None:
    """The switches of a new project start off. `yesmerge project set` turns them on, and the bar then
    names only the switch that is still off."""
    change: ProjectSettingsChange = {"runner_enabled": runner_enabled, "backlog_auto_start": backlog_auto_start}
    change_project_settings(board_database, 1, change)
    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        page = board_client.get("/board").text
        assert limit_switches_of(page) == shown
        assert '<button type="button" class="switch' not in page
        assert backlog_statuses(board_client)[0] == status
        assert board_client.post("/api/project-switch", json={}).status_code == 404


@pytest.mark.parametrize(("chosen_cap", "cap"), [(7, 7), (None, 100)], ids=["a-chosen-cap", "no-chosen-cap"])
def test_the_first_read_of_a_row_from_before_the_settings_carries_the_values_of_the_file_once(  # noqa: PLR0913 -- two fixtures and two parameters, which one model would only rename
    board_checkout: Path, board_database: sqlite3.Connection, chosen_cap: int | None, cap: int
) -> None:
    """The row of acme/widget comes from before the migration of the settings, so it holds no values,
    and keeps the cap that the human chose on the dashboard before. The project's `yesmerge.toml` turns
    the runner and the backlog auto-start on, with a cap of 100. A later change of the file changes
    nothing."""
    board_database.execute(
        "UPDATE projects SET runner_enabled = NULL, backlog_auto_start = NULL, daily_cap = ?", (chosen_cap,)
    )
    config = board_checkout / "yesmerge.toml"
    text = config.read_text()
    config.write_text(f"{text}\n[runner]\nenabled = true\nbacklog_auto_start = true\n[tiers]\nauto_daily_cap = 100\n")
    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        page = board_client.get("/board").text
        assert limit_switches_of(page) == []
        assert limit_bars_of(page)[-1][-1].endswith(f"/{cap}")
    config.write_text(text)
    with open_database() as connection:
        carried = ProjectSettings(runner_enabled=True, backlog_auto_start=True, daily_cap=cap)
        assert settings_of(connection, project_of_id(connection, 1)) == carried


def test_two_saves_of_a_cap_at_the_same_time_leave_the_bar_at_the_stored_cap(
    board_checkout: Path, board_database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second save starts after the first save read its bar, and before that bar reaches the page."""
    read_bar = daily_cap_bar
    second_saves: list[threading.Thread] = []

    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        board_client.get("/board")

        def save(cap: int) -> None:
            assert board_client.post("/api/daily-cap", json={"repository": REPO, "cap": cap}).status_code == 200

        def read_bar_during_a_second_save(connection: sqlite3.Connection, project: Project, now: datetime) -> LimitBar:
            bar = read_bar(connection, project, now)
            if not second_saves:
                second_saves.append(threading.Thread(target=save, args=(7,)))
                second_saves[0].start()
                second_saves[0].join(timeout=0.5)
            return bar

        monkeypatch.setattr(server, "daily_cap_bar", read_bar_during_a_second_save)
        save(5)
        second_saves[0].join()
        shown = limit_bars_of(board_client.get("/board").text)[-1]
    assert (settings_daily_cap(board_database), shown[-1]) == (7, "0/7")


@pytest.mark.parametrize(
    ("repository", "cap", "origin", "status_code"),
    [
        (REPO, -1, None, 422),
        (REPO, MAX_DAILY_CAP + 1, None, 422),
        ("acme/unknown", 5, None, 404),
        (REPO, 5, "http://other.example", 403),
    ],
    ids=["a-cap-under-zero", "a-cap-over-the-highest", "an-unregistered-project", "a-page-of-another-site"],
)
def test_a_refused_daily_cap_leaves_the_cap_as_it_was(  # noqa: PLR0913 -- two fixtures and four parameters, which one model would only rename
    board_client: TestClient,
    board_database: sqlite3.Connection,
    repository: str,
    cap: int,
    origin: str | None,
    status_code: int,
) -> None:
    headers = {} if origin is None else {"Origin": origin}
    answer = board_client.post("/api/daily-cap", json={"repository": repository, "cap": cap}, headers=headers)
    assert answer.status_code == status_code
    assert settings_daily_cap(board_database) == DEFAULT_DAILY_CAP


def test_the_board_shows_the_limit_bars_with_their_hints_above_its_tabs(
    board_checkout: Path, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    """The runner started tier-auto plan task T4 today against a daily cap of 2. The fake machine has 64 of
    its 128 GB free, and the runner's lease of T4 waits for its worker, so a launch reserves one worker
    peak of 1.5 GB beside the floor of 3 GB. No Claude sample exists. One project is registered, so the
    page shows no project list and shows the daily-cap bar of the one project."""
    change_settings(REPO, {"daily_cap": 2})
    open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now)
    expected = [
        ("green", "used memory", "64.0/123.5 GB"),
        ("green", "weekly AI usage", "no fresh sample"),
        ("green", "daily start cap acme/widget", "1/2"),
    ]
    hints = [
        "Used: 64.0 GB = 128.0 GB in the machine − 64.0 GB free. "
        "Limit: 123.5 GB = 128.0 GB − 3.0 GB kept free − 1.5 GB of room for the workers. "
        "The room is what each worker may still grow, up to 1.5 GB per worker. Running workers: 0. "
        "Starting workers: 1. "
        "A new worker starts only while the used memory is at or below the limit.",
        "No fresh reading of the Claude subscription's weekly usage, so this bar holds no worker back and stays "
        "empty. The reading is stale: no sample yet.",
        "Backlog and tier-auto work items started since local midnight that opened a PR or still run: 1. "
        "A start that ends without a PR does not count. "
        "Limit: 2, kept for this project on this machine. "
        "Once the count reaches the limit, the runner starts no more of them until midnight. "
        "Click the limit to change it. While the runner switch or the backlog switch of the project is off, "
        "the bar names it under the track. `yesmerge project set` turns each switch on and off.",
    ]
    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        for show in ("", "needs-you", "up-next"):
            page = board_client.get("/board", params={"show": show}).text
            assert limit_bars_of(page) == expected
            assert limit_hints_of(page) == hints
            assert limit_descriptions_of(page) == hints
            assert page.rindex('class="limit-bars"') < page.index('class="layout-switch"')
        assert limit_bars_of(board_client.get("/board/fragment").text) == expected
    assert "Read GitHub now" not in page
    assert "min old" not in page


@pytest.mark.usefixtures("board_checkout", "board_database")
def test_every_board_tab_shows_first_the_moment_of_its_oldest_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit bars were read 3 hours before the board, so each tab names the moment of the limit bars."""
    limits_at = datetime.now(UTC) - timedelta(hours=3)
    limit_bars_read_at(monkeypatch, limits_at)
    expected = f"computed {clock(limits_at)}"
    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        for group_by in ("next", "plan"):
            assert computed_line_of(board_client.get("/board", params={"group_by": group_by}).text) == expected
        assert computed_line_of(board_client.get("/board/fragment").text) == expected


@pytest.mark.usefixtures("temporary_state")
def test_a_board_of_no_project_names_the_moment_of_the_limit_bars(monkeypatch: pytest.MonkeyPatch) -> None:
    limits_at = datetime.now(UTC) - timedelta(hours=3)
    limit_bars_read_at(monkeypatch, limits_at)
    with with_limit_bars(dashboard_client(server.create_app())) as board_client:
        page = board_client.get("/board")
    assert page.status_code == 200
    assert computed_line_of(page.text) == f"computed {clock(limits_at)}"


def test_a_database_error_of_one_board_names_its_problem(
    board_database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(*arguments: object, **keywords: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("yesmerge.dashboard.board.board_facts", locked)
    board = project_board(board_database, list_projects(board_database)[0])
    assert (board.problem, board.config, board.backlog) == ("database is locked", None, ())


@pytest.mark.parametrize(
    ("kept_name", "new_name", "shown_name"),
    [
        (None, "refused", "refused"),
        ("good", "good later", "good later"),
        ("refused", "refused later", "refused later"),
        ("good", "refused", "good with the problem"),
        ("good with the problem", "refused", "good with the problem"),
    ],
)
def test_a_refused_board_gives_way_to_a_kept_board_that_holds_facts(  # noqa: PLR0913
    board_database: sqlite3.Connection, kept_name: str | None, new_name: str, shown_name: str
) -> None:
    def later(board: ProjectBoard) -> ProjectBoard:
        return board.model_copy(
            update={"facts": board.facts.model_copy(update={"now": board.facts.now + timedelta(1)})}
        )

    good = project_board(board_database, list_projects(board_database)[0])
    refused = good.model_copy(update={"backlog": (), "config": None, "problem": "HTTP 502"})
    boards = {
        "good": good,
        "good later": later(good),
        "refused": refused,
        "refused later": later(refused),
        "good with the problem": good.model_copy(update={"problem": "HTTP 502"}),
    }
    kept = None if kept_name is None else boards[kept_name]
    assert kept_through_refusal(kept, boards[new_name]) == boards[shown_name]


@pytest.mark.parametrize(("path", "target"), [("/", "/board"), ("/inbox", "/board?show=needs-you&group_by=next")])
def test_the_old_addresses_open_the_board(board_client: TestClient, path: str, target: str) -> None:
    assert board_client.get(path, follow_redirects=False).headers["location"] == target
