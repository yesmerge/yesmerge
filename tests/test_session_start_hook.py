"""`yesmerge hook session-start`, which gives a Claude session that the human opens the agents' token
and its git settings through the file that `CLAUDE_ENV_FILE` names."""

import io
import json
import shlex
from collections.abc import Callable
from pathlib import Path

import pytest

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import main
from yesmerge.config.agents_account import AGENTS_TOKEN_VARIABLE, with_agents_git
from yesmerge.domain import session_hooks
from yesmerge.domain.session_hooks import entry_hook
from yesmerge.hooks.session_start import ENVIRONMENT_FILE_VARIABLE

#: A token with a quote and a space, which the export lines must quote for the shell.
AGENTS_TOKEN = "ghp_the agents' token"
#: The variables of a worker, which already runs with the agents' token and its git settings.
WORKER_ENVIRONMENT = with_agents_git({AGENTS_TOKEN_VARIABLE: AGENTS_TOKEN})
#: A line that the file holds before the hook runs, such as one of another hook.
EARLIER_LINE = "export OTHER=1\n"

HookLog = Callable[[], list[dict[str, str]]]


@pytest.fixture(autouse=True)
def claude_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The session's own Claude Code config folder, whose user settings file runs no hook, so the
    plugin's run never steps aside for the settings file of the machine."""
    folder = tmp_path / "claude-config"
    folder.mkdir()
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(folder))
    return folder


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


def run_session_start(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> str:
    """Run the hook on the hook input of a new session, check that it exits 0 and prints nothing to
    standard output, which Claude Code would add to the session's context, and return standard error."""
    hook_input = json.dumps({"session_id": "session-1", "hook_event_name": "SessionStart", "source": "startup"})
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(hook_input.encode()), encoding="ascii"))
    assert main(["hook", "session-start", "--plugin"]) == 0
    out, err = capsys.readouterr()
    assert out == ""
    return err


@pytest.fixture
def environment_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The session's file of exported variables, which already holds `EARLIER_LINE`."""
    path = tmp_path / "session-env" / "sessionstart-hook-0.sh"
    path.parent.mkdir()
    path.write_text(EARLIER_LINE, encoding="utf-8", newline="\n")
    monkeypatch.setenv(ENVIRONMENT_FILE_VARIABLE, str(path))
    for name in WORKER_ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)
    return path


def exported(path: Path) -> dict[str, str]:
    """Each variable that the file's export lines set, read back as the shell reads it. Every line
    ends with a bare line feed, because Git Bash keeps a carriage return in the value."""
    content = path.read_bytes().decode("utf-8")
    assert "\r" not in content
    variables: dict[str, str] = {}
    for line in content.splitlines():
        command, assignment = shlex.split(line)
        assert command == "export"
        name, _, value = assignment.partition("=")
        variables[name] = value
    return variables


@pytest.mark.parametrize(
    "session_token",
    [None, "the-humans-own-token", AGENTS_TOKEN],
    ids=["no-token", "humans-token", "agents-token-without-git-settings"],
)
def test_a_session_gets_the_agents_token_and_its_git_settings(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    environment_file: Path,
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    session_token: str | None,
) -> None:
    if session_token is not None:
        monkeypatch.setenv(AGENTS_TOKEN_VARIABLE, session_token)
    (tmp_path / "worker.env").write_text(f'{AGENTS_TOKEN_VARIABLE}="{AGENTS_TOKEN}"\n', encoding="utf-8")
    assert run_session_start(monkeypatch, capsys) == ""
    assert hook_log() == []
    assert environment_file.read_text(encoding="utf-8").startswith(EARLIER_LINE)
    assert exported(environment_file) == {"OTHER": "1"} | WORKER_ENVIRONMENT


@pytest.mark.parametrize(
    ("worker_file", "session_environment", "names_file"),
    [
        ("", {}, True),
        ("", {AGENTS_TOKEN_VARIABLE: "the-humans-own-token"}, True),
        (f'{AGENTS_TOKEN_VARIABLE}="{AGENTS_TOKEN}"\n', WORKER_ENVIRONMENT, True),
        (f'{AGENTS_TOKEN_VARIABLE}="{AGENTS_TOKEN}"\n', {}, False),
    ],
    ids=["no-agents-token", "no-agents-token-humans-token", "worker", "no-environment-file"],
)
def test_the_hook_writes_nothing_without_a_token_to_give_or_a_file_to_take_it(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    environment_file: Path,
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    worker_file: str,
    session_environment: dict[str, str],
    names_file: bool,  # noqa: FBT001 -- a parametrized case
) -> None:
    (tmp_path / "worker.env").write_text(worker_file, encoding="utf-8")
    for name, value in session_environment.items():
        monkeypatch.setenv(name, value)
    if not names_file:
        monkeypatch.delenv(ENVIRONMENT_FILE_VARIABLE)
    assert run_session_start(monkeypatch, capsys) == ""
    assert hook_log() == []
    assert environment_file.read_text(encoding="utf-8") == EARLIER_LINE


def test_a_file_that_cannot_be_written_is_logged_and_the_hook_exits_0(  # noqa: PLR0913 -- the fixtures
    tmp_path: Path, hook_log: HookLog, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "worker.env").write_text(f"{AGENTS_TOKEN_VARIABLE}=ghp_the-agents-token\n", encoding="utf-8")
    monkeypatch.setenv(ENVIRONMENT_FILE_VARIABLE, str(tmp_path / "missing-folder" / "env.sh"))
    monkeypatch.delenv(AGENTS_TOKEN_VARIABLE, raising=False)
    run_session_start(monkeypatch, capsys)
    [failure] = hook_log()
    assert failure["hook"] == "session-start"
    assert "ghp_the-agents-token" not in failure["error"]


def test_the_plugin_run_steps_aside_while_the_user_settings_file_runs_the_hook(  # noqa: PLR0913 -- the fixtures
    tmp_path: Path,
    claude_config: Path,
    environment_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A WSL2 terminal session runs the plugin's hook and the entry of the user settings file both, so
    the plugin's run leaves the file to the entry."""
    (tmp_path / "worker.env").write_text(f"{AGENTS_TOKEN_VARIABLE}=ghp_the-agents-token\n", encoding="utf-8")
    tool_command = tmp_path / "bin" / "yesmerge"
    tool_command.parent.mkdir()
    tool_command.write_text("")
    monkeypatch.setattr(session_hooks, "TOOL_COMMAND", tool_command)
    entry = {"SessionStart": [{"hooks": [entry_hook("SessionStart")]}]}
    (claude_config / "settings.json").write_text(json.dumps({"hooks": entry}))
    assert run_session_start(monkeypatch, capsys) == ""
    assert environment_file.read_text(encoding="utf-8") == EARLIER_LINE
