"""The start check of an agent CLI before an agent run: the removal of each unapproved quarantine flag
from the program files of the CLI, and the version call of the program that the run starts, found on
the PATH of the run's environment."""

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from platform_marks import SIGKILL_EXIT_STATUS, only_on_macos
from programs import SLEEPER, write_program
from runner_error_lines import runner_errors

from yesmerge.models import YesMergeError
from yesmerge.origins import agent_clis, quarantine
from yesmerge.origins.agent_clis import FailedStart, clear_quarantine, failed_start, on_the_path
from yesmerge.origins.child_processes import KILLED_EXIT_STATUS
from yesmerge.store.logs import log_folder
from yesmerge.store.quarantine_flags import QUARANTINE_FLAGS_LOG

#: The time limit of the version call in the test of a program that hangs at its start. The other
#: tests keep `START_CHECK_SECONDS`, because the first start of a new script can take macOS over a second.
SHORT_LIMIT_SECONDS = 0.5


#: The exit status of a version call that the start check killed at its time limit: SIGKILL on POSIX,
#: and the status with which YesMerge ends a Job object on Windows.
KILLED_STATUS = KILLED_EXIT_STATUS if sys.platform == "win32" else SIGKILL_EXIT_STATUS


def program_on_the_path(folder: Path, source: str) -> dict[str, str]:
    """A program `cli` in `folder` that runs the Python `source`, and an environment whose PATH holds
    `folder` alone."""
    write_program(folder, "cli", source)
    return {"PATH": str(folder)}


@pytest.mark.parametrize(
    ("source", "limit", "expected"),
    [
        ("print('cli 1.2.3')", agent_clis.START_CHECK_SECONDS, None),
        (
            "import sys; print('not signed in', file=sys.stderr); sys.exit(3)",
            agent_clis.START_CHECK_SECONDS,
            FailedStart(exit_status=3, message="`cli --version` exited 3", output="`cli --version`\n\nnot signed in"),
        ),
        (
            SLEEPER,
            SHORT_LIMIT_SECONDS,
            FailedStart(
                exit_status=KILLED_STATUS,
                message=f"`cli --version` did not finish within {SHORT_LIMIT_SECONDS} s",
                output="",
            ),
        ),
    ],
    ids=["starts", "exits-non-zero", "hangs-at-its-start"],
)
def test_the_start_check_runs_the_version_call_of_the_program_on_the_path_of_the_run(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, limit: float, expected: FailedStart | None
) -> None:
    monkeypatch.setattr(agent_clis, "START_CHECK_SECONDS", limit)
    environment = program_on_the_path(tmp_path, source)
    assert failed_start("cli", tmp_path, environment) == expected


@pytest.mark.parametrize(("program", "found"), [("cli", True), ("agy", False)], ids=["on-the-path", "missing"])
def test_on_the_path_reads_the_path_of_the_environment(tmp_path: Path, program: str, found: bool) -> None:
    """The test calls the real `on_the_path`, because the module imports the function by name before
    the autouse fixture `started_agent_clis` replaces `agent_clis.on_the_path`."""
    environment = program_on_the_path(tmp_path, "")
    assert on_the_path(program, environment) is found


def test_a_program_that_is_not_on_the_path_of_the_run_fails_the_start_check(tmp_path: Path) -> None:
    failed = failed_start("cli", tmp_path, {"PATH": str(tmp_path)})
    assert failed is not None
    assert failed.exit_status == 127
    assert failed.message.startswith("`cli --version` could not start:")


# The quarantine flags, `xattr` and the Mach-O programs exist only on macOS, so each test of a flag
# takes the mark `only_on_macos`.

#: The quarantine flag of a file that the human approved, and of a file that the human never approved,
#: in the form that macOS wrote on 2026-11-16.
APPROVED_FLAG = "03c1;6af7f724;;44995B3B-19DD-4778-875F-1610686332D8"
UNAPPROVED_FLAG = "0381;6af7f724;;44995B3B-19DD-4778-875F-1610686332D8"
#: A Mach-O program that is signed by Apple and by no vendor's team.
APPLE_PROGRAM = Path("/bin/ls")
CODEX_TEAM = "2DC432GLL2"


def flag(file: Path, value: str) -> None:
    subprocess.run(("xattr", "-w", quarantine.QUARANTINE_FLAG, value, str(file)), check=True)


