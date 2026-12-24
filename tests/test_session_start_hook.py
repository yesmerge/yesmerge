"""`yesmerge hook session-start`, which gives a Claude session that the human opens the GitHub App
of the owner of its repository, through the file that `CLAUDE_ENV_FILE` names."""

import io
import json
import os
import shlex
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import APP_TOKEN, git
from platform_marks import only_on_posix

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import main
from yesmerge.config.github_apps import GH_FOLDER_VARIABLE, app_variables
from yesmerge.domain import session_hooks
from yesmerge.domain.session_hooks import entry_hook
from yesmerge.hooks import session_start
from yesmerge.hooks.session_start import ENVIRONMENT_FILE_VARIABLE, UNEXPORTED_APP_LINE
from yesmerge.hooks.upgrade_steps import UpgradeNotice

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
    standard error, and return standard output, which Claude Code adds to the session's context."""
    hook_input = json.dumps({"session_id": "session-1", "hook_event_name": "SessionStart", "source": "startup"})
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(hook_input.encode()), encoding="ascii"))
    assert main(["hook", "session-start", "--plugin"]) == 0
    out, err = capsys.readouterr()
    assert err == ""
    return out


@pytest.fixture
def session_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of the session: a repository whose `origin` remote is `acme/widget` on GitHub."""
    folder = tmp_path / "widget"
    folder.mkdir()
    git(folder, "init", "--quiet")
    git(folder, "remote", "add", "origin", "git@github.com:acme/widget.git")
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture
def environment_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The session's file of exported variables, which already holds `EARLIER_LINE`. The session holds
    no variable of an App and no token variable of gh."""
    path = tmp_path / "session-env" / "sessionstart-hook-0.sh"
    path.parent.mkdir()
    path.write_text(EARLIER_LINE, encoding="utf-8", newline="\n")
    monkeypatch.setenv(ENVIRONMENT_FILE_VARIABLE, str(path))
    for name in [*app_variables(path), "GH_TOKEN", "GITHUB_TOKEN"]:
        monkeypatch.delenv(name, raising=False)
    return path


def exported(path: Path) -> tuple[dict[str, str], list[str]]:
    """Each variable that the file's export lines set, read back as the shell reads it, and each variable
    that its `unset` lines unset. Every line ends with a bare line feed, because Git Bash keeps a carriage
    return in the value."""
    content = path.read_bytes().decode("utf-8")
    assert "\r" not in content
    variables: dict[str, str] = {}
    unset: list[str] = []
    for line in content.splitlines():
        command, *arguments = shlex.split(line)
        if command == "unset":
            unset += arguments
            continue
        assert command == "export"
        name, _, value = arguments[0].partition("=")
        variables[name] = value
    return variables, unset


@pytest.mark.usefixtures("session_folder")
@pytest.mark.parametrize(
    ("session_environment", "unset"),
    [
        ({}, []),
        ({"GH_TOKEN": "the-earlier-agents-token"}, ["GH_TOKEN"]),
        ({"GIT_CONFIG_KEY_0": "url.https://github.com/.insteadOf", "GIT_CONFIG_VALUE_0": "git@github.com:"}, []),
    ],
    ids=["new-session", "session-with-a-token", "git-settings-without-the-folder"],
)
def test_a_session_gets_the_app_of_its_repositorys_owner(  # noqa: PLR0913 -- the fixtures and the case
    environment_file: Path,
    register_app: Callable[[str], Path],
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    session_environment: dict[str, str],
    unset: list[str],
) -> None:
    gh_folder = register_app("acme")
    for name, value in session_environment.items():
        monkeypatch.setenv(name, value)
    assert run_session_start(monkeypatch, capsys) == ""
    assert hook_log() == []
    assert environment_file.read_text(encoding="utf-8").startswith(EARLIER_LINE)
    assert exported(environment_file) == ({"OTHER": "1"} | app_variables(gh_folder), unset)


@pytest.fixture
def make_checkout(tmp_path: Path) -> Callable[[str], Path]:
    """A function that makes a repository with an `origin` remote below the test's folder."""

    def make(remote: str) -> Path:
        folder = tmp_path / "checkouts" / remote.replace(":", "/").rstrip("/").rsplit("/", 2)[-2]
        folder.mkdir(parents=True)
        git(folder, "init", "--quiet")
        git(folder, "remote", "add", "origin", remote)
        return folder

    return make


