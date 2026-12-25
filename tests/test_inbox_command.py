"""`yesmerge inbox --json` and `yesmerge inbox --all --json`, from the command line to the printed
JSON, over the project of `widget_board`, and the whole ask of each kind of row. `yesmerge inbox open`,
from the command line to the program that opens the session."""

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from board_samples import merged_task
from conftest import REMOTE_CONTROL_ID, SESSION_LINK, FakeClaude, FakeGithub, git, session_file_text
from widget_board import (
    PULL_REQUEST_BODY,
    a_stop_ends_the_process,
    add_open_delivery,
    answer_in_another_session,
    backlog_issue,
    hold_by_a_live_worker,
    open_lease,
    respond,
    widget_opened,
)

from yesmerge.cli import inbox, main, session_open
from yesmerge.cli.board_facts import SeenProcesses
from yesmerge.cli.inbox import AskSources, InboxJson, InboxProblem, whole_ask
from yesmerge.dashboard.board import ShownAsk
from yesmerge.dashboard.statuses import Status
from yesmerge.dashboard.tasks import Activity, TaskRow
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.models import YesMergeError
from yesmerge.models.board import AskWords, BranchFacts, LastTurn, NeedsYouRow
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.tier_changes import TierState
from yesmerge.models.work import Closing, LeaseEnd
from yesmerge.origins import desktop
from yesmerge.store.work import close_work_item, find_open_work_item, set_pr_number, work_items_of_branch

pytestmark = pytest.mark.usefixtures("claude_home", "own_process_table", "midday_time")

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=UTC)


def inbox_command(capsys: pytest.CaptureFixture[str], *flags: str) -> InboxJson:
    capsys.readouterr()
    assert main(["inbox", "--json", *flags]) == 0
    return InboxJson.model_validate_json(capsys.readouterr().out)


def tasks(shown: InboxJson) -> list[tuple[str, str, str | None]]:
    """The task id, the status label and the session id of each task, in the order of the JSON."""
    return [(task.task, task.row.status.label, task.session_id) for task in shown.tasks]


@pytest.fixture
def widget(board_checkout: Path) -> Path:
    """The widget's checkout, under the name that the fixture `gadget` of `conftest` takes."""
    return board_checkout


