from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from yesmerge.domain.wedge import STALL, activity_at_open, wedge_verdict
from yesmerge.models import ClaudeSession, ProcessRow

NOW = datetime(2026, 9, 22, 14, 30, tzinfo=UTC)
PID = 4242
WORKTREE = "/Users/someone/dev/worktrees/plan/T7"


def process(pid: int, parent_pid: int, command: str, *, listens: bool = False) -> ProcessRow:  # noqa: PLR0913
    return ProcessRow(
        pid=pid,
        parent_pid=parent_pid,
        started_at=NOW - timedelta(hours=3),
        command=command,
        listens=listens,
    )


def bash_tool_shell(pid: int, parent_pid: int, command: str) -> ProcessRow:
    """The shell the Bash tool runs `command` in."""
    snapshot = "source /Users/someone/.claude/shell-snapshots/snapshot-zsh-1.sh 2>/dev/null || true"
    return process(pid, parent_pid, f"/bin/zsh -c {snapshot} && eval '{command}' < /dev/null")


SERVER = f"{WORKTREE}/.venv/bin/python3 {WORKTREE}/.venv/bin/yesmerge dashboard serve --port 8044"


#: The session's process with only Claude Code's own helpers and an MCP server under it.
QUIET = [
    process(PID, 1, "claude --bg"),
    process(PID + 1, PID, "claude bg-pty-host"),
    process(PID + 2, PID, "/opt/homebrew/bin/mcp-grafana -t stdio --disable-write"),
]


def session(**overrides: object) -> ClaudeSession:
    fields: dict[str, object] = {
        "session_id": "9b443874-ddd9-459b-9675-f6397ffb5590",
        "short_id": "9b443874",
        "name": "plan/T7",
        "kind": "background",
        "pid": PID,
        "state": "working",
        "status": "busy",
        "cwd": Path(WORKTREE),
        "started_at": NOW - timedelta(hours=3),
    }
    return ClaudeSession.model_validate(fields | overrides)


def minutes_ago(minutes: float) -> datetime:
    return NOW - timedelta(minutes=minutes)


STALL_MINUTES = STALL // timedelta(minutes=1)
WAITING = {"status": "waiting", "waiting_for": "permission prompt"}
NO_PROGRESS = f"no progress for {STALL_MINUTES + 1} minutes"


