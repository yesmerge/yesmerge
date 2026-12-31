"""No process of an agent CLI of another vendor, such as Codex, gets the sign-in token of Claude Code.
`yesmerge.origins.command` drops the token at each start of such a program. The source test fails on
each new function that starts a process, so that the start test below covers every start of the
package. The leak check of `secret_leaks.py` sets the fake token in the environment of each test."""

import ast
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from conftest import CALL_TIMEOUT
from programs import write_program

from yesmerge.config import CLAUDE_TOKEN_VARIABLE
from yesmerge.domain.vendors import VENDORS
from yesmerge.origins import agent_clis, command
from yesmerge.store.tool_runs import RunPurpose

PACKAGE = Path(__file__).parent.parent / "src" / "yesmerge"
#: The purpose of each detached run of these tests.
PURPOSE = RunPurpose(name="the test run of the token")
#: The line that the fake program writes as its answer, for `command.answer_line`.
ANSWER = "answer"
#: How long a test waits for the fake program of `command.start_detached`, which this process does
#: not wait for.
DETACHED_END_SECONDS = 10.0


def _token_file(folder: Path, program: str) -> Path:
    """The file into which the fake program `program` writes whether it got the token."""
    return folder / f"{Path(program).name}.token"


def _install_program(folder: Path, program: str) -> None:
    """A program `program` in `folder` that writes `with` or `without` into its token file, as it
    got the token or not, and then prints `ANSWER`. It never prints the token's value."""
    source = (
        "import os, pathlib\n"
        f"got = 'with' if {CLAUDE_TOKEN_VARIABLE!r} in os.environ else 'without'\n"
        f"pathlib.Path({str(_token_file(folder, program))!r}).write_text(got + '\\n', encoding='utf-8')\n"
        f"print({ANSWER!r})\n"
    )
    write_program(folder, program, source)


def _start_detached(program: str, folder: Path) -> None:
    command.start_detached([program], folder, folder / "detached.log", purpose=PURPOSE)
    deadline = time.monotonic() + DETACHED_END_SECONDS
    while command.detached_exit_status(_last_line(folder / "detached.log")) is None:
        assert time.monotonic() < deadline, f"the detached `{program}` did not end"
        time.sleep(0.05)


def _last_line(output: Path) -> str:
    lines = output.read_text(encoding="utf-8").splitlines()
    return lines[-1] if lines else ""


def _run_until(program: str, folder: Path) -> None:
    written = _token_file(folder, program)
    command.run_until(
        [program],
        lambda: written.exists() and written.read_text(encoding="utf-8").endswith("\n"),
        CALL_TIMEOUT,
        stdin="",
        folder=folder,
        environment=dict(os.environ),
    )


#: Each start function of `yesmerge.origins.command` as one call that starts the program in the folder
#: with this process's environment, by the function's name.
STARTS: dict[str, Callable[[str, Path], object]] = {
    "run": lambda program, folder: command.run([program], CALL_TIMEOUT, folder=folder),
    "run_to_its_end": lambda program, folder: command.run_to_its_end([program], CALL_TIMEOUT, folder),
    "run_to_log": lambda program, folder: command.run_to_log(
        [program], folder, dict(os.environ), folder / "run.log", purpose=PURPOSE
    ),
    "answer_line": lambda program, _folder: command.answer_line(
        [program], "", CALL_TIMEOUT, lambda line: line == ANSWER
    ),
    "run_or_leave_running": lambda program, _folder: command.run_or_leave_running([program], CALL_TIMEOUT),
    "start_detached": _start_detached,
    "run_until": _run_until,
}
#: The functions of the package that start a process, by their file under the package and their name,
#: that a call of `STARTS` reaches.
COVERED_STARTERS = {
    ("origins/command.py", "_completed"),
    ("origins/command.py", "run_to_log"),
    ("origins/command.py", "answer_line"),
    ("origins/command.py", "run_until"),
    ("origins/command.py", "run_or_leave_running"),
    ("origins/command.py", "_shell_status"),
}
#: The functions of the package that start a process and never start an agent CLI, each with the
#: reason.
STARTERS_OF_NO_AGENT_CLI = {
    ("origins/posix_children.py", "replace_this_process"): "each caller replaces this process with YesMerge itself",
    ("origins/windows_children.py", "replace_this_process"): "each caller replaces this process with YesMerge itself",
    ("origins/posix_children.py", "start_wrapper"): "it starts the wrapper whose `_shell_status` starts the command",
    ("origins/windows_children.py", "start_wrapper"): "it starts the wrapper whose `_shell_status` starts the command",
    ("project/commands.py", "run_step"): "it runs a step of the project's `yesmerge.toml` in the project's shell",
    ("origins/claude_setup_token.py", "setup_token_run"): "it starts only `claude setup-token`, which keeps the token",
    ("origins/uv_tool.py", "run_command"): "it starts only uv and the installed program `yesmerge`",
}
#: The functions of `subprocess` and of `os` that start a process.
SUBPROCESS_STARTS = frozenset({"Popen", "run", "call", "check_call", "check_output", "getoutput", "getstatusoutput"})
OS_START_PREFIXES = ("exec", "spawn", "posix_spawn")
OS_STARTS = frozenset({"system", "popen", "startfile"})
#: The name under which the source test counts the module code of a file.
MODULE_CODE = "<module>"


