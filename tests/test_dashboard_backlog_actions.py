"""The actions of the dashboard's Tasks tab over HTTP: Approve…, Start now, Hold, Drop, Mark my step done,
Reveal, Open in editor and the control that opens a session, over the project of `widget_board`."""

import os
import sqlite3
import threading
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import CALL_TIMEOUT, REMOTE_CONTROL_ID, SESSION_LINK, FakeClaude, FakeGithub, git, session_file_text
from dashboard_pages import (
    STATUS_CELL,
    TablePage,
    backlog,
    board_rows,
    build_again,
    by_branch,
    by_number,
    join_builds,
    open_session_of,
    passes_reach,
    read_github_again,
    status_detail,
)
from fastapi.testclient import TestClient
from widget_board import (
    REPO,
    a_stop_ends_the_process,
    answer_in_another_session,
    backlog_issue,
    hold_by_a_live_worker,
    open_lease,
    respond,
    widget_opened,
)

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.config import default_editor_command
from yesmerge.dashboard import server, step_session
from yesmerge.dashboard.statuses import RUNNER_OFF
from yesmerge.domain.backlog import HOLD_LABEL, HUMAN_ACTION_LABEL
from yesmerge.models import ProcessRow, YesMergeError
from yesmerge.models.github import IssueReference, OpenPullRequests
from yesmerge.origins import claude, desktop, github, processes
from yesmerge.origins import git as git_origin
from yesmerge.prompts import filled_prompt
from yesmerge.store.approvals import newest_issue_row
from yesmerge.store.projects import project_of_repo
from yesmerge.store.work import end_lease, set_pr_number, work_items_of_branch

pytestmark = pytest.mark.usefixtures("claude_home", "own_process_table", "machine", "midday_time")


