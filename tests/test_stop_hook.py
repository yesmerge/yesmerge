"""`yesmerge hook stop`, fed the Stop hook input that Claude Code 2.1.282 wrote, in a
registered repository: the verdict and the exit status, the mode, the stalled-wait check, the link
check, the stop log and the stop notice."""

import io
import json
import os
import shutil
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import (
    REMOTE_CONTROL_ID,
    FakeClaude,
    FakeDesktop,
    FakeNtfy,
    FakeSlack,
    MakeRepository,
    RegisteredCheckout,
    git,
    session_file_text,
)
from pydantic import JsonValue
from sample_rows import insert

from yesmerge import config
from yesmerge.cli import main
from yesmerge.domain.message_links import DeadLink
from yesmerge.domain.turn_end import (
    BARE_STOP_REASON,
    DEAD_LINK_REASON,
    NO_TURN_END_LINE_REASON,
    STALLED_WAIT_REASON,
    STDIN_READER_REASON,
    YES_ARRIVED_REASON,
)
from yesmerge.hooks import stop as stop_hook
from yesmerge.hooks.stop import (
    MODE_VARIABLE,
    _bash_call_leaves,  # pyright: ignore[reportPrivateUsage]
    _count,  # pyright: ignore[reportPrivateUsage]
    _SessionProcesses,  # pyright: ignore[reportPrivateUsage]
)
from yesmerge.models import ProcessRow, YesMergeError
from yesmerge.origins import processes, slack
from yesmerge.origins.command import CommandTimedOutError
from yesmerge.store.connection import open_database
from yesmerge.store.rows import utc_text

HOOK_SAMPLES = Path(__file__).parent / "hook_samples"
SESSION = "3166686d-51fc-4ed0-bc1b-77917ee7983c"
PID = 4242
BRIEF = "Round 2 applied, and the gate is green.\n\n"
REPO = "acme/widget"
#: The text of the notice of the stop `GATE: approval #5` of a session whose transcript gives no title.
APPROVAL = f"{REPO}: PR #5 waits for your yes, in the session {SESSION}"
#: The text of the notice of a decision of the same session, which holds no lease.
NO_LEASE_DECISION = f"{REPO}: a decision waits for you, in the session {SESSION}"
ATTENTION = (
    '[attention]\nwebhook_env_file = ".env"\n'
    'webhook_variables = ["GATE_NOTICE_SLACK_WEBHOOK_URL", "SLACK_ALERT_WEBHOOK_URL"]\n'
)

#: The time a git read of the hook gets in these tests, enough for a loaded machine.
PATIENT_TIMEOUT_SECONDS = 30.0
#: The delay of the slow `git` stand-in, past the hook's own read timeout.
SLOW_GIT_SECONDS = 1.2

type Line = dict[str, object]


@pytest.fixture(autouse=True)
def patient_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gives the hook's git reads and process table `PATIENT_TIMEOUT_SECONDS`. A slow
    read under the parallel suite then logs no failure that a test does not expect."""
    monkeypatch.setattr(stop_hook, "_READ_TIMEOUT_SECONDS", PATIENT_TIMEOUT_SECONDS)


class Hook(NamedTuple):
    """What the hook left after its runs so far: the exit status and the standard error of the
    last run, the lines of the stop log, and the error and the level of each line of the hook log."""

    status: int
    err: str
    turn_ends: list[Line]
    failures: list[str]
    failure_levels: list[str]


RunHook = Callable[..., Hook]


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A repository on the branch `feature`, with `origin/HEAD` at `main` and an empty
    `yesmerge.toml`."""
    checkout = make_repository(tmp_path / "widget", None)
    git(checkout, "update-ref", "refs/remotes/origin/main", "main")
    git(checkout, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git(checkout, "switch", "--quiet", "--create", "feature")
    (checkout / "yesmerge.toml").write_text("")
    return checkout


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The registered repository, with no mode set in the environment."""
    monkeypatch.delenv(MODE_VARIABLE, raising=False)
    return registered_checkout.folder


@pytest.fixture
def run_hook(  # noqa: PLR0913
    checkout: Path,
    temporary_state: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> RunHook:
    """Run the hook on the recorded input of a session in `checkout`, with `fields` replacing the
    recorded values, the mode in the environment when `mode` is given, and `yesmerge.toml` replaced
    when `project_config` is given. Check that the hook prints nothing to standard output, which
    Claude Code would read as the hook's answer."""

    def run(mode: str | None = None, project_config: str | None = None, **fields: object) -> Hook:
        if mode is not None:
            monkeypatch.setenv(MODE_VARIABLE, mode)
        if project_config is not None:
            (checkout / "yesmerge.toml").write_text(project_config)
        recorded = json.loads((HOOK_SAMPLES / "stop.json").read_text())
        stdin = json.dumps(recorded | {"cwd": str(checkout)} | fields, ensure_ascii=False)
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="ascii"))
        status = main(["hook", "stop"])
        out, err = capsys.readouterr()
        assert out == ""
        logs = temporary_state.parent / "logs"
        failure_lines = read_lines(logs.glob("hooks-*.jsonl"))
        failures = [str(line["error"]).rsplit("\n", 2)[-2] for line in failure_lines]
        levels = [str(line["level"]) for line in failure_lines]
        return Hook(status, err, read_lines(logs.glob("stop-*.jsonl")), failures, levels)

    return run


def read_lines(paths: Iterable[Path]) -> list[Line]:
    return [json.loads(line) for path in sorted(paths) if path.is_file() for line in path.read_text().splitlines()]


def turn_end(line: str | None, verdict: str, reason: str, mode: str = "advisory") -> Line:  # noqa: PLR0913
    """A stop log line without its time and folder, for the recorded session on `feature`."""
    return {
        "session_id": SESSION,
        "branch": "feature",
        "turn_end_line": line,
        "verdict": verdict,
        "mode": mode,
        "reason": reason,
        "stop_hook_active": False,
        "background_tasks": 0,
        "session_crons": 0,
        "stdin_readers": None,
    }


