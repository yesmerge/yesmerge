"""`yesmerge inbox --json` and `yesmerge inbox --all --json`, from the command line to the printed
JSON, over the project of `widget_board`, and the whole ask of each kind of row."""

import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import REMOTE_CONTROL_ID, SESSION_LINK, FakeClaude, FakeGithub, git, session_file_text
from widget_board import PULL_REQUEST_BODY, open_lease, respond

from yesmerge.cli import inbox, main
from yesmerge.cli.board_facts import SeenProcesses
from yesmerge.cli.inbox import AskSources, InboxJson, InboxProblem, whole_ask
from yesmerge.dashboard.board import ShownAsk
from yesmerge.dashboard.statuses import Status
from yesmerge.dashboard.tasks import Activity, TaskRow
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.models import YesMergeError
from yesmerge.models.board import AskWords, BranchFacts, LastTurn, NeedsYouRow
from yesmerge.models.tier_changes import TierState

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
    assert problem.repo == "acme/widget"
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
    assert problem.problem.startswith("session session-new: no Remote Control link: ")


@pytest.mark.parametrize("calling", [True, False], ids=["the-calling-session", "another-session"])
@pytest.mark.usefixtures("board_database")
def test_a_task_names_the_interactive_session_that_works_in_its_worktree(  # noqa: PLR0913 -- pytest gives each fixture and the case as its own argument
    tmp_path: Path,
    board_checkout: Path,
    fake_claude: FakeClaude,
    claude_sessions_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    calling: bool,
) -> None:
    """The search counts the calling session, which a launch leaves out."""
    worktree = tmp_path / "worktrees" / "T2"
    git(board_checkout, "worktree", "add", "-b", "widget/T2", str(worktree))
    fake_claude.list_session("human-1", "interactive", os.getpid(), place=("desktop", worktree))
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
    assert [problem.repo for problem in shown.problems] == ["acme/gadget"]


@pytest.mark.usefixtures("board_database")
def test_all_without_json_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["inbox", "--all"])
    assert "--all needs --json" in capsys.readouterr().err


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


def test_the_whole_ask_leaves_out_the_parts_of_a_branch_that_the_board_did_not_read() -> None:
    sources = AskSources(BranchFacts(branch="widget/T5"), lambda pr: "", "")
    assert whole_ask(row("Look", None), sources) == "the detail"
    assert whole_ask(row("Decide", "Decide a demoted PR"), sources) == ""


class _FailingSessionList(SeenProcesses):
    """`SeenProcesses` of `cli/inbox.py` whose read fails, while the boards read the session list."""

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
        problem="the session list or the process table: no task names its interactive session: `claude agents --json` "
        "did not finish within 30 seconds",
    )
    assert shown.problems == (interactive_session_problem,)
    fake_claude.list_fails = True
    shown = inbox_command(capsys)
    assert shown.tasks == ()
    board_problem = InboxProblem(repo="acme/widget", problem="`claude agents --json` exited 1: not logged in")
    assert shown.problems == (board_problem, interactive_session_problem)
