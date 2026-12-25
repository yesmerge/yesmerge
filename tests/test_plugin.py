"""The Claude Code plugin `yesmerge` in `plugin/`: its output styles equal the text that the standards
give them, its `hooks.json` runs the guard as the guard's entry does, and its launcher finds the
`yesmerge` program or says why it cannot."""

import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from programs import shell_script_command, shell_tools_path

from yesmerge.cli.standards import PACKAGE_SKILLS, output_styles_in
from yesmerge.domain.guard import HOOK_TIMEOUT_SECONDS, guard_matcher
from yesmerge.entry import INSTALL_MARKER_SECONDS

PLUGIN = Path(__file__).parents[1] / "plugin"
LAUNCHER = PLUGIN / "hooks" / "yesmerge-hook"
HOOKS = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
#: The start of each hook command, the one variable that the plugin directory allows.
COMMAND_START = '"${CLAUDE_PLUGIN_ROOT}/'
#: The launcher as each command of `hooks.json` names it.
LAUNCHER_IN_HOOKS = "${CLAUDE_PLUGIN_ROOT}/hooks/yesmerge-hook"
#: A program that prints the arguments that it got.
ECHO_PROGRAM = '#!/bin/sh\necho "{name} $*"\n'
MISSING_PROGRAM = "yesmerge: the program yesmerge is not on PATH or in ~/.local/bin;"


def test_the_package_s_skills_are_the_plugin_s_skills() -> None:
    assert PACKAGE_SKILLS.resolve() == (PLUGIN / "skills").resolve()


def test_the_plugin_names_no_version_so_that_each_commit_updates_it() -> None:
    """Claude Code updates a plugin with a version only when the version changes, and a plugin without
    one at each new commit of its marketplace. No step of a merge raises a version in the manifest.
    `scripts/directory_plugin.py` adds the version for Anthropic's plugin directory."""
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert "version" not in manifest


def test_each_output_style_of_the_plugin_equals_the_text_of_the_standards() -> None:
    folder = PLUGIN / "output-styles"
    expected = {path.name: content for path, content in output_styles_in(folder).items()}
    found = {path.name: path.read_bytes() for path in folder.iterdir()}
    assert found == expected, "run `uv run python scripts/write_plugin_styles.py` and commit the files"


def launcher_setting(name: str) -> int:
    """The number that the launcher sets in its variable `name`."""
    (value,) = re.findall(rf"^{name}=(\d+)$", LAUNCHER.read_text(encoding="utf-8"), flags=re.MULTILINE)
    return int(value)


def test_the_guard_hook_runs_on_the_matcher_of_windows_and_waits_out_an_install_and_the_guard() -> None:
    """The one `hooks.json` serves every platform, so it holds the matcher of Windows, which adds the
    PowerShell tool that only Windows offers. The launcher waits for an install for up to the marker's
    life, so the timeout holds that life and the timeout of the guard's entry. A call whose hook timed
    out or failed runs unless the hook blocks on a failure."""
    (entry,) = HOOKS["PreToolUse"]
    (hook,) = entry["hooks"]
    assert (entry["matcher"], hook["onFailure"]) == (guard_matcher("windows"), "block")
    assert hook["timeout"] >= INSTALL_MARKER_SECONDS + HOOK_TIMEOUT_SECONDS


def test_the_launcher_counts_the_install_marker_for_its_life_in_the_program() -> None:
    assert launcher_setting("MARKER_LIFE_MINUTES") * 60 == INSTALL_MARKER_SECONDS


def test_each_hook_command_starts_at_the_plugin_root_and_holds_no_other_variable() -> None:
    commands = [hook["command"] for entries in HOOKS.values() for entry in entries for hook in entry["hooks"]]
    assert sorted(HOOKS) == ["MessageDisplay", "PreToolUse", "SessionEnd", "SessionStart", "Stop"]
    assert all(command.startswith(COMMAND_START) for command in commands)
    assert [re.findall(r"\$", command) for command in commands] == [["$"]] * len(commands)