def app_of_a_command(environment_file: Path, folder: Path, command: str = "true") -> str:
    """The `gh` folder, the token variable and the count of git settings after `command` in a shell in
    `folder` that runs the file first, as Claude Code runs it before each Bash command."""
    script = f'. "{environment_file.as_posix()}"; {command} && echo "${{{GH_FOLDER_VARIABLE}-none}} ${{GH_TOKEN-none}} ${{GIT_CONFIG_COUNT-0}}"'
    return subprocess.run(["bash", "-c", script], cwd=folder, capture_output=True, text=True, check=True).stdout.strip()


@only_on_posix
@pytest.mark.parametrize("start", ["no-repository", "owner-without-an-app"])
def test_a_session_that_starts_outside_gets_the_app_of_the_folder_of_each_command(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    make_checkout: Callable[[str], Path],
    environment_file: Path,
    register_app: Callable[[str], Path],
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    start: str,
) -> None:
    """The session starts in a folder without an App, such as the parent folder of the checkout, and
    enters the repositories later."""
    acme, gadgets = register_app("acme"), register_app("gadgets")
    monkeypatch.setenv("GH_TOKEN", "human")
    other = make_checkout("git@github.com:other/widget.git")
    monkeypatch.chdir(tmp_path if start == "no-repository" else other)
    assert run_session_start(monkeypatch, capsys) == ""
    assert hook_log() == []
    assert environment_file.read_text(encoding="utf-8").startswith(EARLIER_LINE)
    in_acme = make_checkout("git@github.com:Acme/widget.git")
    in_gadgets = make_checkout("https://github.com/gadgets/widget")
    assert app_of_a_command(environment_file, in_acme) == f"{acme} none 4"
    assert app_of_a_command(environment_file, in_gadgets) == f"{gadgets} none 4"
    assert app_of_a_command(environment_file, tmp_path) == "none human 0"
    assert app_of_a_command(environment_file, other) == "none human 0"
    assert app_of_a_command(environment_file, tmp_path, f'cd "{in_acme}"') == f"{acme} none 4"
    assert app_of_a_command(environment_file, in_acme, f'cd "{in_gadgets}"') == f"{gadgets} none 4"
    assert app_of_a_command(environment_file, tmp_path, "! cd missing 2> /dev/null") == "none human 0"
    program = tmp_path / "bin" / "gh"
    program.parent.mkdir()
    program.write_text(f'#!/bin/sh\necho "${{{GH_FOLDER_VARIABLE}-none}}"\n')
    program.chmod(0o755)
    monkeypatch.setenv("PATH", f"{program.parent}{os.pathsep}{os.environ['PATH']}")
    for arguments, expected in (
        ("pr comment 1 --repo Acme/widget --body 'see gadgets/widget'", acme),
        ("pr comment 1 --repo=acme/widget", acme),
        ("api repos/gadgets/widget/issues/1/comments -f body=x", gadgets),
        ("pr comment https://github.com/acme/widget/pull/1", acme),
        ("pr comment 1 --repo other/widget --body 'https://github.com/acme/widget is done'", "none"),
    ):
        printed = app_of_a_command(environment_file, tmp_path, f"gh {arguments}").splitlines()
        assert printed == [str(expected), "none human 0"]


@pytest.mark.parametrize("case", ["no-app", "worker", "worker-outside"])
def test_the_hook_writes_nothing_without_an_app_to_give(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    session_folder: Path,
    environment_file: Path,
    register_app: Callable[[str], Path],
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
) -> None:
    """A worker already runs with the App of its project's owner, by the variables of its settings."""
    if case != "no-app":
        for name, value in app_variables(register_app("acme")).items():
            monkeypatch.setenv(name, value)
    if case == "worker-outside":
        monkeypatch.chdir(tmp_path)
    assert session_folder.is_dir()
    assert run_session_start(monkeypatch, capsys) == ""
    assert hook_log() == []
    assert environment_file.read_text(encoding="utf-8") == EARLIER_LINE