@pytest.mark.parametrize("start", STARTS)
@pytest.mark.parametrize(("program", "token"), [("codex", "without"), ("agy", "without"), ("claude", "with")])
def test_a_program_of_another_vendor_s_agent_cli_starts_without_the_claude_token(  # noqa: PLR0913 -- two fixtures and the three values of a case
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start: str, program: str, token: str
) -> None:
    """Claude Code itself keeps the token, because each worker signs in with it. The PATH holds only
    the folder of the fake program, so that no real agent CLI of this machine can start."""
    assert os.environ[CLAUDE_TOKEN_VARIABLE]
    monkeypatch.setenv("PATH", str(tmp_path))
    _install_program(tmp_path, program)
    STARTS[start](program, tmp_path)
    assert _token_file(tmp_path, program).read_text(encoding="utf-8") == f"{token}\n"


def test_a_program_of_another_vendor_s_agent_cli_by_its_path_starts_without_the_claude_token(tmp_path: Path) -> None:
    _install_program(tmp_path, "codex")
    command.run([str(tmp_path / "codex")], CALL_TIMEOUT)
    assert _token_file(tmp_path, "codex").read_text(encoding="utf-8") == "without\n"


def test_every_function_that_starts_a_process_drops_the_claude_token_for_another_vendor_s_agent_cli() -> None:
    """A new start of Codex outside these functions would hand it a worker's token, and no item of the
    tier-human list would stop the PR."""
    found = set(_process_starters())
    known = COVERED_STARTERS | set(STARTERS_OF_NO_AGENT_CLI)
    assert found - known == set(), (
        "these functions start a process: start the program through a function of `yesmerge.origins.command` "
        "that `STARTS` of this file reaches. For a new such function, add a call to `STARTS` and the function to "
        "`COVERED_STARTERS`. For a function that starts no agent CLI, add it with its reason to "
        "`STARTERS_OF_NO_AGENT_CLI`"
    )
    assert known - found == set(), "these functions start no process any more: remove them from this file"


def test_the_programs_without_the_claude_token_are_the_agent_clis_of_the_other_vendors() -> None:
    """A new vendor whose program `command.OTHER_VENDOR_AGENT_PROGRAMS` lacks would get the token."""
    others = command.OTHER_VENDOR_AGENT_PROGRAMS
    assert others == {rules.program for rules in VENDORS.values()} - {agent_clis.CLAUDE_CLI.name}
    assert others == {cli.name for cli in agent_clis.AGENT_CLIS} - {agent_clis.CLAUDE_CLI.name}


def _process_starters() -> Iterator[tuple[str, str]]:
    """Each top-level function or class of the package, by its file and its name, whose body calls a
    function of `subprocess` or of `os` that starts a process. A file whose module code outside a
    function or a class makes such a call, or that imports such a function by its name, counts with
    the name `<module>`."""
    for path in sorted(PACKAGE.rglob("*.py")):
        file = path.relative_to(PACKAGE).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if any(_imports_a_start(node) for node in ast.walk(tree)):
            yield file, MODULE_CODE
        for statement in tree.body:
            if any(_starts_a_process(node) for node in ast.walk(statement)):
                yield file, _name_of(statement)


def _name_of(statement: ast.stmt) -> str:
    """The name of a top-level function or class, or `MODULE_CODE` for any other statement."""
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return statement.name
    return MODULE_CODE


def _starts_a_process(node: ast.AST) -> bool:
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    owner, name = node.func.value, node.func.attr
    if not isinstance(owner, ast.Name):
        return False
    if owner.id == "subprocess":
        return name in SUBPROCESS_STARTS
    if owner.id == "os":
        return name in OS_STARTS or name.startswith(OS_START_PREFIXES)
    return owner.id == "asyncio" and name.startswith("create_subprocess")


def _imports_a_start(node: ast.AST) -> bool:
    if not isinstance(node, ast.ImportFrom):
        return False
    names = {alias.name for alias in node.names}
    if node.module == "subprocess":
        return bool(names & SUBPROCESS_STARTS)
    if node.module == "os":
        return any(name in OS_STARTS or name.startswith(OS_START_PREFIXES) for name in names)
    return False