@pytest.mark.parametrize(
    ("message", "mode", "expected"),
    [
        ("Merged.\nGATE: done", "advisory", (0, turn_end("GATE: done", "allow", ""), "")),
        ("GATE: hold", "blocking", (0, turn_end("GATE: hold", "allow", "", "blocking"), "")),
        ("Continuing…", "advisory", (0, turn_end(None, "would-block", NO_TURN_END_LINE_REASON), "")),
        (
            "Continuing…",
            "blocking",
            (2, turn_end(None, "block", NO_TURN_END_LINE_REASON, "blocking"), "ends with no turn-end line"),
        ),
        ("GATE: decision", "advisory", (2, turn_end("GATE: decision", "block", BARE_STOP_REASON), "nothing to read")),
    ],
    ids=["done", "hold", "no-turn-end-line-advisory", "no-turn-end-line-blocking", "bare-decision"],
)
def test_the_verdict_decides_the_exit_status_and_the_stop_log_records_it(  # noqa: PLR0913
    run_hook: RunHook, message: str, mode: str, expected: tuple[int, Line, str]
) -> None:
    status, logged, refusal = expected
    before = datetime.now(UTC)
    hook = run_hook(mode, last_assistant_message=message)
    assert hook.status == status
    assert (refusal in hook.err) if refusal else hook.err == ""
    [line] = hook.turn_ends
    assert before <= datetime.fromisoformat(str(line.pop("at"))) <= datetime.now(UTC)
    assert Path(str(line.pop("cwd"))).name == "widget"
    assert line == {"level": "INFO", **logged}
    assert hook.failures == []


@pytest.mark.parametrize(
    ("message", "banners"),
    [("Continuing…", []), ("GATE: decision", [NO_LEASE_DECISION])],
    ids=["no-turn-end-line", "bare-decision"],
)
def test_a_turn_that_went_on_after_a_refusal_ends_and_sends_the_notice_of_its_gate(  # noqa: PLR0913
    run_hook: RunHook, fake_desktop: FakeDesktop, message: str, banners: list[str]
) -> None:
    hook = run_hook("blocking", last_assistant_message=message, stop_hook_active=True)
    assert hook.status == 0
    assert "refused" not in hook.err
    assert [(line["verdict"], line["stop_hook_active"]) for line in hook.turn_ends] == [("would-block", True)]
    assert fake_desktop.banners == banners


@pytest.mark.parametrize(
    ("variable", "machine_config", "logged_mode"),
    [
        (None, None, "advisory"),
        (None, 'stop_hook_mode = "blocking"\n', "blocking"),
        ("advisory", 'stop_hook_mode = "blocking"\n', "advisory"),
        ("block", None, None),
        ("off", None, None),
        (None, 'stop_hook_mode = "off"\n', None),
    ],
    ids=["default", "machine-config", "the-variable-wins", "unknown-means-off", "variable-off", "config-off"],
)
def test_the_mode_comes_from_the_variable_then_the_machine_config(  # noqa: PLR0913
    run_hook: RunHook, variable: str | None, machine_config: str | None, logged_mode: str | None
) -> None:
    if machine_config is not None:
        config.MACHINE_CONFIG_PATH.write_text(machine_config)
    hook = run_hook(variable, last_assistant_message="Continuing…")
    assert hook.status == (2 if logged_mode == "blocking" else 0)
    assert [line["mode"] for line in hook.turn_ends] == ([logged_mode] if logged_mode else [])


@pytest.mark.parametrize("mode", ["advisory", "off"])
def test_gate_done_ends_the_open_lease_in_every_mode(run_hook: RunHook, mode: str) -> None:
    add_lease("feature", ended=False)
    run_hook(mode, last_assistant_message="Merged.\nGATE: done")
    with open_database() as connection:
        assert connection.execute("SELECT end_reason FROM leases").fetchall() == [("gate-done",)]


@pytest.mark.parametrize(
    ("stdin", "reason"),
    [
        ("not json", "Invalid JSON"),
        ("[]", "Input should be an object"),
        ('{"session_id": "s", "cwd": "/"}', "last_assistant_message: Field required"),
    ],
)
def test_an_input_without_a_message_fails_open(  # noqa: PLR0913
    checkout: Path, temporary_state: Path, monkeypatch: pytest.MonkeyPatch, stdin: str, reason: str
) -> None:
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="ascii"))
    assert main(["hook", "stop"]) == 0
    [line] = read_lines((temporary_state.parent / "logs").glob("stop-*.jsonl"))
    assert (line["verdict"], line["mode"], line["session_id"]) == ("fail-open", "advisory", None)
    assert reason in str(line["reason"])


#: The git process that the Claude app keeps under each of its sessions, whose settings name git hooks.
APP_GIT_WATCH = "git -c hook.pre-commit.enabled=false -c core.hooksPath=/dev/null fsmonitor--daemon run"


def process(pid: int, parent_pid: int, command: str) -> ProcessRow:
    return ProcessRow(pid=pid, parent_pid=parent_pid, started_at=datetime.now(UTC), command=command)


ServeSession = Callable[[str | None], None]


@pytest.fixture
def serve_session(fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch) -> ServeSession:
    """List the recorded session with a process that runs `job` beside a Claude helper, or list no
    session when `job` is None. No process has a socket on its standard input."""

    def serve(job: str | None) -> None:
        if job is not None:
            fake_claude.list_session(SESSION, "background", PID)
        table = [process(PID, 1, "claude --bg"), process(PID + 1, PID, "claude bg-pty-host")]
        table += [] if job is None else [process(PID + 2, PID, job)]

        def process_table(timeout: float) -> list[ProcessRow]:
            return table

        monkeypatch.setattr(processes, "process_table", process_table)
        monkeypatch.setattr(processes, "socket_inputs", no_socket_inputs)

    return serve


def no_socket_inputs(timeout: float) -> set[int]:
    return set()


@pytest.mark.parametrize(
    ("job", "markers", "expected"),
    [
        ("uv run pytest -q", "", ("allow", "")),
        ("make e2e", "", ("would-block", STALLED_WAIT_REASON)),
        ("make e2e", 'job_command_markers = ["make e2e"]\n', ("allow", "")),
        (None, "", ("allow", "")),
    ],
    ids=["a-job-under-the-session", "no-job", "a-job-of-the-project-markers", "a-session-the-list-leaves-out"],
)
def test_a_waiting_turn_without_a_job_under_the_session_is_a_stalled_wait(  # noqa: PLR0913
    run_hook: RunHook, serve_session: ServeSession, job: str | None, markers: str, expected: tuple[str, str]
) -> None:
    serve_session(job)
    hook = run_hook(project_config=f"[runner]\n{markers}", last_assistant_message="GATE: waiting for the review")
    assert hook.status == 0
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [expected]


def test_a_session_list_slower_than_a_second_still_feeds_the_stalled_wait_check(
    run_hook: RunHook, serve_session: ServeSession, fake_claude: FakeClaude
) -> None:
    fake_claude.list_seconds = 1.5
    serve_session("make e2e")
    hook = run_hook(last_assistant_message="GATE: waiting for the review")
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [("would-block", STALLED_WAIT_REASON)]
    assert hook.failures == []


