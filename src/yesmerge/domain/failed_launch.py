"""The launches of one reviewer run that failed: how each launch ended, whether `yesmerge review
launch` launches the run again, the run of the other vendor that substitutes a failed run of round 2,
the earlier launches that a launch carries into the installed release, the status that a failed launch
writes into its launch file, and the one step that the launch leaves for the implementer after the last
failed launch."""

import signal
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from yesmerge.domain.direction import LOGIN_COMMAND, SECOND_ROUND
from yesmerge.domain.model_fallback import role_with_fallback
from yesmerge.domain.review_launch import ArmRun
from yesmerge.domain.vendors import VENDORS
from yesmerge.models.reviews import RunStatus, Vendor
from yesmerge.platform import current_platform

#: How one failed launch of a reviewer run ended: the agent CLI failed the start check before the run,
#: YesMerge killed the run at its time limit, YesMerge killed the run because its log was still empty
#: at its first-output limit, the kernel killed the run under memory pressure, the reviewer's settings
#: file denied a call, the vendor's CLI stopped at the usage limit of the subscription, the files of the
#: checkout changed during a run whose settings deny every command, or the run failed in another way, such
#: as an exit status 1 or a missing findings file.
FailedEnd = Literal["start", "timeout", "no-output", "memory", "denied", "quota", "changed-checkout", "error"]
#: The signal by which macOS kills a process under memory pressure. YesMerge sends the same signal at
#: the time limit and at the first-output limit, which the launch file marks with `timed_out` and
#: with `no_first_output`. Windows has no killer under memory pressure, so there the value is None.
_MEMORY_KILL = None if current_platform() == "windows" else -signal.SIGKILL
#: The text by which `claude.log` says that the settings file of the reviewer refused a call.
_DENIED_CALL = "has been denied"
#: The line by which Codex announces the token count of a run on the next line, such as `107,903`. A finished
#: run prints its answer after the count. A run that used tokens before it stopped at the usage limit ends its
#: log with the count, as the log of a Codex run showed on 2026-11-19.
_TOKEN_COUNT_LINE = "tokens used"
#: The count of launches that ended under memory pressure after which the launch starts the challenger.
MEMORY_LAUNCH_LIMIT = 3

#: The failed ends whose status keeps their name. Every other failed end records the status `error`.
_STATUS_OF_END: dict[FailedEnd, RunStatus] = {"timeout": "timeout", "quota": "quota"}

_DENIED_STEP = "Take the steps of *A denied call* of the file below."


@dataclass(frozen=True, kw_only=True)
class FailedRun:
    """The reviewer run whose launches failed: the `vendor`'s run of PR `pr` in review `review_number`,
    or the reuse reviewer with `reuse`. `substitute` marks the run of round 2 that substitutes the
    failed run of the other vendor."""

    pr: int
    review_number: int
    vendor: Vendor
    reuse: bool
    substitute: bool


@dataclass(frozen=True, kw_only=True)
class EarlierLaunches:
    """What an earlier process of the same launch of one reviewer run knew when it replaced itself
    with the installed release: `substitute` marks the run of round 2 that substitutes the failed run
    of the other vendor, and `ends` holds how each earlier launch of the run ended, the newest last. A
    new launch has no earlier launches."""

    substitute: bool
    ends: tuple[FailedEnd, ...]


def failed_end(run: ArmRun, log: str) -> FailedEnd:
    """How the failed launch of `run` ended, by its exit status, by whether YesMerge killed the run at
    its time limit or at its first-output limit, and by the text of its `log`. Only a log that the
    vendor table marks names a denied call, such as the log of a Claude run. A Codex log also holds
    the text that the reviewer read, such as the diff, so only the log's last line before its token
    count can name the usage limit."""
    if run.timed_out:
        return "timeout"
    if run.no_first_output:
        return "no-output"
    if run.exit_status == _MEMORY_KILL:
        return "memory"
    rules = VENDORS[run.vendor]
    if rules.usage_limit_line is not None and _last_line_before_token_count(log).startswith(rules.usage_limit_line):
        return "quota"
    return "denied" if rules.log_names_denied_calls and _DENIED_CALL in log else "error"


def run_status(end: FailedEnd) -> RunStatus:
    """The status of the review run that a failed launch with `end` records: `timeout` and `quota` keep
    their name, and every other end records `error`."""
    return _STATUS_OF_END.get(end, "error")


def _last_line_before_token_count(log: str) -> str:
    """The last line of `log` that holds more than white space, or the empty string. A token count that
    ends the log, the line `_TOKEN_COUNT_LINE` and the count, does not count as a line."""
    lines = [line for line in log.splitlines() if line.strip()]
    if lines[-2:-1] == [_TOKEN_COUNT_LINE] and lines[-1].replace(",", "").isdigit():
        lines = lines[:-2]
    return lines[-1] if lines else ""


