import math
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import IO, cast

import psutil
import pytest
from conftest import CALL_TIMEOUT
from platform_marks import SIGKILL_EXIT_STATUS, only_on_posix
from programs import (
    KILL_SIGNAL,
    PRIORITIES_OF_A_FAMILY,
    SLEEPER,
    ends_within,
    has_run_priority,
    process_runs,
    python_command,
    write_program,
)
from tool_run_lines import tool_runs

from yesmerge.models import YesMergeError
from yesmerge.origins import command as command_module
from yesmerge.origins import job_objects
from yesmerge.origins.command import (
    DETACHED_EXIT_LINE,
    KILLED_EXIT_STATUS,
    ChildGroup,
    CommandTimedOutError,
    DetachedStart,
    NoFirstOutputError,
    RunTimedOutError,
    answer_or_none,
    detached_exit_status,
    error_log_of,
    log_detached_end,
    run,
    run_allowing_exits,
    run_or_leave_running,
    run_to_its_end,
    run_to_log,
    run_until,
    start_detached,
)
from yesmerge.origins.processes import holders, lineage, process_table
from yesmerge.store.tool_runs import RunPurpose

#: The purpose of each logged run of these tests.
PURPOSE = RunPurpose(name="the test run", pr=7)
#: The program of each command of these tests that runs Python source, as an error names it.
PYTHON = sys.executable
#: The exit status of a run that YesMerge ended: SIGKILL on POSIX, and the end of its Job object on
#: Windows.
KILLED_STATUS = KILLED_EXIT_STATUS if sys.platform == "win32" else SIGKILL_EXIT_STATUS
#: The signal that the log of tool runs names for a run that YesMerge ended. Windows has no signals.
KILLED_SIGNAL_NAME = None if sys.platform == "win32" else "SIGKILL"
#: A limit that leaves the Python programs of a test time to start, start a child and write, under
#: the load of a parallel run of the tests.
START_MARGIN = 3.0
#: The Python source of a program that writes `broken` to its standard error and exits 3.
BROKEN = "import sys; print('broken', file=sys.stderr); sys.exit(3)"
#: The Python source of a program that ends itself with SIGTERM on POSIX. On Windows, the same call
#: ends the program with the exit status 15.
ENDS_ITSELF = "import os, signal; os.kill(os.getpid(), signal.SIGTERM)"


@pytest.mark.parametrize(
    ("command", "timeout", "error", "message"),
    [
        (python_command(SLEEPER), 0.1, CommandTimedOutError, f"`{PYTHON} -c {SLEEPER}` did not finish within 0.1 s"),
        (["yesmerge-no-such-program"], CALL_TIMEOUT, YesMergeError, "`yesmerge-no-such-program` could not start"),
        (python_command(BROKEN), CALL_TIMEOUT, YesMergeError, f"`{PYTHON} -c {BROKEN}` exited 3: broken"),
        (
            python_command("\n" + BROKEN.replace("; ", "\n") + "\n"),
            CALL_TIMEOUT,
            YesMergeError,
            f"`{PYTHON} -c import sys print('broken', file=sys.stderr) sys.exit(3)` exited 3: broken",
        ),
    ],
    ids=["timeout", "missing-program", "non-zero-exit", "word-of-several-lines"],
)
def test_a_failed_command_raises_an_error_that_names_it(  # noqa: PLR0913
    command: list[str], timeout: float, error: type[YesMergeError], message: str
) -> None:
    with pytest.raises(YesMergeError, match=re.escape(message)) as raised:
        run(command, timeout)
    assert type(raised.value) is error


def test_the_output_is_stripped_and_the_program_runs_in_the_folder_with_the_environment(tmp_path: Path) -> None:
    source = "import os; print('  ', os.environ['YESMERGE_PROBE'], os.environ.get('HOME', 'unset'), os.getcwd(), ' ')"
    printed = run(python_command(source), CALL_TIMEOUT, environment={"YESMERGE_PROBE": "seen"}, folder=tmp_path)
    assert printed == f"seen unset {tmp_path.resolve()}"


def test_by_default_the_program_inherits_the_folder_and_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("YESMERGE_PROBE", "inherited")
    source = "import os; print(os.environ['YESMERGE_PROBE'], os.getcwd())"
    assert run(python_command(source), CALL_TIMEOUT) == f"inherited {Path.cwd().resolve()}"


def test_the_program_reads_the_given_standard_input() -> None:
    copy = python_command("import sys; sys.stdout.write(sys.stdin.read())")
    assert run(copy, CALL_TIMEOUT, stdin="  handed over\n") == "handed over"


#: The Python source of a caller that prints, in ASCII, what `run` and `run_allowing_exits` read. The
#: program writes the line of `claude --bg` in UTF-8, then a byte that is not UTF-8. It writes the
#: bytes to the standard output for `run`, and to the standard error for `run_allowing_exits`. Every
#: character of the source is ASCII, so that a caller under an ASCII locale can start the program.
UTF8_READER = r"""
import sys
from yesmerge.origins.command import run, run_allowing_exits
written = r"import sys; sys.stdout.buffer.write(b'backgrounded \xc2\xb7 82629dc9 \xc2\xb7 backlog/2\xff')"
print(ascii(run([sys.executable, '-c', written], 30)))
failing = written.replace('stdout', 'stderr') + '; sys.exit(1)'
print(ascii(run_allowing_exits([sys.executable, '-c', failing], 30, '.', {1})))
"""


