"""The limit bars of every tab: the memory in use against the most that lets a launch start, the
week's usage against the launch limit of the pacing rule, and the backlog and tier-auto starts of each
project's local day that opened a PR or still run against its daily cap. A bar is full when the runner
refuses a launch for its limit."""

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from yesmerge.cli.backlog_line import capped_starts_today, daily_cap_of
from yesmerge.cli.board_facts import SeenProcesses
from yesmerge.cli.machine_reading import machine_reading
from yesmerge.cli.usage import pacing_now
from yesmerge.config import MachineConfig
from yesmerge.domain.display import local_clock
from yesmerge.domain.model_roles import MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.domain.pacing import LAUNCH_MARGIN, launch_limit
from yesmerge.domain.pricing import HOUR
from yesmerge.domain.runner import GIGABYTE, memory_needed, pressure_refuses_launch
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.project import load_project_config
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.projects import chosen_daily_cap, list_projects, set_chosen_daily_cap

LimitLevel = Literal["green", "amber", "red"]
#: The share of its limit at which a bar turns amber, and the share at which it turns red.
AMBER_SHARE = 0.7
RED_SHARE = 0.9
MEMORY = "used memory"
DAILY_CAP = "daily start cap"
PACE = "weekly AI usage"
#: The last line of the hint of a bar whose limit holds every launch, with the measure of the bar.
_STARTS_WHILE_AT_MOST_THE_LIMIT = "A new worker starts only while {measure} is at or below the limit."


class LimitBar(FrozenModel):
    """One bar: what it measures, the project it measures when it measures one, its figures as
    `used/limit`, the share of the limit used, and the hint that a hover over the bar shows. The hint
    holds one line per step of the calculation of the figures. `cap` is the daily cap that a click on the
    bar edits, and None on a bar that nobody edits."""

    label: str
    scope: str = ""
    figures: str
    share: Annotated[float, Field(ge=0, le=1)]
    hint: str
    cap: int | None = None

    @property
    def level(self) -> LimitLevel:
        if self.share >= RED_SHARE:
            return "red"
        return "amber" if self.share >= AMBER_SHARE else "green"


class LimitBars(FrozenModel):
    """The bars of every tab, and the moment they were read. The machine's bars sit at the top of the
    tab, and the daily-cap bars sit under the tab's choice list."""

    computed_at: AwareDatetime
    machine_bars: tuple[LimitBar, ...]
    daily_cap_bars: tuple[LimitBar, ...]

    def daily_cap_bars_of(self, project: str) -> tuple[LimitBar, ...]:
        """The daily-cap bar of the chosen project, or of every project when the choice is empty."""
        return tuple(bar for bar in self.daily_cap_bars if project in ("", bar.scope))

    def with_daily_cap_bar(self, new: LimitBar) -> LimitBars:
        """The bars with `new` in place of the daily-cap bar of the same project."""
        bars = tuple(new if bar.scope == new.scope else bar for bar in self.daily_cap_bars)
        return self.model_copy(update={"daily_cap_bars": bars})


def limit_bars(machine: MachineConfig, now: datetime) -> LimitBars:
    """The memory bar and the pace bar of the machine, and the daily-cap bar of every registered
    project. A bar whose reading fails shows the error, full and red, in place of its figures."""
    with open_database() as connection:
        projects = list_projects(connection)
        return LimitBars(
            computed_at=now,
            machine_bars=(
                _or_error(MEMORY, "", lambda: memory_bar(connection, machine, now)),
                _or_error(PACE, "", lambda: pace_bar(connection, machine, now)),
            ),
            daily_cap_bars=tuple(
                _or_error(DAILY_CAP, project.repo, partial(daily_cap_bar, connection, project, now))
                for project in projects
            ),
        )


def memory_bar(connection: Connection, machine: MachineConfig, now: datetime) -> LimitBar:
    """The memory in use against the physical memory less the free memory that a launch needs. A
    critical kernel memory pressure refuses a launch, so it fills the bar."""
    reading = machine_reading(connection, machine, now, SeenProcesses.read(machine.call_timeout_seconds))
    total, free = reading.memory.total_bytes, reading.memory.free_bytes
    kept_free = machine.memory_floor_gb * GIGABYTE
    room = memory_needed(reading, machine) - kept_free
    used, limit = total - free, total - kept_free - room
    hint = [
        f"Used: {_gigabytes(used)} = {_gigabytes(total)} in the machine − {_gigabytes(free)} free.",
        f"Limit: {_gigabytes(limit)} = {_gigabytes(total)} − {_gigabytes(kept_free)} kept free − "
        f"{_gigabytes(room)} of room for the workers.",
        f"The room is what each worker may still grow, up to {machine.worker_peak_gb:g} GB per worker. "
        f"Running workers: {len(reading.held_bytes)}. Starting workers: {reading.starting}.",
        _STARTS_WHILE_AT_MOST_THE_LIMIT.format(measure="the used memory"),
    ]
    refused_for_pressure = pressure_refuses_launch(reading.pressure)
    if refused_for_pressure:
        hint.append(
            f"macOS reports memory pressure level {reading.pressure}, so no worker starts and the bar shows full."
        )
    return LimitBar(
        label=MEMORY,
        figures=f"{used / GIGABYTE:.1f}/{limit / GIGABYTE:.1f} GB",
        share=1.0 if refused_for_pressure else limit_share(used, limit),
        hint="\n".join(hint),
    )