def test_a_stalled_wait_in_blocking_mode_is_refused(run_hook: RunHook, serve_session: ServeSession) -> None:
    serve_session("make e2e")
    hook = run_hook("blocking", last_assistant_message="GATE: waiting for T9's merge")
    assert hook.status == 2
    assert [line["stdin_readers"] for line in hook.turn_ends] == [[]]
    assert "declares GATE: waiting for T9's merge, but no job runs under this session's process" in hook.err
    assert "holds no background task and no cron" in hook.err
    last_row = "GATE: done this session has nothing left to do, and no job of the task still runs"
    assert hook.err.splitlines()[-1].split() == last_row.split()


@pytest.mark.parametrize(
    ("fields", "verdict"),
    [
        ({"background_tasks": [{"id": "agent-1"}]}, "allow"),
        ({"session_crons": [{"id": "cron-1"}]}, "allow"),
        ({"background_tasks": [], "session_crons": []}, "would-block"),
        ({"background_tasks": None, "session_crons": None}, "would-block"),
        ({"background_tasks": {"agent-1": "running"}, "session_crons": None}, "allow"),
    ],
    ids=["a-background-task", "a-session-cron", "empty-lists", "null-fields", "another-shape-fails-open"],
)
def test_a_background_task_or_a_session_cron_is_a_live_job_of_a_waiting_turn(  # noqa: PLR0913
    run_hook: RunHook, serve_session: ServeSession, fields: dict[str, object], verdict: str
) -> None:
    serve_session("make e2e")
    hook = run_hook(last_assistant_message="GATE: waiting for helper B", **fields)
    assert [line["verdict"] for line in hook.turn_ends] == [verdict]


@pytest.mark.parametrize(
    ("fields", "counts"),
    [
        ({"background_tasks": [{"id": "b1"}, "b2"], "session_crons": [{"id": "c1"}]}, (2, 1)),
        ({"background_tasks": None, "session_crons": None}, (None, None)),
        ({"background_tasks": "b1", "session_crons": {"id": "b1"}}, (None, None)),
    ],
    ids=["items", "null-fields", "other-shapes"],
)
def test_the_stop_log_records_the_counts_of_background_tasks_and_session_crons(
    run_hook: RunHook, fields: dict[str, object], counts: tuple[int | None, int | None]
) -> None:
    hook = run_hook(last_assistant_message="Merged.\nGATE: done", **fields)
    [line] = hook.turn_ends
    assert (line["background_tasks"], line["session_crons"]) == counts
    assert "b1" not in json.dumps(line)


@pytest.mark.parametrize(("items", "count"), [([], 0), ([1, "a"], 2), (None, None), ("b1", None), ({"id": "b1"}, None)])
def test_only_a_list_has_a_count(items: JsonValue, count: int | None) -> None:
    assert _count(items) == count


def add_lease(branch: str, *, ended: bool = True, pr_number: int | None = None) -> None:
    """A lease of the recorded session on a new work item of the branch in project 1, with the PR
    number when one is given."""
    at = utc_text(datetime.now(UTC))
    with open_database() as connection:
        (item_id,) = connection.execute(
            "INSERT INTO work_items (project_id, branch, pr_number, started_at) VALUES (1, ?, ?, ?) RETURNING id",
            (branch, pr_number, at),
        ).fetchone()
        lease: dict[str, object] = {"work_item_id": item_id, "session_id": SESSION, "acquired_by": "human"}
        lease |= {"started_at": at} | ({"ended_at": at, "end_reason": "released"} if ended else {})
        insert(connection, "leases", lease)


@pytest.mark.parametrize(("lease", "branch"), [(None, "feature"), ("plan/T7", "plan/T7")], ids=["folder", "lease"])
def test_the_stop_log_names_the_branch_of_the_newest_lease_else_of_the_folder(
    run_hook: RunHook, lease: str | None, branch: str
) -> None:
    """The lease's branch `plan/T7` has no local ref, as after `yesmerge complete` deleted the
    branch, and the hook still logs no failure."""
    if lease is not None:
        add_lease(lease)
    hook = run_hook(last_assistant_message="GATE: decision")
    assert hook.failures == []
    assert [line["branch"] for line in hook.turn_ends] == [branch]