@pytest.mark.usefixtures("board_database")
def test_the_json_lists_the_tasks_of_needs_you_with_the_whole_ask_and_the_checkout(
    board_checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #2 has the session of its runner's worker, and PR #9 has no work item, so no session."""
    shown = inbox_command(capsys)
    assert tasks(shown) == [
        ("acme/widget#2", "Approve", "session-new"),
        ("acme/widget#9", "Approve", None),
    ]
    assert [task.whole_ask for task in shown.tasks] == [PULL_REQUEST_BODY, PULL_REQUEST_BODY]
    assert {task.primary_checkout for task in shown.tasks} == {board_checkout}
    assert [(task.remote_control_url, task.interactive_session) for task in shown.tasks] == [(None, None)] * 2
    assert shown.tasks[0].row.pr_title == "PR 2"
    assert shown.problems == ()


def test_a_decision_before_a_pr_takes_the_id_of_its_branch_and_the_worker_s_text(  # noqa: PLR0913 -- pytest gives each fixture as its own argument
    fake_github: FakeGithub, board_database: sqlite3.Connection, claude_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    open_lease(board_database, "widget/T4", "worker-4", "runner", fake_github.now - timedelta(hours=1))
    respond(claude_home, "worker-4", "Pick A or B.\n\nGATE: decision", fake_github.now - timedelta(minutes=5))
    [decision] = [task for task in inbox_command(capsys).tasks if task.row.branch == "widget/T4"]
    assert (decision.task, decision.session_id) == ("acme/widget:widget/T4", "worker-4")
    assert decision.whole_ask == "Pick A or B.\n\nGATE: decision"


@pytest.mark.usefixtures("board_database")
def test_the_json_lists_a_step_of_the_human_only_once_no_item_of_its_after_line_is_open(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #2 is open, and PR #1 merged."""
    fake_github.put_issue(backlog_issue(44, (HUMAN_ACTION_LABEL,), 3, after=(1, 2)))
    fake_github.put_issue(backlog_issue(45, (HUMAN_ACTION_LABEL,), 3, after=(1,)))
    steps = [task for task in tasks(inbox_command(capsys)) if task[1] == "Your step"]
    assert steps == [("acme/widget#45", "Your step", None)]


def test_a_merged_task_lists_its_commands_before_the_ask_of_a_later_pr_of_its_branch(
    fake_github: FakeGithub, board_database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #1 of `widget/T1` merged with one command that waits, and the later #79 of the branch waits for
    the human's yes."""
    fake_github.bodies[1] = "## After the merge\n\nSet the repository:\n\n```bash\nset-it <repo>\n```\n"
    add_open_delivery(board_database, "widget/T1", 1, fake_github.now - timedelta(minutes=12))
    fake_github.add(79, "widget/T1", "OPEN", widget_opened(fake_github))
    fake_github.bodies[79] = "The body of #79."
    [merged] = [task for task in inbox_command(capsys).tasks if task.row.branch == "widget/T1"]
    assert (merged.task, merged.row.status.label, merged.row.pr, merged.row.asked_pr) == (
        "acme/widget#1",
        "Merged · your step",
        1,
        79,
    )
    assert merged.whole_ask == (
        "#1 is merged, run 1 command to finish: set the repository\n\n```\nset-it <repo>\n```\n\nThe body of #79."
    )


@pytest.mark.usefixtures("board_database")
def test_a_failed_read_of_a_pr_body_leaves_the_task_with_an_empty_ask_and_names_the_problem(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.failing_pull_requests.add(2)
    shown = inbox_command(capsys)
    assert [(task.task, task.whole_ask) for task in shown.tasks] == [
        ("acme/widget#2", ""),
        ("acme/widget#9", PULL_REQUEST_BODY),
    ]
    [problem] = shown.problems
    assert (problem.repo, problem.kind) == ("acme/widget", "task")
    assert problem.problem.startswith("PR #2: the whole ask lacks the body: ")


@pytest.mark.usefixtures("board_database")
def test_a_task_holds_the_remote_control_link_of_its_session(
    claude_sessions_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    claude_sessions_root.mkdir()
    (claude_sessions_root / "1.json").write_text(session_file_text("session-new", REMOTE_CONTROL_ID))
    assert inbox_command(capsys).tasks[0].remote_control_url == SESSION_LINK.url


@pytest.mark.parametrize(
    "unreadable",
    [b'{"sessionId": "session-new", "bridgeSessionId": 7}', b'"session-new" \xff'],
    ids=["a-field-of-the-wrong-type", "a-byte-that-is-no-utf-8"],
)
@pytest.mark.usefixtures("board_database")
def test_a_session_file_that_cannot_be_read_leaves_the_task_without_a_link_and_names_the_problem(
    claude_sessions_root: Path, capsys: pytest.CaptureFixture[str], unreadable: bytes
) -> None:
    claude_sessions_root.mkdir()
    (claude_sessions_root / "1.json").write_bytes(unreadable)
    shown = inbox_command(capsys)
    assert [task.task for task in shown.tasks] == ["acme/widget#2", "acme/widget#9"]
    assert shown.tasks[0].remote_control_url is None
    [problem] = shown.problems
    assert problem.kind == "task"
    assert problem.problem.startswith("session session-new: no Remote Control link: ")


@pytest.mark.parametrize("calling", [True, False], ids=["the-calling-session", "another-session"])
@pytest.mark.usefixtures("board_database")
def test_a_task_names_the_interactive_session_that_works_in_its_worktree(  # noqa: PLR0913 -- pytest gives each fixture and the case as its own argument
    worktree_of_t2: Path,
    fake_claude: FakeClaude,
    claude_sessions_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    calling: bool,
) -> None:
    """The search counts the calling session, which a launch leaves out."""
    fake_claude.list_session("human-1", "interactive", os.getpid(), place=("desktop", worktree_of_t2))
    claude_sessions_root.mkdir()
    (claude_sessions_root / "1.json").write_text(session_file_text("human-1", REMOTE_CONTROL_ID))
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, "human-1" if calling else "another")
    first, second = inbox_command(capsys).tasks
    assert first.interactive_session is not None
    assert first.interactive_session.model_dump() == {
        "session_id": "human-1",
        "calling": calling,
        "remote_control_url": SESSION_LINK.url,
    }
    assert second.interactive_session is None


@pytest.mark.usefixtures("board_database")
def test_every_project_lists_its_tasks_in_the_order_of_needs_you_and_a_failed_read_as_a_problem(  # noqa: PLR0913 -- pytest gives each fixture as its own argument
    fake_github: FakeGithub,
    board_database: sqlite3.Connection,
    claude_home: Path,
    gadget: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Each task unblocks no other, so the longest wait comes first. The widget's decision waits the
    shortest. The PRs of both projects opened at one moment, so they keep the order of the projects'
    names. A broken `yesmerge.toml` fails the gadget's next read."""
    open_lease(board_database, "widget/T4", "worker-4", "runner", fake_github.now - timedelta(hours=1))
    respond(claude_home, "worker-4", "Pick A or B.\n\nGATE: decision", fake_github.now - timedelta(minutes=5))
    shown = inbox_command(capsys, "--all")
    assert [task.task for task in shown.tasks] == [
        "acme/gadget#2",
        "acme/gadget#9",
        "acme/widget#2",
        "acme/widget#9",
        "acme/widget:widget/T4",
    ]
    assert {len(task.row.unblocks) for task in shown.tasks} == {0}
    assert shown.problems == ()
    (gadget / "yesmerge.toml").write_text("[project\n", encoding="utf-8")
    shown = inbox_command(capsys, "--all")
    assert [task.task for task in shown.tasks] == ["acme/widget#2", "acme/widget#9", "acme/widget:widget/T4"]
    assert [(problem.repo, problem.kind) for problem in shown.problems] == [("acme/gadget", "board")]


@pytest.mark.usefixtures("board_database")
def test_all_without_json_or_tree_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["inbox", "--all"])
    assert "--all needs --json or --tree" in capsys.readouterr().err


@pytest.mark.usefixtures("board_database", "gadget")
def test_the_tree_numbers_the_tasks_of_every_project_in_one_sequence(capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert main(["inbox", "--tree", "--all"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if line.startswith("**")] == ["**acme/gadget**", "**acme/widget**"]
    numbered = [line.split()[1:3] for line in lines if line.startswith("  - ")]
    assert [number for number, _ in numbered] == ["`1`", "`2`", "`3`", "`4`"]
    assert [name.split("]")[0] for _, name in numbered] == ["[#2", "[#9", "[#2", "[#9"]


def row(label: str, ask: AskWords | None, detail: str = "the detail") -> TaskRow:
    """A row of PR #5 with the status `label`, and with an item of `ask` when `ask` is given."""
    asks = ()
    if ask is not None:
        item = NeedsYouRow(
            kind="decision" if ask == "Decide" else "waiting",
            ask=ask,
            branch="widget/T5",
            pr=None if ask == "Decide" else 5,
            tier="human",
            held=False,
            blocks=0,
            waiting_since=NOW,
            text="The decision.\n\nGATE: decision" if ask == "Decide" else "",
        )
        asks = (ShownAsk(item=item, subject="PR 5"),)
    return TaskRow(
        repo="acme/widget",
        branch="widget/T5",
        id="#5",
        title="Task T5",
        source="plan #1",
        issue=50,
        status=Status(label=label, group="needs-you", detail=detail),  # pyright: ignore[reportArgumentType]
        asks=asks,
        pr=None if ask == "Decide" else 5,
        activity=Activity(text="", tone="idle", times=()),
    )


def test_the_whole_ask_of_a_merged_task_that_needs_your_step_holds_its_commands() -> None:
    task = merged_task(DeliveryStep.VERIFIED, commands=("set-it", "read-it"), lines_above=("", ""))
    sources = AskSources(BranchFacts(branch="widget/T5", delivery=task), lambda pr: "", "The body of #50.")
    assert whole_ask(row("Merged · your step", None), sources) == (
        "the detail\n\n```\nset-it\n```\n\n```\nread-it\n```"
    )


def facts(turn_end_line: str) -> BranchFacts:
    """The facts of the branch, whose last turn ended at `turn_end_line`, and whose tier a demotion
    moved."""
    turn = LastTurn(turn_end_line=turn_end_line, at=NOW, text=f"\nThe brief.\n\n{turn_end_line}\n", last_response=True)
    tier = TierState(
        pr=5,
        branch="widget/T5",
        intake="auto",
        tier="human",
        path=("auto", "human"),
        cause="challenge",
        reason="the complexity",
    )
    return BranchFacts(branch="widget/T5", last_turn=turn, tier=tier)


@pytest.mark.parametrize(
    ("label", "ask", "turn_end_line", "expected"),
    [
        ("Approve", "Approve the implementation", "GATE: approval #5", "The brief.\n\nGATE: approval #5"),
        ("Approve", "Approve the spec", "GATE: approval #6", "The body of #5."),
        ("Decide", "Decide a demoted PR", "GATE: waiting", "the complexity\n\nThe body of #5."),
        ("Decide", "Decide", "GATE: decision", "The decision.\n\nGATE: decision"),
        ("Look", "Look — nobody is driving it", "GATE: done", "the detail\n\nThe brief.\n\nGATE: done"),
        ("Look", None, "GATE: done", "the detail\n\nThe brief.\n\nGATE: done"),
        ("Your step", None, "GATE: done", "The body of #50."),
    ],
    ids=[
        "approve-after-an-approval-stop",
        "approve-after-the-stop-of-another-pr",
        "decide-a-demoted-pr",
        "decide",
        "look-nobody-drives-it",
        "look-without-an-ask",
        "your-step",
    ],
)
def test_the_whole_ask_of_each_kind_of_row(  # noqa: PLR0913 -- pytest passes each parametrized value as its own argument
    label: str, ask: AskWords | None, turn_end_line: str, expected: str
) -> None:
    sources = AskSources(facts(turn_end_line), lambda pr: f"The body of #{pr}.", "The body of #50.")
    assert whole_ask(row(label, ask), sources) == expected


def later_ask(ask: AskWords, pr: int | None) -> ShownAsk:
    """An item of the branch of PR `pr`, or a decision item when `pr` is None."""
    item = NeedsYouRow(
        kind="decision" if pr is None else "waiting",
        ask=ask,
        branch="widget/T5",
        pr=pr,
        tier="human",
        held=False,
        blocks=0,
        waiting_since=NOW,
        text="The decision.\n\nGATE: decision" if pr is None else "",
    )
    return ShownAsk(item=item, subject="" if pr is None else f"PR {pr}")


@pytest.mark.parametrize(
    ("label", "asks", "expected"),
    [
        (
            "Merged · your step",
            (later_ask("Approve the implementation", 9),),
            "the detail\n\n```\nset-it\n```\n\n```\nset-it\n```\n\nThe body of #9.",
        ),
        ("Merged · checking", (later_ask("Approve the implementation", 9),), "the detail\n\nThe body of #9."),
        ("Merged · delivery failed", (later_ask("Approve the implementation", 9),), "the detail\n\nThe body of #9."),
        (
            "Merged · your decision",
            (later_ask("Decide", None), later_ask("Approve the implementation", 9)),
            "the detail\n\nThe decision.\n\nGATE: decision\n\nThe body of #9.",
        ),
        (
            "Merged · your step",
            (later_ask("Look — you answered it in another session", 9),),
            "the detail\n\n```\nset-it\n```\n\n```\nset-it\n```\n\nThe brief.\n\nGATE: done",
        ),
        (
            "Merged · your decision",
            (
                later_ask("Look — you answered it in another session", None),
                later_ask("Look — you answered it in another session", 9),
            ),
            "the detail\n\nThe brief.\n\nGATE: done",
        ),
    ],
    ids=[
        "your-step-and-a-yes",
        "checking-and-a-yes",
        "delivery-failed-and-a-yes",
        "your-decision-and-a-yes",
        "your-step-and-an-answer",
        "two-answered-items",
    ],
)
def test_the_whole_ask_of_a_merged_task_keeps_its_own_part_before_the_ask_of_a_later_pr(
    label: str, asks: tuple[ShownAsk, ...], expected: str
) -> None:
    """The row of `widget/T5` shows the open delivery of #7, and the later #9 of the branch asks the human.
    The section "After the merge" of #7 runs one command twice, such as a check before and after a change."""
    task = merged_task(DeliveryStep.VERIFIED, commands=("set-it", "set-it"), lines_above=("", ""))
    branch = facts("GATE: done").model_copy(update={"delivery": task})
    sources = AskSources(branch, lambda pr: f"The body of #{pr}.", "The body of #50.")
    merged = row(label, None).model_copy(update={"asks": asks, "pr": 7})
    assert whole_ask(merged, sources) == expected


def test_the_whole_ask_leaves_out_the_parts_of_a_branch_that_the_board_did_not_read() -> None:
    sources = AskSources(BranchFacts(branch="widget/T5"), lambda pr: "", "")
    assert whole_ask(row("Look", None), sources) == "the detail"
    assert whole_ask(row("Decide", "Decide a demoted PR"), sources) == ""


class _FailingSessionList(SeenProcesses):
    """A `SeenProcesses` whose read fails, while the boards read the session list."""

    @classmethod
    def read(cls, timeout: float) -> SeenProcesses:
        raise YesMergeError("`claude agents --json` did not finish within 30 seconds")


@pytest.mark.usefixtures("board_database")
def test_a_failed_read_of_the_session_list_still_prints_the_json(  # noqa: PLR0913 -- pytest gives each fixture as its own argument
    fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """After the boards, a failed read keeps the tasks without an interactive session. A read that
    fails for the boards too leaves the problems of both reads and no task."""
    monkeypatch.setattr(inbox, "SeenProcesses", _FailingSessionList)
    shown = inbox_command(capsys)
    assert [(task.task, task.interactive_session) for task in shown.tasks] == [
        ("acme/widget#2", None),
        ("acme/widget#9", None),
    ]
    interactive_session_problem = InboxProblem(
        repo="acme/widget",
        kind="task",
        problem="the session list or the process table: no task names its interactive session: `claude agents --json` "
        "did not finish within 30 seconds",
    )
    assert shown.problems == (interactive_session_problem,)
    fake_claude.list_fails = True
    shown = inbox_command(capsys)
    assert shown.tasks == ()
    board_problem = InboxProblem(
        repo="acme/widget", kind="board", problem="`claude agents --json` exited 1: not logged in"
    )
    assert shown.problems == (board_problem, interactive_session_problem)


T2_TASK = "acme/widget#2"
T2_OPEN = ("open", "claude://resume?session=session-new")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    """The commands that `yesmerge inbox open` runs on macOS to open a session in the app."""
    commands: list[tuple[str, ...]] = []

    def run(command: tuple[str, ...], timeout: float) -> str:
        commands.append(command)
        return ""

    monkeypatch.setattr(inbox, "current_platform", lambda: "macos")
    monkeypatch.setattr(desktop, "current_platform", lambda: "macos")
    monkeypatch.setattr(desktop, "run", run)
    return commands


@pytest.mark.parametrize("task", [T2_TASK, "ACME/Widget#2"], ids=["as-listed", "another-case-of-the-repository"])
@pytest.mark.usefixtures("board_database")
def test_open_stops_the_resting_worker_then_opens_the_session_in_the_app(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own argument
    fake_claude: FakeClaude, opened: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str], task: str
) -> None:
    hold_by_a_live_worker(fake_claude, "session-new", "idle")
    a_stop_ends_the_process(fake_claude)
    assert main(["inbox", "open", task]) == 0
    assert fake_claude.stopped == ["short-session-new"]
    assert opened == [T2_OPEN]
    assert capsys.readouterr().out == "opened session session-new in the Claude app; its worker is stopped\n"


def test_open_takes_the_id_of_a_branch_and_stops_nothing_without_a_live_worker(  # noqa: PLR0913 -- pytest gives each fixture as its own argument
    fake_github: FakeGithub,
    board_database: sqlite3.Connection,
    claude_home: Path,
    fake_claude: FakeClaude,
    opened: list[tuple[str, ...]],
) -> None:
    open_lease(board_database, "widget/T4", "worker-4", "runner", fake_github.now - timedelta(hours=1))
    respond(claude_home, "worker-4", "Pick A or B.\n\nGATE: decision", fake_github.now - timedelta(minutes=5))
    assert main(["inbox", "open", "acme/widget:widget/T4"]) == 0
    assert opened == [("open", "claude://resume?session=worker-4")]
    assert fake_claude.stopped == []


def test_open_finds_the_session_of_a_closed_work_item_whose_issue_is_still_open(  # noqa: PLR0913 -- pytest gives each fixture as its own argument
    fake_github: FakeGithub, board_database: sqlite3.Connection, claude_home: Path, opened: list[tuple[str, ...]]
) -> None:
    """The board reads no facts of the branch, and its row stays listed with the issue."""
    lease = open_lease(board_database, "backlog/40", "worker-40", "runner", fake_github.now - timedelta(hours=1))
    respond(claude_home, "worker-40", "Done.\n\nGATE: done", fake_github.now - timedelta(minutes=5))
    item = find_open_work_item(board_database, 1, "backlog/40")
    assert item is not None
    ends = LeaseEnd(lease=lease, reason="complete")
    closing = Closing(work_item=item, outcome="resolved", usage={}, at=fake_github.now, ends=ends)
    close_work_item(board_database, closing)
    assert main(["inbox", "open", "acme/widget#40"]) == 0
    assert opened == [("open", "claude://resume?session=worker-40")]


def test_open_opens_the_task_s_own_session_after_an_answer_in_another_session(
    fake_github: FakeGithub, board_database: sqlite3.Connection, opened: list[tuple[str, ...]]
) -> None:
    """The worker of T2 ended its last turn two hours ago, and the human answered PR #2 after that."""
    set_pr_number(board_database, work_items_of_branch(board_database, 1, "widget/T2")[-1], 2)
    answer_in_another_session(board_database, fake_github.now - timedelta(hours=1))
    assert main(["inbox", "open", T2_TASK]) == 0
    assert opened == [T2_OPEN]


@pytest.mark.usefixtures("board_database")
def test_open_stops_a_worker_in_a_turn_only_with_interrupt(
    fake_claude: FakeClaude, opened: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    hold_by_a_live_worker(fake_claude, "session-new", "busy")
    a_stop_ends_the_process(fake_claude)
    assert main(["inbox", "open", T2_TASK]) == 1
    assert "`yesmerge inbox open acme/widget#2 --interrupt` stops it" in capsys.readouterr().err
    assert (fake_claude.stopped, opened) == ([], [])
    assert main(["inbox", "open", T2_TASK, "--interrupt"]) == 0
    assert (fake_claude.stopped, opened) == (["short-session-new"], [T2_OPEN])


@pytest.mark.parametrize(
    ("caller", "session_file", "refusal"),
    [
        (
            "another",
            session_file_text("human-1", REMOTE_CONTROL_ID),
            'the interactive session "desktop" (human-1) works in the worktree of widget/T2; answer the task there: '
            f"{SESSION_LINK.url}\n",
        ),
        (
            "another",
            None,
            'the interactive session "desktop" (human-1) works in the worktree of widget/T2; answer the task there\n',
        ),
        (
            "another",
            '{"sessionId": "human-1", "bridgeSessionId": 7}',
            "answer the task there (no Remote Control link: ",
        ),
        ("human-1", None, "this session works in the worktree of acme/widget#2; answer the task here\n"),
    ],
    ids=["with-a-link", "without-a-link", "with-an-unreadable-link", "the-calling-session"],
)
@pytest.mark.usefixtures("board_database")
def test_open_refuses_a_second_session_beside_a_live_one_and_stops_nothing(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own argument
    worktree_of_t2: Path,
    fake_claude: FakeClaude,
    claude_sessions_root: Path,
    opened: list[tuple[str, ...]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caller: str,
    session_file: str | None,
    refusal: str,
) -> None:
    hold_by_a_live_worker(fake_claude, "session-new", "idle")
    fake_claude.list_session("human-1", "interactive", os.getpid(), place=("desktop", worktree_of_t2))
    claude_sessions_root.mkdir()
    if session_file is not None:
        (claude_sessions_root / "1.json").write_text(session_file)
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, caller)
    assert main(["inbox", "open", T2_TASK]) == 1
    assert refusal in capsys.readouterr().err
    assert (fake_claude.stopped, opened) == ([], [])


@pytest.mark.usefixtures("board_database")
def test_open_names_the_live_session_of_a_task_without_a_session_of_its_own(  # noqa: PLR0913 -- pytest gives each fixture as its own argument
    tmp_path: Path,
    board_checkout: Path,
    fake_claude: FakeClaude,
    opened: list[tuple[str, ...]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    worktree = tmp_path / "worktrees" / "typo"
    git(board_checkout, "worktree", "add", "-b", "fix/typo", str(worktree))
    fake_claude.list_session("human-1", "interactive", os.getpid(), place=("desktop", worktree))
    assert main(["inbox", "open", "acme/widget#9"]) == 1
    refusal = 'the interactive session "desktop" (human-1) works in the worktree of fix/typo; answer the task there'
    assert refusal in capsys.readouterr().err
    assert opened == []


@pytest.mark.usefixtures("board_database")
def test_open_opens_the_task_s_own_session_again_while_it_is_live(
    worktree_of_t2: Path, fake_claude: FakeClaude, opened: list[tuple[str, ...]]
) -> None:
    """The app shows a session that is open already once."""
    fake_claude.list_session("session-new", "interactive", os.getpid(), place=("desktop", worktree_of_t2))
    assert main(["inbox", "open", T2_TASK]) == 0
    assert opened == [T2_OPEN]


@pytest.mark.usefixtures("board_database", "worktree_of_t2")
def test_open_opens_nothing_when_the_search_for_a_live_session_fails(
    opened: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(session_open, "SeenProcesses", _FailingSessionList)
    assert main(["inbox", "open", T2_TASK]) == 1
    assert "`claude agents --json` did not finish within 30 seconds" in capsys.readouterr().err
    assert opened == []


@pytest.mark.parametrize("platform", ["linux", "wsl", "windows"])
@pytest.mark.usefixtures("board_database")
def test_open_prints_the_resume_command_on_every_platform_but_macos(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own argument
    opened: list[tuple[str, ...]], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], platform: str
) -> None:
    monkeypatch.setattr(inbox, "current_platform", lambda: platform)
    assert main(["inbox", "open", T2_TASK]) == 0
    assert capsys.readouterr().out == "claude --resume session-new\n"
    assert opened == []


@pytest.mark.usefixtures("board_database", "opened")
def test_a_failed_open_of_the_app_names_the_resume_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fail(command: tuple[str, ...], timeout: float) -> str:
        raise YesMergeError("`open` exited 1: no application")

    monkeypatch.setattr(desktop, "run", fail)
    assert main(["inbox", "open", T2_TASK]) == 1
    assert "no application; `claude --resume session-new` opens the session" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("task", "refusal"),
    [
        ("acme/widget#9", "acme/widget#9 has no session to open; its page is https://github.com/acme/widget/pull/9"),
        ("acme/widget#77", "no task acme/widget#77 is listed"),
        ("acme/absent#2", "no project is registered for acme/absent"),
    ],
    ids=["no-session", "no-task", "no-project"],
)
@pytest.mark.usefixtures("board_database")
def test_open_refuses_a_task_that_it_cannot_open(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own argument
    opened: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str], task: str, refusal: str
) -> None:
    assert main(["inbox", "open", task]) == 1
    assert refusal in capsys.readouterr().err
    assert opened == []


@pytest.mark.usefixtures("board_database")
def test_open_names_the_read_of_the_board_that_failed(
    fake_claude: FakeClaude, opened: list[tuple[str, ...]], capsys: pytest.CaptureFixture[str]
) -> None:
    fake_claude.list_fails = True
    assert main(["inbox", "open", T2_TASK]) == 1
    assert "the tasks of acme/widget could not be read: " in capsys.readouterr().err
    assert opened == []
