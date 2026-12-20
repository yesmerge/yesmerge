"""The markdown of `yesmerge inbox --tree`, from the waiting tasks to the text."""

import sys
from datetime import UTC, datetime
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest

from yesmerge.cli.inbox import InboxJson, InboxProblem, InteractiveSession, WaitingTask
from yesmerge.cli.inbox_tree import inbox_tree, print_markdown
from yesmerge.dashboard.board import ShownAsk
from yesmerge.dashboard.statuses import Status
from yesmerge.dashboard.tasks import Activity, TaskRow, Unblocked
from yesmerge.models.board import NeedsYouRow

PLAN = "#1 Plan one"


def waiting(name: str, **row: object) -> WaitingTask:
    """The task `name` of acme/widget, whose row takes the fields `row`."""
    fields: dict[str, object] = {
        "repo": "acme/widget",
        "branch": "widget/T5",
        "id": name,
        "title": f"Task {name}",
        "source": "",
        "status": Status(label="Approve", group="needs-you", detail="the implementation"),
        "activity": Activity(text="", tone="idle", times=()),
    }
    shown = TaskRow.model_validate(fields | row)
    return WaitingTask(
        task=f"{shown.repo}{name}",
        row=shown,
        primary_checkout=Path("/widget"),
        session_id=None,
        whole_ask="",
        remote_control_url=None,
        interactive_session=None,
    )


def test_the_tree_groups_by_project_and_plan_in_the_order_of_their_first_tasks() -> None:
    first = waiting("#2", plan=PLAN, plan_url="https://plan/1", status_url="https://pr/2")
    tasks = (first, waiting("#3", repo="acme/gadget"), waiting(":widget/T5"), waiting("#4", plan=PLAN))
    assert inbox_tree(InboxJson(tasks=tasks, problems=())) == (
        "**acme/widget**\n\n"
        "- **[#1](https://plan/1) Plan one**\n"
        "  - `1` [#2](https://pr/2) Task #2 · Approve\n"
        "  - `2` #4 Task #4 · Approve\n"
        "- **No plan**\n"
        "  - `3` widget/T5 Task :widget/T5 · Approve\n\n"
        "**acme/gadget**\n\n"
        "- **No plan**\n"
        "  - `4` #3 Task #3 · Approve"
    )


def test_the_heading_of_a_closed_parent_holds_its_number_alone() -> None:
    """A space before the closing asterisks would show them in place of bold text."""
    tree = inbox_tree(InboxJson(tasks=(waiting("#2", plan="#1", plan_url="https://plan/1"),), problems=()))
    assert "- **[#1](https://plan/1)**\n" in tree


def test_a_line_shows_the_hold_the_waiting_tasks_the_link_and_a_short_title() -> None:
    item = NeedsYouRow(
        kind="waiting",
        ask="Approve the implementation",
        branch="widget/T5",
        pr=5,
        tier="human",
        held=True,
        blocks=1,
        waiting_since=datetime(2026, 12, 19, tzinfo=UTC),
        text="",
    )
    task = waiting(
        "#5",
        title="word " * 30,
        asks=(ShownAsk(item=item, subject=""),),
        unblocks=(Unblocked(id="#6", label="Blocked", title=""),),
    )
    live = InteractiveSession(session_id="live", calling=False, remote_control_url="https://phone/live")
    task = task.model_copy(update={"interactive_session": live, "remote_control_url": "https://phone/own"})
    line = inbox_tree(InboxJson(tasks=(task,), problems=())).splitlines()[-1]
    assert line.endswith("word… · Approve, on hold · **1 waits** · [📱 open](https://phone/live)")
    assert len(line.split(" · ")[0]) < 75


def test_no_task_and_a_problem_are_both_said() -> None:
    shown = InboxJson(tasks=(), problems=(InboxProblem(repo="acme/widget", problem="no read"),))
    assert inbox_tree(shown) == "No task waits for you.\n\nThe list can lack tasks:\n\n- acme/widget: no read"


def test_the_phone_symbol_prints_on_a_windows_code_page(monkeypatch: pytest.MonkeyPatch) -> None:
    written = BytesIO()
    output = TextIOWrapper(written, encoding="cp1252", newline="\n")
    monkeypatch.setattr(sys, "stdout", output)
    print_markdown("📱 open")
    output.flush()
    assert written.getvalue().decode("utf-8") == "📱 open\n"
