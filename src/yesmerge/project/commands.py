"""The one runner of a command that a project's `yesmerge.toml` configures."""

import subprocess
import time
from collections.abc import Container, Mapping, Sequence
from pathlib import Path

from yesmerge.models import YesMergeError
from yesmerge.origins.command import ChildGroup, at_low_priority, close_group, end_group, join_group, new_group
from yesmerge.platform import current_platform, project_shell
from yesmerge.project import Step, format_duration
from yesmerge.store.tool_runs import EndedRun, RunPurpose, log_ended_run

#: How much of each output stream of a failed step its error message keeps, from the end.
FAILURE_OUTPUT_CHARACTERS = 2000

#: How long the processes of a timed-out step have to exit on SIGTERM before they get SIGKILL.
TERMINATION_GRACE_SECONDS = 5.0


def run_step(  # noqa: PLR0913 -- a bundle of the step's options would change every caller for one keyword
    step: Step,
    folder: Path,
    accepted_exit_codes: Container[int] = (0,),
    *,
    environment: Mapping[str, str] | None = None,
    pr: int | None = None,
    low_priority: bool = False,
    inherited_descriptors: Sequence[int] = (),
) -> str:
    """Run the step's command in `folder` through the login shell of `project_shell`, with
    `environment`, by default this process's, and return its standard output. A command that cannot
    start, a timeout and an exit outside `accepted_exit_codes` each raise `YesMergeError` naming the
    step. The error of such an exit ends with the end of the step's standard output and then the end
    of its error output, because a test runner names its failing test on standard output while a
    wrapper such as `uv` writes to the error output. The step runs in a group of its own, a session
    on POSIX, as `new_group` says, so that a timeout or an interruption ends every process of the
    group, and not only `bash`. On POSIX, a child that starts a session of its own escapes the
    group. On Windows, no child leaves the step's Job object. On POSIX, the step also inherits the
    open file descriptors of `inherited_descriptors`, so that a lock such as the test slot's stays
    held until the step exits. A step that exited or timed out gets its line in the log of tool
    runs, with `pr`, the PR that the step serves, or None. With `low_priority`, the step and each of
    its children run at low OS priority, as `at_low_priority` and `new_group` say."""
    shell_command = [*project_shell(), step.run]
    launched_command = at_low_priority(shell_command) if low_priority else shell_command
    try:
        process = subprocess.Popen(
            launched_command,
            cwd=folder,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=environment,
            pass_fds=() if current_platform() == "windows" else inherited_descriptors,
            **new_group(own_session=True, low_priority=low_priority),
        )
    except OSError as error:
        raise YesMergeError(f"step {step.name} could not start in {folder}: {error}") from error
    # Git Bash asks to break away for each program that it starts, so a Job object that allowed it
    # would let the programs of a timed-out step run on.
    group = join_group(process, shell_command, allow_breakaway=False)
    started = time.monotonic()
    limit = step.timeout.total_seconds()

    def log_the_end(timed_out: bool) -> None:
        log_ended_run(
            EndedRun(
                program="bash",
                purpose=RunPurpose(name=f"the step {step.name}", pr=pr),
                end="timeout" if timed_out else "exit",
                exit_status=process.returncode,
                duration_s=time.monotonic() - started,
                limit_s=limit if timed_out else None,
            )
        )

    try:
        stdout, stderr = process.communicate(timeout=limit)
    except subprocess.TimeoutExpired as error:
        _end_step(group)
        log_the_end(timed_out=True)
        raise YesMergeError(f"step {step.name} did not finish within {format_duration(step.timeout)}") from error
    except BaseException:
        _end_step(group)
        raise
    finally:
        close_group(group, wait_until=None)
    log_the_end(timed_out=False)
    if process.returncode not in accepted_exit_codes:
        stripped = (stream.strip() for stream in (stdout, stderr))
        output = "\n".join(text[-FAILURE_OUTPUT_CHARACTERS:] for text in stripped if text)
        raise YesMergeError(f"step {step.name} (`{step.run}`) exited {process.returncode} in {folder}: {output}")
    return stdout


def _end_step(group: ChildGroup[str]) -> None:
    """End every process of the step's `group`, on POSIX with SIGTERM, the grace and SIGKILL, and reap
    the step's shell. The reap waits for the shell alone and closes the pipes, because a child in a
    session of its own may hold the pipes open after the end of the group."""
    end_group(group, TERMINATION_GRACE_SECONDS)
    with group.process:
        group.process.wait()
