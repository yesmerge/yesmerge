import contextlib
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import cast

import psutil
import pytest
from platform_marks import only_on_posix
from programs import KILL_SIGNAL, PRIORITIES_OF_A_FAMILY, has_run_priority, process_runs
from tool_run_lines import tool_runs

from yesmerge.models import YesMergeError
from yesmerge.origins.command import KILLED_EXIT_STATUS
from yesmerge.project import Step, commands
from yesmerge.project.commands import FAILURE_OUTPUT_CHARACTERS, run_step

#: The Python of the test run, as the bash command of a step names it. Git Bash reads a backslash as an
#: escape, so the path takes the form with slashes.
PYTHON = shlex.quote(Path(sys.executable).as_posix())


def python_step(source: str) -> str:
    """The bash command of a step that runs the Python `source` with the Python of the test run."""
    return f"{PYTHON} -c {shlex.quote(source)}"


def test_a_step_runs_in_the_folder_and_returns_its_output(tmp_path: Path) -> None:
    step = Step(
        name="where", run=f"{python_step('import os; print(os.getcwd())')} && echo done", timeout=timedelta(seconds=10)
    )
    assert run_step(step, tmp_path).splitlines() == [str(tmp_path.resolve()), "done"]


LONG_ERROR_OUTPUT = "start" + "x" * FAILURE_OUTPUT_CHARACTERS + "end"
LONG_STANDARD_OUTPUT = "start" + "y" * FAILURE_OUTPUT_CHARACTERS + "FAILED tests/test_flaky.py::test_once"


@pytest.mark.parametrize(
    ("run", "expected_output"),
    [
        (f"echo {LONG_ERROR_OUTPUT} >&2; exit 3", LONG_ERROR_OUTPUT[-FAILURE_OUTPUT_CHARACTERS:]),
        ("echo database is locked; exit 3", "database is locked"),
        (
            f"echo {LONG_STANDARD_OUTPUT}; echo 'Installed 3 packages' >&2; exit 3",
            f"{LONG_STANDARD_OUTPUT[-FAILURE_OUTPUT_CHARACTERS:]}\nInstalled 3 packages",
        ),
    ],
    ids=["error-output-only", "standard-output-only", "both-outputs"],
)
def test_a_failed_step_is_named_with_the_end_of_each_output(tmp_path: Path, run: str, expected_output: str) -> None:
    step = Step(name="tests", run=run, timeout=timedelta(seconds=10))
    with pytest.raises(YesMergeError) as raised:
        run_step(step, tmp_path)
    assert str(raised.value) == f"step tests (`{run}`) exited 3 in {tmp_path}: {expected_output}"


#: How long a test waits for launchd or init to reap a killed child of a step.
REAP_WAIT_SECONDS = 5.0

#: How often a test looks whether a killed child of a step has exited.
POLL_SECONDS = 0.05
#: How long the interrupt test waits for the step's child to write its pid. A login shell of Git Bash
#: on a busy machine takes some seconds to start.
CHILD_START_SECONDS = 30

#: The termination grace of a test, shorter than the grace of a real step.
TEST_GRACE_SECONDS = 0.5

#: The timeout of a step whose child must write its pid first. A Python child can take seconds to start
#: under the load of a parallel run of the tests.
SLOW_STEP_TIMEOUT = timedelta(seconds=5)
#: The name of the file into which the child of a step writes its pid.
CHILD_FILE = "child"
#: The bash command of a step that starts a child, waits until the child wrote its pid to `CHILD_FILE`,
#: and hangs. The child is Python, because the `$!` of Git Bash is no pid of Windows.
FAMILY_THAT_HANGS = (
    python_step(f"import os, pathlib, time; pathlib.Path({CHILD_FILE!r}).write_text(str(os.getpid())); time.sleep(30)")
    + f" & until [ -s {CHILD_FILE} ]; do sleep {POLL_SECONDS}; done; sleep 30"
)


def _wait_for_exit(process_id: int) -> bool:
    deadline = time.monotonic() + REAP_WAIT_SECONDS
    while process_runs(process_id):
        if time.monotonic() > deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


@pytest.mark.parametrize("ignore_sigterm", [False, True], ids=["exits-on-sigterm", "ignores-sigterm"])
def test_a_step_past_its_timeout_is_named_and_its_children_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ignore_sigterm: bool
) -> None:
    monkeypatch.setattr(commands, "TERMINATION_GRACE_SECONDS", TEST_GRACE_SECONDS)
    trap = "trap '' TERM; " if ignore_sigterm else ""
    step = Step(name="slow", run=f"{trap}{FAMILY_THAT_HANGS}", timeout=SLOW_STEP_TIMEOUT)
    started = time.monotonic()
    with pytest.raises(YesMergeError, match=re.escape("step slow did not finish within 5s")):
        run_step(step, tmp_path)
    # A child that outlived the end of the group would hold the step's output open until its own end.
    assert time.monotonic() - started < SLOW_STEP_TIMEOUT.total_seconds() + REAP_WAIT_SECONDS
    assert _wait_for_exit(int((tmp_path / CHILD_FILE).read_text(encoding="utf-8")))