def daily_cap_bar(connection: Connection, project: Project, now: datetime) -> LimitBar:
    """The backlog and tier-auto work items the runner started in the local day that opened a PR or
    still run, against the project's daily cap."""
    default_cap = load_project_config(project.primary_checkout).tiers.auto_daily_cap
    cap = daily_cap_of(connection, project.id, default_cap)
    source = (
        "set by auto_daily_cap in [tiers] of the project's yesmerge.toml."
        if chosen_daily_cap(connection, project.id) is None
        else f"set on the dashboard. The project's yesmerge.toml says {default_cap}."
    )
    counted = capped_starts_today(connection, project.id, now)
    hint = (
        f"Backlog and tier-auto work items started since local midnight that opened a PR or still run: {counted}.",
        "A start that ends without a PR does not count.",
        f"Limit: {cap}, {source}",
        "Once the count reaches the limit, the runner starts no more of them until midnight.",
        "Click the limit to change it.",
    )
    return LimitBar(
        label=DAILY_CAP,
        scope=project.repo,
        figures=f"{counted}/{cap}",
        share=limit_share(counted, cap),
        hint="\n".join(hint),
        cap=cap,
    )


def choose_daily_cap(connection: Connection, project: Project, cap: int) -> None:
    """Keep `cap` as the project's daily cap. The default of the project's `yesmerge.toml` removes the
    choice, so the project follows the file again."""
    default_cap = load_project_config(project.primary_checkout).tiers.auto_daily_cap
    set_chosen_daily_cap(connection, project.id, None if cap == default_cap else cap)


def pace_bar(connection: Connection, machine: MachineConfig, now: datetime) -> LimitBar:
    """The week's usage of the newest Claude sample against the launch limit of the pacing rule. The
    bar is full while the check `rate_limited` refuses. Otherwise, without a fresh sample, the pacing
    rule refuses no launch, so the bar is empty."""
    pacing = pacing_now(connection, machine.usage, MODEL_OF_ROLE[WORKER_ROLE], now)
    if pacing.refusal is not None and pacing.refusal.check == "rate_limited":
        hint = ("The pacing rule holds every worker back.", f"The refusal is {pacing.refusal.reason}.")
        return LimitBar(label=PACE, figures="rate limited", share=1.0, hint="\n".join(hint))
    if pacing.sample is None or pacing.allowance is None:
        if pacing.stale_reason is None:
            raise AssertionError("the pacing rule computed no allowance from a fresh sample")
        hint = (
            "No fresh reading of the Claude subscription's weekly usage, so this bar holds no worker back and stays "
            "empty.",
            f"The reading is {pacing.stale_reason}.",
        )
        return LimitBar(label=PACE, figures="no fresh sample", share=0.0, hint="\n".join(hint))
    sample = pacing.sample
    used = sample.seven_day_percent
    limit = launch_limit((now - sample.window_started_at) / HOUR, machine.usage)
    hint = (
        f"Used: {used:.1f}% used so far of the Claude subscription's weekly limit, read at "
        f"{local_clock(sample.at, now)}. The {used:.1f}% is the blue line on the graph of the Usage tab.",
        f"Limit: {limit:.1f}%, the red dashed line on the graph of the Usage tab. The line keeps a margin of "
        f"{LAUNCH_MARGIN:g}% for the launch.",
        _STARTS_WHILE_AT_MOST_THE_LIMIT.format(measure="the used share"),
    )
    return LimitBar(
        label=PACE,
        figures=f"{used:.1f}/{limit:.1f}%",
        share=limit_share(used, limit),
        hint="\n".join(hint),
    )


def limit_share(used: float, limit: float) -> float:
    """The share of `limit` that `used` holds, from 0 to 1. A limit at or under 0 is reached."""
    return 1.0 if limit <= 0 else min(1.0, max(0.0, used / limit))


def _gigabytes(size: float) -> str:
    """`size` bytes as gigabytes with one decimal, such as `7.2 GB`."""
    return f"{size / GIGABYTE:.1f} GB"


def _or_error(label: str, scope: str, build: Callable[[], LimitBar]) -> LimitBar:
    try:
        return build()
    except YesMergeError as error:
        return LimitBar(label=label, scope=scope, figures="unreadable", share=1.0, hint=str(error))