@pytest.mark.usefixtures("session_folder", "environment_file")
@pytest.mark.parametrize("start", ["inside", "outside"])
@pytest.mark.parametrize("file_case", ["not-named", "not-writable"])
def test_a_session_that_the_hook_cannot_give_the_app_reads_why_in_its_context(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    register_app: Callable[[str], Path],
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    file_case: str,
    start: str,
) -> None:
    register_app("acme")
    if start == "outside":
        monkeypatch.chdir(tmp_path)
    if file_case == "not-named":
        monkeypatch.delenv(ENVIRONMENT_FILE_VARIABLE)
    else:
        monkeypatch.setenv(ENVIRONMENT_FILE_VARIABLE, str(tmp_path / "missing-folder" / "env.sh"))
    assert json.loads(run_session_start(monkeypatch, capsys)) == {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": UNEXPORTED_APP_LINE.format(owner="acme"),
        }
    }
    errors = [failure["error"].splitlines()[-1].split(":")[0] for failure in hook_log()]
    assert errors == ([] if file_case == "not-named" else ["FileNotFoundError"])
    assert APP_TOKEN not in json.dumps(hook_log())


@pytest.mark.usefixtures("session_folder")
def test_a_failed_renewal_is_logged_after_the_session_got_the_app(  # noqa: PLR0913 -- the fixtures
    environment_file: Path,
    register_app: Callable[[str], Path],
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The session then uses the last token while it lives, and never writes as the human."""
    gh_folder = register_app("acme")
    expired = time.time() - 2 * 3600
    os.utime(gh_folder / "hosts.yml", (expired, expired))
    (gh_folder.parent / "1.pem").unlink()
    assert run_session_start(monkeypatch, capsys) == ""
    assert exported(environment_file)[0][GH_FOLDER_VARIABLE] == str(gh_folder)
    [failure] = hook_log()
    assert failure["hook"] == "session-start"
    assert "the GitHub App of acme got no token" in failure["error"]


@pytest.mark.usefixtures("session_folder")
def test_the_plugin_run_steps_aside_while_the_user_settings_file_runs_the_hook(  # noqa: PLR0913 -- the fixtures
    tmp_path: Path,
    claude_config: Path,
    environment_file: Path,
    register_app: Callable[[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A WSL2 terminal session runs the plugin's hook and the entry of the user settings file both, so
    the plugin's run leaves the file to the entry."""
    register_app("acme")
    tool_command = tmp_path / "bin" / "yesmerge"
    tool_command.parent.mkdir()
    tool_command.write_text("")
    monkeypatch.setattr(session_hooks, "TOOL_COMMAND", tool_command)
    entry = {"SessionStart": [{"hooks": [entry_hook("SessionStart")]}]}
    (claude_config / "settings.json").write_text(json.dumps({"hooks": entry}))
    assert run_session_start(monkeypatch, capsys) == ""
    assert environment_file.read_text(encoding="utf-8") == EARLIER_LINE


@pytest.mark.usefixtures("session_folder")
def test_the_line_of_the_upgrade_steps_and_the_app_s_line_share_the_one_printed_object(
    register_app: Callable[[str], Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude Code reads one JSON object of a hook's output. Only the line of the upgrade steps is for
    the human too."""
    register_app("acme")
    monkeypatch.delenv(ENVIRONMENT_FILE_VARIABLE, raising=False)

    def notice(*, plugin: bool) -> UpgradeNotice:
        return UpgradeNotice(human=f"the line of plugin={plugin}", agent=f"the text of plugin={plugin}")

    monkeypatch.setattr(session_start, "upgrade_steps", notice)
    unexported = UNEXPORTED_APP_LINE.format(owner="acme")
    assert json.loads(run_session_start(monkeypatch, capsys)) == {
        "systemMessage": "the line of plugin=True",
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": f"the text of plugin=True\n{unexported}",
        },
    }


@pytest.mark.usefixtures("session_folder")
def test_a_session_without_the_app_reads_why_also_when_the_renewal_fails(  # noqa: PLR0913 -- the fixtures
    register_app: Callable[[str], Path],
    hook_log: HookLog,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gh_folder = register_app("acme")
    monkeypatch.delenv(ENVIRONMENT_FILE_VARIABLE, raising=False)
    expired = time.time() - 2 * 3600
    os.utime(gh_folder / "hosts.yml", (expired, expired))
    (gh_folder.parent / "1.pem").unlink()
    printed = json.loads(run_session_start(monkeypatch, capsys))
    assert printed["hookSpecificOutput"]["additionalContext"] == UNEXPORTED_APP_LINE.format(owner="acme")
    [failure] = hook_log()
    assert "the GitHub App of acme got no token" in failure["error"]
