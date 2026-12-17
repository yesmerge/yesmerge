"""`yesmerge hook message-display`, the `MessageDisplay` hook that the user settings file of Claude
Code, through `message_display_hook.sh`, and the plugin `yesmerge` run on every batch of streamed
assistant text.

The hook puts the local time on its own line above the first batch of a message, `index` 0, and
passes every later batch through untouched. A headless run, `claude -p` or an Agent SDK, gets no
time. The hook acts only through what it prints, so every test runs the program's entry point and
reads only its standard output and its exit status."""

import io
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest
from programs import shell_script_command, shell_tools_path

from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.entry import main

SCRIPT = Path(__file__).parent.parent / "plugin" / "hooks" / "message_display_hook.sh"
TIME_LINE_PATTERN = re.compile(r"^([01]\d|2[0-3]):[0-5]\d:[0-5]\d$")
FIRST_BATCH_PAYLOAD = json.dumps({"index": 0, "final": True, "delta": "ready"})
ENTRYPOINT_VARIABLE = "CLAUDE_CODE_ENTRYPOINT"


#: One run of `yesmerge hook message-display` with a hook input and the hook's arguments, as
#: `yesmerge.entry` starts it, with its exit status and its standard output.
RunHook = Callable[..., tuple[int, str]]


@pytest.fixture
def run_hook(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> RunHook:
    monkeypatch.delenv(ENTRYPOINT_VARIABLE, raising=False)

    def call(payload: str, *arguments: str) -> tuple[int, str]:
        monkeypatch.setattr(sys, "argv", ["yesmerge", "hook", "message-display", *arguments])
        # The locale encoding of Windows, which must not decode the hook input.
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(payload.encode()), encoding="cp1252"))
        status = main()
        return status, capsys.readouterr().out

    return call


class TestFirstBatch:
    @pytest.mark.parametrize(
        ("delta", "final"),
        [
            ("ready", True),
            ("## Status\nall good\n", True),
            ("```sh\necho hi\n```\n", True),
            ("line1\nline2", False),
            ("line1\n", True),
            ("Done \u2014 \u05dd ready", True),
        ],
        ids=["plain-text", "markdown-heading", "code-fence", "inner-newline", "trailing-newline", "utf-8"],
    )
    def test_a_batch_at_index_zero_gets_the_local_time_on_its_own_line_above_the_delta_kept_whole(
        self, run_hook: RunHook, delta: str, final: bool
    ) -> None:
        """The time sits on its own line rather than inline before the first character, so a
        heading, a bullet, a blockquote or a fence opener keeps column 1 and still renders as
        one. A batch that ends a line, a paragraph or a code block keeps its trailing newline."""
        status, printed = run_hook(json.dumps({"index": 0, "final": final, "delta": delta}, ensure_ascii=False))

        assert status == 0
        output = json.loads(printed)["hookSpecificOutput"]
        time_line, _, rest = output["displayContent"].partition("\n")
        assert output["hookEventName"] == "MessageDisplay"
        assert TIME_LINE_PATTERN.match(time_line) is not None
        assert rest == delta


class TestEntrypoint:
    @pytest.mark.parametrize("entrypoint", ["sdk-cli", "sdk-ts", "sdk-py"])
    def test_a_headless_run_prints_nothing(
        self, run_hook: RunHook, monkeypatch: pytest.MonkeyPatch, entrypoint: str
    ) -> None:
        """`claude -p` and the Agent SDKs print the stamped text as the reply, so a run whose
        entrypoint starts with `sdk-` must keep the original delta."""
        monkeypatch.setenv(ENTRYPOINT_VARIABLE, entrypoint)
        assert run_hook(FIRST_BATCH_PAYLOAD) == (0, "")

    @pytest.mark.parametrize("entrypoint", ["cli", "claude-vscode", "claude-desktop"])
    def test_an_interactive_session_is_stamped(
        self, run_hook: RunHook, monkeypatch: pytest.MonkeyPatch, entrypoint: str
    ) -> None:
        monkeypatch.setenv(ENTRYPOINT_VARIABLE, entrypoint)
        status, printed = run_hook(FIRST_BATCH_PAYLOAD)

        content = json.loads(printed)["hookSpecificOutput"]["displayContent"]
        assert (status, TIME_LINE_PATTERN.match(content.partition("\n")[0]) is not None) == (0, True)


