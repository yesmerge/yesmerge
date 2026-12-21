"""`yesmerge config worker-token`: the token that the output of `claude setup-token` holds, the
worker environment file that the command writes, the hidden prompt when the output holds no token, and
the refusals that leave the file as it was. A shell script stands in for `claude`."""

import os
import stat
from pathlib import Path

import pytest
from platform_marks import only_on_posix

from yesmerge.cli import main, worker_token
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.cli.worker_token import text_with_token, token_of_output
from yesmerge.origins import claude_setup_token
from yesmerge.platform import Platform

TOKEN = "sk-ant-oat01-Ab_9-xY"
OLD_TEXT = "# the workers\nexport CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-old\nOTHER=1\n"
NEW_TEXT = f"# the workers\nOTHER=1\nCLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n"
#: The output of `claude setup-token`, with its colors, as a script of the test prints it.
SETUP_TOKEN_OUTPUT = (
    f"\\033[32mYour OAuth token (valid for 1 year):\\033[39m\\n\\n{TOKEN}\\n\\nStore this token securely.\\n"
)


@pytest.mark.parametrize(
    ("output", "token"),
    [
        (f"\x1b[32mYour OAuth token (valid for 1 year):\x1b[39m\r\n\r\n\x1b[1m{TOKEN}\x1b[22m\r\n", TOKEN),
        (f"{TOKEN}\x1b[2KStore this token securely", TOKEN),
        (f"sk-ant-oat01-first\r\n\x1b[1A\x1b[2K{TOKEN}\r\n", TOKEN),
        ("Use this token by setting: export CLAUDE_CODE_OAUTH_TOKEN=<token>", None),
        ("", None),
    ],
)
def test_the_token_of_the_output_is_the_last_one_without_the_terminal_sequences(output: str, token: str | None) -> None:
    assert token_of_output(output) == token