def test_an_interrupted_step_ends_its_children(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The wait for the step ends in a `KeyboardInterrupt` once the step's child wrote its pid. Each
    later wait, such as the grace of the end of the group, runs as usual."""
    monkeypatch.setattr(commands, "TERMINATION_GRACE_SECONDS", TEST_GRACE_SECONDS)
    child_file = tmp_path / CHILD_FILE
    communicate = cast(
        "Callable[[subprocess.Popen[str], str | None, float | None], tuple[str, str]]",
        subprocess.Popen.communicate,  # pyright: ignore[reportUnknownMemberType]
    )
    interrupted: list[bool] = []

    def interrupted_communicate(
        process: subprocess.Popen[str], text: str | None = None, timeout: float | None = None
    ) -> tuple[str, str]:
        if interrupted:
            return communicate(process, text, timeout)
        interrupted.append(True)
        deadline = time.monotonic() + CHILD_START_SECONDS
        while not child_file.is_file() or not child_file.read_text(encoding="utf-8"):
            if time.monotonic() > deadline:
                pytest.fail(f"the step's child wrote no pid to {child_file} within {CHILD_START_SECONDS} s")
            time.sleep(POLL_SECONDS)
        raise KeyboardInterrupt

    monkeypatch.setattr(subprocess.Popen, "communicate", interrupted_communicate)
    step = Step(name="slow", run=FAMILY_THAT_HANGS, timeout=timedelta(seconds=10))
    with pytest.raises(KeyboardInterrupt):
        run_step(step, tmp_path)
    assert _wait_for_exit(int(child_file.read_text(encoding="utf-8")))


#: The test delays the child's setsid past the step's timeout. A loaded machine can cause the same delay.
SETSID_AFTER_TIMEOUT = "time.sleep(2); "


@only_on_posix
@pytest.mark.parametrize("before_setsid", ["", SETSID_AFTER_TIMEOUT], ids=["child-escapes", "child-dies-before-setsid"])
def test_a_timed_out_step_whose_child_may_start_its_own_session_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before_setsid: str
) -> None:
    monkeypatch.setattr(commands, "TERMINATION_GRACE_SECONDS", TEST_GRACE_SECONDS)
    child_file = tmp_path / "child"
    escaping_child = python_step(f"import os, time; {before_setsid}os.setsid(); time.sleep(30)")
    step = Step(name="slow", run=f"{escaping_child} & echo $! > {child_file}; sleep 30", timeout=timedelta(seconds=1))
    started = time.monotonic()
    try:
        with pytest.raises(YesMergeError, match=re.escape("step slow did not finish within 1s")):
            run_step(step, tmp_path)
        assert time.monotonic() - started < REAP_WAIT_SECONDS
    finally:
        # The step's group kill ends a child that has not called setsid yet.
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(child_file.read_text(encoding="utf-8")), KILL_SIGNAL)


#: The timeout of a step at low priority. A busy machine can keep such a step waiting for the processor
#: for many seconds.
LOW_PRIORITY_STEP_TIMEOUT = timedelta(seconds=60)


@pytest.mark.parametrize("low_priority", [False, True], ids=["normal", "low"])
def test_a_step_at_low_priority_runs_with_its_children_at_low_priority(tmp_path: Path, low_priority: bool) -> None:
    step = Step(name="tests", run=python_step(PRIORITIES_OF_A_FAMILY), timeout=LOW_PRIORITY_STEP_TIMEOUT)
    printed = run_step(step, tmp_path, low_priority=low_priority)
    own = int(psutil.Process().nice())
    assert [has_run_priority(int(priority), own, low_priority) for priority in printed.split()] == [True, True]


@only_on_posix
def test_a_step_at_low_priority_on_a_machine_without_nice_names_nice(tmp_path: Path) -> None:
    step = Step(name="tests", run="true", timeout=timedelta(seconds=10))
    with pytest.raises(YesMergeError, match=r"step tests could not start in .*'nice'"):
        run_step(step, tmp_path, environment={"PATH": str(tmp_path)}, low_priority=True)


def test_a_step_in_a_missing_folder_is_named(tmp_path: Path) -> None:
    step = Step(name="sync", run="true", timeout=timedelta(seconds=10))
    with pytest.raises(YesMergeError, match="step sync could not start in"):
        run_step(step, tmp_path / "missing")


#: The exit status of a step that YesMerge ended at its timeout: SIGTERM on POSIX, and the status with
#: which YesMerge ends a Job object on Windows.
TIMED_OUT_STATUS = KILLED_EXIT_STATUS if sys.platform == "win32" else -signal.SIGTERM


@pytest.mark.parametrize(
    ("run", "timeout", "end", "exit_status", "level"),
    [("exit 3", 10, "exit", 3, "INFO"), ("sleep 30", 0.5, "timeout", TIMED_OUT_STATUS, "WARNING")],
    ids=["exit", "timeout"],
)
def test_a_step_writes_its_end_with_its_pr_to_the_log_of_tool_runs(  # noqa: PLR0913 -- the values of the cases
    tmp_path: Path, run: str, timeout: float, end: str, exit_status: int, level: str
) -> None:
    step = Step(name="probe", run=run, timeout=timedelta(seconds=timeout))
    with pytest.raises(YesMergeError):
        run_step(step, tmp_path, pr=12)
    [line] = tool_runs()
    assert (line["program"], line["purpose"], line["pr"], line["end"], line["exit_status"], line["level"]) == (
        "bash",
        "the step probe",
        12,
        end,
        exit_status,
        level,
    )
    assert line["log"] is None


@only_on_posix
@pytest.mark.parametrize(("inherited", "output"), [(True, "0\n"), (False, "1\n")], ids=["inherited", "closed"])
def test_a_step_inherits_only_the_descriptors_that_the_call_names(tmp_path: Path, inherited: bool, output: str) -> None:
    """The `tests` step of a delivery's rerun keeps the test slot held through the descriptor. Windows
    passes no file descriptor to a child."""
    with (tmp_path / "held").open("a", encoding="utf-8") as held:
        descriptor = held.fileno()
        probe = f"python3 -I -c 'import os; os.fstat({descriptor})' 2>/dev/null; echo $?"
        step = Step(name="probe", run=probe, timeout=timedelta(seconds=10))
        passed = (descriptor,) if inherited else ()
        assert run_step(step, tmp_path, inherited_descriptors=passed) == output