def test_a_batch_above_index_zero_prints_nothing(run_hook: RunHook) -> None:
    assert run_hook(json.dumps({"index": 3, "final": False, "delta": "more text"})) == (0, "")


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        json.dumps({"final": True, "delta": "ready"}),
        json.dumps({"index": "0", "delta": "ready"}),
        json.dumps({"index": True, "delta": "ready"}),
        json.dumps({"index": 0, "final": True, "delta": None}),
        json.dumps(["index", "delta"]),
    ],
    ids=["malformed", "missing index", "index of text", "index of true", "delta of the wrong type", "a list"],
)
def test_an_unusable_input_prints_nothing_and_fails(run_hook: RunHook, payload: str) -> None:
    """A failed `MessageDisplay` hook shows the original delta, so a failure costs one time only."""
    status, printed = run_hook(payload)
    assert (status, printed) == (1, "")


OLD_ENTRY = {
    "hooks": {"MessageDisplay": [{"hooks": [{"type": "command", "command": 'sh "$HOME/x/message_display_hook.sh"'}]}]}
}
OTHER_ENTRY = {"hooks": {"MessageDisplay": [{"hooks": [{"type": "command", "command": "other-stamp"}]}]}}


def set_home(monkeypatch: pytest.MonkeyPatch, home: str) -> None:
    """Make `home` the home folder. `Path.home` reads `USERPROFILE` on Windows, not `HOME`."""
    monkeypatch.setenv("HOME", home)
    monkeypatch.setenv("USERPROFILE", home)


@pytest.mark.parametrize(
    ("settings", "stamped"),
    [(OLD_ENTRY, False), (OTHER_ENTRY, True), (None, True), ("not json", True), ({"hooks": []}, True)],
    ids=["the old entry", "another MessageDisplay hook", "no user settings file", "an unreadable file", "no event"],
)
@pytest.mark.parametrize("folder_by", [CLAUDE_CONFIG_VARIABLE, "HOME"])
def test_the_plugin_run_prints_nothing_while_the_user_settings_file_holds_the_script_s_entry(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    run_hook: RunHook, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, settings: object, stamped: bool, folder_by: str
) -> None:
    config_folder = tmp_path / ".claude"
    config_folder.mkdir()
    if settings is not None:
        text = settings if isinstance(settings, str) else json.dumps(settings)
        (config_folder / "settings.json").write_text(text, encoding="utf-8")
    if folder_by == CLAUDE_CONFIG_VARIABLE:
        monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(config_folder))
        set_home(monkeypatch, "/nonexistent")
    else:
        monkeypatch.delenv(CLAUDE_CONFIG_VARIABLE, raising=False)
        set_home(monkeypatch, str(tmp_path))

    status, printed = run_hook(FIRST_BATCH_PAYLOAD, "--plugin")

    assert (status, bool(printed)) == (0, stamped)


def test_the_script_runs_the_installed_program_with_the_hook_input(tmp_path: Path) -> None:
    """The settings files run the script, and the script hands the batch to the installed program."""
    program = tmp_path / ".local" / "bin" / "yesmerge"
    program.parent.mkdir(parents=True)
    program.write_text('#!/bin/sh\necho "$* $(cat)"\n', encoding="utf-8", newline="\n")
    program.chmod(0o755)
    run = subprocess.run(
        shell_script_command(SCRIPT),
        input="batch",
        env={"HOME": str(tmp_path), "PATH": shell_tools_path()},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (run.returncode, run.stdout) == (0, "hook message-display batch\n")


def test_the_script_fails_and_prints_nothing_without_the_installed_program(tmp_path: Path) -> None:
    run = subprocess.run(
        shell_script_command(SCRIPT),
        input=FIRST_BATCH_PAYLOAD,
        env={"HOME": str(tmp_path), "PATH": shell_tools_path()},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert (run.returncode != 0, run.stdout) == (True, "")