def test_the_output_reads_as_utf_8_whatever_the_locale_of_the_caller() -> None:
    # A locale of Latin-1 reads the output as cp1252 does on Windows. Python keeps the locale as it is.
    # On a machine without that locale, the caller runs under the ASCII locale, which is not UTF-8 either.
    latin_locale = {"LC_ALL": "en_US.ISO8859-1", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"}
    printed = run(python_command(UTF8_READER), CALL_TIMEOUT, environment={**os.environ, **latin_locale})
    expected = ascii("backgrounded \N{MIDDLE DOT} 82629dc9 \N{MIDDLE DOT} backlog/2\N{REPLACEMENT CHARACTER}")
    assert printed.splitlines() == [expected, expected]


@pytest.mark.parametrize(
    ("source", "none_on", "answer"),
    [("print(' found ')", (1,), "found"), ("raise SystemExit(1)", (1,), None), ("raise SystemExit(128)", (128,), None)],
    ids=["exit-0", "exit-1", "exit-128-in-none-on"],
)
def test_an_answer_is_the_output_or_none_for_an_exit_in_none_on(
    source: str, none_on: tuple[int, ...], answer: str | None
) -> None:
    assert answer_or_none(python_command(source), CALL_TIMEOUT, none_on=none_on) == answer


@pytest.mark.parametrize(("status", "none_on"), [(2, (1,)), (1, (128,))], ids=["exit-2", "exit-1-outside-none-on"])
def test_an_answer_of_another_failure_raises(status: int, none_on: tuple[int, ...]) -> None:
    source = f"raise SystemExit({status})"
    with pytest.raises(YesMergeError, match=re.escape(f"`{PYTHON} -c {source}` exited {status}")):
        answer_or_none(python_command(source), CALL_TIMEOUT, none_on=none_on)


def test_a_run_allowing_exits_runs_in_the_folder_returns_its_errors_and_raises_only_for_another_exit(
    tmp_path: Path,
) -> None:
    source = (
        "import pathlib, sys; pathlib.Path('here').touch(); print('out'); print('built', file=sys.stderr); sys.exit(1)"
    )
    assert run_allowing_exits(python_command(source), CALL_TIMEOUT, tmp_path, (0, 1)) == "built\n"
    assert (tmp_path / "here").exists()
    usage = "print('usage'); raise SystemExit(4)"
    with pytest.raises(YesMergeError, match=re.escape(f"`{PYTHON} -c {usage}` exited 4: usage")):
        run_allowing_exits(python_command(usage), CALL_TIMEOUT, tmp_path, (0, 1))


def test_a_run_to_its_end_returns_both_outputs_and_the_exit_status_of_a_program_that_reads_no_input(
    tmp_path: Path,
) -> None:
    source = (
        "import pathlib, sys; pathlib.Path('here').touch(); sys.stdin.read(); print('out');"
        " print('broken', file=sys.stderr); sys.exit(3)"
    )
    completed = run_to_its_end(python_command(source), CALL_TIMEOUT, tmp_path)
    assert (completed.returncode, completed.stdout, completed.stderr) == (3, "out\n", "broken\n")
    assert (tmp_path / "here").exists()
    with pytest.raises(CommandTimedOutError):
        run_to_its_end(python_command(SLEEPER), 0.1, tmp_path)


@pytest.mark.parametrize(
    ("split", "in_log", "in_error_log"),
    [(False, "seen {}\nbroken\n", None), (True, "seen {}\n", "broken\n")],
    ids=["one-log", "error-log"],
)
def test_a_logged_run_writes_its_outputs_to_its_logs_reads_no_input_and_returns_its_exit_status(  # noqa: PLR0913
    tmp_path: Path, split: bool, in_log: str, in_error_log: str | None
) -> None:
    """Without an error log, the log holds both outputs. With one, `<log>.err` holds the standard error."""
    log = tmp_path / "arm.log"
    error_log = tmp_path / "arm.log.err"
    source = (
        "import os, sys; print(os.environ['YESMERGE_PROBE'], os.getcwd(), flush=True);"
        " print('broken', file=sys.stderr, flush=True); sys.stdin.read(); sys.exit(3)"
    )
    environment = {"YESMERGE_PROBE": "seen"}
    started = run_to_log(
        python_command(source),
        tmp_path,
        environment,
        log,
        purpose=PURPOSE,
        error_log=error_log_of(log) if split else None,
    )
    assert started == 3
    assert log.read_text(encoding="utf-8") == in_log.format(tmp_path.resolve())
    assert (error_log.read_text(encoding="utf-8") if error_log.is_file() else None) == in_error_log


@only_on_posix
@pytest.mark.parametrize(("inherited", "exit_status"), [(True, 0), (False, 1)], ids=["inherited", "closed"])
def test_a_logged_run_inherits_only_the_descriptors_that_the_call_names(
    tmp_path: Path, inherited: bool, exit_status: int
) -> None:
    """Windows passes no file descriptor to a child, so the test runs only on POSIX."""
    with (tmp_path / "held").open("a", encoding="utf-8") as held:
        descriptor = held.fileno()
        probe = [sys.executable, "-I", "-c", "import os, sys; os.fstat(int(sys.argv[1]))", str(descriptor)]
        passed = (descriptor,) if inherited else ()
        assert (
            run_to_log(probe, tmp_path, {}, tmp_path / "arm.log", purpose=PURPOSE, inherited_descriptors=passed)
            == exit_status
        )


#: The Python source of a program that starts a child, writes its own id and the child's id to the
#: file of its first argument, or to its standard output without one, and waits for the child, which
#: sleeps.
HANGING_FAMILY = (
    "import os, subprocess, sys\n"
    f"child = subprocess.Popen([sys.executable, '-c', {SLEEPER!r}])\n"
    "ids = f'{os.getpid()} {child.pid}'\n"
    "if len(sys.argv) > 1:\n"
    "    with open(sys.argv[1], 'w', encoding='utf-8') as file: file.write(ids)\n"
    "else:\n"
    "    print(ids, flush=True)\n"
    "child.wait()\n"
)


def _ids_in(file: Path) -> list[int]:
    """The ids of processes that `file` holds, separated by spaces."""
    return [int(pid) for pid in file.read_text(encoding="utf-8").split()]


#: How long a test waits for the processes of a kill to end. A kill ends a process a moment after the
#: call that sends it returns.
END_WAIT_SECONDS = 5.0
#: How often a test looks whether the processes of a kill have ended.
END_POLL_SECONDS = 0.05


def _running_after_the_kill(file: Path) -> list[bool]:
    """Whether each process whose id `file` holds still runs, once every one of them has ended or
    `END_WAIT_SECONDS` have passed."""
    pids = _ids_in(file)
    deadline = time.monotonic() + END_WAIT_SECONDS
    while any(map(process_runs, pids)) and time.monotonic() < deadline:
        time.sleep(END_POLL_SECONDS)
    return [process_runs(pid) for pid in pids]


@pytest.mark.parametrize("split", [False, True], ids=["one-log", "error-log"])
def test_a_logged_run_past_its_time_limit_has_its_whole_process_group_killed(tmp_path: Path, split: bool) -> None:
    log = tmp_path / "arm.log"
    error_log = error_log_of(log) if split else None
    logs = f"{log} and {error_log}" if split else f"{log}"
    with pytest.raises(
        RunTimedOutError, match=re.escape(f"`{PYTHON}` did not finish within {START_MARGIN} s; its output is in {logs}")
    ) as raised:
        run_to_log(
            python_command(HANGING_FAMILY),
            tmp_path,
            {},
            log,
            purpose=PURPOSE,
            time_limit=START_MARGIN,
            error_log=error_log,
        )
    assert raised.value.exit_status == KILLED_STATUS
    assert _running_after_the_kill(log) == [False, False]


#: The file into which `HANGING_FAMILY` writes the ids of a program that writes nothing to its logs.
IDS_FILE = "ids"
#: A first-output limit that leaves a program of a test, such as Python, time to start and write
#: under the load of a parallel run of the tests.
FIRST_OUTPUT_MARGIN = 2.0


@pytest.mark.parametrize("split", [False, True], ids=["one-log", "error-log"])
def test_a_logged_run_whose_logs_stay_empty_past_its_first_output_limit_has_its_process_group_killed(
    tmp_path: Path, split: bool
) -> None:
    log = tmp_path / "arm.log"
    error_log = error_log_of(log) if split else None
    logs = f"{log} and {error_log}" if split else f"{log}"
    message = f"`{PYTHON}` wrote no output within {START_MARGIN} s; its logs are {logs}"
    with pytest.raises(NoFirstOutputError, match=re.escape(message)) as raised:
        run_to_log(
            python_command(HANGING_FAMILY, IDS_FILE),
            tmp_path,
            {},
            log,
            purpose=PURPOSE,
            time_limit=60,
            first_output_limit=START_MARGIN,
            error_log=error_log,
        )
    assert raised.value.exit_status == KILLED_STATUS
    assert _running_after_the_kill(tmp_path / IDS_FILE) == [False, False]


@pytest.mark.parametrize(
    ("source", "split", "limit"),
    [
        (
            f"import time; print('started', flush=True); time.sleep({FIRST_OUTPUT_MARGIN + 1}); raise SystemExit(4)",
            False,
            FIRST_OUTPUT_MARGIN,
        ),
        (
            "import sys, time; print('started', file=sys.stderr, flush=True);"
            f" time.sleep({FIRST_OUTPUT_MARGIN + 1}); raise SystemExit(4)",
            True,
            FIRST_OUTPUT_MARGIN,
        ),
        ("raise SystemExit(4)", False, 60.0),
    ],
    ids=["output", "error-log", "exit-before-the-limit"],
)
def test_a_logged_run_that_writes_or_exits_within_its_first_output_limit_runs_to_its_end(  # noqa: PLR0913 -- the values of the cases
    tmp_path: Path, source: str, split: bool, limit: float
) -> None:
    log = tmp_path / "arm.log"
    error_log = error_log_of(log) if split else None
    started = time.monotonic()
    assert (
        run_to_log(
            python_command(source), tmp_path, {}, log, purpose=PURPOSE, first_output_limit=limit, error_log=error_log
        )
        == 4
    )
    assert time.monotonic() - started < 30


#: The Python source of a program that writes a line and then sleeps.
STARTED_SLEEPER = f"print('started', flush=True); {SLEEPER}"


@pytest.mark.parametrize(
    ("source", "time_limit", "first_output_limit"),
    [
        (STARTED_SLEEPER, FIRST_OUTPUT_MARGIN + 1, FIRST_OUTPUT_MARGIN),
        (SLEEPER, 0.5, 60.0),
    ],
    ids=["past-the-first-output-limit", "shorter-than-the-first-output-limit"],
)
def test_the_time_limit_of_a_logged_run_counts_from_its_start(  # noqa: PLR0913 -- the values of the cases
    tmp_path: Path, source: str, time_limit: float, first_output_limit: float
) -> None:
    started = time.monotonic()
    with pytest.raises(RunTimedOutError, match=re.escape(f"`{PYTHON}` did not finish within {time_limit} s")) as raised:
        run_to_log(
            python_command(source),
            tmp_path,
            {},
            tmp_path / "arm.log",
            purpose=PURPOSE,
            time_limit=time_limit,
            first_output_limit=first_output_limit,
        )
    assert not isinstance(raised.value, NoFirstOutputError)
    assert time.monotonic() - started < 30


def test_a_logged_run_whose_wait_ends_in_another_exception_has_its_process_group_killed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = tmp_path / "arm.log"
    real_wait: Callable[[subprocess.Popen[bytes], float | None], int] = subprocess.Popen[bytes].wait
    waits: list[float | None] = []

    def interrupted_wait(process: subprocess.Popen[bytes], timeout: float | None = None) -> int:
        waits.append(timeout)
        if len(waits) == 1:
            while not log.read_text(encoding="utf-8"):
                time.sleep(0.05)
            raise KeyboardInterrupt
        return real_wait(process, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", interrupted_wait)
    with pytest.raises(KeyboardInterrupt):
        run_to_log(python_command(HANGING_FAMILY), tmp_path, {}, log, purpose=PURPOSE, time_limit=60.0)
    assert _running_after_the_kill(log) == [False, False]


def test_a_logged_run_of_a_program_that_cannot_start_raises(tmp_path: Path) -> None:
    with pytest.raises(YesMergeError, match="`yesmerge-no-such-program` could not start"):
        run_to_log(["yesmerge-no-such-program"], tmp_path, {}, tmp_path / "arm.log", purpose=PURPOSE)


@pytest.mark.parametrize(
    ("command", "message"),
    [
        (["yesmerge-no-such-program"], "`yesmerge-no-such-program` could not start"),
        (python_command(BROKEN), f"`{PYTHON} -c {BROKEN}` exited 3: broken"),
    ],
    ids=["missing-program", "non-zero-exit"],
)
def test_a_program_that_fails_within_the_wait_raises_an_error_that_names_it(command: list[str], message: str) -> None:
    with pytest.raises(YesMergeError, match=re.escape(message)):
        run_or_leave_running(command, CALL_TIMEOUT)


#: The Python source of a program that does nothing and exits 0.
SUCCEEDS = "pass"


def test_a_program_that_succeeds_within_the_wait_returns() -> None:
    run_or_leave_running(python_command(SUCCEEDS), CALL_TIMEOUT)


#: How long a test waits for a detached program to end.
_DETACHED_END_SECONDS = 10.0


def _wait_until_released(output: Path) -> None:
    """Wait until the wrapper has written the line of the exit status to `output`, which it writes
    last, and then until no process holds `output`."""
    deadline = time.monotonic() + _DETACHED_END_SECONDS
    while DETACHED_EXIT_LINE not in output.read_text(encoding="utf-8"):
        assert time.monotonic() < deadline, f"{output} holds no exit status"
        time.sleep(0.05)
    deadline = time.monotonic() + _DETACHED_END_SECONDS
    while holders(output, CALL_TIMEOUT):
        assert time.monotonic() < deadline, f"a process still holds {output}"
        time.sleep(0.05)


#: The file whose creation lets the program of `WAITS_FOR_ITS_RELEASE` exit.
RELEASE_FILE = "release"
#: The Python source of a program that writes its id and its folder, waits until the file
#: `RELEASE_FILE` exists, and exits 3.
WAITS_FOR_ITS_RELEASE = (
    "import os, pathlib, time\n"
    "print(os.getpid())\n"
    "print(os.getcwd(), flush=True)\n"
    f"while not pathlib.Path({RELEASE_FILE!r}).exists(): time.sleep(0.05)\n"
    "raise SystemExit(3)\n"
)


def test_a_detached_program_is_no_descendant_of_its_starter_and_ends_its_output_with_its_exit_status(
    tmp_path: Path,
) -> None:
    """Windows keeps the id of the process that started a process as its parent, also outside the
    starter's Job object, so the test reads the lineage only on POSIX. On Windows,
    `test_on_windows_a_detached_wrapper_breaks_away_from_the_job_object_unless_the_job_object_forbids_it`
    holds the start outside the Job object."""
    output = tmp_path / "out"
    start_detached(python_command(WAITS_FOR_ITS_RELEASE), tmp_path, output, purpose=PURPOSE)
    try:
        assert holders(output, CALL_TIMEOUT)
        pid = int(_first_line_of(output))
        if sys.platform != "win32":
            assert os.getpid() not in lineage(pid, process_table(CALL_TIMEOUT))
    finally:
        (tmp_path / RELEASE_FILE).touch()
    _wait_until_released(output)
    assert output.read_text(encoding="utf-8") == f"{pid}\n{tmp_path.resolve()}\nexit status 3\n"
    [line] = tool_runs()
    assert (line["program"], line["purpose"], line["pr"], line["end"], line["exit_status"], line["log"]) == (
        PYTHON,
        "the test run",
        7,
        "exit",
        3,
        str(output),
    )


#: The output file of a detached program that the tests name and never write.
DETACHED_OUTPUT = Path("/x/out")


@pytest.mark.parametrize(
    ("shell_status", "end", "exit_status", "signal_name"),
    [
        ("3", "exit", 3, None),
        ("128", "exit", 128, None),
        pytest.param("137", "signal", -9, "SIGKILL", marks=only_on_posix),
    ],
    ids=["exit", "exit-128", "killed"],
)
def test_the_end_of_a_detached_program_reads_a_shell_status_past_128_as_a_kill_by_a_signal(  # noqa: PLR0913 -- the values of the cases
    shell_status: str, end: str, exit_status: int, signal_name: str | None
) -> None:
    """Windows has no signals, and `test_the_end_of_a_detached_program_on_windows_reads_every_status_as_an_exit`
    holds its case of a status past 128."""
    start = DetachedStart(program="codex", purpose=PURPOSE, started=time.time() - 5, output=DETACHED_OUTPUT)
    log_detached_end([start.model_dump_json(), shell_status])
    [line] = tool_runs()
    assert (line["end"], line["exit_status"], line["signal"], line["purpose"], line["log"]) == (
        end,
        exit_status,
        signal_name,
        "the test run",
        str(DETACHED_OUTPUT),
    )
    duration = line["duration_s"]
    assert isinstance(duration, float)
    assert duration >= 5


def test_a_detached_program_that_cannot_start_ends_its_output_with_the_shell_s_exit_status(tmp_path: Path) -> None:
    output = tmp_path / "out"
    start_detached(["yesmerge-no-such-program"], tmp_path, output, purpose=PURPOSE)
    _wait_until_released(output)
    assert output.read_text(encoding="utf-8").endswith("exit status 127\n")


def _first_line_of(output: Path) -> str:
    deadline = time.monotonic() + _DETACHED_END_SECONDS
    while "\n" not in output.read_text(encoding="utf-8"):
        assert time.monotonic() < deadline, f"{output} holds no line"
        time.sleep(0.05)
    return output.read_text(encoding="utf-8").splitlines()[0]


_PROMPT_VARIABLE_NAMES = ("GIT_TERMINAL_PROMPT", "GIT_SSH_COMMAND", "GH_PROMPT_DISABLED")


def _program_that_prints_the_prompt_variables(folder: Path, name: str) -> None:
    source = f"import os; print('|'.join(os.environ.get(name, 'unset') for name in {_PROMPT_VARIABLE_NAMES!r}))"
    write_program(folder, name, source)


@pytest.mark.parametrize(
    ("program", "environment", "printed"),
    [
        ("git", None, "0|ssh -o BatchMode=yes|unset"),
        ("gh", None, "unset|unset|1"),
        ("git", {"GIT_SSH_COMMAND": "ssh -i own-key"}, "0|ssh -i own-key -o BatchMode=yes|unset"),
        ("git", {"GIT_TERMINAL_PROMPT": "1"}, "0|ssh -o BatchMode=yes|unset"),
        ("gh", {"GH_PROMPT_DISABLED": "0"}, "unset|unset|1"),
        ("yesmerge-probe", None, "unset|unset|unset"),
    ],
    ids=[
        "git",
        "gh",
        "git-adds-batch-mode-to-the-callers-ssh-command",
        "git-overrides-the-callers-prompt",
        "gh-overrides-the-callers-prompt",
        "another-program",
    ],
)
def test_git_and_gh_run_with_their_prompts_off(  # noqa: PLR0913
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str, environment: dict[str, str] | None, printed: str
) -> None:
    for variable in _PROMPT_VARIABLE_NAMES:
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    _program_that_prints_the_prompt_variables(tmp_path, program)
    if environment is not None:
        environment = {**environment, "PATH": os.environ["PATH"]}
    assert run([program], CALL_TIMEOUT, environment=environment) == printed
    assert answer_or_none([program], CALL_TIMEOUT) == run([program], CALL_TIMEOUT)


def test_a_logged_run_writes_its_end_and_its_seconds_to_the_first_output(tmp_path: Path) -> None:
    log = tmp_path / "arm.log"
    late = python_command("import time; time.sleep(1.5); print('late'); raise SystemExit(2)")
    assert run_to_log(late, tmp_path, {}, log, purpose=PURPOSE) == 2
    [line] = tool_runs()
    assert (line["level"], line["program"], line["purpose"], line["pr"], line["end"], line["exit_status"]) == (
        "INFO",
        PYTHON,
        "the test run",
        7,
        "exit",
        2,
    )
    first_output, duration = line["first_output_s"], line["duration_s"]
    assert isinstance(first_output, float)
    assert isinstance(duration, float)
    assert 1.0 <= first_output <= duration
    assert line["log"] == str(log)


def test_a_logged_run_that_writes_nothing_has_no_seconds_to_the_first_output(tmp_path: Path) -> None:
    assert run_to_log(python_command(SUCCEEDS), tmp_path, {}, tmp_path / "arm.log", purpose=PURPOSE) == 0
    [line] = tool_runs()
    assert line["first_output_s"] is None


@pytest.mark.parametrize(
    ("source", "time_limit", "first_output_limit", "end"),
    [(STARTED_SLEEPER, 0.5, None, "timeout"), (SLEEPER, 60.0, 0.5, "no-output")],
    ids=["time-limit", "first-output-limit"],
)
def test_a_logged_run_killed_at_a_limit_writes_the_limit_as_its_end(  # noqa: PLR0913 -- the values of the cases
    tmp_path: Path, source: str, time_limit: float, first_output_limit: float | None, end: str
) -> None:
    with pytest.raises(RunTimedOutError):
        run_to_log(
            python_command(source),
            tmp_path,
            {},
            tmp_path / "arm.log",
            purpose=PURPOSE,
            time_limit=time_limit,
            first_output_limit=first_output_limit,
        )
    [line] = tool_runs()
    assert (line["level"], line["end"], line["signal"], line["exit_status"]) == (
        "WARNING",
        end,
        KILLED_SIGNAL_NAME,
        KILLED_STATUS,
    )


def test_a_short_call_gets_a_line_only_when_it_times_out_or_a_signal_kills_it() -> None:
    """On Windows, the end of a program by `os.kill` is an exit with a status, which gets no line."""
    run(python_command(SUCCEEDS), CALL_TIMEOUT)
    with pytest.raises(CommandTimedOutError):
        run(python_command(SLEEPER), 0.1)
    with pytest.raises(YesMergeError):
        run(python_command(ENDS_ITSELF), CALL_TIMEOUT)
    with pytest.raises(YesMergeError):
        run_or_leave_running(python_command(ENDS_ITSELF), CALL_TIMEOUT)
    run_or_leave_running(python_command(SUCCEEDS), CALL_TIMEOUT)
    lines = [(line["program"], line["purpose"], line["end"], line["level"], line["signal"]) for line in tool_runs()]
    kills = [] if sys.platform == "win32" else [(PYTHON, None, "signal", "WARNING", "SIGTERM")] * 2
    assert lines == [(PYTHON, None, "timeout", "WARNING", None), *kills]


class DescheduledClock:
    """The clock of `run_to_log` in a process that the system does not schedule for a while after its
    first look at the time: the second look waits `pause` seconds and then reads 100 s later than the
    real clock, past every limit of the test."""

    def __init__(self, pause: float) -> None:
        self.pause = pause
        self.looks = 0
        self.time = time.time

    def monotonic(self) -> float:
        self.looks += 1
        if self.looks == 1:
            return time.monotonic()
        if self.looks == 2:  # noqa: PLR2004 -- the second look is the one after the pause
            time.sleep(self.pause)
        return time.monotonic() + 100


def test_a_logged_run_that_exits_before_its_limit_while_the_caller_waits_unscheduled_returns_its_exit_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run still runs at the first look, exits during the pause, and the next look reads past the
    time limit. The run ended by itself, so the call returns its exit status."""
    monkeypatch.setattr(command_module, "time", DescheduledClock(pause=2.0))
    log = tmp_path / "arm.log"
    exits_later = python_command("import time; time.sleep(1.2); raise SystemExit(5)")
    assert run_to_log(exits_later, tmp_path, {}, log, purpose=PURPOSE, time_limit=10.0) == 5
    [line] = tool_runs()
    assert (line["end"], line["exit_status"]) == ("exit", 5)


@only_on_posix
def test_the_kill_of_a_group_whose_every_process_is_an_unreaped_zombie_returns_the_exit_status() -> None:
    """macOS answers EPERM, and Linux delivers the signal, for a group of zombies. Windows has neither
    process groups nor zombies."""
    process = subprocess.Popen(["sh", "-c", "exit 5"], process_group=0)
    os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
    assert command_module._ended_group(ChildGroup(process, None)) == 5  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("line", "status"),
    [("exit status 0", 0), ("exit status 127", 127), ("downloading", None), ("exit status", None)],
)
def test_the_exit_status_of_a_detached_command_comes_only_from_its_exit_line(line: str, status: int | None) -> None:
    assert detached_exit_status(line) == status


def is_the_answer(line: str) -> bool:
    return line.startswith("answer")


#: The Python source of a server that writes a notice, answers after a delay, and exits at the end of
#: its input, also before its answer, as `codex app-server` does. It exits by `os._exit`, because the
#: normal shutdown of Python flushes the standard output, and aborts with SIGABRT while the thread of
#: the answer still holds the output.
DELAYED_SERVER = (
    "import os, sys, threading, time\n"
    "first = sys.stdin.readline().strip()\n"
    "print('notice', flush=True)\n"
    "second = sys.stdin.readline().strip()\n"
    "def answer():\n"
    "    time.sleep(0.2)\n"
    "    print(f'answer to {first} and {second}', flush=True)\n"
    "threading.Thread(target=answer, daemon=True).start()\n"
    "sys.stdin.read()\n"
    "os._exit(0)\n"
)
#: The Python source that makes a write of a thread other than the main thread hold the standard output
#: until the process ends. So the thread of `DELAYED_SERVER` always holds the output when the server
#: exits.
HELD_OUTPUT = (
    "import io, sys, threading\n"
    "class HeldOutput(io.FileIO):\n"
    "    def write(self, data):\n"
    "        count = super().write(data)\n"
    "        if threading.current_thread() is not threading.main_thread():\n"
    "            threading.Event().wait()\n"
    "        return count\n"
    "sys.stdout = io.TextIOWrapper(io.BufferedWriter(HeldOutput(1, 'w')))\n"
)
#: The Python source of a server that writes a notice and then sleeps.
NOTICE_SLEEPER = f"print('notice', flush=True); {SLEEPER}"


@pytest.mark.parametrize("server", [DELAYED_SERVER, HELD_OUTPUT + DELAYED_SERVER], ids=["free-output", "held-output"])
def test_the_answer_line_keeps_the_input_open_until_the_answer_and_skips_the_other_lines(server: str) -> None:
    started = time.monotonic()
    line = command_module.answer_line(python_command(server), "one\ntwo\n", CALL_TIMEOUT, is_the_answer)
    assert line == "answer to one and two"
    assert time.monotonic() - started < CALL_TIMEOUT
    assert tool_runs() == []


def test_a_server_that_stays_after_its_answer_is_killed_at_the_timeout() -> None:
    staying = python_command(f"print('answer', flush=True); {SLEEPER}")
    line = command_module.answer_line(staying, "", START_MARGIN, is_the_answer)
    assert line == "answer"
    assert tool_runs() == []


@pytest.mark.parametrize(
    ("source", "timeout", "error", "message"),
    [
        (
            "print('notice'); raise SystemExit(3)",
            CALL_TIMEOUT,
            YesMergeError,
            "exited 3: the output ended before the answer",
        ),
        (NOTICE_SLEEPER, 0.2, CommandTimedOutError, "did not answer within 0.2 s"),
    ],
    ids=["exit-before-the-answer", "no-answer"],
)
def test_a_server_without_an_answer_raises_an_error_that_names_it(  # noqa: PLR0913 -- one parameter per column of the cases
    source: str, timeout: float, error: type[YesMergeError], message: str
) -> None:
    with pytest.raises(YesMergeError, match=re.escape(f"`{PYTHON} -c {source}` {message}")) as raised:
        command_module.answer_line(python_command(source), "request\n", timeout, is_the_answer)
    assert type(raised.value) is error


def test_the_timeout_of_a_server_gets_a_line_in_the_log_of_tool_runs() -> None:
    with pytest.raises(CommandTimedOutError):
        command_module.answer_line(python_command(SLEEPER), "", 0.2, is_the_answer)
    assert [(line["program"], line["end"]) for line in tool_runs()] == [(PYTHON, "timeout")]


def test_a_server_that_cannot_start_raises_an_error_that_names_it() -> None:
    with pytest.raises(YesMergeError, match="`yesmerge-no-such-program` could not start"):
        command_module.answer_line(["yesmerge-no-such-program"], "", CALL_TIMEOUT, is_the_answer)


def test_a_line_that_is_not_utf_8_reaches_the_test_of_the_answer() -> None:
    source = r"import sys; sys.stdout.buffer.write(b'answer \xff\n')"
    line = command_module.answer_line(python_command(source), "", CALL_TIMEOUT, is_the_answer)
    assert line == "answer \ufffd"


@only_on_posix
def test_a_server_that_a_signal_kills_before_its_answer_gets_a_line_in_the_log_of_tool_runs() -> None:
    """Windows has no signals: there the end of a program by another process is an exit with a status."""
    with pytest.raises(YesMergeError, match="exited -9: the output ended before the answer"):
        command_module.answer_line(["sh", "-c", "kill -9 $$"], "", CALL_TIMEOUT, is_the_answer)
    assert [(line["program"], line["exit_status"]) for line in tool_runs()] == [("sh", -9)]


@pytest.fixture
def as_on_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the command module take the Windows branch of each choice by the platform."""
    monkeypatch.setattr(command_module, "current_platform", lambda: "windows")


@pytest.fixture
def as_on_posix(monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the command module take the POSIX branch of each choice by the platform."""
    monkeypatch.setattr(command_module, "current_platform", lambda: "linux")


#: The text of a shim that pnpm writes, which starts node by `%~dp0` and not by `%_prog%`.
PNPM_SHIM = '@SETLOCAL\r\n@IF EXIST "%~dp0\\node.exe" (\r\n  "%~dp0\\node.exe"  "%~dp0\\cli.js" %*\r\n)\r\n'
#: The command line of the shim that npm 10 writes for Codex, after its lines that set `dp0` and `_prog`.
NPM_SHIM_LINE = (
    'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
    '"%dp0%\\node_modules\\@openai\\codex\\bin\\codex.js" %*'
)
#: A shim of npm 10 for Codex, as npm writes it with Windows line ends.
NPM_SHIM = (
    "@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\nSETLOCAL\r\nCALL :find_dp0\r\n\r\n"
    'IF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n  SET "_prog=node"\r\n'
    f"  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n)\r\n\r\n{NPM_SHIM_LINE}\r\n"
)
#: The path of the Codex script under the folder of `NPM_SHIM`.
CODEX_SCRIPT = Path("node_modules/@openai/codex/bin/codex.js")


def write_shim(folder: Path, name: str, text: str) -> Path:
    """Write the shim `name` with `text` into `folder`, and return its path."""
    folder.mkdir(parents=True, exist_ok=True)
    shim = folder / name
    shim.write_text(text, encoding="utf-8", newline="")
    return shim


@pytest.mark.parametrize(
    ("folder", "name"),
    [("npm", "codex.CMD"), ("A B", "run.bat")],
    ids=["cmd-shim", "bat-shim-under-a-space"],
)
def test_on_windows_a_shim_that_npm_did_not_write_runs_through_cmd(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path, folder: str, name: str
) -> None:
    shim = str(write_shim(tmp_path / folder, name, PNPM_SHIM))
    quoted = f'"{shim}"' if " " in shim else shim
    monkeypatch.setattr(command_module, "program_on_path", lambda _program, path=None: shim)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    monkeypatch.setenv("COMSPEC", "C:/Windows/cmd.exe")
    assert (
        command_module.runnable(["codex", "exec", "Reply with exactly: OK"])
        == f'"C:/Windows/cmd.exe" /d /s /c "{quoted} exec "Reply with exactly: OK""'
    )


def test_on_windows_a_program_runs_by_its_full_path(monkeypatch: pytest.MonkeyPatch, as_on_windows: None) -> None:
    paths: list[str | None] = []

    def on_the_path(_program: str, path: str | None = None) -> str | None:
        paths.append(path)
        return "C:/Git/cmd/git.exe"

    monkeypatch.setattr(command_module, "program_on_path", on_the_path)
    assert command_module.runnable(["codex", "exec", "Reply with exactly: OK"], {"PATH": "C:/npm"}) == [
        "C:/Git/cmd/git.exe",
        "exec",
        "Reply with exactly: OK",
    ]
    assert paths == ["C:/npm"]


def test_on_windows_a_program_that_the_path_does_not_hold_raises_as_its_start_would(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None
) -> None:
    """Windows would search the current folder for the bare name, so the name never reaches the start."""
    monkeypatch.setattr(command_module, "program_on_path", lambda _program, path=None: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(FileNotFoundError, match="no folder of the PATH holds the program: 'codex'"):
        command_module.runnable(["codex", "exec", "-"], {"PATH": "C:/npm"})


def test_on_windows_a_run_of_a_program_that_the_path_does_not_hold_names_the_program(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path
) -> None:
    monkeypatch.setattr(command_module, "program_on_path", lambda _program, path=None: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(
        YesMergeError, match=re.escape("`codex --version` could not start: [Errno 2] no folder of the PATH")
    ):
        command_module.run(["codex", "--version"], CALL_TIMEOUT, folder=tmp_path)


@pytest.mark.parametrize(
    ("shim_text", "node_beside", "node_on_path", "expected_node"),
    [
        (NPM_SHIM, True, "C:/node/node.exe", "beside"),
        (NPM_SHIM, False, "C:/node/node.exe", "C:/node/node.exe"),
        (
            NPM_SHIM_LINE.removeprefix("endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & ") + "\n",
            False,
            "C:/node/node.exe",
            "C:/node/node.exe",
        ),
    ],
    ids=["node-beside-the-shim", "node-on-the-path", "shim-of-an-older-npm"],
)
def test_on_windows_an_npm_shim_runs_its_script_on_node_with_every_argument_unchanged(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch,
    as_on_windows: None,
    tmp_path: Path,
    shim_text: str,
    node_beside: bool,
    node_on_path: str,
    expected_node: str,
) -> None:
    shim = write_shim(tmp_path, "codex.cmd", shim_text)
    (tmp_path / CODEX_SCRIPT).parent.mkdir(parents=True)
    (tmp_path / CODEX_SCRIPT).write_text("", encoding="utf-8")
    if node_beside:
        (tmp_path / "node.exe").write_text("", encoding="utf-8")
    searched: list[tuple[str, str | None]] = []

    def on_the_path(name: str, path: str | None = None) -> str | None:
        searched.append((name, path))
        return str(shim) if name == "codex" else node_on_path

    monkeypatch.setattr(command_module, "program_on_path", on_the_path)
    prompt = 'Review "Fix A & B"\nat 100% | ^ <in >out !x!\r\n'
    node = str(tmp_path / "node.exe") if expected_node == "beside" else expected_node
    assert command_module.runnable(["codex", "exec", prompt], {"PATH": "C:/npm"}) == [
        node,
        str(tmp_path / CODEX_SCRIPT),
        "exec",
        prompt,
    ]
    assert searched == [("codex", "C:/npm")] + ([] if node_beside else [("node.exe", "C:/npm")])


def test_on_windows_an_npm_shim_without_a_node_on_the_path_raises_as_its_start_would(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path
) -> None:
    """Windows would search the current folder for the bare name `node.exe`."""
    shim = str(write_shim(tmp_path, "codex.cmd", NPM_SHIM))
    (tmp_path / CODEX_SCRIPT).parent.mkdir(parents=True)
    (tmp_path / CODEX_SCRIPT).write_text("", encoding="utf-8")
    monkeypatch.setattr(command_module, "program_on_path", lambda name, path=None: shim if name == "codex" else None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(FileNotFoundError, match="no folder of the PATH holds the program: 'node.exe'"):
        command_module.runnable(["codex", "exec", "-"])


@pytest.mark.parametrize(
    ("shim_text", "script_written"),
    [
        (NPM_SHIM, False),
        (NPM_SHIM.replace('"%_prog%"  "%dp0%', '"%_prog%" --no-warnings "%dp0%'), True),
        (PNPM_SHIM, True),
    ],
    ids=["script-missing", "node-option", "pnpm-shim"],
)
def test_on_windows_a_shim_that_names_no_script_file_alone_refuses_a_prompt_of_many_lines(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path, shim_text: str, script_written: bool
) -> None:
    shim = str(write_shim(tmp_path, "codex.cmd", shim_text))
    if script_written:
        (tmp_path / CODEX_SCRIPT).parent.mkdir(parents=True)
        (tmp_path / CODEX_SCRIPT).write_text("", encoding="utf-8")
    monkeypatch.setattr(command_module, "program_on_path", lambda _program, path=None: shim)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(YesMergeError, match=re.escape(f"`{shim}` runs through cmd, which would change")):
        command_module.runnable(["codex", "exec", "two\nlines"])


def test_on_posix_a_program_runs_as_the_command_names_it(as_on_posix: None) -> None:
    assert command_module.runnable(["codex", "exec", "-"]) == ["codex", "exec", "-"]


@pytest.mark.parametrize(
    ("own_session", "options"),
    [(False, {"process_group": 0}), (True, {"start_new_session": True})],
    ids=["process-group", "session"],
)
def test_on_posix_a_new_group_is_a_process_group_or_a_session(
    as_on_posix: None, own_session: bool, options: dict[str, object]
) -> None:
    assert command_module.new_group(own_session=own_session) == options


@pytest.mark.parametrize(("low_priority", "priority_class"), [(False, 0), (True, 0x00004000)], ids=["normal", "low"])
def test_on_windows_a_new_group_starts_the_child_suspended_without_a_window(
    as_on_windows: None, low_priority: bool, priority_class: int
) -> None:
    suspended_without_window = 0x00000200 | 0x08000000 | 0x00000004
    assert command_module.new_group(own_session=True, low_priority=low_priority) == {
        "creationflags": suspended_without_window | priority_class
    }


def test_on_posix_a_command_at_low_priority_runs_under_nice(as_on_posix: None) -> None:
    assert command_module.at_low_priority(["bash", "-lc", "make test"]) == [
        "nice",
        "-n",
        "10",
        "bash",
        "-lc",
        "make test",
    ]


def test_on_windows_a_command_at_low_priority_stays_as_it_is(as_on_windows: None) -> None:
    assert command_module.at_low_priority(["bash", "-lc", "make test"]) == ["bash", "-lc", "make test"]


@pytest.mark.parametrize("low_priority", [False, True], ids=["normal", "low"])
def test_a_logged_run_at_low_priority_runs_with_its_children_at_low_priority(
    tmp_path: Path, low_priority: bool
) -> None:
    log = tmp_path / "check.log"
    status = run_to_log(
        python_command(PRIORITIES_OF_A_FAMILY), tmp_path, {}, log, purpose=PURPOSE, low_priority=low_priority
    )
    assert status == 0
    own = int(psutil.Process().nice())
    priorities = log.read_text(encoding="utf-8").split()
    assert [has_run_priority(int(priority), own, low_priority) for priority in priorities] == [True, True]


@only_on_posix
def test_a_logged_run_at_low_priority_on_a_machine_without_nice_names_nice(tmp_path: Path) -> None:
    """Windows sets the priority by the start options of the program, and needs no `nice`."""
    with pytest.raises(YesMergeError, match=r"`nice -n 10 sh -c true` could not start: .*'nice'"):
        run_to_log(
            ["sh", "-c", "true"],
            tmp_path,
            {"PATH": str(tmp_path)},
            tmp_path / "check.log",
            purpose=PURPOSE,
            low_priority=True,
        )


def test_on_windows_a_child_that_cannot_join_a_job_object_ends_and_raises(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None
) -> None:
    def refused(_pid: int, *, allow_breakaway: bool) -> int:
        raise OSError(5, "Access is denied")

    monkeypatch.setattr(job_objects, "job_of_suspended", refused)
    process = subprocess.Popen(python_command(SLEEPER))
    with pytest.raises(YesMergeError, match=re.escape("`sleep 30` could not join a Job object: [Errno 5] Access")):
        command_module.join_group(process, ["sleep", "30"])
    assert process.returncode is not None


class FakeJobObjects:
    """The Job object functions of Windows, as calls that the test reads, with a Job object that
    holds `active` processes until the test's `empties_after` reads of its count."""

    def __init__(self, empties_after: int) -> None:
        self.calls: list[tuple[str, int]] = []
        self.counts_left = empties_after

    def end_job(self, job: int, exit_status: int) -> None:
        self.calls.append(("end", exit_status))

    def active_processes(self, job: int) -> int:
        self.calls.append(("count", job))
        self.counts_left -= 1
        return max(self.counts_left, 0)

    def close_job(self, job: int) -> None:
        self.calls.append(("close", job))


@pytest.fixture
def fake_jobs(monkeypatch: pytest.MonkeyPatch) -> FakeJobObjects:
    jobs = FakeJobObjects(empties_after=2)
    for name in ("end_job", "active_processes", "close_job"):
        monkeypatch.setattr(job_objects, name, getattr(jobs, name))
    monkeypatch.setattr(command_module, "_GROUP_CHECK_SECONDS", 0)
    return jobs


def test_the_end_of_a_group_on_windows_ends_its_job_object_with_the_killed_status(fake_jobs: FakeJobObjects) -> None:
    command_module.end_group(ChildGroup(subprocess.Popen(python_command(SUCCEEDS)), job=41), grace_seconds=5)
    assert fake_jobs.calls == [("end", command_module.KILLED_EXIT_STATUS)]


@pytest.mark.parametrize(
    ("wait_seconds", "calls"),
    [(None, [("close", 41)]), (60.0, [("count", 41), ("count", 41), ("close", 41)]), (-1.0, [("close", 41)])],
    ids=["at-once", "until-empty", "past-the-limit"],
)
def test_the_close_of_a_group_on_windows_waits_until_its_job_object_is_empty_or_the_limit_passes(
    fake_jobs: FakeJobObjects, wait_seconds: float | None, calls: list[tuple[str, int]]
) -> None:
    process = subprocess.Popen(python_command(SUCCEEDS))
    process.wait()
    wait_until = None if wait_seconds is None else time.monotonic() + wait_seconds
    command_module.close_group(ChildGroup(process, job=41), wait_until=wait_until)
    assert fake_jobs.calls == calls


def test_the_close_of_a_group_on_posix_does_nothing(fake_jobs: FakeJobObjects) -> None:
    process = subprocess.Popen(python_command(SUCCEEDS))
    process.wait()
    command_module.close_group(ChildGroup(process, job=None), wait_until=math.inf)
    assert fake_jobs.calls == []


@pytest.mark.parametrize(
    ("source", "deadline", "answer"),
    [
        ("print('notice'); print('answer one'); print('after')", CALL_TIMEOUT, "answer one"),
        ("import sys; print('notice'); sys.stdout.write('answer')", CALL_TIMEOUT, None),
        (NOTICE_SLEEPER, 0.2, CommandTimedOutError),
    ],
    ids=["answer", "end-before-the-answer", "no-answer"],
)
def test_the_reader_of_windows_gives_the_first_answer_of_its_lines(
    source: str, deadline: float, answer: str | type[CommandTimedOutError] | None
) -> None:
    """The reader of Windows reads the lines by a thread, and a last line without its end is no line."""
    with subprocess.Popen(python_command(source), stdout=subprocess.PIPE) as server:
        assert server.stdout is not None
        lines = command_module._lines_by_thread(server.stdout, time.monotonic() + deadline)  # pyright: ignore[reportPrivateUsage]
        if isinstance(answer, type):
            with pytest.raises(answer):
                command_module._first_answer(lines, is_the_answer)  # pyright: ignore[reportPrivateUsage]
            server.kill()
        else:
            assert command_module._first_answer(lines, is_the_answer) == answer  # pyright: ignore[reportPrivateUsage]


def _not_executable(folder: Path) -> str:
    """Write into `folder` a program file that the system cannot run, and return its path: a file
    without the right to run on POSIX, and a file that holds no program on Windows."""
    program = folder / "not-executable.exe"
    program.write_text("#!/bin/sh\n", encoding="utf-8")
    return str(program)


@pytest.mark.parametrize(
    ("program", "status"),
    [
        ("yesmerge-no-such-program", "127"),
        ("not-executable", "126"),
        pytest.param("killed", "137", marks=only_on_posix),
    ],
    ids=["missing", "cannot-run", "killed-by-a-signal"],
)
def test_a_detached_program_ends_its_output_with_the_status_that_a_shell_gives(
    tmp_path: Path, program: str, status: str
) -> None:
    """Windows has no signals, so the case of a kill by a signal runs only on POSIX."""
    commands = {"not-executable": [_not_executable(tmp_path)], "killed": ["sh", "-c", "kill -9 $$"]}
    output = tmp_path / "out"
    start_detached(commands.get(program, [program]), tmp_path, output, purpose=PURPOSE)
    _wait_until_released(output)
    assert output.read_text(encoding="utf-8").endswith(f"exit status {status}\n")


def test_the_end_of_a_detached_program_on_windows_reads_every_status_as_an_exit(as_on_windows: None) -> None:
    start = DetachedStart(program="codex", purpose=PURPOSE, started=time.time(), output=Path("/x/out"))
    log_detached_end([start.model_dump_json(), "3221225786"])
    [line] = tool_runs()
    assert (line["end"], line["exit_status"], line["signal"]) == ("exit", 3221225786, None)


def test_on_windows_the_replacement_of_this_process_exits_with_the_status_of_the_new_program(
    as_on_windows: None,
) -> None:
    with pytest.raises(SystemExit) as raised:
        command_module.replace_this_process(sys.executable, ["python", "-c", "raise SystemExit(4)"])
    assert raised.value.code == 4


def test_on_windows_a_child_that_joins_its_job_object_keeps_the_job_s_handle(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None
) -> None:
    monkeypatch.setattr(job_objects, "job_of_suspended", lambda _pid, **_options: 41)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    process = subprocess.Popen(python_command(SUCCEEDS))
    assert command_module.join_group(process, ["true"]) == ChildGroup(process, 41)
    process.wait()


class FakeStarts:
    """The starts of `subprocess.Popen` on Windows, by their start options, of which the first
    `refusals` raise the error that an outer Job object gives."""

    def __init__(self, refusals: int, winerror: int | None = 5) -> None:
        self.flags: list[int] = []
        self.refusals = refusals
        self.winerror = winerror

    def __call__(self, wrapper: list[str], **options: object) -> None:
        creationflags = options["creationflags"]
        assert isinstance(creationflags, int)
        self.flags.append(creationflags)
        if len(self.flags) <= self.refusals:
            refused = PermissionError(13, "Access is denied")
            refused.winerror = self.winerror  # pyright: ignore[reportAttributeAccessIssue]
            raise refused


#: The start options of a detached wrapper on Windows, with and without the breakaway of its Job object.
DETACHED = 0x00000008 | 0x00000200 | 0x01000000
INSIDE_THE_JOB = 0x00000008 | 0x00000200


@pytest.mark.parametrize(
    ("refusals", "flags"), [(0, [DETACHED]), (1, [DETACHED, INSIDE_THE_JOB])], ids=["breaks-away", "stays-inside"]
)
def test_on_windows_a_detached_wrapper_breaks_away_from_the_job_object_unless_the_job_object_forbids_it(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path, refusals: int, flags: list[int]
) -> None:
    starts = FakeStarts(refusals)
    monkeypatch.setattr(subprocess, "Popen", starts)
    start_detached(["codex", "--version"], tmp_path, tmp_path / "out", purpose=PURPOSE)
    assert starts.flags == flags


def test_on_windows_a_detached_wrapper_refused_for_another_reason_raises(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path
) -> None:
    monkeypatch.setattr(subprocess, "Popen", FakeStarts(refusals=1, winerror=None))
    with pytest.raises(YesMergeError, match="`codex --version` could not start"):
        start_detached(["codex", "--version"], tmp_path, tmp_path / "out", purpose=PURPOSE)


@pytest.mark.parametrize(
    ("folder", "code", "message"),
    [
        ("missing", None, "could not start"),
        pytest.param(".", "raise SystemExit(3)", "exited 3", marks=only_on_posix),
    ],
    ids=["wrapper-cannot-start", "wrapper-fails"],
)
def test_a_detached_wrapper_that_cannot_start_or_fails_raises_an_error_that_names_the_command(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, folder: str, code: str | None, message: str
) -> None:
    """On Windows the start does not wait for the wrapper, so the case of a wrapper that fails runs
    only on POSIX."""
    if code is not None:
        monkeypatch.setattr(command_module, "_DETACHED_WRAPPER_CODE", code)
    with pytest.raises(YesMergeError, match=re.escape(f"`codex --version` {message}")):
        start_detached(["codex", "--version"], tmp_path / folder, tmp_path / "out", purpose=PURPOSE)


@pytest.mark.parametrize(
    ("program", "status"),
    [
        ("exit", 3),
        ("yesmerge-no-such-program", 127),
        ("not-executable", 126),
        pytest.param("killed", 137, marks=only_on_posix),
    ],
    ids=["exit", "missing", "cannot-run", "killed"],
)
def test_the_wrapper_gives_the_status_of_its_command_as_a_shell_does(tmp_path: Path, program: str, status: int) -> None:
    """Windows has no signals, so the case of a kill by a signal runs only on POSIX."""
    commands = {
        "exit": python_command("raise SystemExit(3)"),
        "not-executable": [_not_executable(tmp_path)],
        "killed": ["sh", "-c", "kill -9 $$"],
    }
    assert command_module._shell_status(commands.get(program, [program])) == status  # pyright: ignore[reportPrivateUsage]


def test_the_wrapper_on_windows_writes_the_end_of_its_command_without_a_fork(
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(command_module, "_shell_status", lambda _command: 5)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    start = DetachedStart(program="codex", purpose=PURPOSE, started=time.time(), output=Path("/x/out"))
    command_module.run_detached([start.model_dump_json(), "codex", "--version"])
    assert capsys.readouterr().out == "exit status 5\n"
    assert [(line["program"], line["exit_status"]) for line in tool_runs()] == [("codex", 5)]


def test_a_short_call_past_its_timeout_ends_with_every_process_that_holds_its_output(tmp_path: Path) -> None:
    """A grandchild that holds the output open ends with the call, so the call returns at its timeout."""
    started = time.monotonic()
    with pytest.raises(CommandTimedOutError):
        run(python_command(HANGING_FAMILY, IDS_FILE), START_MARGIN, folder=tmp_path)
    assert time.monotonic() - started < 10
    assert _running_after_the_kill(tmp_path / IDS_FILE) == [False, False]


@pytest.mark.parametrize(
    ("folder", "argument"),
    [
        *(
            ("npm", argument)
            for argument in [
                "two\nlines",
                'a "quoted" title',
                "%PATH%",
                "Fix A & B",
                "a | b",
                "<in",
                ">out",
                "^",
                "!x!",
                "end\r",
            ]
        ),
        ("100%", "-"),
    ],
)
def test_on_windows_a_shim_path_or_argument_that_cmd_would_change_raises(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, tmp_path: Path, folder: str, argument: str
) -> None:
    shim = str(write_shim(tmp_path / folder, "codex.cmd", PNPM_SHIM))
    monkeypatch.setattr(command_module, "program_on_path", lambda _program, path=None: shim)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(YesMergeError, match=re.escape(f"`{shim}` runs through cmd, which would change")):
        command_module.runnable(["codex", "exec", argument])


def test_on_windows_a_program_file_takes_any_argument(monkeypatch: pytest.MonkeyPatch, as_on_windows: None) -> None:
    monkeypatch.setattr(command_module, "program_on_path", lambda _program, path=None: "C:/Program Files/codex.exe")  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    assert command_module.runnable(["codex", "exec", "two\nlines & more"]) == [
        "C:/Program Files/codex.exe",
        "exec",
        "two\nlines & more",
    ]


#: The Python source of a server that starts a child that holds its output, writes the child's id to
#: the file of its first argument, and exits.
LEAVES_A_CHILD = (
    "import subprocess, sys\n"
    f"child = subprocess.Popen([sys.executable, '-c', {SLEEPER!r}], stdout=sys.stdout)\n"
    "with open(sys.argv[1], 'w', encoding='utf-8') as file: file.write(str(child.pid))\n"
)


def test_a_server_read_that_ends_without_an_answer_ends_the_process_that_the_server_left(tmp_path: Path) -> None:
    """A server that exits while its child holds the output raises at the deadline, and the child ends."""
    ids = tmp_path / IDS_FILE
    with pytest.raises(CommandTimedOutError):
        command_module.answer_line(python_command(LEAVES_A_CHILD, str(ids)), "", START_MARGIN, is_the_answer)
    assert _running_after_the_kill(ids) == [False]


#: The Python source of the start of a server that reads a request and writes a notice.
NOTICE_AFTER_A_REQUEST = "import sys; sys.stdin.readline(); print('notice', flush=True)"


@pytest.mark.parametrize(
    ("source", "answer"),
    [
        (f"{NOTICE_AFTER_A_REQUEST}; print('answer one')", "answer one"),
        (NOTICE_AFTER_A_REQUEST, "the output ended before the answer"),
        (f"{NOTICE_AFTER_A_REQUEST}; {SLEEPER}", "did not answer within"),
    ],
    ids=["answer", "exit-before-the-answer", "no-answer"],
)
def test_the_answer_line_on_windows_reads_by_a_thread_and_ends_the_group(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, as_on_windows: None, source: str, answer: str
) -> None:
    """On Windows the server read takes the reader by a thread. On POSIX, the group of POSIX stands in
    for the Job object, because POSIX starts no Job object."""
    readers: list[str] = []
    real_reader = command_module._lines_by_thread  # pyright: ignore[reportPrivateUsage]

    def lines_by_thread(output: IO[bytes], deadline: float) -> Iterator[bytes]:
        readers.append("thread")
        return real_reader(output, deadline)

    monkeypatch.setattr(command_module, "_lines_by_thread", lines_by_thread)
    if sys.platform != "win32":
        monkeypatch.setattr(command_module, "new_group", lambda **_options: {"start_new_session": True})  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
        monkeypatch.setattr(command_module, "join_group", lambda process, _command: ChildGroup(process, None))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    server = python_command(source)
    if answer.startswith("answer"):
        assert command_module.answer_line(server, "request\n", CALL_TIMEOUT, is_the_answer) == answer
    else:
        started = time.monotonic()
        with pytest.raises(YesMergeError, match=answer):
            command_module.answer_line(server, "request\n", START_MARGIN, is_the_answer)
        # The end of the group stops the `sleep 30` of the case without an answer.
        assert time.monotonic() - started < 10
    assert readers == ["thread"]


#: The Python source of a program that writes its input to the file `said` and its id to `IDS_FILE`, and
#: then sleeps.
WORK_THEN_SLEEP = (
    "import os, pathlib, sys\n"
    f"pathlib.Path('{IDS_FILE}').write_text(str(os.getpid()), encoding='utf-8')\n"
    "pathlib.Path('said').write_text(sys.stdin.read(), encoding='utf-8')\n"
    f"{SLEEPER}\n"
)


def test_a_run_ends_the_program_once_its_work_is_done(tmp_path: Path) -> None:
    said = tmp_path / "said"

    def is_done() -> bool:
        return said.exists() and said.read_text(encoding="utf-8") == "go"

    run_until(
        python_command(WORK_THEN_SLEEP),
        is_done,
        CALL_TIMEOUT,
        stdin="go",
        folder=tmp_path,
        environment=dict(os.environ),
    )
    [pid] = _ids_in(tmp_path / IDS_FILE)
    assert ends_within(pid, END_WAIT_SECONDS)


@pytest.mark.parametrize(
    ("source", "timeout", "error", "message"),
    [
        ("print('not signed in'); raise SystemExit(1)", CALL_TIMEOUT, YesMergeError, "exited 1: not signed in"),
        (SLEEPER, 0.2, CommandTimedOutError, "did not finish within 0.2 s"),
    ],
    ids=["an-early-exit", "a-timeout"],
)
def test_a_program_that_never_does_its_work_raises_an_error_that_says_why(  # noqa: PLR0913 -- pytest passes each value of a case as its own argument
    tmp_path: Path, source: str, timeout: float, error: type[YesMergeError], message: str
) -> None:
    with pytest.raises(error, match=re.escape(message)):
        run_until(
            python_command(source), lambda: False, timeout, stdin="", folder=tmp_path, environment=dict(os.environ)
        )


def test_a_signal_that_ends_the_program_before_its_work_gets_a_line_in_the_log_of_tool_runs(tmp_path: Path) -> None:
    source = "import os, signal; os.kill(os.getpid(), getattr(signal, 'SIGKILL', signal.SIGTERM))"
    with pytest.raises(YesMergeError, match="exited"):
        run_until(
            python_command(source), lambda: False, CALL_TIMEOUT, stdin="", folder=tmp_path, environment=dict(os.environ)
        )
    if sys.platform != "win32":
        assert [(line["program"], line["signal"]) for line in tool_runs()] == [(PYTHON, "SIGKILL")]


#: The Python source of a program that starts a child outside its group, in a session of its own on
#: POSIX and outside its Job object on Windows, with its own output, and waits for it. The child
#: writes its id to the file `IDS_FILE` and sleeps.
ESCAPING_FAMILY = (
    "import subprocess, sys\n"
    "outside = {'creationflags': subprocess.CREATE_BREAKAWAY_FROM_JOB} if sys.platform == 'win32'"
    " else {'start_new_session': True}\n"
    "child = 'import os, pathlib; "
    f'pathlib.Path("{IDS_FILE}").write_text(str(os.getpid()), encoding="utf-8"); {SLEEPER}\'\n'
    "subprocess.Popen([sys.executable, '-c', child], stdout=sys.stdout, **outside).wait()\n"
)


def test_a_short_call_past_its_timeout_returns_while_a_process_of_another_session_holds_its_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process that left the group, as an SSH control master does, cannot hold the call past its end.
    The process writes its id only after it left the group, and outlives the call. The timeout of the
    call starts only once the id is written, so a slow start on a loaded machine cannot use it up."""
    ids = tmp_path / IDS_FILE
    communicate = cast(
        "Callable[[subprocess.Popen[str], str | None, float | None], tuple[str, str]]",
        subprocess.Popen.communicate,  # pyright: ignore[reportUnknownMemberType]
    )
    timeouts_started: list[float] = []

    def communicate_once_the_id_is_written(
        process: subprocess.Popen[str], text: str | None = None, timeout: float | None = None
    ) -> tuple[str, str]:
        deadline = time.monotonic() + CALL_TIMEOUT
        while not ids.is_file() or not ids.read_text(encoding="utf-8"):
            assert time.monotonic() < deadline, f"the process wrote no id to {ids} within {CALL_TIMEOUT} s"
            time.sleep(END_POLL_SECONDS)
        timeouts_started.append(time.monotonic())
        return communicate(process, text, timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", communicate_once_the_id_is_written)
    with pytest.raises(CommandTimedOutError):
        run(python_command(ESCAPING_FAMILY), 0.1, folder=tmp_path)
    assert time.monotonic() - timeouts_started[0] < 10
    [pid] = _ids_in(ids)
    assert process_runs(pid)
    os.kill(pid, KILL_SIGNAL)
