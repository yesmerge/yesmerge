"""The writer of the log of tool runs, `tool-runs-<year>-<month>.jsonl`, which the health monitor reads.
The wrappers of `yesmerge.origins.command` and `yesmerge.project.commands` write one line for each long
run, such as a reviewer run, a check or a step, also when the run succeeds. They write one line for
each short call, such as a call of `gh`, that timed out or that a signal killed, and none for a short
call that ended by itself. The code that owns a retry rule writes one line at ERROR when the retries of
a run are spent. It writes the line at WARNING instead when the run stopped at the usage limit of its
vendor, and when the newest run printed the answer of `agy` that the servers of its model were
unavailable. `log_spent_tries` of `yesmerge.cli.headless_runs` also writes it at WARNING when the newest run
printed the Claude CLI's answer that the run found no connection to the API. A line
holds no prompt and no output of the run. The Usage tab reads the lines as `LoggedToolRun`."""

import signal
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.store.logs import LoggedLine, LogLevel, append_log_line

TOOL_RUNS_LOG = "tool-runs"
#: The purpose of the line that `yesmerge evidence run` writes after it waited for a test slot.
SLOT_WAIT_PURPOSE = "the wait for a test slot"

#: How a run ended: it exited by itself, a signal from outside YesMerge killed it, YesMerge killed it
#: at its time limit, YesMerge killed it because its logs were still empty at its first-output limit,
#: every run that its retry rule allows failed, the last run stopped at the usage limit of its vendor,
#: every run failed and the last run found no connection to the API of its vendor, or every run failed
#: and the last run found the servers of its model unavailable.
RunEnd = Literal[
    "exit", "signal", "timeout", "no-output", "retries-spent", "usage-limit", "no-connection", "servers-unavailable"
]

#: The level of each end, as the section *Log levels* of the coding standard defines them. A timeout
#: and a kill are WARNING, because the wrapper cannot tell whether a retry follows. The code that owns
#: the retry rule writes the one ERROR when the retries are spent. A usage limit is WARNING, because a
#: run after the reset of the limit repairs it. A lost connection is WARNING, because a run after the
#: connection comes back repairs it. Unavailable servers are WARNING, because a run after the servers
#: recover repairs it.
_LEVEL_OF_END: dict[RunEnd, LogLevel] = {
    "exit": "INFO",
    "signal": "WARNING",
    "timeout": "WARNING",
    "no-output": "WARNING",
    "retries-spent": "ERROR",
    "usage-limit": "WARNING",
    "no-connection": "WARNING",
    "servers-unavailable": "WARNING",
}


class RunPurpose(FrozenModel):
    """What a long run is for, as its caller names it: `name`, such as `the codex reviewer run`, and
    the PR that the run serves, or None when the run serves no PR or the caller does not know it."""

    name: str
    pr: int | None = None

    def text(self) -> str:
        """The purpose as a log line names it, such as `the codex reviewer run of PR #12`."""
        return self.name if self.pr is None else f"{self.name} of PR #{self.pr}"


class ToolRunLine(FrozenModel):
    """One line of the log of tool runs. `program` is None for the line of spent retries, because the
    line's purpose names the runs. `purpose` is None for a short call. `exit_status` is None
    when YesMerge killed a short call at its timeout, because the call's exit status is then unknown.
    `signal` names the signal that ended the run, such as `SIGKILL`. `first_output_s` is None when
    the run wrote no output or when the wrapper cannot see the output. `log` is the path of the run's
    log, or None for a run whose output stays in memory, such as a step. `message` is the text whose
    signature the health monitor files."""

    program: str | None
    purpose: str | None
    pr: int | None
    end: RunEnd
    exit_status: int | None
    signal: str | None
    duration_s: float | None
    first_output_s: float | None
    log: str | None
    message: str


class LoggedToolRun(LoggedLine):
    """A line of the log of tool runs as the Usage tab reads it: the time of the run's end, its
    purpose, its PR and its duration, each as `ToolRunLine` names it."""

    purpose: str | None
    pr: int | None
    duration_s: float | None


@dataclass(frozen=True, kw_only=True)
class EndedRun:
    """What a wrapper knows of a run that ended: the `program`, the `purpose`, or None for a short
    call, how the run ended, its exit status, its duration and its seconds to the first output, its
    logs, and the limit at which YesMerge killed it, or None. An `end` of `exit` with a negative exit
    status is a kill by the signal of that number."""

    program: str
    purpose: RunPurpose | None
    end: Literal["exit", "timeout", "no-output"]
    exit_status: int | None
    duration_s: float | None
    first_output_s: float | None = None
    logs: Sequence[Path] = ()
    limit_s: float | None = None


