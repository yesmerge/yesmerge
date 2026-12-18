"""The rules of the runner's launch: the stop of an idle worker and of a stalled worker, the
relaunch cap, the machine's refusal of a launch, the worker that failed on its sign-in, the pacing of
a pass, and the tier labels that a pass replaces. A count reads the lease rows of the work item, oldest
first. The takeover rule is in `yesmerge.domain.leases`, and the waits and the order of the backlog issues are in
`yesmerge.domain.backlog`."""

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Literal, TypeGuard

from pydantic import AwareDatetime

from yesmerge.config import MachineConfig
from yesmerge.domain.clock import local_day_start, next_local_day_start
from yesmerge.domain.direction import CLOUDFLARE_BLOCK, LOGIN_COMMAND
from yesmerge.domain.turn_end import DECISION_TURN_END_LINE, DONE_TURN_END_LINE, HOLD_TURN_END_LINE
from yesmerge.models import FrozenModel, MemoryPressure, PhysicalMemory
from yesmerge.models.github import TIER_LABEL_PREFIX, Issue, OpenItem
from yesmerge.models.work import Lease

#: The relaunch cap allows a relaunch at most once an hour and three times a local day.
#: A launch after new input passes the hour window, as `relaunch_limit` says.
RELAUNCH_INTERVAL = timedelta(hours=1)
RELAUNCHES_PER_DAY = 3
#: The start of the reason of the throttled note that `[tiers] auto_daily_cap` writes.
DAILY_CAP_REACHED = "the daily cap of backlog and tier-auto starts is reached"
#: A pass stops the runner's worker that has rested this long since its turn ended at a stop for the human,
#: at `GATE: done` or with no turn-end line. Its process holds memory a launch needs, and a relaunch
#: resumes its session.
IDLE_STOP = timedelta(minutes=30)
#: What happens to the runner's own worker at rest, as `rest_verdict` says.
type RestVerdict = Literal["stop", "takeover", "keep"]
#: The scheduled runner job starts a pass this often.
PASS_INTERVAL = timedelta(seconds=300)
#: A pass starts no launch once it has run this long. A branch that the budget leaves waits for the next pass.
PASS_LAUNCH_BUDGET = timedelta(minutes=10)
#: The longest time that a pass runs after the `[setup]` of its last launch: the rest of that launch, the steps
#: after the launches, and the passes of the later projects.
PASS_TAIL = timedelta(minutes=5)
GIGABYTE = 1024**3
#: The kind of the API error of a model call that the API refused for the sign-in, as the CLI writes it on
#: the record of the failed call.
AUTHENTICATION_FAILED = "authentication_failed"
#: The message of the runner's error line when a worker failed on its sign-in token. The message names no
#: project and no session, so that the health step reads each such line as one signature.
WORKER_SIGNED_OUT = (
    "a worker failed on its sign-in token, so the runner starts no worker until a sign-in passes; "
    f"only the human renews the token with `{LOGIN_COMMAND}`"
)


class RelaunchLimit(FrozenModel):
    """The limit of the relaunch cap that refuses a relaunch, and when the next one may start."""

    window: Literal["hour", "day"]
    relaunches_today: int
    next_at: AwareDatetime


class MachineReading(FrozenModel):
    """What a launch reads of the machine."""

    #: The holders that run as workers: live, in a turn and not wedged. None when the machine sets no
    #: worker cap, because only the cap check of `machine_refusal` reads the count.
    running: int | None
    #: The physical footprint of each worker in a turn, a wedged one included.
    held_bytes: tuple[int, ...]
    #: The runner's leases whose worker has no process yet, inside the bind timeout.
    starting: int
    #: None on a platform without a pressure level, such as Linux, where the free memory alone
    #: judges a launch.
    pressure: MemoryPressure | None
    memory: PhysicalMemory


def rest_verdict(turn_end_line: str | None, human_stop: bool, rested: timedelta) -> RestVerdict:
    """What happens to the runner's own worker that has rested for `rested`, as `rest_began_at_turn_end`
    of `yesmerge.cli.sessions` reads the rest, at its last turn-end line or with no turn-end line. A worker
    at a turn-end line that is no stop for the human and not `GATE: done` waits on no one, so a launch takes the
    worker over at any rest. Every other worker stops after `IDLE_STOP`, before the launches of the
    pass. Before that, a launch takes over a worker at `GATE: done`, and keeps a worker at a stop for
    the human or with no turn-end line. The takeover is `takeover` of `yesmerge.domain.leases`."""
    if turn_end_line is not None and not human_stop and turn_end_line != DONE_TURN_END_LINE:
        return "takeover"
    if rested >= IDLE_STOP:
        return "stop"
    return "takeover" if turn_end_line == DONE_TURN_END_LINE else "keep"


def idle_stop_reason(turn_end_line: str | None, human_stop: bool, rested: timedelta) -> str | None:
    """Why a pass stops the runner's worker at rest, or None while `rest_verdict` keeps the worker
    running or leaves the worker to a launch's takeover."""
    if rest_verdict(turn_end_line, human_stop, rested) != "stop":
        return None
    at = "without a turn-end line" if turn_end_line is None else f"at {turn_end_line}"
    return f"idle {at} for {rested // timedelta(minutes=1)} minutes"


