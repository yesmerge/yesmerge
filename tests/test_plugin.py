"""The Claude Code plugin `yesmerge` in `plugin/`: its output styles equal the text that the standards
give them, its `hooks.json` runs the guard as the guard's entry does, and its launcher finds the
`yesmerge` program or says why it cannot."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from programs import shell_script_command, shell_tools_path

from yesmerge.cli.standards import PACKAGE_SKILLS, output_styles_in
from yesmerge.domain.guard import HOOK_TIMEOUT_SECONDS, guard_matcher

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
    one at each new commit of its marketplace. No step of a merge raises a version in the manifest."""
    manifest = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert "version" not in manifest


def test_each_output_style_of_the_plugin_equals_the_text_of_the_standards() -> None:
    folder = PLUGIN / "output-styles"
    expected = {path.name: content for path, content in output_styles_in(folder).items()}
    found = {path.name: path.read_bytes() for path in folder.iterdir()}
    assert found == expected, "run `uv run python scripts/write_plugin_styles.py` and commit the files"


def test_the_guard_hook_runs_on_the_matcher_of_windows_and_the_timeout_of_the_guard_s_entry() -> None:
    """The one `hooks.json` serves every platform, so it holds the matcher of Windows, which adds the
    PowerShell tool that only Windows offers."""
    (entry,) = HOOKS["PreToolUse"]
    (hook,) = entry["hooks"]
    assert (entry["matcher"], hook["timeout"]) == (guard_matcher("windows"), HOOK_TIMEOUT_SECONDS)


def test_each_hook_command_starts_at_the_plugin_root_and_holds_no_other_variable() -> None:
    commands = [hook["command"] for entries in HOOKS.values() for entry in entries for hook in entry["hooks"]]
    assert sorted(HOOKS) == ["MessageDisplay", "PreToolUse", "SessionEnd", "SessionStart", "Stop"]
    assert all(command.startswith(COMMAND_START) for command in commands)
    assert [re.findall(r"\$", command) for command in commands] == [["$"]] * len(commands)


def write_program(folder: Path, name: str) -> None:
    folder.mkdir(parents=True)
    program = folder / "yesmerge"
    program.write_text(ECHO_PROGRAM.format(name=name), encoding="utf-8", newline="\n")
    program.chmod(0o755)


def launch(home: Path, path: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the launcher with `arguments`, the home folder `home` and the `PATH` `path`. On Windows, Git
    Bash runs the launcher, and the fake programs, which are shell scripts, as Claude Code runs a hook."""
    return subprocess.run(
        shell_script_command(LAUNCHER, *arguments),
        env={"HOME": str(home), "PATH": path},
        input="{}",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_the_launcher_runs_the_program_that_path_finds_before_the_installed_one(tmp_path: Path) -> None:
    write_program(tmp_path / "on-path", "found")
    write_program(tmp_path / ".local" / "bin", "installed")
    launched = launch(tmp_path, os.pathsep.join([str(tmp_path / "on-path"), shell_tools_path()]), "guard", "--plugin")
    assert (launched.returncode, launched.stdout) == (0, "found hook guard --plugin\n")


def test_the_launcher_runs_the_installed_program_when_path_finds_none(tmp_path: Path) -> None:
    write_program(tmp_path / ".local" / "bin", "installed")
    launched = launch(tmp_path, shell_tools_path(), "session-end")
    assert (launched.returncode, launched.stdout) == (0, "installed hook session-end\n")


@pytest.mark.parametrize(
    ("hook", "status"), [("guard", 2), ("stop", 1), ("session-start", 1), ("session-end", 1), ("message-display", 1)]
)
def test_without_the_program_the_guard_refuses_and_every_other_hook_fails(
    tmp_path: Path, hook: str, status: int
) -> None:
    launched = launch(tmp_path, shell_tools_path(), hook)
    assert (launched.returncode, launched.stdout, launched.stderr.startswith(MISSING_PROGRAM)) == (status, "", True)


def test_the_message_display_hook_runs_the_program_s_plugin_run(tmp_path: Path) -> None:
    write_program(tmp_path / ".local" / "bin", "installed")
    (entry,) = HOOKS["MessageDisplay"]
    (hook,) = entry["hooks"]
    arguments = hook["command"].removeprefix(f'"{LAUNCHER_IN_HOOKS}" ').split()
    launched = launch(tmp_path, shell_tools_path(), *arguments)
    assert (launched.returncode, launched.stdout) == (0, "installed hook message-display --plugin\n")