def test_start_now_shows_starting_while_the_launch_runs_then_its_refusal(
    board_client: TestClient, board_checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    launches: list[tuple[Path, str, str | None]] = []

    def launch(folder: Path, branch: str, prompt: str | None) -> int:
        launches.append((folder, branch, prompt))
        release.wait(5)
        raise YesMergeError("issue #43 carries tier:auto and the worker cap of 2 is reached")

    monkeypatch.setattr(server, "launch_in", launch)
    start = {"repository": REPO, "numbers": [43]}
    assert board_client.post("/api/backlog/start", json=start).json() == {"status": "starting"}
    assert board_client.post("/api/backlog/start", json=start).status_code == 200
    row = by_number(backlog(board_client))[43]
    assert (row.cells[STATUS_CELL], row.attributes.get("data-start-in-flight")) == ("Running starting", "1")
    release.set()
    for _ in range(50):
        if status_detail(by_number(backlog(board_client))[43]) != "starting":
            break
        time.sleep(0.1)
    assert (
        status_detail(by_number(backlog(board_client))[43])
        == "refused: issue #43 carries tier:auto and the worker cap of 2 is reached"
    )
    assert launches == [(board_checkout, "backlog/43", None)]
    unknown = board_client.post("/api/backlog/start", json={"repository": REPO, "numbers": [99]})
    assert unknown.status_code == 404


def test_a_lease_that_opens_after_a_refused_start_now_reads_running(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(folder: Path, branch: str, prompt: str | None) -> int:
        raise YesMergeError("the worker cap of 2 is reached")

    monkeypatch.setattr(server, "launch_in", refuse)
    board_client.post("/api/backlog/start", json={"repository": REPO, "numbers": [40]})
    for _ in range(50):
        if status_detail(by_number(backlog(board_client))[40]).startswith("refused"):
            break
        time.sleep(0.1)
    else:
        raise AssertionError("the refused Start now never showed")
    lease = open_lease(board_database, "backlog/40", "worker-40", "runner", board_github.now)
    assert status_detail(by_number(backlog(board_client))[40]) == (
        f"lease {lease.id} open since {lease.started_at.astimezone():%Y-%m-%d %H:%M}"
    )


def test_a_hold_on_a_board_that_a_refused_read_emptied_answers_and_builds_the_board_again(
    board_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(repo: str, timeout: float) -> OpenPullRequests:
        raise YesMergeError("`gh pr list` exited 1: HTTP 502")

    def hold(repo: str, timeout: float, number: int) -> str:
        return f"held {repo}#{number}"

    monkeypatch.setattr(github, "open_pull_requests", unreachable)
    monkeypatch.setattr(server, "hold_issue", hold)
    assert board_client.get("/board").status_code == 200
    passes = board_client.get("/api/passes").json()["passes"]
    answer = board_client.post("/api/backlog/hold", json={"repository": REPO, "numbers": [40]})
    assert answer.json() == {"status": "held acme/widget#40"}
    edit_and_build = 2  # the edit that skips the refused board, then the build that the hold starts
    passes_reach(board_client, passes + edit_and_build)
    page = board_client.get("/board")
    assert (page.status_code, TablePage(page.text, "task-row").rows) == (200, [])


def test_the_backlog_actions_write_each_issue_and_list_the_backlog_as_github_now_has_it(
    board_client: TestClient, board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[tuple[str, int, str]] = []

    def drop(repo: str, timeout: float, number: int, reason: str) -> str:  # noqa: PLR0913
        written.append((repo, number, reason))
        board_github.closed[number] = "not_planned"
        return f"dropped {repo}#{number}"

    monkeypatch.setattr(server, "drop_issue", drop)
    backlog(board_client)
    reads = board_github.calls.count("open_backlog_issues")
    dropped = board_client.post(
        "/api/backlog/drop", json={"repository": REPO, "numbers": [41, 42], "reason": "done elsewhere"}
    )
    assert dropped.json() == {"status": "dropped acme/widget#41; dropped acme/widget#42"}
    assert board_github.calls.count("open_backlog_issues") == reads + 1
    assert [row.attributes["data-number"] for row in backlog(board_client)] == ["40", "43"]
    blank = board_client.post("/api/backlog/drop", json={"repository": REPO, "numbers": [40], "reason": "  "})
    assert blank.status_code == 422
    assert written == [
        (REPO, 41, "done elsewhere"),
        (REPO, 42, "done elsewhere"),
    ]


def test_a_hold_writes_each_issue_and_the_page_shows_it_held_while_github_lags(
    board_client: TestClient, board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub's list of open issues still shows the held issues without the label `hold`."""
    written: list[int] = []

    def hold(repo: str, timeout: float, number: int) -> str:
        written.append(number)
        return f"held {repo}#{number}"

    monkeypatch.setattr(server, "hold_issue", hold)
    reads = board_github.calls.count("open_backlog_issues")
    answer = board_client.post("/api/backlog/hold", json={"repository": REPO, "numbers": [40, 41]})
    assert answer.json() == {"status": "held acme/widget#40; held acme/widget#41"}
    assert (written, board_github.calls.count("open_backlog_issues")) == ([40, 41], reads + 1)
    for _ in range(2):
        rows = by_number(backlog(board_client))
        assert [status_detail(rows[number]) for number in (40, 41, 42)] == [
            "the issue carries the label hold",
            "the issue carries the label hold",
            RUNNER_OFF.status.detail,
        ]
        build_again(board_client, monkeypatch)


def decision_of(connection: sqlite3.Connection, number: int) -> tuple[str, tuple[int, ...], str, str] | None:
    """The decision, the items, the source and the words of the issue's newest row, or None."""
    row = newest_issue_row(connection, project_of_repo(connection, REPO).id, number)
    return None if row is None else (row.decision, row.items, row.source, row.words)


def test_approve_records_the_yes_on_each_issue_then_lifts_its_hold_and_mirrors_it(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    board_github.labels[41].append(HOLD_LABEL)
    answer = board_client.post("/api/approve", json={"repository": REPO, "numbers": [40, 41], "items": [8, 1]})
    assert answer.json() == {
        "status": "approved acme/widget#40, covering items 1 and 8; approved acme/widget#41, covering items 1 and 8"
    }
    assert [decision_of(board_database, number) for number in (40, 41)] == [("yes", (1, 8), "dashboard", "")] * 2
    assert HOLD_LABEL not in board_github.labels[41]
    assert [number for number, _ in board_github.comments] == [40, 41]
    assert "The human said yes on this issue on the dashboard" in board_github.comments[0][1]
    assert "covering items 1 and 8 of the tier-human list" in board_github.comments[0][1]
    assert by_number(backlog(board_client))[41].attributes["data-actions"] == "approve start hold drop"


def test_approve_refuses_an_item_that_no_yes_on_an_issue_covers_and_writes_nothing(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    answer = board_client.post("/api/approve", json={"repository": REPO, "numbers": [40], "items": [1, 4]})
    assert answer.status_code == 422
    assert "not 4" in answer.json()["detail"]
    assert (decision_of(board_database, 40), board_github.comments) == (None, [])


def test_a_yes_whose_comment_fails_stands_and_the_answer_names_the_issue(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    board_github.failing.add("add_comment")
    answer = board_client.post("/api/approve", json={"repository": REPO, "numbers": [40], "items": []})
    assert answer.json() == {
        "status": "approved acme/widget#40, covering no item; the yes stands, and acme/widget#40 got no comment: "
        "`gh add_comment` exited 1: HTTP 502"
    }
    assert decision_of(board_database, 40) == ("yes", (), "dashboard", "")


def test_a_yes_whose_label_removal_fails_stands_and_the_page_still_lists_the_label(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    board_github.labels[41].append(HOLD_LABEL)
    board_github.failing.add("remove_label")
    answer = board_client.post("/api/approve", json={"repository": REPO, "numbers": [41], "items": [1]})
    assert answer.json() == {
        "status": "approved acme/widget#41, covering item 1; the yes stands, and the label hold of acme/widget#41 "
        "stays: `gh remove_label` exited 1: HTTP 502"
    }
    assert decision_of(board_database, 41) == ("yes", (1,), "dashboard", "")
    assert status_detail(by_number(backlog(board_client))[41]) == "the issue carries the label hold"


def test_a_hold_whose_row_write_fails_answers_500_and_sets_no_label(
    board_client: TestClient, board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(connection: sqlite3.Connection, decisions: object) -> list[object]:
        raise YesMergeError("issue #40 is held since 2026-11-02T07:00:00+02:00")

    monkeypatch.setattr(server, "add_issue_decisions", refused)
    answer = board_client.post("/api/backlog/hold", json={"repository": REPO, "numbers": [40]})
    assert (answer.status_code, answer.json()["detail"]) == (
        500,
        "nothing was recorded: issue #40 is held since 2026-11-02T07:00:00+02:00",
    )
    assert (HOLD_LABEL in board_github.labels[40], board_github.comments) == (False, [])


def test_hold_records_the_hold_then_sets_the_label_and_mirrors_it(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    answer = board_client.post("/api/backlog/hold", json={"repository": REPO, "numbers": [40]})
    assert answer.json() == {"status": "held acme/widget#40: the runner starts no worker on it"}
    assert decision_of(board_database, 40) == ("hold", (), "dashboard", "")
    assert HOLD_LABEL in board_github.labels[40]
    assert [number for number, _ in board_github.comments] == [40]
    assert board_github.comments[0][1].startswith("The human held this issue on the dashboard at ")


def test_a_hold_whose_label_fails_stands_and_the_answer_says_the_label_is_missing(
    board_client: TestClient, board_github: FakeGithub, board_database: sqlite3.Connection
) -> None:
    board_github.failing.add("add_label")
    answer = board_client.post("/api/backlog/hold", json={"repository": REPO, "numbers": [40, 41]})
    missing = "the label hold is missing: `gh add_label` exited 1: HTTP 502"
    assert answer.json() == {
        "status": f"the hold of acme/widget#40 stands, and {missing}; the hold of acme/widget#41 stands, and {missing}"
    }
    assert [decision_of(board_database, number) for number in (40, 41)] == [("hold", (), "dashboard", "")] * 2
    assert [number for number, _ in board_github.comments] == [40, 41]
    assert [status_detail(by_number(backlog(board_client))[number]) for number in (40, 41)] == [
        RUNNER_OFF.status.detail
    ] * 2


def test_mark_my_step_done_closes_only_the_issues_of_a_human_step(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    board_github.put_issue(backlog_issue(44, (HUMAN_ACTION_LABEL,), 3))
    read_github_again(board_client, board_database, monkeypatch)
    written: list[int] = []

    def finish(repo: str, timeout: float, number: int) -> str:
        written.append(number)
        return f"closed {repo}#{number}"

    monkeypatch.setattr(server, "finish_step", finish)
    refused = board_client.post("/api/backlog/done", json={"repository": REPO, "numbers": [44, 40]})
    assert (refused.status_code, written) == (404, [])
    assert refused.json()["detail"].startswith("the backlog lists no issue [40] with the label human-action")
    done = board_client.post("/api/backlog/done", json={"repository": REPO, "numbers": [44]})
    assert (done.json(), written) == ({"status": "closed acme/widget#44"}, [44])
    assert 44 not in by_number(backlog(board_client))


@pytest.fixture
def opened_addresses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The addresses that the server opens on a Mac, oldest first."""
    opened: list[str] = []

    def run(command: tuple[str, ...], timeout: float) -> None:
        assert command[0] == "open"
        opened.append(command[1])

    monkeypatch.setattr(desktop, "run", run)
    monkeypatch.setattr(desktop, "current_platform", lambda: "macos")
    return opened


@pytest.fixture
def human_step(  # noqa: PLR0913 -- four fixtures, which a model of the case would only rename
    board_client: TestClient,
    board_github: FakeGithub,
    board_database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> IssueReference:
    """An issue of a step that only the human can do, which the board lists."""
    board_github.put_issue(backlog_issue(44, (HUMAN_ACTION_LABEL,), 3))
    read_github_again(board_client, board_database, monkeypatch)
    return IssueReference(repo=REPO, number=44)


def test_your_step_opens_the_session_after_its_first_turn(  # noqa: PLR0913 -- five fixtures, which a model of the case would only rename
    board_client: TestClient,
    board_checkout: Path,
    human_step: IssueReference,
    opened_addresses: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turns: list[claude.FirstTurn] = []

    def run_first_turn(turn: claude.FirstTurn, timeout: float) -> None:
        assert 0 < timeout < step_session.OPEN_LIMIT_SECONDS
        assert opened_addresses == []
        turns.append(turn)

    monkeypatch.setattr(claude, "run_first_turn", run_first_turn)
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, "/another/claude-home")
    refused = board_client.post("/api/session/step", json={"repository": REPO, "number": 40})
    assert (refused.status_code, turns) == (404, [])
    answer = board_client.post("/api/session/step", json={"repository": REPO, "number": human_step.number})
    assert answer.json() == {"status": "started"}
    (turn,) = turns
    assert opened_addresses == [desktop.resume_url(turn.session_id)]
    assert turn.folder == board_checkout
    assert CLAUDE_CONFIG_VARIABLE not in turn.environment
    assert turn.prompt.startswith(filled_prompt("step/human_step.md", issue=44, repo=REPO))
    assert "acme/widget#44, issue, open, by acme (OWNER): " in turn.prompt


def test_your_step_leaves_the_prompt_to_the_human_when_the_first_turn_fails(  # noqa: PLR0913 -- five fixtures, which a model of the case would only rename
    board_client: TestClient,
    board_checkout: Path,
    human_step: IssueReference,
    opened_addresses: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run_first_turn(turn: claude.FirstTurn, timeout: float) -> None:
        raise YesMergeError("`claude -p` did not finish within 9 s")

    monkeypatch.setattr(claude, "run_first_turn", run_first_turn)
    answer = board_client.post("/api/session/step", json={"repository": REPO, "number": human_step.number})
    assert answer.json() == {"status": "unsent"}
    (address,) = opened_addresses
    parts = urlsplit(address)
    assert (parts.scheme, parts.netloc, parts.path) == ("claude", "code", "/new")
    prompt = filled_prompt("step/human_step.md", issue=44, repo=REPO)
    assert parse_qs(parts.query) == {"q": [prompt], "folder": [str(board_checkout)]}


def test_your_step_waits_for_no_read_of_the_issue_past_the_limit(
    human_step: IssueReference, opened_addresses: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def read(step: IssueReference, timeout: float) -> str:
        release.wait(CALL_TIMEOUT)
        return "the issue"

    def run_first_turn(turn: claude.FirstTurn, timeout: float) -> None:
        pytest.fail("no time is left for a first turn")

    monkeypatch.setattr(step_session, "text_with_comments", read)
    monkeypatch.setattr(step_session, "OPEN_LIMIT_SECONDS", 0.6)
    monkeypatch.setattr(claude, "run_first_turn", run_first_turn)
    assert step_session.open_session(human_step, Path("checkout")) == "unsent"
    assert not release.is_set()
    release.set()
    assert [urlsplit(address).path for address in opened_addresses] == ["/new"]


def test_a_failed_open_of_the_step_session_answers_the_failure(
    board_client: TestClient, human_step: IssueReference, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_first_turn(turn: claude.FirstTurn, timeout: float) -> None:
        pass

    def open_in_app(session_id: str, timeout: float) -> None:
        raise YesMergeError("`open` exited 1: no app")

    monkeypatch.setattr(claude, "run_first_turn", run_first_turn)
    monkeypatch.setattr(desktop, "open_in_app", open_in_app)
    answer = board_client.post("/api/session/step", json={"repository": REPO, "number": human_step.number})
    assert (answer.status_code, answer.json()) == (502, {"detail": "`open` exited 1: no app"})


@pytest.mark.parametrize(
    ("platform", "program"),
    [("macos", "open"), ("windows", "explorer"), ("linux", "xdg-open"), ("wsl", "xdg-open")],
)
def test_a_session_opens_with_the_program_of_the_platform_that_opens_an_address(
    platform: str, program: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    opened: list[tuple[str, ...]] = []

    def run(command: tuple[str, ...], *_rest: object) -> None:
        opened.append(command)

    monkeypatch.setattr(desktop, "run", run)
    monkeypatch.setattr(desktop, "run_allowing_exits", run)
    monkeypatch.setattr(desktop, "current_platform", lambda: platform)
    desktop.open_new_session("Carry out issue 44", Path("checkout"), 1)
    desktop.open_in_app("11111111-2222", 1)
    new_session = desktop.new_session_url("Carry out issue 44", Path("checkout"))
    assert opened == [(program, new_session), (program, "claude://resume?session=11111111-2222")]


def test_a_closed_issue_that_github_still_lists_leaves_the_page_and_stays_out_after_a_build(
    board_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GitHub's list of open issues still names an issue a few seconds after its close."""

    def drop(repo: str, timeout: float, number: int, reason: str) -> str:  # noqa: PLR0913
        return f"dropped {repo}#{number}"

    monkeypatch.setattr(server, "drop_issue", drop)
    board_client.post("/api/backlog/drop", json={"repository": REPO, "numbers": [41], "reason": "done elsewhere"})
    assert [row.attributes["data-number"] for row in backlog(board_client)] == ["40", "42", "43"]
    build_again(board_client, monkeypatch)
    assert [row.attributes["data-number"] for row in backlog(board_client)] == ["40", "42", "43"]


def test_a_failed_backlog_write_answers_its_error(board_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(repo: str, timeout: float, number: int, reason: str) -> str:  # noqa: PLR0913
        raise YesMergeError("`gh api` exited 1: HTTP 502")

    monkeypatch.setattr(server, "drop_issue", fails)
    passes = board_client.get("/api/passes").json()["passes"]
    answer = board_client.post("/api/backlog/drop", json={"repository": REPO, "numbers": [40], "reason": "stale"})
    assert (answer.status_code, answer.json()) == (502, {"detail": "`gh api` exited 1: HTTP 502"})
    passes_reach(board_client, passes + 1)


def test_reveal_shows_only_a_path_under_a_project(  # noqa: PLR0913
    board_client: TestClient, board_checkout: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    revealed: list[Path] = []

    def reveal_path(path: Path, timeout: float) -> None:
        revealed.append(path)

    monkeypatch.setattr(desktop, "reveal_path", reveal_path)
    settings = board_checkout / "yesmerge.toml"
    assert board_client.post("/api/reveal", json={"path": str(settings)}).status_code == 200
    assert board_client.post("/api/reveal", json={"path": str(tmp_path)}).status_code == 400
    assert board_client.post("/api/reveal", json={"path": str(board_checkout / "absent")}).status_code == 404
    assert revealed == [settings]


@pytest.mark.parametrize(
    ("config_text", "editor_name", "editor_command"),
    [
        pytest.param('[editor]\nname = "Zed"\ncommand = ["zed", "--new"]\n', "Zed", ("zed", "--new"), id="set"),
        pytest.param("", "VS Code", default_editor_command(), id="default"),
    ],
)
def test_open_in_editor_runs_the_machine_editor_on_a_project_folder(  # noqa: PLR0913
    board_client: TestClient,
    board_checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    config_text: str,
    editor_name: str,
    editor_command: tuple[str, ...],
) -> None:
    commands: list[tuple[str, ...]] = []

    def run(command: tuple[str, ...], timeout: float) -> str:
        commands.append(command)
        return ""

    monkeypatch.setattr(desktop, "run", run)
    (tmp_path / "config.toml").write_text(config_text)
    assert f'data-editor-name="{editor_name}"' in board_client.get("/board").text
    assert board_client.post("/api/open-in-editor", json={"path": str(board_checkout)}).status_code == 200
    assert board_client.post("/api/open-in-editor", json={"path": str(tmp_path)}).status_code == 400
    assert commands == [(*editor_command, str(board_checkout.resolve()))]


OPEN_T2 = {"repository": REPO, "branch": "widget/T2"}


T2_ADDRESS = "claude://resume?session=session-new"


@pytest.mark.parametrize(
    ("kind", "status", "label"),
    [
        ("background", "idle", "Stop the idle worker and open in Claude Code"),
        ("background", "busy", "Interrupt the running worker and open in Claude Code"),
        # The CLI lists a background session whose process has exited without a status.
        ("background", None, "Open in Claude Code"),
        ("interactive", "idle", "Open in Claude Code"),
    ],
)
def test_the_control_that_opens_a_session_says_what_it_does_to_a_live_worker(  # noqa: PLR0913
    board_client: TestClient, fake_claude: FakeClaude, kind: str, status: str | None, label: str
) -> None:
    fake_claude.list_session("session-new", kind, None if status is None else os.getpid(), "short")
    fake_claude.sessions[-1]["status"] = status
    assert open_session_of(by_branch(board_rows(board_client))["widget/T2"]) == ("widget/T2", label)
    pane = board_client.get("/api/detail/widget/T2", params={"repository": REPO}).text
    assert f'data-branch="widget/T2">{label}</button>' in pane


def test_a_worker_whose_lease_ended_still_counts_as_live(  # noqa: PLR0913
    board_client: TestClient,
    board_github: FakeGithub,
    fake_claude: FakeClaude,
    board_database: sqlite3.Connection,
    claude_home: Path,
) -> None:
    """A worker that ended its turn with `GATE: done` holds no lease, and its process lives on."""
    board_github.add(4, "widget/T4", "OPEN", widget_opened(board_github))
    lease = open_lease(board_database, "widget/T4", "worker-4", "runner", board_github.now - timedelta(hours=1))
    respond(claude_home, "worker-4", "Done.\n\nGATE: done", board_github.now - timedelta(minutes=5))
    end_lease(board_database, lease, "gate-done", board_github.now - timedelta(minutes=5))
    hold_by_a_live_worker(fake_claude, "worker-4", "idle")
    labels = {row.attributes["data-branch"]: open_session_of(row)[1] for row in board_rows(board_client)}
    assert labels["widget/T4"] == "Stop the idle worker and open in Claude Code"


def test_opening_a_session_without_a_live_worker_stops_nothing(
    board_client: TestClient, fake_claude: FakeClaude
) -> None:
    answer = board_client.post("/api/session/open", json=OPEN_T2)
    assert (answer.status_code, answer.json()) == (200, {"status": "not running", "url": T2_ADDRESS})
    assert fake_claude.stopped == []


@pytest.mark.parametrize(
    ("unknown", "detail"),
    [
        ({"branch": "widget/T3"}, "no session of widget/T3 is on record"),
        ({"repository": "acme/absent"}, "no project of acme/absent is registered"),
    ],
)
def test_opening_a_session_of_a_branch_without_one_or_of_an_unknown_repository_answers_404(
    board_client: TestClient, unknown: dict[str, str], detail: str
) -> None:
    answer = board_client.post("/api/session/open", json=OPEN_T2 | unknown)
    assert (answer.status_code, answer.json()) == (404, {"detail": detail})


@pytest.mark.parametrize(
    ("hours_ago", "session", "status"),
    [
        # The worker of T2 ended its last turn two hours ago.
        (1, "session-answer", "you answered it in another session · 1 check fails"),
        (3, "session-new", "the implementation · 1 check fails"),
    ],
)
def test_an_answer_after_the_worker_s_last_turn_replaces_the_ask_and_opens_the_answer_s_session(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own parameter
    board_client: TestClient,
    board_database: sqlite3.Connection,
    board_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    hours_ago: int,
    session: str,
    status: str,
) -> None:
    """The human answered on PR #2 in another session. An answer said after the worker's last turn
    replaces the worker's ask for the yes. An answer said before that turn changes nothing."""
    item = work_items_of_branch(board_database, 1, "widget/T2")[-1]
    set_pr_number(board_database, item, 2)
    answer_in_another_session(board_database, board_github.now - timedelta(hours=hours_ago))
    build_again(board_client, monkeypatch)
    assert status_detail(by_branch(board_rows(board_client))["widget/T2"]) == status
    opened = board_client.post("/api/session/open", json=OPEN_T2)
    assert opened.json() == {"status": "not running", "url": f"claude://resume?session={session}"}


def test_opening_a_session_stops_its_resting_worker_and_waits_for_the_exit(
    board_client: TestClient, fake_claude: FakeClaude
) -> None:
    hold_by_a_live_worker(fake_claude, "session-new", "idle")
    a_stop_ends_the_process(fake_claude)
    answer = board_client.post("/api/session/open", json=OPEN_T2)
    assert (answer.status_code, answer.json()) == (200, {"status": "stopped", "url": T2_ADDRESS})
    assert fake_claude.stopped == ["short-session-new"]
    # A stop starts a build of the board, which must end before the fixtures remove the database.
    join_builds()


@pytest.mark.parametrize("interrupt", [False, True])
@pytest.mark.parametrize(
    ("session_file", "ending"),
    [
        (session_file_text("human-1", REMOTE_CONTROL_ID), f"answer the task there: {SESSION_LINK.url}"),
        (None, "answer the task there"),
        ('{"sessionId": "human-1", "bridgeSessionId": 7}', "answer the task there (no Remote Control link: "),
    ],
    ids=["with-a-link", "without-a-link", "with-an-unreadable-link"],
)
def test_opening_a_session_beside_a_live_one_is_refused_and_stops_nothing(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own parameter
    board_client: TestClient,
    worktree_of_t2: Path,
    fake_claude: FakeClaude,
    claude_sessions_root: Path,
    interrupt: bool,
    session_file: str | None,
    ending: str,
) -> None:
    """The confirmed stop of the worker confirms no second session."""
    hold_by_a_live_worker(fake_claude, "session-new", "idle")
    fake_claude.list_session("human-1", "interactive", os.getpid(), place=("my fix", worktree_of_t2))
    claude_sessions_root.mkdir()
    if session_file is not None:
        (claude_sessions_root / "1.json").write_text(session_file)
    answer = board_client.post("/api/session/open", json=OPEN_T2 | {"interrupt": interrupt})
    assert answer.status_code == 423
    refusal = f'the interactive session "my fix" (human-1) works in the worktree of widget/T2; {ending}'
    assert answer.json()["detail"].startswith(refusal)
    assert fake_claude.stopped == []


def test_the_branch_s_own_session_opens_again_while_it_is_live(
    board_client: TestClient, worktree_of_t2: Path, fake_claude: FakeClaude
) -> None:
    fake_claude.list_session("session-new", "interactive", os.getpid(), place=("desktop", worktree_of_t2))
    answer = board_client.post("/api/session/open", json=OPEN_T2)
    assert (answer.status_code, answer.json()) == (200, {"status": "not running", "url": T2_ADDRESS})


def test_a_session_in_the_primary_checkout_refuses_no_open_of_a_branch_checked_out_there(
    board_client: TestClient, board_checkout: Path, fake_claude: FakeClaude
) -> None:
    git(board_checkout, "switch", "-c", "widget/T2")
    fake_claude.list_session("human-1", "interactive", os.getpid(), place=("desktop", board_checkout))
    assert board_client.post("/api/session/open", json=OPEN_T2).status_code == 200


def test_a_failed_search_for_a_live_session_answers_no_address(
    board_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(folder: Path, branch: str, timeout: float) -> Path | None:
        raise YesMergeError("`git worktree list` exited 128")

    monkeypatch.setattr(git_origin, "worktree_of_branch", fail)
    answer = board_client.post("/api/session/open", json=OPEN_T2)
    assert (answer.status_code, answer.json()) == (502, {"detail": "`git worktree list` exited 128"})


def test_a_worker_in_a_turn_is_stopped_only_once_the_human_confirmed(
    board_client: TestClient, fake_claude: FakeClaude
) -> None:
    hold_by_a_live_worker(fake_claude, "session-new", "busy")
    a_stop_ends_the_process(fake_claude)
    refused = board_client.post("/api/session/open", json=OPEN_T2)
    assert (refused.status_code, refused.json()["detail"]) == (
        409,
        server.INTERRUPT_QUESTION.format(branch="widget/T2"),
    )
    assert fake_claude.stopped == []
    confirmed = board_client.post("/api/session/open", json=OPEN_T2 | {"interrupt": True})
    assert confirmed.json() == {"status": "stopped", "url": T2_ADDRESS}
    assert fake_claude.stopped == ["short-session-new"]
    join_builds()


@pytest.mark.parametrize(
    ("responses", "label", "status_code"),
    [
        # A background server of the worker, such as the stage-D server that stage F keeps, makes the
        # CLI read a worker at its gate as busy.
        (("Done.\n\nGATE: approval #4",), "Stop the idle worker and open in Claude Code", 200),
        (("Done.\n\nGATE: waiting the test run",), "Interrupt the running worker and open in Claude Code", 409),
        # A response after the turn-end line belongs to a new turn.
        (
            ("Done.\n\nGATE: approval #4", "Reading the comment."),
            "Interrupt the running worker and open in Claude Code",
            409,
        ),
    ],
)
def test_a_busy_worker_whose_last_response_ended_its_turn_rests_unless_it_waits_on_a_job(  # noqa: PLR0913 -- pytest gives each fixture and each case value as its own parameter
    board_client: TestClient,
    fake_claude: FakeClaude,
    board_github: FakeGithub,
    claude_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    responses: tuple[str, ...],
    label: str,
    status_code: int,
) -> None:
    worker = ProcessRow(pid=os.getpid(), parent_pid=1, started_at=board_github.now, command="claude --bg")
    server_row = worker.model_copy(update={"pid": os.getpid() + 1, "parent_pid": os.getpid(), "listens": True})

    def table(timeout: float) -> list[ProcessRow]:
        return [worker, server_row]

    monkeypatch.setattr(processes, "process_table", table)
    for minutes, text in enumerate(responses):
        respond(claude_home, "session-new", text, board_github.now - timedelta(minutes=5 - minutes))
    hold_by_a_live_worker(fake_claude, "session-new", "busy")
    a_stop_ends_the_process(fake_claude)
    assert open_session_of(by_branch(board_rows(board_client))["widget/T2"]) == ("widget/T2", label)
    answer = board_client.post("/api/session/open", json=OPEN_T2)
    assert answer.status_code == status_code
    assert fake_claude.stopped == (["short-session-new"] if status_code == 200 else [])
    join_builds()


@pytest.mark.parametrize(
    ("stop_fails", "failure"),
    [(True, "`claude stop` exited 1: no such session"), (False, "still runs 0.3 s after `claude stop`")],
)
def test_a_stop_that_fails_or_leaves_the_process_alive_answers_no_address(  # noqa: PLR0913
    board_client: TestClient, fake_claude: FakeClaude, tmp_path: Path, stop_fails: bool, failure: str
) -> None:
    (tmp_path / "config.toml").write_text("call_timeout_seconds = 0.3\n")
    hold_by_a_live_worker(fake_claude, "session-new", "idle")
    fake_claude.stop_fails = stop_fails
    answer = board_client.post("/api/session/open", json=OPEN_T2)
    assert answer.status_code == 502
    assert failure in answer.json()["detail"]
    assert "url" not in answer.json()
