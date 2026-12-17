"""The write and the removal of the guard's entry, the doctor's line about the entry, and the entry's
command, which lets the call run for every exit status of the tool other than 2, so that a missing
or crashed tool refuses no call."""

import json
import subprocess
from pathlib import Path

import pytest
from platform_marks import only_on_posix

from yesmerge.cli import guard_install, main
from yesmerge.config.claude_settings import command_line
from yesmerge.domain.guard import GUARD_MATCHER
from yesmerge.domain.guard.entry import guard_entry_command, guard_entry_hook
from yesmerge.domain.guard.state import GUARD_ENTRY_MARKER, TOOL_COMMAND, settings_edit
from yesmerge.models import YesMergeError
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

OTHER_KEYS = {
    "model": "sonnet",
    "hooks": {
        "Stop": [{"hooks": [{"type": "command", "command": "~/.claude/hooks/stop-sound.sh"}]}],
        "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "sh other.sh", "timeout": 5}]}],
    },
    "theme": "dark",
}


def install(settings: Path) -> None:
    guard_install.write_entry(settings)


@pytest.fixture
def registered() -> None:
    with open_database() as connection:
        add_project(connection, "acme/widget", Path("/src/widget"))


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    """The test's user settings file, which the autouse fixture `temporary_state` points at."""
    return tmp_path / "claude" / "settings.json"