def test_the_launcher_reads_no_variable_that_the_plugin_directory_takes_for_a_credential() -> None:
    """The validation of Anthropic's plugin directory refuses a hook script that reads `$PWD`, with the
    finding "May use a credential from the user's machine"."""
    assert re.findall(r"\$\{?PWD\b", LAUNCHER.read_text(encoding="utf-8")) == []


def write_program(folder: Path, name: str, text: str = ECHO_PROGRAM) -> None:
    folder.mkdir(parents=True)
    program = folder / "yesmerge"
    program.write_text(text.format(name=name), encoding="utf-8", newline="\n")
    program.chmod(0o755)


@dataclass(frozen=True)
class Machine:
    """What the launcher sees: the home folder, the `PATH`, the current folder, when Claude Code
    names it, the folder in which the session started, and the database that `YESMERGE_DB` names."""

    home: Path
    path: str
    folder: Path
    start_folder: Path | None = None
    database: Path | None = None


def launch(machine: Machine, *arguments: str, launcher: Path = LAUNCHER) -> subprocess.CompletedProcess[str]:
    """Run `launcher` with `arguments` on `machine`. On Windows, Git Bash runs the launcher, and the
    fake programs, which are shell scripts, as Claude Code runs a hook."""
    start = {} if machine.start_folder is None else {"CLAUDE_PROJECT_DIR": str(machine.start_folder)}
    database = {} if machine.database is None else {"YESMERGE_DB": str(machine.database)}
    return subprocess.run(
        shell_script_command(launcher, *arguments),
        env={"HOME": str(machine.home), "PATH": machine.path} | start | database,
        cwd=machine.folder,
        input="{}",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_the_launcher_runs_the_program_that_path_finds_before_the_installed_one(tmp_path: Path) -> None:
    write_program(tmp_path / "on-path", "found")
    write_program(tmp_path / ".local" / "bin", "installed")
    path = os.pathsep.join([str(tmp_path / "on-path"), shell_tools_path()])
    launched = launch(Machine(tmp_path, path, tmp_path), "guard", "--plugin")
    assert (launched.returncode, launched.stdout) == (0, "found hook guard --plugin\n")


def test_the_launcher_runs_the_installed_program_when_path_finds_none(tmp_path: Path) -> None:
    write_program(tmp_path / ".local" / "bin", "installed")
    launched = launch(Machine(tmp_path, shell_tools_path(), tmp_path), "session-end")
    assert (launched.returncode, launched.stdout) == (0, "installed hook session-end\n")


#: The age of the install marker at the start of a test whose install runs.
MARKER_AGE_MINUTES = 1
#: A program that prints whether a fresh install marker `{marker}` stands, and then its arguments.
MARKER_PROGRAM = (
    '#!/bin/sh\nif [ -n "$(find "{marker}" -mmin -10 2> /dev/null)" ]; then echo "during the install"; fi\n'
    'echo "{{name}} $*"\n'
)
#: When the install of a test ends, after the start of the launcher. A launcher that runs the program
#: at once runs it well before.
INSTALL_END_SECONDS = 2.0
#: A `sleep` that records its argument in `{slept}` and then runs `{install_end}`, the end of the install.
SLEEP_PROGRAM = '#!/bin/sh\necho "$1" > "{slept}"\n{install_end}\n'
#: The time of the fake `date` at the call, in seconds.
CLOCK_START = 1000
#: A `date` that prints `{start}` until the `sleep` recorded its argument in `{slept}`, and then `{late}`.
LATE_CLOCK = '#!/bin/sh\nif [ -f "{slept}" ]; then echo {late}; else echo {start}; fi\n'


def write_install_marker(database: Path, age_minutes: float) -> None:
    """Write the install marker beside `database`, changed `age_minutes` ago."""
    marker = database.parent / "installing"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    changed = marker.stat().st_mtime - age_minutes * 60
    os.utime(marker, (changed, changed))


def database_of(tmp_path: Path, named_database: bool) -> Path:
    """The database that `YESMERGE_DB` names, or else the default one."""
    return tmp_path / "other" / "yesmerge.db" if named_database else tmp_path / ".local/state/yesmerge/yesmerge.db"


@pytest.mark.parametrize("hook", ["stop", "session-start", "session-end", "message-display"])
def test_while_the_install_marker_stands_every_hook_but_the_guard_does_nothing(tmp_path: Path, hook: str) -> None:
    write_program(tmp_path / ".local" / "bin", "installed")
    write_install_marker(database_of(tmp_path, False), MARKER_AGE_MINUTES)
    launched = launch(Machine(tmp_path, shell_tools_path(), tmp_path), hook, "--plugin")
    assert (launched.returncode, launched.stdout, launched.stderr) == (0, "", "")


def sleep_ending_the_install(tmp_path: Path, install_end: str, clock: str) -> tuple[str, Path]:
    """A `PATH` whose `sleep` runs `install_end`, a shell command, and whose `date` is `clock`, with
    the file in which the `sleep` records its argument."""
    folder = tmp_path / "wait-programs"
    folder.mkdir()
    slept = tmp_path / "slept"
    programs = {"sleep": SLEEP_PROGRAM.format(slept=slept.as_posix(), install_end=install_end), "date": clock}
    for name, text in programs.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
        (folder / name).chmod(0o755)
    return os.pathsep.join([str(folder), shell_tools_path()]), slept


def removed(marker: Path) -> None:
    marker.unlink()


def aged(marker: Path) -> None:
    """Make `marker` older than its life."""
    changed = marker.stat().st_mtime - INSTALL_MARKER_SECONDS
    os.utime(marker, (changed, changed))


@pytest.mark.parametrize(
    ("named_database", "install_end"),
    [(False, removed), (True, removed), (False, aged)],
    ids=["marker-removed", "marker-removed-beside-a-named-database", "marker-older-than-its-life"],
)
def test_a_guard_call_waits_until_the_install_marker_is_gone_or_stale_and_then_runs_the_guard(
    tmp_path: Path, named_database: bool, install_end: Callable[[Path], None]
) -> None:
    """The program prints whether a fresh marker stood when the launcher ran it."""
    database = database_of(tmp_path, named_database)
    marker = database.parent / "installing"
    write_program(tmp_path / ".local" / "bin", "installed", MARKER_PROGRAM.format(marker=marker.as_posix()))
    write_install_marker(database, MARKER_AGE_MINUTES)
    machine = Machine(tmp_path, shell_tools_path(), tmp_path, database=database if named_database else None)
    install = threading.Timer(INSTALL_END_SECONDS, install_end, [marker])
    install.start()
    try:
        launched = launch(machine, "guard", "--plugin")
    finally:
        install.join()
    assert (launched.returncode, launched.stdout, launched.stderr) == (0, "installed hook guard --plugin\n", "")


@pytest.mark.skipif(sys.platform == "win32", reason="Git Bash puts its own `date` and `sleep` before the PATH")
def test_a_guard_call_waits_at_most_one_marker_life_for_an_install_that_writes_the_marker_again(
    tmp_path: Path,
) -> None:
    """Without the end of the wait, the call would pass the hook's timeout, and Claude Code would
    refuse it."""
    write_program(tmp_path / ".local" / "bin", "installed")
    marker = (database_of(tmp_path, False).parent / "installing").as_posix()
    write_install_marker(database_of(tmp_path, False), MARKER_AGE_MINUTES)
    late = CLOCK_START + INSTALL_MARKER_SECONDS + 1
    clock = LATE_CLOCK.format(slept=(tmp_path / "slept").as_posix(), start=CLOCK_START, late=late)
    path, slept = sleep_ending_the_install(tmp_path, f'touch "{marker}"', clock)
    launched = launch(Machine(tmp_path, path, tmp_path), "guard", "--plugin")
    assert (launched.returncode, launched.stdout, launched.stderr) == (0, "installed hook guard --plugin\n", "")
    assert slept.read_text(encoding="utf-8") == "1\n"


def test_an_install_marker_older_than_ten_minutes_counts_no_more(tmp_path: Path) -> None:
    write_program(tmp_path / ".local" / "bin", "installed")
    write_install_marker(tmp_path / ".local/state/yesmerge/yesmerge.db", 11)
    launched = launch(Machine(tmp_path, shell_tools_path(), tmp_path), "guard", "--plugin")
    assert (launched.returncode, launched.stdout) == (0, "installed hook guard --plugin\n")


@pytest.fixture
def project_machine(tmp_path: Path) -> Machine:
    """A machine without the program, whose current folder lies below the top folder of a project that
    chose YesMerge."""
    folder = tmp_path / "project" / "src"
    folder.mkdir(parents=True)
    (tmp_path / "project" / "yesmerge.toml").touch()
    return Machine(tmp_path, shell_tools_path(), folder)


@pytest.mark.parametrize(
    ("hook", "status"), [("guard", 2), ("stop", 1), ("session-start", 1), ("session-end", 1), ("message-display", 1)]
)
def test_without_the_program_the_guard_of_a_project_refuses_and_every_other_hook_fails(
    project_machine: Machine, hook: str, status: int
) -> None:
    launched = launch(project_machine, hook)
    assert (launched.returncode, launched.stdout, launched.stderr.startswith(MISSING_PROGRAM)) == (status, "", True)


def test_without_the_program_the_guard_refuses_outside_the_project_in_which_the_session_started(
    project_machine: Machine,
) -> None:
    elsewhere = replace(project_machine, folder=project_machine.home, start_folder=project_machine.folder)
    launched = launch(elsewhere, "guard")
    assert (launched.returncode, launched.stderr.startswith(MISSING_PROGRAM)) == (2, True)


@pytest.mark.parametrize("hook", ["guard", "stop", "session-end", "message-display"])
def test_without_the_program_a_hook_outside_a_yesmerge_project_does_nothing(tmp_path: Path, hook: str) -> None:
    """A plugin of Anthropic's directory is on in every project of its user, so a refusal there would
    stop every tool call of a user who has not installed the program yet."""
    launched = launch(Machine(tmp_path, shell_tools_path(), tmp_path, start_folder=tmp_path), hook)
    assert (launched.returncode, launched.stdout, launched.stderr) == (0, "", "")


def test_without_the_program_the_session_start_outside_a_yesmerge_project_names_the_install(tmp_path: Path) -> None:
    """The install names the version that the plugin needs."""
    version = (PLUGIN / "program-version").read_text(encoding="utf-8").strip()
    launched = launch(Machine(tmp_path, shell_tools_path(), tmp_path, start_folder=tmp_path), "session-start")
    assert launched.returncode == 1
    assert f"uv tool install --python 3.14 yesmerge=={version}, or turn" in launched.stderr


@pytest.mark.parametrize(
    "program_version",
    [None, "0.1220.1\n0.1209.1\n", "v0.1220.1\n", "0.1220.1\n\n", "0.1220.1", "1..2\n", "0.1220\n"],
    ids=["no-file", "second-line", "tag", "blank-line", "no-line-end", "empty-part", "two-parts"],
)
def test_without_the_program_a_plugin_without_one_version_names_the_install_of_the_newest(
    tmp_path: Path, program_version: str | None
) -> None:
    """Such as a plugin of a release before `program-version`."""
    plugin = tmp_path / "plugin"
    (plugin / "hooks").mkdir(parents=True)
    launcher = plugin / "hooks" / LAUNCHER.name
    launcher.write_bytes(LAUNCHER.read_bytes())
    if program_version is not None:
        (plugin / "program-version").write_text(program_version, encoding="utf-8", newline="\n")
    machine = Machine(tmp_path, shell_tools_path(), tmp_path, start_folder=tmp_path)
    launched = launch(machine, "session-start", launcher=launcher)
    assert (launched.returncode, "uv tool install --python 3.14 yesmerge, or turn" in launched.stderr) == (1, True)


def test_the_message_display_hook_runs_the_program_s_plugin_run(tmp_path: Path) -> None:
    write_program(tmp_path / ".local" / "bin", "installed")
    (entry,) = HOOKS["MessageDisplay"]
    (hook,) = entry["hooks"]
    arguments = hook["command"].removeprefix(f'"{LAUNCHER_IN_HOOKS}" ').split()
    launched = launch(Machine(tmp_path, shell_tools_path(), tmp_path), *arguments)
    assert (launched.returncode, launched.stdout) == (0, "installed hook message-display --plugin\n")