def flag_of(file: Path) -> str | None:
    read = subprocess.run(("xattr", "-p", quarantine.QUARANTINE_FLAG, str(file)), capture_output=True, text=True)
    return read.stdout.strip() if read.returncode == 0 else None


def a_program(file: Path) -> Path:
    file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(APPLE_PROGRAM, file)
    return file


def signed_by_every_team(_file: Path, _team_id: str) -> bool:
    return True


def quarantine_lines() -> list[tuple[str, str, str]]:
    """The program, the file and the level of each line of the log of quarantine flags, oldest first."""
    paths = sorted(log_folder().glob(f"{QUARANTINE_FLAGS_LOG}-*.jsonl"))
    lines = [json.loads(text) for path in paths for text in path.read_text().splitlines()]
    return [(line["program"], line["file"], line["level"]) for line in lines]


@dataclass(frozen=True)
class CodexInstall:
    """A Codex install in the layout of its package: the folder on the PATH, and the program files."""

    path: dict[str, str]
    codex: Path
    rg: Path
    resources: Path


@pytest.fixture
def codex_install(tmp_path: Path) -> CodexInstall:
    """A Codex install whose `bin/codex` the human approved, whose helper `rg` the human never
    approved, and whose unapproved JSON file has the executable bit, as on 2026-11-16."""
    root = tmp_path / "Caskroom" / "codex" / "0.169.0"
    codex = a_program(root / "bin" / "codex")
    rg = a_program(root / "codex-path" / "rg")
    resources = root / "codex-resources" / "runtime.json"
    resources.parent.mkdir(parents=True)
    resources.write_text("{}")
    resources.chmod(0o755)
    on_the_path = tmp_path / "bin"
    on_the_path.mkdir()
    (on_the_path / "codex").symlink_to(codex)
    flag(codex, APPROVED_FLAG)
    flag(rg, UNAPPROVED_FLAG)
    flag(resources, UNAPPROVED_FLAG)
    return CodexInstall(path={"PATH": str(on_the_path)}, codex=codex, rg=rg, resources=resources)


@only_on_macos
@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, False), (APPROVED_FLAG, False), (UNAPPROVED_FLAG, True)],
    ids=["none", "03c1", "0381"],
)
def test_a_file_is_unapproved_when_its_quarantine_flag_lacks_the_approval_bit(
    tmp_path: Path, value: str | None, expected: bool
) -> None:
    file = a_program(tmp_path / "program")
    if value is not None:
        flag(file, value)
    assert quarantine.unapproved(file) is expected


@only_on_macos
def test_a_quarantine_flag_that_this_yesmerge_cannot_read_raises(tmp_path: Path) -> None:
    file = a_program(tmp_path / "program")
    flag(file, "not-hexadecimal;6af7f724")
    with pytest.raises(YesMergeError, match="cannot read"):
        quarantine.unapproved(file)


@only_on_macos
def test_a_flag_that_xattr_may_not_read_raises_and_never_reads_as_no_flag(tmp_path: Path) -> None:
    file = a_program(tmp_path / "program")
    flag(file, UNAPPROVED_FLAG)
    file.chmod(0o000)
    with pytest.raises(YesMergeError, match="Permission denied"):
        quarantine.unapproved(file)


@only_on_macos
def test_a_folder_that_cannot_be_read_raises_and_hides_no_program_file(tmp_path: Path) -> None:
    hidden = tmp_path / "codex-path"
    a_program(hidden / "rg")
    hidden.chmod(0o000)
    try:
        with pytest.raises(PermissionError):
            quarantine.program_files(tmp_path)
    finally:
        hidden.chmod(0o755)


@only_on_macos
def test_the_program_files_of_a_folder_are_its_mach_o_files_with_the_executable_bit(tmp_path: Path) -> None:
    program = a_program(tmp_path / "bin" / "codex")
    library = a_program(tmp_path / "lib" / "libz.dylib")
    not_executable = a_program(tmp_path / "lib" / "data.bin")
    not_executable.chmod(0o644)
    script = tmp_path / "bin" / "start.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    (tmp_path / "bin" / "link").symlink_to(program)
    assert quarantine.program_files(tmp_path) == [program, library]


