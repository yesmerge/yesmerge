"""The limit bars of every tab: the memory bar, the pace bar and the daily-cap bar of each project,
over the database of `connection`, whose project 1 has no readable `yesmerge.toml`."""

import re
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeMachine

from yesmerge.config import MachineConfig
from yesmerge.dashboard import limits
from yesmerge.dashboard.limits import (
    DAILY_CAP,
    MEMORY,
    PACE,
    LimitBar,
    LimitLevel,
    limit_bars,
    limit_share,
    memory_bar,
    pace_bar,
)
from yesmerge.domain.pacing import PacingResult
from yesmerge.models import MemoryPressure, YesMergeError
from yesmerge.models.usage import FailedRow, Sample
from yesmerge.origins import processes
from yesmerge.store.usage import add_usage_row

pytestmark = pytest.mark.usefixtures("fake_claude", "own_process_table")
#: The fake machine has 64 of its 128 GB free, so a floor of 4 GB leaves 124 GB to use.
MACHINE = MachineConfig(memory_floor_gb=4.0)


@pytest.mark.parametrize(
    ("share", "level"), [(0.0, "green"), (0.69, "green"), (0.7, "amber"), (0.89, "amber"), (0.9, "red"), (1.0, "red")]
)
def test_a_bar_turns_amber_then_red_as_it_nears_its_limit(share: float, level: LimitLevel) -> None:
    assert LimitBar(label=PACE, figures="", share=share, hint="").level == level


def test_the_memory_bar_shows_the_memory_in_use_against_the_memory_a_launch_leaves_usable(
    connection: sqlite3.Connection, machine: FakeMachine
) -> None:
    bar = memory_bar(connection, MACHINE, datetime.now(UTC))
    assert (bar.figures, bar.share, bar.level) == ("64.0/124.0 GB", 64 / 124, "green")


def test_a_critical_memory_pressure_fills_the_memory_bar(connection: sqlite3.Connection, machine: FakeMachine) -> None:
    machine.pressure = MemoryPressure.CRITICAL
    bar = memory_bar(connection, MACHINE, datetime.now(UTC))
    assert (bar.figures, bar.share, bar.level) == ("64.0/124.0 GB", 1.0, "red")
    assert bar.hint.splitlines()[-1] == (
        "macOS reports memory pressure level 4, so no worker starts and the bar shows full."
    )


@pytest.mark.parametrize("pressure", [MemoryPressure.WARNING, None], ids=["warning", "no-pressure-level"])
def test_a_warning_or_no_memory_pressure_leaves_the_memory_bar_to_the_free_memory_and_the_hint_shows_the_sums(
    connection: sqlite3.Connection, machine: FakeMachine, pressure: MemoryPressure | None
) -> None:
    machine.pressure = pressure
    bar = memory_bar(connection, MACHINE, datetime.now(UTC))
    assert (bar.figures, bar.share, bar.level) == ("64.0/124.0 GB", 64 / 124, "green")
    assert bar.hint.splitlines() == [
        "Used: 64.0 GB = 128.0 GB in the machine − 64.0 GB free.",
        "Limit: 124.0 GB = 128.0 GB − 4.0 GB kept free − 0.0 GB of room for the workers.",
        "The room is what each worker may still grow, up to 1.5 GB per worker. Running workers: 0. "
        "Starting workers: 0.",
        "A new worker starts only while the used memory is at or below the limit.",
    ]


def test_the_pace_bar_without_a_sample_is_empty_and_says_launches_go_on(connection: sqlite3.Connection) -> None:
    bar = pace_bar(connection, MACHINE, datetime.now(UTC))
    assert (bar.figures, bar.share) == ("no fresh sample", 0.0)
    assert bar.hint.splitlines() == [
        "No fresh reading of the Claude subscription's weekly usage, so this bar holds no worker back and stays empty.",
        "The reading is stale: no sample yet.",
    ]


