"""The lease steps of the hooks, `yesmerge hook stop` and `yesmerge hook session-end`, fed the hook
input that Claude Code 2.1.282 wrote, recorded in `hook_samples` with its paths trimmed. The gate
checks of `yesmerge hook stop` are off here, and `test_stop_hook.py` tests them."""

import io
import json
import sqlite3
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import pytest

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import main
from yesmerge.domain import session_hooks
from yesmerge.domain.session_hooks import SessionHookEvent, entry_hook
from yesmerge.hooks.stop import MODE_VARIABLE
from yesmerge.models.work import Claim, Intake
from yesmerge.store.work import claim

HOOK_SAMPLES = Path(__file__).parent / "hook_samples"
#: The session id of the recorded hook input.
SESSION = "3166686d-51fc-4ed0-bc1b-77917ee7983c"
OTHER_SESSION = "session-2"
#: The start of the error of a new folder where a file of the same name stands.
FOLDER_EXISTS_ERROR = "[WinError 183]" if sys.platform == "win32" else "[Errno 17] File exists"
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")


def hook_input(sample: str, **fields: object) -> str:
    """The recorded hook input of `sample`, with `fields` replacing the recorded values."""
    return json.dumps(json.loads((HOOK_SAMPLES / f"{sample}.json").read_text()) | fields, ensure_ascii=False)


def open_lease(connection: sqlite3.Connection, session_id: str, branch: str) -> None:
    request = Claim(
        project_id=1, branch=branch, session_id=session_id, acquired_by="human", at=datetime.now(UTC), intake=INTAKE
    )
    claim(connection, request)


def end_reasons(connection: sqlite3.Connection) -> dict[str, str | None]:
    """The end reason of each session's lease, None while it is open."""
    return dict(connection.execute("SELECT session_id, end_reason FROM leases ORDER BY id").fetchall())


RunHook = Callable[[str, str], str]
HookLog = Callable[[], list[dict[str, str]]]


@pytest.fixture
def run_hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> RunHook:
    """Run `yesmerge hook <arguments>` on `stdin` with the gate checks off, check that it exits 0 and
    prints nothing to standard output, which Claude Code would read as the hook's answer, and return
    its standard error."""

    def run(arguments: str, stdin: str) -> str:
        monkeypatch.setenv(MODE_VARIABLE, "off")
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(stdin.encode()), encoding="ascii"))
        assert main(["hook", *arguments.split()]) == 0
        out, err = capsys.readouterr()
        assert out == ""
        return err

    return run


@pytest.fixture
def hook_log(temporary_state: Path) -> HookLog:
    """Every line of every hook log, in the `logs` folder beside the test's database."""

    def lines() -> list[dict[str, str]]:
        return [
            json.loads(line)
            for path in sorted((temporary_state.parent / "logs").glob("hooks-*.jsonl"))
            for line in path.read_text().splitlines()
        ]

    return lines


@pytest.fixture
def leases(connection: sqlite3.Connection) -> sqlite3.Connection:
    """The recorded session holds `feature`, and another session holds `other`."""
    open_lease(connection, SESSION, "feature")
    open_lease(connection, OTHER_SESSION, "other")
    return connection


@pytest.mark.parametrize(
    ("message", "end_reason"),
    [
        ("Recorded for the T11 check.\nGATE: done", "gate-done"),
        ("All merged.\n\n  GATE: done  \n\n", "gate-done"),
        ("הפסק הדין נוסף לאתר.\nGATE: done", "gate-done"),
        ("Round 2 applied.\n\nGATE: approval #1", None),
        ("GATE: done\nOne more thing: the sweep still runs.", None),
        ("", None),
    ],
    ids=["recorded", "blank-lines-around", "hebrew", "another-gate", "done-not-last", "empty"],
)
def test_the_stop_hook_ends_the_lease_only_when_the_last_line_is_gate_done(  # noqa: PLR0913
    run_hook: RunHook, hook_log: HookLog, leases: sqlite3.Connection, message: str, end_reason: str | None
) -> None:
    assert run_hook("stop", hook_input("stop", last_assistant_message=message)) == ""
    assert end_reasons(leases) == {SESSION: end_reason, OTHER_SESSION: None}
    assert hook_log() == []


def test_the_session_end_hook_ends_the_lease(run_hook: RunHook, hook_log: HookLog, leases: sqlite3.Connection) -> None:
    assert run_hook("session-end", hook_input("session_end")) == ""
    assert end_reasons(leases) == {SESSION: "session-end", OTHER_SESSION: None}
    assert hook_log() == []


@pytest.mark.parametrize(("action", "sample"), [("stop", "stop"), ("session-end", "session_end")])
def test_a_session_without_an_open_lease_changes_nothing(  # noqa: PLR0913
    run_hook: RunHook, hook_log: HookLog, connection: sqlite3.Connection, action: str, sample: str
) -> None:
    open_lease(connection, OTHER_SESSION, "other")
    assert run_hook(action, hook_input(sample)) == ""
    assert end_reasons(connection) == {OTHER_SESSION: None}
    assert hook_log() == []


def test_a_turn_without_gate_done_leaves_the_database_unopened(run_hook: RunHook, temporary_state: Path) -> None:
    """The Stop hook runs at the end of every turn of every session."""
    run_hook("stop", hook_input("stop", last_assistant_message="GATE: waiting review"))
    assert not temporary_state.parent.exists()