def test_the_install_adds_one_entry_keeps_every_other_key_and_a_rerun_changes_nothing(
    settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings.parent.mkdir()
    settings.write_text(json.dumps(OTHER_KEYS), encoding="utf-8")
    install(settings)
    written = settings.read_text(encoding="utf-8")
    install(settings)
    assert settings.read_text(encoding="utf-8") == written
    assert capsys.readouterr().out.splitlines() == [
        f"added the guard entry to {settings}",
        "the guard entry is present",
    ]
    installed = json.loads(written)
    *kept, entry = installed["hooks"]["PreToolUse"]
    assert installed | {"hooks": {**installed["hooks"], "PreToolUse": kept}} == OTHER_KEYS
    assert list(installed) == list(OTHER_KEYS)
    assert entry["matcher"] == GUARD_MATCHER
    assert entry["hooks"] == [guard_entry_hook() | {"timeout": 15}]
    assert settings_edit(settings, "Write", {"content": written}) is None


@pytest.mark.parametrize(
    ("present", "command"),
    [
        ({"matcher": "Bash|Monitor|Edit|Write|MultiEdit|NotebookEdit|mcp__.*"}, f'"{TOOL_COMMAND}" hook guard'),
        ({}, f'"{TOOL_COMMAND}" hook guard'),
        (
            {"matcher": "Bash|Monitor|Edit|Write|MultiEdit|NotebookEdit"},
            f'"{TOOL_COMMAND}" hook guard; status=$?; [ "$status" -eq 0 ] || [ "$status" -eq 2 ] || status=2; exit "$status"',
        ),
    ],
    ids=["mcp-matcher", "no-matcher", "fail-closed-command"],
)
def test_the_install_rewrites_a_present_entry_and_changes_nothing_else(  # noqa: PLR0913
    settings: Path, capsys: pytest.CaptureFixture[str], present: dict[str, str], command: str
) -> None:
    hook = {"type": "command", "command": command, "timeout": 9}
    before = json.loads(json.dumps(OTHER_KEYS))
    before["hooks"]["PreToolUse"].append(present | {"hooks": [hook]})
    settings.parent.mkdir()
    settings.write_text(json.dumps(before), encoding="utf-8")
    install(settings)
    written = settings.read_text(encoding="utf-8")
    install(settings)
    assert settings.read_text(encoding="utf-8") == written
    assert capsys.readouterr().out.splitlines() == [
        f"rewrote the guard entry in {settings} to run {guard_entry_command()} on {GUARD_MATCHER}",
        "the guard entry is present",
    ]
    after = json.loads(written)
    *kept, entry = after["hooks"]["PreToolUse"]
    assert after | {"hooks": {**after["hooks"], "PreToolUse": kept}} == OTHER_KEYS
    assert entry == {"matcher": GUARD_MATCHER, "hooks": [hook | guard_entry_hook()]}


def test_the_install_rewrites_the_guard_command_of_an_entry_that_holds_another_hook_and_the_matcher(
    settings: Path,
) -> None:
    hooks = [{"type": "command", "command": "/opt/yesmerge hook guard"}, {"type": "command", "command": "sh audit.sh"}]
    settings.parent.mkdir()
    settings.write_text(
        json.dumps({"hooks": {"PreToolUse": [{"matcher": GUARD_MATCHER, "hooks": hooks}]}}), encoding="utf-8"
    )
    install(settings)
    (entry,) = json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert entry["hooks"] == [hooks[0] | guard_entry_hook(), hooks[1]]


def test_the_install_refuses_to_set_the_matcher_of_an_entry_that_holds_another_hook(settings: Path) -> None:
    hooks = [
        {"type": "command", "command": "/opt/yesmerge hook guard"},
        {"type": "command", "command": "sh audit.sh"},
    ]
    text = json.dumps({"hooks": {"PreToolUse": [{"matcher": "mcp__.*|Bash", "hooks": hooks}]}})
    settings.parent.mkdir()
    settings.write_text(text, encoding="utf-8")
    with pytest.raises(YesMergeError, match="holds the guard hook in an entry with other hooks"):
        install(settings)
    assert settings.read_text(encoding="utf-8") == text


def test_the_install_creates_a_missing_settings_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    other = tmp_path / "other" / "settings.json"
    install(other)
    (entry,) = json.loads(other.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert GUARD_ENTRY_MARKER in command_line(entry["hooks"][0])
    assert capsys.readouterr().out == f"added the guard entry to {other}\n"


@pytest.mark.parametrize(
    ("text", "refusal"),
    [("{", "is not a settings file"), ("[]", "is not a settings file"), ('{"hooks": []}', "is not a settings file")],
    ids=["not-json", "not-an-object", "hooks-not-an-object"],
)
def test_a_file_that_is_not_a_settings_file_is_refused_and_kept(settings: Path, text: str, refusal: str) -> None:
    settings.parent.mkdir()
    settings.write_text(text, encoding="utf-8")
    with pytest.raises(YesMergeError, match=refusal):
        install(settings)
    assert settings.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("content", "line"),
    [
        (None, "guard entry: missing from {settings}; `yesmerge standards install` adds it"),
        ("installed", f"guard entry: {{settings}} runs {TOOL_COMMAND}"),
        ("other", f"guard entry: {{settings}} runs a guard that is not the installed {TOOL_COMMAND}"),
        ("{", "guard entry: {settings} is not a settings file"),
    ],
    ids=["missing", "installed", "another-tool", "not-json"],
)
@pytest.mark.usefixtures("registered", "gh_signed_in")
def test_the_doctor_reports_the_guard_entry(  # noqa: PLR0913
    settings: Path, capsys: pytest.CaptureFixture[str], content: str | None, line: str
) -> None:
    if content == "installed":
        install(settings)
    elif content == "other":
        other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/yesmerge hook guard"}]}
        settings.parent.mkdir()
        settings.write_text(json.dumps({"hooks": {"PreToolUse": [other]}}), encoding="utf-8")
    elif content is not None:
        settings.parent.mkdir()
        settings.write_text(content, encoding="utf-8")
    capsys.readouterr()
    main(["doctor"])
    printed = [text for text in capsys.readouterr().out.splitlines() if text.startswith("guard entry:")]
    assert len(printed) == 1
    assert printed[0].startswith(line.format(settings=settings))


@pytest.mark.parametrize(
    ("tool", "status"),
    [
        ("exit 0", 0),
        ("echo 'REFUSED (push-to-master): no' >&2; exit 2", 2),
        ("echo Traceback >&2; exit 1", 1),
        (None, 127),
    ],
    ids=["allow", "refusal", "crash", "missing"],
)
# Windows takes the guard's entry in the exec form, with no shell, so the tool's own exit status
# reaches Claude Code there.
@only_on_posix
def test_the_entry_passes_on_the_exit_status_of_the_guard(  # noqa: PLR0913
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tool: str | None, status: int
) -> None:
    """Claude Code refuses the call only on the exit status 2, so a crash and a missing tool let the
    call run."""
    program = tmp_path / "bin" / "yesmerge"
    if tool is not None:
        program.parent.mkdir()
        program.write_text(f"#!/bin/sh\ncat > /dev/null\n{tool}\n")
        program.chmod(0o755)
    monkeypatch.setattr("yesmerge.domain.guard.entry.TOOL_COMMAND", program)
    completed = subprocess.run(
        ["sh", "-c", guard_entry_command()], input="{}", capture_output=True, text=True, check=False
    )
    assert completed.returncode == status


def test_a_settings_file_that_another_process_holds_open_fails_the_install_and_leaves_no_temporary_file(
    settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On Windows the rename over a file that another process holds open fails, and the human runs the
    install again."""
    settings.parent.mkdir()
    settings.write_text(json.dumps(OTHER_KEYS), encoding="utf-8")

    def held_open(_path: Path, _target: Path) -> Path:
        raise PermissionError(13, "the file is open in another process")

    monkeypatch.setattr(Path, "replace", held_open)
    with pytest.raises(YesMergeError, match="could not be replaced"):
        install(settings)
    assert [path.name for path in settings.parent.iterdir()] == ["settings.json"]
    assert json.loads(settings.read_text(encoding="utf-8")) == OTHER_KEYS


def test_the_removal_takes_each_guard_hook_and_keeps_every_other_hook_and_key() -> None:
    audit = {"type": "command", "command": "sh audit.sh"}
    guard_entry = {"matcher": GUARD_MATCHER, "hooks": [{"type": "command", "command": guard_entry_command()}]}
    mixed_entry = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/opt/yesmerge hook guard"}, audit]}
    settings = json.loads(json.dumps(OTHER_KEYS))
    settings["hooks"]["PreToolUse"] += [guard_entry, mixed_entry]
    assert guard_install.remove_entry(settings)
    expected = json.loads(json.dumps(OTHER_KEYS))
    expected["hooks"]["PreToolUse"].append({"matcher": "Bash", "hooks": [audit]})
    assert settings == expected
    assert not guard_install.remove_entry(settings)


def test_the_removal_of_the_only_hook_leaves_no_empty_hooks_key() -> None:
    guard_entry = {"matcher": GUARD_MATCHER, "hooks": [{"type": "command", "command": guard_entry_command()}]}
    settings: dict[str, object] = {"model": "sonnet", "hooks": {"PreToolUse": [guard_entry]}}
    assert guard_install.remove_entry(settings)
    assert settings == {"model": "sonnet"}