def log_ended_run(run: EndedRun) -> None:
    """Write the line of `run` to the log of tool runs, at the level of its end."""
    killed_by = None if run.exit_status is None or run.exit_status >= 0 else _signal_name(-run.exit_status)
    end: RunEnd = "signal" if run.end == "exit" and killed_by is not None else run.end
    who = f"`{run.program}`" if run.purpose is None else f"`{run.program}` for {run.purpose.text()}"
    _append(
        ToolRunLine(
            program=run.program,
            purpose=None if run.purpose is None else run.purpose.name,
            pr=None if run.purpose is None else run.purpose.pr,
            end=end,
            exit_status=run.exit_status,
            signal=killed_by,
            duration_s=run.duration_s,
            first_output_s=run.first_output_s,
            log=" and ".join(map(str, run.logs)) or None,
            message=f"{who} {_what_happened(end, killed_by, run)}",
        )
    )


def log_spent_retries(purpose: RunPurpose, ends: Sequence[str], log: Path) -> None:
    """Write at ERROR that every run of `purpose` that its retry rule allows failed, with how each run
    ended, the oldest first, and the log of the newest run."""
    _append(
        _line_of_runs(
            purpose,
            "retries-spent",
            log,
            f"failed, and its retry rule allows no other run; the runs ended: {', '.join(ends)}",
        )
    )


def log_usage_limit(purpose: RunPurpose, ends: Sequence[str], log: Path) -> None:
    """Write at WARNING that the newest run of `purpose` stopped at the usage limit of its vendor, with
    how each run ended, the oldest first, and the log of the newest run."""
    _append(
        _line_of_runs(
            purpose,
            "usage-limit",
            log,
            f"stopped at the usage limit of its vendor, and a run after the reset of the limit can succeed; "
            f"the runs ended: {', '.join(ends)}",
        )
    )


def log_lost_connection(purpose: RunPurpose, ends: Sequence[str], log: Path) -> None:
    """Write at WARNING that every run of `purpose` that its retry rule allows failed, and that the newest
    run found no connection to the API of its vendor, with how each run ended, the oldest first, and the
    log of the newest run."""
    _append(
        _line_of_runs(
            purpose,
            "no-connection",
            log,
            f"found no connection to the API of its vendor, and a run after the connection comes back can "
            f"succeed; the runs ended: {', '.join(ends)}",
        )
    )


def log_unavailable_servers(purpose: RunPurpose, ends: Sequence[str], log: Path) -> None:
    """Write at WARNING that every run of `purpose` that its retry rule allows failed, and that the newest
    run found the servers of its model unavailable, with how each run ended, the oldest first, and the
    log of the newest run."""
    _append(
        _line_of_runs(
            purpose,
            "servers-unavailable",
            log,
            f"found the servers of its model unavailable, and a run after the servers recover can succeed; "
            f"the runs ended: {', '.join(ends)}",
        )
    )


def _line_of_runs(purpose: RunPurpose, end: RunEnd, log: Path, what_happened: str) -> ToolRunLine:  # noqa: PLR0913 -- a bundle of the four values would serve only its four callers
    """The line that the code of a retry rule writes on the runs of `purpose`, which ended as `end`, with
    the `log` of the newest run, and with the message of `what_happened` after the purpose."""
    return ToolRunLine(
        program=None,
        purpose=purpose.name,
        pr=purpose.pr,
        end=end,
        exit_status=None,
        signal=None,
        duration_s=None,
        first_output_s=None,
        log=str(log),
        message=f"{purpose.text()} {what_happened}",
    )


def _what_happened(end: RunEnd, killed_by: str | None, run: EndedRun) -> str:
    """The part of the message after the program: what happened to `run`, which ended as `end`, by
    the signal `killed_by` or by none."""
    duration = "" if run.duration_s is None else f" after {run.duration_s:.0f} s"
    match end:
        case "timeout":
            return f"did not finish within {run.limit_s} s, so YesMerge killed it"
        case "no-output":
            return f"wrote no output within {run.limit_s} s, so YesMerge killed it"
        case "signal":
            return f"was killed by {killed_by}{duration}"
        case _:
            return f"exited {run.exit_status}{duration}"


def _signal_name(number: int) -> str:
    """The name of the signal `number`, such as `SIGKILL`, or `signal <number>` for a number that
    names no signal of this system."""
    try:
        return signal.Signals(number).name
    except ValueError:
        return f"signal {number}"


def _append(line: ToolRunLine) -> None:
    """Append `line` at the level of its end. A log that cannot be written is printed to standard
    error, and the run's caller goes on, because the run itself ended as the line says."""
    try:
        append_log_line(TOOL_RUNS_LOG, datetime.now(UTC), _LEVEL_OF_END[line.end], line)
    except (OSError, YesMergeError) as log_error:
        print(f"yesmerge: the log of tool runs could not be written: {log_error}", file=sys.stderr)