@pytest.mark.parametrize(
    ("stdin", "error"),
    [
        ("not json", "Invalid JSON"),
        ("[]", "Input should be an object"),
        ("", "Invalid JSON: EOF while parsing a value"),
        ('{"reason": "other"}', "session_id\n  Field required"),
    ],
    ids=["not-json", "not-an-object", "empty", "no-session"],
)
def test_a_malformed_session_end_input_is_logged_and_the_hook_exits_0(  # noqa: PLR0913
    run_hook: RunHook, hook_log: HookLog, stdin: str, error: str
) -> None:
    """`test_stop_hook.py` tests a malformed Stop hook input, which the stop log records."""
    before = datetime.now(UTC)
    assert run_hook("session-end", stdin) == ""
    [line] = hook_log()
    assert line["hook"] == "session-end"
    assert line["error"].startswith("Traceback (most recent call last):")
    assert error in line["error"]
    assert before <= datetime.fromisoformat(line["at"]) <= datetime.now(UTC)


def test_a_database_the_hook_cannot_open_is_logged(
    run_hook: RunHook, hook_log: HookLog, leases: sqlite3.Connection
) -> None:
    leases.execute("PRAGMA user_version = 99")
    run_hook("session-end", hook_input("session_end"))
    [line] = hook_log()
    assert "the database is newer than this YesMerge; update the tool" in line["error"]


def test_a_log_that_cannot_be_written_goes_to_standard_error(run_hook: RunHook, temporary_state: Path) -> None:
    temporary_state.parent.mkdir()
    (temporary_state.parent / "logs").write_text("a file where the log folder belongs\n", encoding="utf-8")
    before = datetime.now(UTC)
    [line, message] = run_hook("session-end", "not json").splitlines()
    failure = json.loads(line)
    assert before <= datetime.fromisoformat(failure["at"]) <= datetime.now(UTC)
    assert failure["hook"] == "session-end"
    assert "Invalid JSON" in failure["error"]
    assert message.startswith(f"the hook log could not be written: {FOLDER_EXISTS_ERROR}")


class StepAside(NamedTuple):
    """A case of the plugin's run of a lease hook beside the user settings file."""

    #: Whether the run is the plugin's, with `--plugin`.
    plugin: bool
    #: Whether the user settings file holds the event's entry.
    entry: bool
    #: Whether the installed tool that the entry runs exists.
    tool: bool
    #: Whether the run ends the lease.
    ends_lease: bool


#: The hook input sample and the event of each lease hook, and the end reason of its lease.
LEASE_HOOKS: dict[str, tuple[str, SessionHookEvent, str]] = {
    "stop": ("stop", "Stop", "gate-done"),
    "session-end": ("session_end", "SessionEnd", "session-end"),
}


@pytest.mark.parametrize("action", LEASE_HOOKS)
@pytest.mark.parametrize(
    "case",
    [
        StepAside(plugin=True, entry=True, tool=True, ends_lease=False),
        StepAside(plugin=True, entry=True, tool=False, ends_lease=True),
        StepAside(plugin=True, entry=False, tool=True, ends_lease=True),
        StepAside(plugin=False, entry=True, tool=True, ends_lease=True),
    ],
    ids=["plugin-steps-aside", "tool-missing", "no-entry", "entry-run"],
)
def test_the_plugin_run_steps_aside_while_the_user_settings_file_runs_the_hook(  # noqa: PLR0913 -- the fixtures and the cases
    run_hook: RunHook,
    leases: sqlite3.Connection,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    case: StepAside,
) -> None:
    """A session of a project with the plugin runs both the plugin's hook and the entry of the user
    settings file that `yesmerge standards install` writes. The plugin's run ends no lease while the entry
    runs the installed tool."""
    sample, event, end_reason = LEASE_HOOKS[action]
    config_folder = tmp_path / "claude-config"
    config_folder.mkdir()
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(config_folder))
    tool_command = tmp_path / "bin" / "yesmerge"
    if case.tool:
        tool_command.parent.mkdir()
        tool_command.write_text("")
    monkeypatch.setattr(session_hooks, "TOOL_COMMAND", tool_command)
    hooks = {event: [{"hooks": [entry_hook(event)]}]} if case.entry else {}
    (config_folder / "settings.json").write_text(json.dumps({"hooks": hooks}))
    run_hook(f"{action} --plugin" if case.plugin else action, hook_input(sample, last_assistant_message="GATE: done"))
    assert end_reasons(leases)[SESSION] == (end_reason if case.ends_lease else None)


@pytest.mark.parametrize("action", LEASE_HOOKS)
def test_the_plugin_run_judges_when_the_user_settings_file_is_not_json(  # noqa: PLR0913 -- the fixtures and the case
    run_hook: RunHook, leases: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """A user settings file that cannot be read runs no hook, so the plugin's run must not step aside."""
    sample, _event, end_reason = LEASE_HOOKS[action]
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(tmp_path))
    (tmp_path / "settings.json").write_text("not json")
    tool_command = tmp_path / "yesmerge"
    tool_command.write_text("")
    monkeypatch.setattr(session_hooks, "TOOL_COMMAND", tool_command)
    run_hook(f"{action} --plugin", hook_input(sample, last_assistant_message="GATE: done"))
    assert end_reasons(leases)[SESSION] == end_reason