def stall_stop_reason(wedge: str, turn_end_line: str | None) -> str | None:
    """Why a pass stops the runner's worker in a turn, or None while the worker keeps running: its
    wedge verdict, unless its last turn-end line is `GATE: decision` or `GATE: hold`, where the supervisor
    step sends the human a notice instead. The launches of the same pass relaunch the branch of an
    open PR under the relaunch cap, and a later pass starts a backlog issue without a PR again."""
    if turn_end_line in (DECISION_TURN_END_LINE, HOLD_TURN_END_LINE):
        return None
    return f"stalled: {wedge}"


def failed_on_its_sign_in(api_error: str | None, text: str) -> bool:
    """Whether the model call of a response with the API error `api_error` and the text `text` failed on
    the sign-in, such as on a revoked or an expired token. The CLI gives a request that Cloudflare blocked
    the same kind of error, and a later call can pass that block without a new sign-in."""
    return api_error == AUTHENTICATION_FAILED and CLOUDFLARE_BLOCK not in text


def relaunch_limit(leases: Sequence[Lease], now: datetime, new_input_at: datetime | None) -> RelaunchLimit | None:
    """The limit that refuses a relaunch of the work item now, or None. A launch meets only the day
    window when new input came at `new_input_at`, after the newest relaunch started. The human's launch
    by hand is new input at `now`, and so is the end of the After wait of the branch's issue, at
    `after_wait_end`. GitHub gives a close time in whole seconds, so new input in the second in which
    the relaunch started counts as after it."""
    today = relaunches_today(leases, now)
    if len(today) >= RELAUNCHES_PER_DAY:
        return RelaunchLimit(window="day", relaunches_today=len(today), next_at=next_local_day_start(now))
    within_the_hour = [start for start in _relaunch_starts(leases) if start > now - RELAUNCH_INTERVAL]
    if within_the_hour and (new_input_at is None or new_input_at < within_the_hour[-1].replace(microsecond=0)):
        next_at = within_the_hour[-1] + RELAUNCH_INTERVAL
        return RelaunchLimit(window="hour", relaunches_today=len(today), next_at=next_at)
    return None


def after_wait_end(items: Iterable[Issue | None]) -> datetime | None:
    """When the After wait of a backlog issue ended: when the last of `items`, the items of its After
    line, closed. None while an item is open, and when no item closed. An item is None when GitHub
    holds nothing under its number, which gives no time."""
    closed = [item for item in items if item is not None]
    if any(item.closed_at is None for item in closed):
        return None
    return max((item.closed_at for item in closed if item.closed_at is not None), default=None)


def relaunches_today(leases: Sequence[Lease], now: datetime) -> list[datetime]:
    """When each relaunch of the work item since the local midnight before `now` started, the oldest
    first."""
    return [start for start in _relaunch_starts(leases) if start >= local_day_start(now)]


def _relaunch_starts(leases: Sequence[Lease]) -> list[datetime]:
    """When each relaunch of the work item started, the oldest first. The relaunches are the leases
    that the runner opened, the item's first lease left out."""
    return sorted(lease.started_at for lease in leases[1:] if lease.acquired_by == "runner")


class MachineRefusal(FrozenModel):
    """Why the machine refuses a launch, and the cause of the launch block that the refusal opens."""

    cause: Literal["worker_cap", "memory"]
    reason: str


def machine_refusal(reading: MachineReading, config: MachineConfig) -> MachineRefusal | None:
    """Why the machine refuses a launch, or None: the worker cap, a critical kernel memory pressure,
    or free memory under `memory_needed`."""
    if config.worker_cap is not None:
        if reading.running is None:
            raise ValueError("a reading under a worker cap counts the workers that run")
        launched = reading.running + reading.starting
        if launched >= config.worker_cap:
            return MachineRefusal(
                cause="worker_cap",
                reason=f"the worker cap of {config.worker_cap} is reached: {launched} run or are starting",
            )
    if pressure_refuses_launch(reading.pressure):
        return MachineRefusal(
            cause="memory", reason=f"the kernel reports memory pressure level {reading.pressure.value}, critical"
        )
    needed = memory_needed(reading, config)
    free = reading.memory.free_bytes
    if free < needed:
        return MachineRefusal(cause="memory", reason=f"{free / GIGABYTE:.1f} GB free, needs {needed / GIGABYTE:.1f} GB")
    return None


def pressure_refuses_launch(pressure: MemoryPressure | None) -> TypeGuard[MemoryPressure]:
    """Whether the kernel's memory pressure refuses a launch. A warning level leaves the free
    memory check as the bound, since macOS compresses memory at that level as a matter of course.
    None, the reading of a platform without a pressure level, refuses no launch."""
    return pressure is not None and pressure >= MemoryPressure.CRITICAL


def memory_needed(reading: MachineReading, config: MachineConfig) -> float:
    """The free bytes a launch needs: the floor plus the reserved headroom. The headroom is the
    unreached part of the peak of each worker in a turn, and a whole peak for each worker that has
    no process yet."""
    peak = config.worker_peak_gb * GIGABYTE
    reserved = sum(max(0.0, peak - held) for held in reading.held_bytes) + peak * reading.starting
    return config.memory_floor_gb * GIGABYTE + reserved


def tier_labels_to_replace(item: OpenItem) -> tuple[str, ...]:
    """The tier labels that a runner pass replaces with the mark on an open item:
    every tier label of an issue, and none of a PR, which keeps its tier label."""
    if item.pull_request:
        return ()
    return tuple(label for label in item.labels if label.startswith(TIER_LABEL_PREFIX))