@pytest.mark.parametrize(
    ("overrides", "last_progress_at", "processes", "expected"),
    [
        ({"status": "idle"}, minutes_ago(600), QUIET, None),
        (WAITING, minutes_ago(STALL_MINUTES - 1), QUIET, None),
        (WAITING, minutes_ago(STALL_MINUTES + 1), QUIET, NO_PROGRESS),
        (WAITING, None, QUIET, None),
        ({}, minutes_ago(STALL_MINUTES - 1), QUIET, None),
        ({}, minutes_ago(STALL_MINUTES + 1), QUIET, NO_PROGRESS),
        ({"status": "shell"}, minutes_ago(STALL_MINUTES + 1), QUIET, NO_PROGRESS),
        ({}, None, QUIET, None),
        ({"kind": "interactive"}, minutes_ago(600), QUIET, None),
        ({"status": None, "state": "done"}, minutes_ago(600), QUIET, None),
        ({"status": None, "state": "blocked"}, minutes_ago(600), QUIET, "no progress for 600 minutes"),
        (WAITING | {"pid": None}, minutes_ago(600), QUIET, None),
        (WAITING, minutes_ago(600), QUIET[1:], None),
    ],
    ids=[
        "idle-is-never-wedged",
        "waiting-on-a-prompt-less-than-the-stall",
        "waiting-on-a-prompt-past-the-stall",
        "waiting-on-a-prompt-without-a-timeline",
        "silent-less-than-the-stall",
        "silent-past-the-stall-with-no-job",
        "a-shell-status-is-in-a-turn",
        "no-timeline-is-no-evidence-of-silence",
        "an-interactive-session-is-never-wedged",
        "no-status-and-done-is-between-turns",
        "no-status-and-blocked-is-in-a-turn",
        "no-process",
        "an-exited-process",
    ],
)
def test_the_verdict_follows_the_worker_recovery_rule(  # noqa: PLR0913
    overrides: dict[str, object], last_progress_at: datetime | None, processes: list[ProcessRow], expected: str | None
) -> None:
    assert wedge_verdict(session(**overrides), last_progress_at, processes, NOW, project_markers=()) == expected


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ([process(PID + 3, PID, "/usr/bin/python -m pytest tests/")], None),
        ([process(PID + 3, PID, "/bin/zsh"), process(PID + 4, PID + 3, "uv run pre-commit run")], None),
        ([process(PID + 3, PID, "git -c hook.pre-commit.enabled=false fsmonitor--daemon run")], NO_PROGRESS),
        ([process(PID + 3, PID, "git -c hook.pre-commit.enabled=false commit && pre-commit run")], None),
        ([process(PID + 3, 1, f"{WORKTREE}/.venv/bin/python -m pytest tests/")], None),
        ([process(PID + 3, 1, f"{Path(WORKTREE, '.venv', 'bin', 'python')} -m pytest tests/")], None),
        ([process(PID + 3, 1, f"{WORKTREE}/.venv/bin/python3 -m scripts.dev_dashboard.server")], NO_PROGRESS),
        ([process(PID + 3, 1, f"/usr/local/bin/claude --add-dir {WORKTREE}/docs")], NO_PROGRESS),
        ([process(PID + 3, 1, f"{WORKTREE}0/.venv/bin/python -m pytest")], NO_PROGRESS),
        ([process(PID + 3, 1, "uv run pytest")], NO_PROGRESS),
        (
            [
                bash_tool_shell(PID + 3, PID, "uv run yesmerge dashboard serve --port 8044"),
                process(PID + 4, PID + 3, "uv run yesmerge dashboard serve --port 8044"),
                process(PID + 5, PID + 4, SERVER, listens=True),
            ],
            NO_PROGRESS,
        ),
        (
            [
                bash_tool_shell(PID + 3, 1, f"cd {WORKTREE} && .venv/bin/python3 -m scripts.dev_dashboard.server"),
                process(
                    PID + 4, PID + 3, f"{WORKTREE}/.venv/bin/python3 -m scripts.dev_dashboard.server", listens=True
                ),
            ],
            NO_PROGRESS,
        ),
        (
            [
                bash_tool_shell(PID + 3, PID, "uv run yesmerge dashboard serve --port 8044"),
                process(PID + 4, PID + 3, SERVER, listens=True),
                bash_tool_shell(PID + 5, PID, "uv run pytest"),
                process(PID + 6, PID + 5, "uv run pytest"),
            ],
            None,
        ),
        (
            [
                bash_tool_shell(PID + 3, PID, "uv run pytest"),
                process(PID + 4, PID + 3, "uv run pytest"),
                process(PID + 5, PID + 4, f"{WORKTREE}/.venv/bin/python3 -m pytest tests/", listens=True),
            ],
            None,
        ),
        (
            [
                process(PID + 3, PID, "uv run pytest"),
                process(PID + 4, PID + 3, f"{WORKTREE}/.venv/bin/python3 -m pytest tests/"),
                process(PID + 5, PID + 4, f"{WORKTREE}/.venv/bin/python3 -m http.server", listens=True),
            ],
            None,
        ),
    ],
    ids=[
        "a-job-under-the-process",
        "a-job-under-a-child-of-a-child",
        "a-git-hook-setting-is-no-job",
        "a-job-beside-a-git-hook-setting",
        "a-detached-job-in-the-worktree",
        "a-detached-job-in-the-worktree-by-a-path-of-this-platform",
        "a-server-in-the-worktree-is-no-job",
        "a-claude-process-in-the-worktree-is-no-job",
        "a-process-in-a-sibling-worktree-is-no-job",
        "a-job-under-another-process-is-no-job",
        "a-server-of-uv-run-in-the-bash-tool-is-no-job",
        "a-detached-server-of-the-bash-tool-in-the-worktree-is-no-job",
        "a-job-beside-a-server-is-a-job",
        "a-test-run-that-listens-is-a-job",
        "a-test-run-that-starts-a-server-is-a-job",
    ],
)
def test_a_running_job_is_progress(extra: list[ProcessRow], expected: str | None) -> None:
    assert (
        wedge_verdict(session(), minutes_ago(STALL_MINUTES + 1), [*QUIET, *extra], NOW, project_markers=()) == expected
    )


@pytest.mark.parametrize(
    ("markers", "expected"), [((), NO_PROGRESS), (("make e2e",), None)], ids=["tool-only", "project"]
)
@pytest.mark.parametrize("parent_pid", [PID, 1], ids=["under-the-process", "detached-in-the-worktree"])
def test_a_project_job_is_progress(markers: tuple[str, ...], expected: str | None, parent_pid: int) -> None:
    table = [*QUIET, process(PID + 3, parent_pid, f"make e2e -C {WORKTREE}/app")]
    assert wedge_verdict(session(), minutes_ago(STALL_MINUTES + 1), table, NOW, project_markers=markers) == expected


#: The stage-D server that a worker keeps for the human, in a background call of the Bash tool.
KEPT_SERVER = [
    bash_tool_shell(PID + 3, PID, "uv run yesmerge dashboard serve --port 8044"),
    process(PID + 4, PID + 3, "uv run yesmerge dashboard serve --port 8044"),
    process(PID + 5, PID + 4, SERVER, listens=True),
]
TEST_RUN = [process(PID + 3, PID, "/usr/bin/python -m pytest tests/")]


@pytest.mark.parametrize(
    ("overrides", "extra", "turn_end_line", "expected"),
    [
        # Without a server, a background subagent may keep the CLI's status busy.
        ({}, [], "GATE: approval #4", "working"),
        ({}, KEPT_SERVER, "GATE: approval #4", "resting"),
        ({}, [*KEPT_SERVER, *TEST_RUN], "GATE: approval #4", "working"),
        ({}, KEPT_SERVER, "GATE: waiting the test run", "working"),
        ({}, [], None, "working"),
        ({"status": "idle"}, [], None, "resting"),
        ({"kind": "interactive"}, [], "GATE: done", None),
    ],
)
def test_a_busy_session_at_a_turn_end_line_rests_at_open_unless_it_waits_or_runs_a_job(  # noqa: PLR0913 -- pytest gives each case value as its own parameter
    overrides: dict[str, object], extra: list[ProcessRow], turn_end_line: str | None, expected: str | None
) -> None:
    assert activity_at_open(session(**overrides), [*QUIET, *extra], (), turn_end_line) == expected
