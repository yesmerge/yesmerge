"""The guard on Windows: the paths of the tool's install, the matcher with the PowerShell tool, the
guard's entry in the exec form, the program word without `.exe`, and the paths of Git Bash. The suite
on macOS and Linux names the platform `windows` in each test that needs it."""

import json
from pathlib import Path

import pytest

from yesmerge.cli import guard_install
from yesmerge.domain.guard import entry as guard_entry
from yesmerge.domain.guard import guard_matcher, judge_command
from yesmerge.domain.guard import paths as guard_paths
from yesmerge.domain.guard.entry import entry_problem, guard_entry_hook
from yesmerge.domain.guard.paths import program_name, windows_form
from yesmerge.domain.guard.state import HOME, TOOL_COMMAND, settings_edit
from yesmerge.domain.guard.verdicts import GuardContext
from yesmerge.platform import Platform, tool_command, uv_tool_folder

#: The guard's entry of today, in the shell form, which an install on Windows rewrites.
SHELL_FORM_HOOK = {"type": "command", "command": f'"{TOOL_COMMAND}" hook guard', "timeout": 15}


@pytest.fixture
def on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (guard_entry, guard_paths):
        monkeypatch.setattr(module, "current_platform", lambda: "windows")


@pytest.fixture
def on_macos(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in (guard_entry, guard_paths):
        monkeypatch.setattr(module, "current_platform", lambda: "macos")


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    """The test's user settings file, which the autouse fixture `temporary_state` points at."""
    return tmp_path / "claude" / "settings.json"


def test_the_tool_is_an_exe_in_local_bin_and_uv_installs_it_below_appdata(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", "/profile/AppData/Roaming")
    assert (tool_command("windows"), uv_tool_folder("windows")) == (
        HOME / ".local/bin/yesmerge.exe",
        Path("/profile/AppData/Roaming/uv/tools/yesmerge"),
    )
    assert (tool_command("macos"), uv_tool_folder("linux")) == (
        HOME / ".local/bin/yesmerge",
        HOME / ".local/share/uv/tools/yesmerge",
    )


@pytest.mark.parametrize(("platform", "named"), [("windows", True), ("macos", False), ("linux", False), ("wsl", False)])
def test_the_matcher_names_the_powershell_tool_only_on_windows(platform: Platform, named: bool) -> None:
    assert ("PowerShell" in guard_matcher(platform).split("|")) == named


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    ("word", "name"),
    [("git.exe", "git"), ("C:/Program Files/Git/cmd/git.EXE", "git"), ("gh", "gh"), ("setup.exe.txt", "setup.exe.txt")],
)
def test_a_program_word_drops_exe_on_windows(word: str, name: str) -> None:
    assert program_name(word) == name


@pytest.mark.usefixtures("on_macos")
def test_a_program_word_keeps_exe_on_macos() -> None:
    assert program_name("/usr/local/bin/git.exe") == "git.exe"


@pytest.mark.usefixtures("on_windows")
def test_git_exe_reads_as_git_for_every_rule(guard_context: GuardContext) -> None:
    command = "git push --force origin main"
    assert judge_command(command.replace("git", "git.exe", 1), guard_context) == judge_command(command, guard_context)


@pytest.mark.usefixtures("on_windows")
@pytest.mark.parametrize(
    ("path", "named"),
    [
        ("/c/Users/me/.claude", "C:/Users/me/.claude"),
        ("/D", "D:/"),
        ("/cache/x", "/cache/x"),
        ("relative/c/x", "relative/c/x"),
    ],
)
def test_a_path_of_git_bash_names_its_windows_drive(path: str, named: str) -> None:
    assert windows_form(Path(path)) == Path(named)


@pytest.mark.usefixtures("on_macos")
def test_a_path_of_git_bash_form_stays_on_macos() -> None:
    assert windows_form(Path("/c/Users/me")) == Path("/c/Users/me")


@pytest.mark.usefixtures("on_windows")
def test_the_install_writes_the_guard_s_entry_in_the_exec_form_and_a_rerun_changes_nothing(
    settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    exec_form = {"type": "command", "command": str(TOOL_COMMAND), "args": ["hook", "guard"]}
    assert guard_entry_hook() == exec_form
    guard_install.write_entry(settings)
    written = settings.read_text(encoding="utf-8")
    guard_install.write_entry(settings)
    (entry,) = json.loads(written)["hooks"]["PreToolUse"]
    assert entry["hooks"] == [exec_form | {"timeout": 15}]
    assert (settings.read_text(encoding="utf-8"), capsys.readouterr().out.splitlines()[-1]) == (
        written,
        "the guard entry is present",
    )
    assert (entry_problem(settings), settings_edit(settings, "Write", {"content": written})) == (None, None)
    assert settings_edit(settings, "Write", {"content": "{}"}) is not None


@pytest.mark.usefixtures("on_windows")
def test_the_install_rewrites_an_entry_of_the_shell_form_into_the_exec_form(settings: Path) -> None:
    settings.parent.mkdir()
    entry = {"matcher": "Bash", "hooks": [SHELL_FORM_HOOK]}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")
    guard_install.write_entry(settings)
    (rewritten,) = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert rewritten["hooks"] == [guard_entry_hook() | {"timeout": 15}]


@pytest.mark.usefixtures("on_macos")
def test_the_install_on_macos_rewrites_an_entry_of_the_exec_form_into_the_shell_form(settings: Path) -> None:
    settings.parent.mkdir()
    exec_form = {"type": "command", "command": str(TOOL_COMMAND), "args": ["hook", "guard"], "timeout": 15}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"hooks": [exec_form]}]}}), encoding="utf-8")
    guard_install.write_entry(settings)
    (rewritten,) = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert rewritten["hooks"] == [SHELL_FORM_HOOK]