@pytest.mark.parametrize(
    ("text", "written"),
    [
        ("", f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n"),
        ("OTHER=1", f"OTHER=1\nCLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n"),
        (OLD_TEXT, NEW_TEXT),
        (
            "CLAUDE_CODE_OAUTH_TOKEN=a\nCLAUDE_CODE_OAUTH_TOKEN_FILE=b\n",
            f"CLAUDE_CODE_OAUTH_TOKEN_FILE=b\nCLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n",
        ),
    ],
)
def test_the_file_keeps_every_other_line_and_ends_with_the_one_token_line(text: str, written: str) -> None:
    assert text_with_token(text, TOKEN) == written


@pytest.fixture
def worker_file(tmp_path: Path) -> Path:
    """The worker environment file of the machine config, with an old token and another line."""
    path = tmp_path / "folder" / "worker.env"
    (tmp_path / "config.toml").write_text(f"[usage]\nworker_environment_file = '{path}'\n", encoding="utf-8")
    path.parent.mkdir()
    path.write_text(OLD_TEXT, encoding="utf-8")
    return path


@pytest.fixture
def in_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The standard input and the standard output count as a terminal."""

    def is_a_terminal(descriptor: int) -> bool:
        return descriptor in {worker_token.STANDARD_INPUT, worker_token.STANDARD_OUTPUT}

    monkeypatch.setattr(os, "isatty", is_a_terminal)


def no_terminal(_descriptor: int) -> bool:
    return False


def fake_claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Path:
    """Put a shell script with the lines `script` on the path of `claude` for the command, and return
    the script."""
    program = tmp_path / "claude"
    program.write_text(f'#!/bin/sh\ntest "$1" = setup-token || exit 9\n{script}\n', encoding="utf-8")
    program.chmod(0o755)

    def found(_name: str) -> str:
        return str(program)

    monkeypatch.setattr(worker_token, "program_on_path", found)
    return program


def typed_into_the_prompt(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    """Let the hidden prompt of the command read `text`."""

    def typed(_prompt: str) -> str:
        return text

    monkeypatch.setattr(worker_token, "getpass", typed)


@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_the_command_writes_the_token_that_setup_token_prints_into_a_private_file(
    tmp_path: Path, worker_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The script fails unless its terminal is wider than the token, so that no line break splits it."""
    fake_claude(
        tmp_path, monkeypatch, f'test "$(stty size | cut -d " " -f 2)" -gt 200 || exit 8\nprintf "{SETUP_TOKEN_OUTPUT}"'
    )
    worker_file.chmod(0o644)

    assert main(["config", "worker-token"]) == 0

    assert worker_file.read_text(encoding="utf-8") == NEW_TEXT
    assert stat.S_IMODE(worker_file.stat().st_mode) == 0o600


@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_a_line_that_the_human_saves_during_the_sign_in_stays_in_the_file(
    tmp_path: Path, worker_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The script stands in for an editor that saves a line into the file while the sign-in waits."""
    fake_claude(tmp_path, monkeypatch, f'printf "SAVED=2\\n" >> "{worker_file}"\nprintf "{SETUP_TOKEN_OUTPUT}"')

    assert main(["config", "worker-token"]) == 0

    assert (
        worker_file.read_text(encoding="utf-8") == f"# the workers\nOTHER=1\nSAVED=2\nCLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n"
    )


@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_an_output_without_a_token_asks_for_the_token_in_a_hidden_prompt(
    tmp_path: Path, worker_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_claude(tmp_path, monkeypatch, 'printf "Your OAuth token:\\n"')
    typed_into_the_prompt(monkeypatch, f" {TOKEN}\n")

    assert main(["config", "worker-token"]) == 0

    assert worker_file.read_text(encoding="utf-8") == NEW_TEXT


@pytest.mark.parametrize(
    ("script", "typed", "message"),
    [
        ("exit 3", TOKEN, "`claude setup-token` exited 3"),
        ('printf "no token\\n"', "my password", "the text is no token of `claude setup-token`"),
    ],
)
@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_a_failed_run_or_a_typed_text_that_is_no_token_leaves_the_file_as_it_was(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    tmp_path: Path,
    worker_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    script: str,
    typed: str,
    message: str,
) -> None:
    fake_claude(tmp_path, monkeypatch, script)
    typed_into_the_prompt(monkeypatch, typed)

    assert main(["config", "worker-token"]) == 1

    assert message in capsys.readouterr().err
    assert worker_file.read_text(encoding="utf-8") == OLD_TEXT


@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_a_file_that_cannot_be_read_refuses_before_setup_token_runs(  # noqa: PLR0913 -- pytest passes each fixture as a parameter of its own
    tmp_path: Path, worker_file: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The script writes a marker file, which shows that `claude setup-token` ran."""
    marker = tmp_path / "setup-token-ran"
    fake_claude(tmp_path, monkeypatch, f'touch "{marker}"\nprintf "{SETUP_TOKEN_OUTPUT}"')
    worker_file.write_bytes(b"OTHER=\xc3\x28\n")

    assert main(["config", "worker-token"]) == 1

    assert "is neither UTF-8 nor UTF-16" in capsys.readouterr().err
    assert not marker.exists()


@pytest.mark.parametrize("in_session", [True, False])
def test_the_command_refuses_inside_a_session_or_without_a_terminal(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own
    tmp_path: Path,
    worker_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    request: pytest.FixtureRequest,
    in_session: bool,
) -> None:
    """Inside a session, the terminal checks pass, so that only the session marker refuses."""
    fake_claude(tmp_path, monkeypatch, f'printf "{TOKEN}\\n"')
    if in_session:
        monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")
        request.getfixturevalue("in_a_terminal")
    else:
        monkeypatch.setattr(os, "isatty", no_terminal)

    assert main(["config", "worker-token"]) == 1

    assert "in a terminal of your own, outside Claude Code" in capsys.readouterr().err
    assert worker_file.read_text(encoding="utf-8") == OLD_TEXT


@only_on_posix
def test_on_windows_the_run_writes_straight_to_the_terminal_and_gives_no_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows has no pseudo-terminal, so the caller gets the exit status alone and asks for the token."""
    program = fake_claude(tmp_path, monkeypatch, f'printf "{TOKEN}\\n"\nexit 3')

    def on_windows() -> Platform:
        return "windows"

    monkeypatch.setattr(claude_setup_token, "current_platform", on_windows)

    assert claude_setup_token.setup_token_run(str(program)) == (3, "")


@only_on_posix
@pytest.mark.usefixtures("in_a_terminal")
def test_the_command_writes_a_missing_file_in_a_missing_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "new" / "worker.env"
    (tmp_path / "config.toml").write_text(f"[usage]\nworker_environment_file = '{path}'\n", encoding="utf-8")
    fake_claude(tmp_path, monkeypatch, f'printf "{SETUP_TOKEN_OUTPUT}"')

    assert main(["config", "worker-token"]) == 0

    assert path.read_text(encoding="utf-8") == f"CLAUDE_CODE_OAUTH_TOKEN={TOKEN}\n"