@only_on_macos
def test_a_program_signed_by_apple_fails_the_signature_check_for_a_vendor_team(tmp_path: Path) -> None:
    assert not quarantine.signed_by(a_program(tmp_path / "program"), CODEX_TEAM)


@only_on_macos
def test_the_start_check_removes_the_unapproved_flag_of_each_program_file_that_the_vendor_signed(
    codex_install: CodexInstall, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only `rg` is a program file with an unapproved flag. The JSON file keeps its flag, because it is no program."""
    checked: list[tuple[Path, str]] = []

    def signed_by(file: Path, team_id: str) -> bool:
        checked.append((file, team_id))
        return True

    monkeypatch.setattr(quarantine, "signed_by", signed_by)
    clear_quarantine("codex", codex_install.path)
    assert checked == [(codex_install.rg, CODEX_TEAM)]
    assert flag_of(codex_install.rg) is None
    assert flag_of(codex_install.codex) == APPROVED_FLAG
    assert flag_of(codex_install.resources) == UNAPPROVED_FLAG
    assert quarantine_lines() == [("codex", str(codex_install.rg), "WARNING")]
    assert runner_errors() == []


@only_on_macos
def test_a_program_file_that_fails_its_signature_check_keeps_its_flag_and_logs_at_critical(
    codex_install: CodexInstall,
) -> None:
    """The copy of an Apple program in the place of `rg` carries no signature of OpenAI's team."""
    clear_quarantine("codex", codex_install.path)
    assert flag_of(codex_install.rg) == UNAPPROVED_FLAG
    assert quarantine_lines() == [("codex", str(codex_install.rg), "CRITICAL")]
    assert runner_errors() == []


@only_on_macos
def test_the_start_check_of_a_cli_whose_install_is_its_one_file_reads_only_that_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder of Claude Code's file holds an earlier version, which no run starts."""
    monkeypatch.setattr(quarantine, "signed_by", signed_by_every_team)
    current = a_program(tmp_path / "versions" / "2.1.325")
    earlier = a_program(tmp_path / "versions" / "2.1.323")
    for file in (current, earlier):
        flag(file, UNAPPROVED_FLAG)
    (tmp_path / "claude").symlink_to(current)
    clear_quarantine("claude", {"PATH": str(tmp_path)})
    assert (flag_of(current), flag_of(earlier)) == (None, UNAPPROVED_FLAG)
    assert quarantine_lines() == [("claude", str(current), "WARNING")]


@only_on_macos
def test_off_macos_the_start_check_reads_no_quarantine_flag(
    codex_install: CodexInstall, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_clis, "current_platform", lambda: "linux")
    clear_quarantine("codex", codex_install.path)
    assert flag_of(codex_install.rg) == UNAPPROVED_FLAG
    assert (quarantine_lines(), runner_errors()) == ([], [])


def test_a_program_that_is_not_on_the_path_is_left_to_the_start_check(tmp_path: Path) -> None:
    clear_quarantine("agy", {"PATH": str(tmp_path)})
    assert (quarantine_lines(), runner_errors()) == ([], [])


@only_on_macos
def test_a_flag_that_cannot_be_removed_goes_to_the_runner_errors_and_the_next_file_is_still_cleared(
    codex_install: CodexInstall, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`bin/codex` comes before `codex-path/rg`, and the removal of its flag fails."""
    removed = quarantine.remove_flag

    def refused_for_codex(file: Path) -> None:
        if file == codex_install.codex:
            raise YesMergeError(f"`xattr -d com.apple.quarantine {file}` exited 1")
        removed(file)

    flag(codex_install.codex, UNAPPROVED_FLAG)
    monkeypatch.setattr(quarantine, "signed_by", signed_by_every_team)
    monkeypatch.setattr(quarantine, "remove_flag", refused_for_codex)
    clear_quarantine("codex", codex_install.path)
    error = f"`xattr -d com.apple.quarantine {codex_install.codex}` exited 1"
    assert runner_errors() == [
        (None, f"the quarantine flags of the agent CLI `codex` could not be cleared: {error}", "ERROR")
    ]
    assert (flag_of(codex_install.codex), flag_of(codex_install.rg)) == (UNAPPROVED_FLAG, None)
    assert quarantine_lines() == [("codex", str(codex_install.rg), "WARNING")]