def launches_again(run: FailedRun, ends: Sequence[FailedEnd], newest_model: str) -> bool:
    """Whether the launch starts `run` once more after the failed launches `ends`, the newest last, whose
    newest launch ran `newest_model`. A run under memory pressure starts again until
    `MEMORY_LAUNCH_LIMIT` launches ended so. A run of a model whose role has a fallback, such as Gemini 4
    Neon, starts again on the model of the fallback role after its first launch that ended at the usage
    limit, as `yesmerge.domain.model_fallback` says. Any other failed end starts the run again once, when
    the run's round allows a second launch on that end."""
    newest = ends[-1]
    if newest == "memory":
        return ends.count("memory") < MEMORY_LAUNCH_LIMIT
    if newest == "quota" and role_with_fallback(newest_model) is not None:
        return ends.count("quota") == 1
    other_ends = [end for end in ends if end != "memory"]
    return len(other_ends) == 1 and newest in _ends_launched_again(run)


def _ends_launched_again(run: FailedRun) -> frozenset[FailedEnd]:
    """The ends after which a run gets its second launch. Every run gets one after a timeout. The
    required run of round 1, such as the Claude run, the run of round 3 and later, and the reuse
    reviewer get one after an error too. A denied call gets none, because the settings file refuses the same call again.
    A usage limit gets none, because the limit stands until the subscription's window resets.
    A failed start check gets none, because a CLI that cannot start fails the next launch too.
    A run without first output gets none, because a CLI that hangs at its start hangs at the next start too.
    A changed checkout gets none, because the second launch would review files that changed during the first one."""
    first_round_required = run.review_number == 1 and VENDORS[run.vendor].round1_required
    if run.reuse or first_round_required or run.review_number > SECOND_ROUND:
        return frozenset({"timeout", "error"})
    return frozenset({"timeout"})


def substitute_vendor(run: FailedRun, ends: Sequence[FailedEnd]) -> Vendor | None:
    """The vendor whose run the launch starts in place of the failed run of round 2, or None for a run
    of another round, for a substitute, and for a run whose last launch ended under memory pressure."""
    if run.review_number != SECOND_ROUND or run.reuse or run.substitute or ends[-1] == "memory":
        return None
    return VENDORS[run.vendor].substitute


def step_left(run: FailedRun, ends: Sequence[FailedEnd], *, substitute_starts: bool = True) -> str:
    """The one step that the failed launches `ends` of `run` leave for the implementer. Pass
    `substitute_starts=False` when the launch starts no substitute of a failed run of round 2, such as a
    substitute whose agent CLI the PATH does not find. The step then records only the failed run."""
    if ends[-1] == "memory":
        return (
            f"Run `yesmerge challenge pr {run.pr} --signal failed-fixes "
            '--reason "<the failure and its failing boundary>"`.'
        )
    if ends[-1] != "denied":
        return _round_step(run, substitute_starts)
    # A denied run of round 3 launches again after the fix of its settings file, and asks the human only when that launch fails.
    if run.review_number > SECOND_ROUND:
        return _DENIED_STEP
    return f"{_DENIED_STEP} {_round_step(run, substitute_starts)}"


_BRIEF_ON_THE_LOG = (
    "Write the decision brief, with the lines of the log that name the failure. When the log names a rejected "
    f"token, such as a `401`, ask the human in the brief to run `{LOGIN_COMMAND}`."
)
_RECORD_THE_SUBSTITUTE = "Record the failed run, and the run that the launch starts in its place."
_RECORD_BOTH = "Record the failed runs of both vendors."
_RECORD_THE_FAILED_RUN = "Record the failed run."
_GO_ON_WITH_THE_OTHERS = "Go on with the other reviewer runs of round 1."
_BRIEF_ON_ROUND_2 = "Write the decision brief, with the finding of round 2 that raised the signal `second-review`."
_REUSE_STEP = "Say on the PR that the reuse reviewer failed, and go on without the run."


def _round_step(run: FailedRun, substitute_starts: bool) -> str:
    """The step that the round of `run` leaves after its last failed launch: by whether the vendor table
    marks the run required in round 1, by whether the run substitutes a failed run of round 2 or gets
    a substitute that starts, and the same step for each round after round 2."""
    if run.reuse:
        return _REUSE_STEP
    if run.review_number == 1:
        return _BRIEF_ON_THE_LOG if VENDORS[run.vendor].round1_required else _GO_ON_WITH_THE_OTHERS
    if run.review_number == SECOND_ROUND:
        if run.substitute:
            return _RECORD_BOTH
        return _RECORD_THE_SUBSTITUTE if substitute_starts else _RECORD_THE_FAILED_RUN
    return _BRIEF_ON_ROUND_2