@pytest.mark.parametrize("sample_age", [None, timedelta(minutes=10)], ids=["no-sample", "a-fresh-sample"])
def test_the_pace_bar_is_full_while_a_rate_limited_row_refuses(
    connection: sqlite3.Connection, sample_age: timedelta | None
) -> None:
    now = datetime.now(UTC)
    if sample_age is not None:
        sample = Sample(
            at=now - sample_age,
            seven_day_percent=10.0,
            seven_day_resets_at=now + timedelta(days=3),
            window_started_at=now - timedelta(days=4),
            five_hour_percent=None,
            five_hour_resets_at=None,
            fable_percent=None,
        )
        add_usage_row(connection, "claude", sample)
    add_usage_row(connection, "claude", FailedRow(at=now - timedelta(minutes=4), kind="rate_limited"))
    bar = pace_bar(connection, MACHINE, now)
    assert (bar.figures, bar.share, bar.level) == ("rate limited", 1.0, "red")
    assert bar.hint.splitlines() == [
        "The pacing rule holds every worker back.",
        "The refusal is rate_limited: a Claude usage reading 4 minutes ago failed with rate_limited, and no sample "
        "came after it, so the subscription's limit is spent.",
    ]


def test_the_pace_bar_refuses_a_fresh_result_without_an_allowance(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = PacingResult(model="claude-opus-5-5", sample=None, allowance=None, refusal=None)

    def no_allowance(*arguments: object) -> PacingResult:
        return result

    monkeypatch.setattr(limits, "pacing_now", no_allowance)
    with pytest.raises(AssertionError, match="no allowance from a fresh sample"):
        pace_bar(connection, MACHINE, datetime.now(UTC))


@pytest.mark.usefixtures("usage_allows")
def test_the_pace_bar_shows_the_weeks_usage_against_the_launch_limit(connection: sqlite3.Connection) -> None:
    # The week started four days ago, so twice the even pace passes 100, while the reserve of 20% of the
    # three days left holds back 8.6%. The launch margin is 0.2%, so the limit is 91.2%.
    bar = pace_bar(connection, MACHINE, datetime.now(UTC))
    assert (bar.figures, bar.level) == ("10.0/91.2%", "green")
    assert bar.share == pytest.approx(10 / (100 - 0.2 * 72 / 168 * 100 - 0.2), abs=1e-3)
    used, *steps = bar.hint.splitlines()
    assert re.fullmatch(
        r"Used: 10\.0% used so far of the Claude subscription's weekly limit, read at "
        r"(\d{4}-\d\d-\d\d )?\d\d:\d\d\. The 10\.0% is the blue line on the graph of the Usage tab\.",
        used,
    )
    assert steps == [
        "Limit: 91.2%, the red dashed line on the graph of the Usage tab. The line keeps a margin of 0.2% for the "
        "launch.",
        "A new worker starts only while the used share is at or below the limit.",
    ]


@pytest.mark.parametrize(
    ("used", "limit", "share"),
    [(1.0, 4.0, 0.25), (5.0, -1.0, 1.0), (5.0, 0.0, 1.0), (-1.0, 4.0, 0.0), (9.0, 4.0, 1.0)],
    ids=["a-quarter", "a-limit-under-zero", "a-limit-of-zero", "usage-under-zero", "usage-over-the-limit"],
)
def test_a_limit_at_or_under_zero_or_usage_over_it_fills_the_bar(used: float, limit: float, share: float) -> None:
    assert limit_share(used, limit) == share


@pytest.mark.usefixtures("machine")
def test_a_reading_that_fails_shows_its_error_in_a_full_red_bar(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(timeout: float) -> MemoryPressure:
        raise YesMergeError("`sysctl` exited 1")

    monkeypatch.setattr(processes, "memory_pressure", fails)
    now = datetime.now(UTC)
    read = limit_bars(MACHINE, now)
    assert read.computed_at == now
    memory, pace = read.machine_bars
    (daily_cap,) = read.daily_cap_bars
    assert memory == LimitBar(label=MEMORY, figures="unreadable", share=1.0, hint="`sysctl` exited 1")
    assert (daily_cap.label, daily_cap.scope, daily_cap.figures, daily_cap.level) == (
        DAILY_CAP,
        "acme/widget",
        "unreadable",
        "red",
    )
    assert pace.label == PACE