def test_an_approval_stop_sends_its_notice_once(  # noqa: PLR0913 -- four fixtures, which a model would only rename
    run_hook: RunHook, checkout: Path, fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    url = os.environ.pop(slack.WEBHOOK_URL_VARIABLE)
    (checkout / ".env").write_text(f'# the alerts\nSLACK_ALERT_WEBHOOK_URL="{url}"\n')
    message = f"{BRIEF}GATE: approval #5"
    assert run_hook(project_config=ATTENTION, last_assistant_message=message).status == 0
    hook = run_hook(last_assistant_message=message)
    assert hook.status == 0
    assert fake_desktop.banners == fake_slack.lines == [APPROVAL]
    assert [line["verdict"] for line in hook.turn_ends] == ["allow", "allow"]
    assert hook.failures == []


def add_a_yes_on_pr_5(head_sha: str, *, then_a_hold: bool = False) -> int:
    """The human's yes on PR 5 of a new work item of `feature` at the commit `head_sha`, and a later
    hold when `then_a_hold` is true. Return the work item's id."""
    said = datetime.now(UTC)
    with open_database() as connection:
        (item_id,) = connection.execute(
            "INSERT INTO work_items (project_id, branch, pr_number, started_at) VALUES (1, 'feature', 5, ?) RETURNING id",
            (utc_text(said),),
        ).fetchone()
        decisions = [("yes", head_sha), ("hold", None)] if then_a_hold else [("yes", head_sha)]
        for offset, (decision, head) in enumerate(decisions):
            at = utc_text(said + timedelta(seconds=offset))
            row = {"work_item_id": item_id, "decision": decision, "said_at": at, "words": decision}
            insert(connection, "approvals", row | {"said_in_session": "human", "head_sha": head, "recorded_at": at})
    return item_id


@pytest.mark.parametrize(
    ("at_the_head", "then_a_hold", "refused"),
    [(True, False, True), (False, False, False), (True, True, False)],
    ids=["yes-at-the-head", "yes-at-an-older-commit", "a-hold-after-the-yes"],
)
def test_an_approval_stop_on_a_pr_with_a_yes_at_the_sessions_commit_is_refused_and_sends_no_notice(  # noqa: PLR0913 -- three fixtures and the three values of a case, which a model of the case would only rename
    run_hook: RunHook,
    checkout: Path,
    fake_desktop: FakeDesktop,
    at_the_head: bool,
    then_a_hold: bool,
    refused: bool,
) -> None:
    """The yes arrived while the session wrote its approval request, so the refusal sends the
    session to the delivery. A yes at an older commit may not cover a later commit, and a later hold
    stops the PR, so both turns end and send the notice."""
    add_a_yes_on_pr_5(git(checkout, "rev-parse", "HEAD") if at_the_head else "0" * 40, then_a_hold=then_a_hold)
    hook = run_hook(last_assistant_message=f"{BRIEF}GATE: approval #5")
    assert hook.status == (2 if refused else 0)
    assert ("`yesmerge gate check` on the PR" in hook.err) is refused
    assert [line["verdict"] for line in hook.turn_ends] == ["block" if refused else "allow"]
    assert fake_desktop.banners == ([] if refused else [APPROVAL])
    assert hook.failures == []


def lease_end_reasons() -> list[str | None]:
    with open_database() as connection:
        return [reason for (reason,) in connection.execute("SELECT end_reason FROM leases")]


@pytest.mark.parametrize(
    ("at_the_head", "delivery", "refused"),
    [
        (True, None, True),
        (False, None, False),
        (True, {"stage": 4}, False),
        (True, {"stage": 0, "closed_at": "2026-12-17T23:01:29.000000Z", "note": "the gate refused"}, True),
    ],
    ids=["yes-at-the-head", "yes-at-an-older-commit", "an-open-delivery", "a-delivery-closed-before-its-merge"],
)
def test_a_done_stop_on_a_branch_whose_pr_holds_a_yes_at_the_sessions_commit_is_refused_and_keeps_the_lease(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    run_hook: RunHook, checkout: Path, at_the_head: bool, delivery: dict[str, object] | None, refused: bool
) -> None:
    """The worker of the branch found the yes and left the delivery to the session of the yes, which
    had left it to the worker. The refusal sends the worker to the delivery, and the worker keeps
    its lease. A yes at an older commit may not cover a later commit, and a PR with an open delivery
    may wait for its production check, so both turns end and end the lease. A delivery that the gate
    closed before its merge leaves the PR undelivered."""
    item_id = add_a_yes_on_pr_5(git(checkout, "rev-parse", "HEAD") if at_the_head else "0" * 40)
    at = utc_text(datetime.now(UTC))
    with open_database() as connection:
        insert(
            connection,
            "leases",
            {"work_item_id": item_id, "session_id": SESSION, "acquired_by": "runner", "started_at": at},
        )
        if delivery is not None:
            insert(connection, "deliveries", {"work_item_id": item_id, "evaluated_head": "a"} | delivery)
    hook = run_hook("blocking", last_assistant_message="The yes waits for its session.\n\nGATE: done")
    assert hook.status == (2 if refused else 0)
    assert ("`yesmerge gate check` on the PR" in hook.err) is refused
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [
        ("block", YES_ARRIVED_REASON) if refused else ("allow", "")
    ]
    assert lease_end_reasons() == [None if refused else "gate-done"]
    assert hook.failures == []


def test_a_done_stop_after_the_refusal_by_the_arrived_yes_ends_and_ends_the_lease(
    run_hook: RunHook, checkout: Path
) -> None:
    """The session ran `yesmerge deliver`, which left the delivery to another session, so the
    session ends its turn again."""
    item_id = add_a_yes_on_pr_5(git(checkout, "rev-parse", "HEAD"))
    at = utc_text(datetime.now(UTC))
    with open_database() as connection:
        insert(
            connection,
            "leases",
            {"work_item_id": item_id, "session_id": SESSION, "acquired_by": "human", "started_at": at},
        )
    message = "Merged.\nGATE: done"
    assert run_hook(last_assistant_message=message).status == 2
    hook = run_hook(last_assistant_message=message, stop_hook_active=True)
    assert hook.status == 0
    assert [line["verdict"] for line in hook.turn_ends] == ["block", "would-block"]
    assert lease_end_reasons() == ["gate-done"]


def test_an_arrived_yes_refuses_the_approval_stop_once_also_after_a_refusal_for_another_reason(
    run_hook: RunHook, checkout: Path, fake_desktop: FakeDesktop
) -> None:
    """The hook refuses an approval request for a dead link, and the human's yes arrives while the
    session writes the request again. The hook refuses the next end of the turn for the arrived yes.
    It allows a third end, which the session takes when the yes does not cover the PR."""
    dead_link = "See [it](docs/no-such-file.md).\n\nGATE: approval #5"
    assert run_hook("blocking", last_assistant_message=dead_link).status == 2
    add_a_yes_on_pr_5(git(checkout, "rev-parse", "HEAD"))
    message = f"{BRIEF}GATE: approval #5"
    refused = run_hook(last_assistant_message=message, stop_hook_active=True)
    assert refused.status == 2
    assert "`yesmerge gate check` on the PR" in refused.err
    hook = run_hook(last_assistant_message=message, stop_hook_active=True)
    assert hook.status == 0
    assert "refused" not in hook.err
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [
        ("block", DEAD_LINK_REASON),
        ("block", YES_ARRIVED_REASON),
        ("would-block", YES_ARRIVED_REASON),
    ]
    assert fake_desktop.banners == [APPROVAL]
    assert hook.failures == []


def test_an_arrived_yes_refused_in_an_earlier_turn_is_refused_again_in_a_new_turn(
    run_hook: RunHook, checkout: Path
) -> None:
    """The refusal of an earlier turn of the session lies behind the first end of the new turn, so
    the walk back through the stop log stops before it."""
    add_a_yes_on_pr_5(git(checkout, "rev-parse", "HEAD"))
    message = f"{BRIEF}GATE: approval #5"
    assert run_hook(last_assistant_message=message).status == 2
    assert run_hook(last_assistant_message=message, stop_hook_active=True).status == 0
    assert run_hook("blocking", last_assistant_message="Continuing…").status == 2
    hook = run_hook(last_assistant_message=message, stop_hook_active=True)
    assert hook.status == 2
    assert [line["reason"] for line in hook.turn_ends][-2:] == [NO_TURN_END_LINE_REASON, YES_ARRIVED_REASON]


def test_a_failed_read_of_the_stop_log_allows_an_approval_stop_after_a_refusal(  # noqa: PLR0913 -- four fixtures, which a model would only rename
    run_hook: RunHook, checkout: Path, monkeypatch: pytest.MonkeyPatch, fake_desktop: FakeDesktop
) -> None:
    """A read that fails cannot tell whether the turn already got the refusal by the arrived yes, so
    the hook refuses nothing, which keeps a broken read from refusing the turn without end."""
    add_a_yes_on_pr_5(git(checkout, "rev-parse", "HEAD"))

    def fail(*_: object) -> None:
        raise YesMergeError("the stop log cannot be read")

    monkeypatch.setattr(stop_hook, "parsed_between", fail)
    hook = run_hook(last_assistant_message=f"{BRIEF}GATE: approval #5", stop_hook_active=True)
    assert hook.status == 0
    assert "refused" not in hook.err
    assert [line["verdict"] for line in hook.turn_ends] == ["would-block"]
    assert fake_desktop.banners == [APPROVAL]
    assert hook.failures == ["yesmerge.models.YesMergeError: the stop log cannot be read"]


@pytest.mark.parametrize(
    ("lease", "text"),
    [
        (None, NO_LEASE_DECISION),
        ("plan/T7", f"{REPO}: a decision on the branch plan/T7 waits for you, in the session {SESSION}"),
    ],
    ids=["no-lease", "lease"],
)
def test_a_decision_turn_sends_the_notice_of_the_sessions_decision_key(  # noqa: PLR0913
    run_hook: RunHook, fake_desktop: FakeDesktop, lease: str | None, text: str
) -> None:
    if lease is not None:
        add_lease(lease)
    run_hook(last_assistant_message=f"{BRIEF}GATE: decision")
    assert fake_desktop.banners == [text]


@pytest.mark.parametrize(
    ("gate", "pr_number", "expected"),
    [
        ("GATE: approval #5", None, ("PR #5 waits for your yes", "PR #5", "https://github.com/acme/widget/pull/5")),
        (
            "GATE: decision",
            40,
            ("a decision on PR #40 waits for you", "PR #40", "https://github.com/acme/widget/pull/40"),
        ),
        (
            "GATE: decision",
            None,
            ("a decision on issue #12 waits for you", "issue #12", "https://github.com/acme/widget/issues/12"),
        ),
    ],
    ids=["approval", "decision-with-a-pr", "decision-of-a-backlog-issue"],
)
def test_a_stop_notice_names_the_session_by_its_title_and_links_the_pr_or_the_issue(  # noqa: PLR0913 -- the fixtures and the case
    run_hook: RunHook,
    tmp_path: Path,
    fake_desktop: FakeDesktop,
    fake_slack: FakeSlack,
    fake_ntfy: FakeNtfy,
    gate: str,
    pr_number: int | None,
    expected: tuple[str, str, str],
) -> None:
    waits, name, url = expected
    transcript = tmp_path / f"{SESSION}.jsonl"
    transcript.write_text(
        "".join(f'{{"type":"custom-title","customTitle":"{title}"}}\n' for title in ("old", "Fix the T7 bug"))
    )
    add_lease("backlog/12", pr_number=pr_number)
    hook = run_hook(last_assistant_message=f"{BRIEF}{gate}", transcript_path=str(transcript))
    text = f'{REPO}: {waits}, in the session "Fix the T7 bug"'
    assert fake_desktop.banners == fake_slack.lines == [text]
    section = {"type": "section", "text": {"type": "plain_text", "text": text}}
    button = {"type": "button", "text": {"type": "plain_text", "text": f"Open {name}"}, "url": url}
    assert fake_slack.blocks == [[section, {"type": "actions", "elements": [button]}]]
    assert [(post.line, post.click) for post in fake_ntfy.posts] == [(text, url)]
    assert hook.failures == []


#: The Slack button that opens the PR of the stop `GATE: approval #5`.
PR_BUTTON = {
    "type": "button",
    "text": {"type": "plain_text", "text": "Open PR #5"},
    "url": "https://github.com/acme/widget/pull/5",
}


def test_the_notice_of_an_app_session_opens_the_session_in_the_claude_app(  # noqa: PLR0913 -- five fixtures, which a model would only rename
    run_hook: RunHook, claude_sessions_root: Path, fake_desktop: FakeDesktop, fake_slack: FakeSlack, fake_ntfy: FakeNtfy
) -> None:
    claude_sessions_root.mkdir()
    (claude_sessions_root / f"{PID}.json").write_text(session_file_text(SESSION, REMOTE_CONTROL_ID))
    hook = run_hook(last_assistant_message=f"{BRIEF}GATE: approval #5")
    session_url = f"https://claude.ai/code/{REMOTE_CONTROL_ID}"
    session_button = {"type": "button", "text": {"type": "plain_text", "text": "Open the session"}, "url": session_url}
    [blocks] = fake_slack.blocks
    assert blocks[1] == {"type": "actions", "elements": [PR_BUTTON, session_button]}  # pyright: ignore[reportIndexIssue]
    assert [(post.line, post.click) for post in fake_ntfy.posts] == [(APPROVAL, session_url)]
    assert hook.failures == []


def test_a_failed_read_of_the_session_file_is_logged_and_the_notice_goes_out_without_the_session(  # noqa: PLR0913 -- four fixtures, which a model would only rename
    run_hook: RunHook, claude_sessions_root: Path, fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    claude_sessions_root.mkdir()
    (claude_sessions_root / f"{PID}.json").write_text(f'{{"pid": {PID}, "note": "{SESSION}"}}')
    hook = run_hook(last_assistant_message=f"{BRIEF}GATE: approval #5")
    [blocks] = fake_slack.blocks
    assert blocks[1] == {"type": "actions", "elements": [PR_BUTTON]}  # pyright: ignore[reportIndexIssue]
    assert len(hook.failures) == 1
    assert "is no session file that YesMerge can read" in hook.failures[0]


def test_an_unreadable_title_is_logged_and_the_notice_names_the_session_by_its_id(  # noqa: PLR0913 -- four fixtures, which a model would only rename
    run_hook: RunHook, tmp_path: Path, temporary_state: Path, fake_desktop: FakeDesktop
) -> None:
    transcript = tmp_path / f"{SESSION}.jsonl"
    transcript.write_text('{"customTitle":"no type", "note":"custom-title"}\n')
    assert run_hook(last_assistant_message=f"{BRIEF}GATE: approval #5", transcript_path=str(transcript)).status == 0
    assert fake_desktop.banners == [APPROVAL]
    [failure] = read_lines((temporary_state.parent / "logs").glob("hooks-*.jsonl"))
    assert "a record this YesMerge cannot read" in str(failure["error"])


@pytest.mark.parametrize(
    ("gate", "text"),
    [
        ("GATE: decision", f"{REPO}: a decision on the branch plan/T7 waits for you, in the session {SESSION}"),
        ("GATE: approval #5", APPROVAL),
    ],
    ids=["decision", "approval"],
)
def test_each_new_stop_of_a_branch_sends_its_own_notice_and_a_repeated_stop_sends_none(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    run_hook: RunHook, fake_desktop: FakeDesktop, gate: str, text: str
) -> None:
    add_lease("plan/T7")
    for brief in (BRIEF, BRIEF, "Round 3 applied, and the gate is green.\n\n"):
        assert run_hook(last_assistant_message=f"{brief}{gate}").status == 0
    assert fake_desktop.banners == [text, text]


def test_a_reply_turn_is_allowed_and_sends_no_notice(
    run_hook: RunHook, fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    hook = run_hook("blocking", last_assistant_message="Yes, the hook reads the last line.\n\nGATE: reply")
    assert hook.status == 0
    assert [(line["turn_end_line"], line["verdict"]) for line in hook.turn_ends] == [("GATE: reply", "allow")]
    assert fake_desktop.banners == fake_slack.lines == []
    assert hook.failures == []


def failing_notice(*arguments: object) -> None:
    raise YesMergeError("the notice failed")


def test_a_failed_later_step_is_logged_and_the_verdict_stands(
    run_hook: RunHook, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(stop_hook, "send_notice", failing_notice)
    assert run_hook(last_assistant_message="GATE: decision").status == 2
    hook = run_hook(last_assistant_message=f"{BRIEF}GATE: decision")
    assert hook.status == 0
    assert hook.failures == ["yesmerge.models.YesMergeError: the notice failed"]
    assert [line["verdict"] for line in hook.turn_ends] == ["block", "allow"]


@pytest.mark.parametrize("project_config", [None, ""], ids=["no-yesmerge-toml", "yesmerge-toml"])
def test_a_folder_outside_a_registered_project_logs_no_failure_and_still_judges(  # noqa: PLR0913
    run_hook: RunHook, tmp_path: Path, make_repository: MakeRepository, project_config: str | None
) -> None:
    other = make_repository(tmp_path / "gadget", None)
    if project_config is not None:
        (other / "yesmerge.toml").write_text(project_config)
    add_lease("feature")
    hook = run_hook(last_assistant_message="GATE: decision", cwd=str(other))
    assert hook.status == 2
    assert hook.failures == []
    assert [(line["branch"], line["verdict"]) for line in hook.turn_ends] == [("main", "block")]


def test_a_registered_checkout_without_its_yesmerge_toml_logs_the_failure_and_still_judges(
    run_hook: RunHook, checkout: Path
) -> None:
    (checkout / "yesmerge.toml").unlink()
    hook = run_hook(last_assistant_message="GATE: decision")
    assert hook.status == 2
    assert hook.failures == [
        f"yesmerge.models.YesMergeError: {checkout} has no yesmerge.toml; `yesmerge init` writes a template"
    ]
    assert [line["verdict"] for line in hook.turn_ends] == ["block"]


def test_a_folder_outside_every_repository_logs_no_failure_and_still_judges(run_hook: RunHook, tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    add_lease("feature")
    hook = run_hook(last_assistant_message="GATE: decision", cwd=str(plain))
    assert hook.status == 2
    assert hook.failures == []
    assert [(line["branch"], line["verdict"]) for line in hook.turn_ends] == [(None, "block")]


@pytest.mark.parametrize("repository", [False, True], ids=["no-repository", "an-unregistered-repository"])
def test_a_session_without_a_lease_outside_every_registered_project_is_not_judged(  # noqa: PLR0913 -- the fixtures and the case
    run_hook: RunHook, tmp_path: Path, make_repository: MakeRepository, repository: bool
) -> None:
    """The `Stop` entry of the user settings file runs the hook in such a session too."""
    folder = tmp_path / "gadget"
    if repository:
        make_repository(folder, None)
    else:
        folder.mkdir()
    hook = run_hook("blocking", last_assistant_message="The capital is Paris.", cwd=str(folder))
    assert (hook.status, hook.err, hook.turn_ends, hook.failures) == (0, "", [], [])


def test_a_session_of_the_parent_folder_with_a_lease_is_refused_a_wait_without_a_job(
    run_hook: RunHook, serve_session: ServeSession, tmp_path: Path
) -> None:
    """The session of PR #71 started in the parent folder of the checkout, ended its turn to wait for
    GitHub Actions, and stood still for 11 hours. Under it runs the git process of the Claude app."""
    parent = tmp_path / "parent"
    parent.mkdir()
    add_lease("feature", ended=False)
    serve_session(APP_GIT_WATCH)
    hook = run_hook("blocking", last_assistant_message="GATE: waiting the GitHub test jobs of PR 71", cwd=str(parent))
    assert hook.status == 2
    assert [line["reason"] for line in hook.turn_ends] == [STALLED_WAIT_REASON]
    assert "gh run watch <run> --exit-status" in hook.err


def test_a_removed_folder_inside_a_checkout_logs_no_failure_and_still_judges(run_hook: RunHook, checkout: Path) -> None:
    add_lease("feature")
    hook = run_hook(last_assistant_message="GATE: decision", cwd=str(checkout / "removed-worktree"))
    assert hook.status == 2
    assert hook.failures == []
    assert [(line["branch"], line["verdict"]) for line in hook.turn_ends] == [(None, "block")]


def test_a_folder_whose_git_calls_fail_logs_one_failure_and_still_judges(run_hook: RunHook, tmp_path: Path) -> None:
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / ".git").write_text(f"gitdir: {tmp_path / 'missing'}\n")
    add_lease("feature")
    hook = run_hook(last_assistant_message="GATE: decision", cwd=str(broken))
    assert hook.status == 2
    assert len(hook.failures) == 1
    assert "rev-parse" in hook.failures[0]
    assert [(line["branch"], line["verdict"]) for line in hook.turn_ends] == [(None, "block")]


def test_the_patient_reads_let_a_git_read_pass_the_hooks_own_timeout(
    run_hook: RunHook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under `patient_reads`, a `git` that answers after `SLOW_GIT_SECONDS`, past the hook's own
    1-second timeout, still gives the hook the branch. A loaded machine under the parallel suite
    slows git in the same way."""
    real_git = shutil.which("git")
    folder = tmp_path / "slow-bin"
    folder.mkdir()
    slow_git = folder / "git"
    slow_git.write_text(f'#!/bin/sh\nsleep {SLOW_GIT_SECONDS}\nexec "{real_git}" "$@"\n')
    slow_git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
    hook = run_hook(last_assistant_message="GATE: decision")
    assert hook.failures == []
    assert [line["branch"] for line in hook.turn_ends] == ["feature"]


@pytest.mark.usefixtures("fake_desktop")
def test_a_decision_on_a_branch_that_adds_a_proposal_page_alone_is_allowed(run_hook: RunHook, checkout: Path) -> None:
    """The Stop hook no longer refuses the proposal stop without a page review."""
    page = checkout / "docs" / "proposals" / "2026-10-10-widget.html"
    page.parent.mkdir(parents=True)
    page.write_text("written by a test\n")
    git(checkout, "add", "--all")
    git(checkout, "commit", "--quiet", "--message", "add the page")
    hook = run_hook("blocking", last_assistant_message=f"{BRIEF}GATE: decision")
    assert hook.status == 0
    assert [line["verdict"] for line in hook.turn_ends] == ["allow"]
    assert hook.failures == []


@pytest.fixture
def worktree(checkout: Path, tmp_path: Path) -> Path:
    """A worktree of `checkout` on the branch `backlog/7`, with `docs/only-on-the-branch.md`, a file
    that the primary checkout lacks."""
    folder = tmp_path / "worktrees" / "backlog-7"
    git(checkout, "worktree", "add", "--quiet", "-b", "backlog/7", str(folder))
    (folder / "docs").mkdir()
    (folder / "docs" / "only-on-the-branch.md").write_text("written by a test\n")
    return folder


def test_a_dead_link_of_the_last_message_refuses_the_end_and_names_the_link(
    run_hook: RunHook, worktree: Path, fake_desktop: FakeDesktop
) -> None:
    """The hook resolves a link against the primary checkout, as the app does, also for a session in
    a worktree. The link to `yesmerge.toml`, a file of the primary checkout, opens."""
    approval = "GATE: approval [#7](https://github.com/acme/widget/pull/7)"
    message = f"See [the config](yesmerge.toml) and\n[the mockup](docs/only-on-the-branch.md).\n\n{approval}"
    hook = run_hook("blocking", last_assistant_message=message, cwd=str(worktree))
    assert hook.status == 2
    assert "end the turn again with the same turn-end line" in hook.err
    assert "GATE: approval #7" not in hook.err, "the refusal would tell the session to drop the PR's link"
    assert (
        "  line 2: [the mockup](docs/only-on-the-branch.md) leads nowhere in the Claude app: no such file" in hook.err
    )
    assert "the config" not in hook.err
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [("block", DEAD_LINK_REASON)]
    assert fake_desktop.banners == []
    assert hook.failures == []


@pytest.mark.parametrize(
    ("mode", "stop_hook_active"), [("advisory", False), ("blocking", True)], ids=["advisory-mode", "after-a-refusal"]
)
def test_a_dead_link_is_only_logged_in_advisory_mode_and_after_a_refusal(
    run_hook: RunHook, mode: str, stop_hook_active: bool
) -> None:
    hook = run_hook(mode, last_assistant_message="See [it](~/notes.md).\nGATE: done", stop_hook_active=stop_hook_active)
    assert (hook.status, hook.err) == (0, "")
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [("would-block", DEAD_LINK_REASON)]


def test_a_folder_outside_every_repository_checks_no_link(
    run_hook: RunHook, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def spy(message: str, session_folder: Path) -> tuple[DeadLink, ...]:
        calls.append(message)
        return ()

    monkeypatch.setattr(stop_hook, "dead_links", spy)
    plain = tmp_path / "plain"
    plain.mkdir()
    add_lease("feature")
    hook = run_hook("blocking", last_assistant_message="See [it](~/notes.md).\nGATE: done", cwd=str(plain))
    assert (hook.status, calls) == (0, [])
    assert [line["verdict"] for line in hook.turn_ends] == ["allow"]
    assert hook.failures == []


def failing_link_check(*arguments: object) -> None:
    raise YesMergeError("the link check failed")


def test_a_failed_link_check_is_logged_and_allows_the_end(run_hook: RunHook, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(stop_hook, "dead_links", failing_link_check)
    hook = run_hook("blocking", last_assistant_message="See [it](~/notes.md).\nGATE: done")
    assert hook.status == 0
    assert hook.failures == ["yesmerge.models.YesMergeError: the link check failed"]
    assert [line["verdict"] for line in hook.turn_ends] == ["allow"]


#: The shell of a Bash call of the recorded session, and the process that it runs.
BASH_SHELL = PID + 10
BASH_LEAF = PID + 11
NO_PIDS: list[int] = []
NO_TOPS: dict[int, str] = {}
NO_READERS: list[str] = []


@pytest.fixture
def serve_bash_call(
    serve_session: ServeSession, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str, set[int], dict[int, str]], list[list[int]]]:
    """List the recorded session with a Bash call that runs `program`, give the standard input of
    each pid of `on_a_socket` a socket, and give each sampled pid its top frame from `tops`. The
    returned list collects the pids of each `sample` request."""
    sampled: list[list[int]] = []

    def serve(program: str, on_a_socket: set[int], tops: dict[int, str]) -> list[list[int]]:
        serve_session("claude helper")
        snapshot = "source /Users/someone/.claude/shell-snapshots/snapshot-zsh-1.sh 2>/dev/null || true"
        table = [
            process(PID, 1, "claude --bg"),
            process(BASH_SHELL, PID, f"/bin/zsh -c {snapshot} && eval '{program} > body.md'"),
            process(BASH_LEAF, BASH_SHELL, f"{program} --secret-token abc"),
        ]

        def process_table(timeout: float) -> list[ProcessRow]:
            return table

        def socket_inputs(timeout: float) -> set[int]:
            return on_a_socket

        monkeypatch.setattr(processes, "process_table", process_table)
        monkeypatch.setattr(processes, "socket_inputs", socket_inputs)

        def stack_tops(pids: list[int], timeout: float) -> dict[int, str]:
            sampled.append(pids)
            return {pid: tops[pid] for pid in pids if pid in tops}

        monkeypatch.setattr(processes, "stack_tops", stack_tops)
        return sampled

    return serve


@pytest.mark.parametrize(
    ("program", "on_a_socket", "tops", "expected"),
    [
        ("/bin/cat", {BASH_LEAF}, {BASH_LEAF: "read"}, ([[BASH_LEAF]], [f"{BASH_LEAF} cat"])),
        ("sleep", {BASH_LEAF}, {BASH_LEAF: "__semwait_signal"}, ([[BASH_LEAF]], NO_READERS)),
        ("cat", set[int](), {BASH_LEAF: "read"}, ([NO_PIDS], NO_READERS)),
        ("cat", {BASH_LEAF}, NO_TOPS, ([[BASH_LEAF]], NO_READERS)),
    ],
    ids=["a-read-of-a-socket", "a-sleep", "no-socket", "no-top-frame"],
)
def test_the_stop_log_of_a_waiting_turn_names_each_bash_call_that_waits_on_its_standard_input(  # noqa: PLR0913 -- two fixtures and the four values of a case, which a model would only rename
    run_hook: RunHook,
    serve_bash_call: Callable[[str, set[int], dict[int, str]], list[list[int]]],
    program: str,
    on_a_socket: set[int],
    tops: dict[int, str],
    expected: tuple[list[list[int]], list[str]],
) -> None:
    """The log names the program without its arguments, and a turn with a reader is refused."""
    sampled = serve_bash_call(program, on_a_socket, tops)
    hook = run_hook("blocking", last_assistant_message="GATE: waiting gh pr create")
    verdict = ("block", STDIN_READER_REASON) if expected[1] else ("allow", "")
    assert hook.status == (2 if expected[1] else 0)
    assert [(line["verdict"], line["reason"], line["stdin_readers"]) for line in hook.turn_ends] == [
        (*verdict, expected[1])
    ]
    assert sampled == expected[0]
    assert "secret" not in json.dumps(hook.turn_ends)
    assert hook.failures == []


def test_the_refusal_by_a_stdin_reader_names_each_process(
    run_hook: RunHook, serve_bash_call: Callable[[str, set[int], dict[int, str]], list[list[int]]]
) -> None:
    serve_bash_call("cat", {BASH_LEAF}, {BASH_LEAF: "read"})
    hook = run_hook("blocking", last_assistant_message="GATE: waiting gh pr create")
    assert "declares GATE: waiting gh pr create, but each process below runs in a Bash call" in hook.err
    assert hook.err.splitlines()[-1] == f"  {BASH_LEAF} cat"
    assert "secret" not in hook.err


def test_a_turn_end_after_a_refusal_by_a_stdin_reader_ends(
    run_hook: RunHook, serve_bash_call: Callable[[str, set[int], dict[int, str]], list[list[int]]]
) -> None:
    serve_bash_call("cat", {BASH_LEAF}, {BASH_LEAF: "read"})
    hook = run_hook("blocking", last_assistant_message="GATE: waiting gh pr create", stop_hook_active=True)
    assert hook.status == 0
    assert [(line["verdict"], line["reason"]) for line in hook.turn_ends] == [("would-block", STDIN_READER_REASON)]


def test_a_turn_other_than_gate_waiting_runs_no_stdin_check(
    run_hook: RunHook, serve_bash_call: Callable[[str, set[int], dict[int, str]], list[list[int]]]
) -> None:
    sampled = serve_bash_call("cat", {BASH_LEAF}, {BASH_LEAF: "read"})
    hook = run_hook(last_assistant_message="Merged.\nGATE: done")
    assert [line["stdin_readers"] for line in hook.turn_ends] == [None]
    assert sampled == []


class FailedRead(NamedTuple):
    """A read of a waiting turn that fails with `error`, and the level of its line in the hook log."""

    read: str
    error: YesMergeError
    level: str


LSOF_TIMEOUT = CommandTimedOutError("`lsof -nP -d 0 -Ft` did not finish within 1.0 s")
PS_TIMEOUT = CommandTimedOutError("`ps -A -ww -o pid=,ppid=,lstart=,command=` did not finish within 1.0 s")


@pytest.mark.parametrize(
    "failed",
    [
        FailedRead("socket_inputs", LSOF_TIMEOUT, "WARNING"),
        FailedRead("socket_inputs", YesMergeError("`lsof -nP -d 0 -Ft` exited 1: lsof: status error"), "ERROR"),
        FailedRead("process_table", PS_TIMEOUT, "ERROR"),
    ],
)
def test_a_failed_read_of_a_waiting_turn_goes_to_the_hook_log_and_the_turn_ends(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter, so no object can join the three fixtures
    run_hook: RunHook,
    serve_bash_call: Callable[[str, set[int], dict[int, str]], list[list[int]]],
    monkeypatch: pytest.MonkeyPatch,
    failed: FailedRead,
) -> None:
    """A timeout of the stdin check, which the next waiting turn runs again, logs at WARNING. Every
    other error of the stdin check, and a timeout of another read, logs at ERROR."""
    serve_bash_call("cat", {BASH_LEAF}, {BASH_LEAF: "read"})

    def fail(timeout: float) -> object:
        raise failed.error

    monkeypatch.setattr(processes, failed.read, fail)
    hook = run_hook("blocking", last_assistant_message="GATE: waiting gh pr create")
    assert hook.status == 0
    assert [(line["verdict"], line["stdin_readers"]) for line in hook.turn_ends] == [("allow", None)]
    assert hook.failures == [f"{type(failed.error).__module__}.{type(failed.error).__name__}: {failed.error}"]
    assert hook.failure_levels == [failed.level]


def bash_tool_shell(pid: int, parent_pid: int, command: str) -> ProcessRow:
    """The shell in which the Bash tool runs `command`."""
    snapshot = "source /Users/someone/.claude/shell-snapshots/snapshot-zsh-1.sh 2>/dev/null || true"
    return process(pid, parent_pid, f"/bin/zsh -c {snapshot} && eval '{command}'")


def test_the_bash_call_leaves_are_the_childless_processes_inside_a_bash_call_of_the_session() -> None:
    """A shell that runs a pipeline waits for its children, and a shell that runs a builtin, such as
    `read`, is a leaf itself. A process outside every Bash call, such as an MCP server, is no leaf
    of a call, and neither is a call of another session."""
    table = [
        process(PID, 1, "claude --bg"),
        process(PID + 1, PID, "/opt/homebrew/bin/mcp-grafana -t stdio"),
        bash_tool_shell(PID + 10, PID, "cat > body.md"),
        process(PID + 11, PID + 10, "cat"),
        bash_tool_shell(PID + 20, PID, "read answer"),
        bash_tool_shell(PID + 30, 1, "cat"),
        process(PID + 31, PID + 30, "cat"),
    ]
    leaves = _bash_call_leaves(_SessionProcesses(PID, table))
    assert [row.pid for row in leaves] == [PID + 11, PID + 20]


def test_a_session_that_the_table_leaves_out_has_no_bash_call_leaves() -> None:
    assert _bash_call_leaves(_SessionProcesses(PID, [bash_tool_shell(PID + 10, PID, "cat")])) == []
