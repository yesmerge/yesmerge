"""The rules of the runner's launch: the idle-stop rule, the stall-stop rule, the relaunch cap, the
machine's refusal and the tier labels that a pass replaces. The takeover rule's tests are in
`test_lease_rules.py`, and the tests of the backlog line and the backlog waits are in `test_backlog.py`."""

from datetime import UTC, datetime, timedelta
from typing import Literal

import pytest

from yesmerge.config import MachineConfig
from yesmerge.domain.leases import LAUNCH_FAILED, NEVER_BOUND, SESSION_GONE, START_OUTCOME_UNKNOWN, rest_verdict
from yesmerge.domain.runner import (
    MachineReading,
    MachineRefusal,
    RelaunchLimit,
    after_wait_end,
    failed_on_its_sign_in,
    idle_stop_reason,
    machine_refusal,
    relaunch_limit,
    stall_stop_reason,
    tier_labels_to_replace,
)
from yesmerge.models import MemoryPressure, PhysicalMemory
from yesmerge.models.github import Issue, OpenItem
from yesmerge.models.work import AcquiredBy, Lease

#: 10:30 in Jerusalem.
NOW = datetime(2026, 9, 26, 7, 30, tzinfo=UTC)
GIGABYTE = 1024**3
#: Half a second in hours, which starts a lease half a second into its second.
HALF_A_SECOND_IN_HOURS = 0.5 / 3600


def lease(  # noqa: PLR0913
    acquired_by: AcquiredBy, started: datetime, end_reason: str | None = None, ended: datetime | None = None
) -> Lease:
    return Lease(
        id=1,
        work_item_id=1,
        session_id="worker-1",
        acquired_by=acquired_by,
        started_at=started,
        ended_at=ended if ended is not None else (None if end_reason is None else started + timedelta(minutes=5)),
        end_reason=end_reason,
    )


@pytest.mark.parametrize(
    ("turn_end_line", "human_stop", "rested_minutes", "expected"),
    [
        ("GATE: decision", True, 29, "keep"),
        ("GATE: decision", True, 30, "stop"),
        (None, False, 29, "keep"),
        (None, False, 30, "stop"),
        ("GATE: done", False, 29, "takeover"),
        ("GATE: done", False, 30, "stop"),
        ("GATE: approval #7", False, 600, "takeover"),
        ("GATE: waiting CI", False, 600, "takeover"),
    ],
    ids=[
        "human-stop-before-the-idle-stop",
        "human-stop-at-the-idle-stop",
        "no-turn-end-line-before-the-idle-stop",
        "no-turn-end-line-at-the-idle-stop",
        "done-before-the-idle-stop",
        "done-at-the-idle-stop",
        "a-given-approval",
        "a-wait",
    ],
)
def test_one_rule_stops_takes_over_or_keeps_a_resting_worker(  # noqa: PLR0913
    turn_end_line: str | None, human_stop: bool, rested_minutes: int, expected: str
) -> None:
    assert rest_verdict(turn_end_line, human_stop, timedelta(minutes=rested_minutes)) == expected


@pytest.mark.parametrize(
    ("turn_end_line", "human_stop", "rested_minutes", "expected"),
    [
        ("GATE: decision", True, 31, "idle at GATE: decision for 31 minutes"),
        ("GATE: done", False, 45, "idle at GATE: done for 45 minutes"),
        (None, False, 45, "idle without a turn-end line for 45 minutes"),
        ("GATE: decision", True, 29, None),
        ("GATE: waiting CI", False, 45, None),
    ],
    ids=["at-a-decision", "at-done", "without-a-turn-end-line", "rested-too-short", "at-a-wait"],
)
def test_the_idle_stop_names_the_turn_end_line_and_the_rest(  # noqa: PLR0913
    turn_end_line: str | None, human_stop: bool, rested_minutes: int, expected: str | None
) -> None:
    assert idle_stop_reason(turn_end_line, human_stop, timedelta(minutes=rested_minutes)) == expected


@pytest.mark.parametrize(
    ("turn_end_line", "expected"),
    [
        (None, "stalled: no progress for 95 minutes"),
        ("GATE: done", "stalled: no progress for 95 minutes"),
        ("GATE: approval #7", "stalled: no progress for 95 minutes"),
        ("GATE: decision", None),
        ("GATE: hold", None),
    ],
    ids=["without-a-turn-end-line", "after-done", "after-an-approval", "after-a-decision", "after-a-hold"],
)
def test_a_pass_stops_a_stalled_worker_unless_its_last_turn_end_line_is_a_decision_or_a_hold(
    turn_end_line: str | None, expected: str | None
) -> None:
    assert stall_stop_reason("no progress for 95 minutes", turn_end_line) == expected


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("starts", "new_input_minutes_ago", "expected"),
    [
        ([], None, None),
        ([("runner", 20)], None, None),
        ([("runner", 20), ("runner", 5)], None, None),
        (
            [("human", 20), ("runner", 1)],
            None,
            RelaunchLimit(window="hour", relaunches_today=1, next_at=NOW + timedelta(minutes=30)),
        ),
        ([("human", 20), ("runner", 1)], 0, None),
        ([("human", 20), ("runner", 1)], 10, None),
        ([("human", 20), ("runner", 1 - HALF_A_SECOND_IN_HOURS)], 30, None),
        (
            [("human", 20), ("runner", 1)],
            40,
            RelaunchLimit(window="hour", relaunches_today=1, next_at=NOW + timedelta(minutes=30)),
        ),
        ([("runner", 20), ("resume", 1)], None, None),
        ([("runner", 20), ("runner", 12), ("runner", 9), ("runner", 5)], None, None),
        (
            [("runner", 20), ("runner", 9), ("runner", 6), ("runner", 3)],
            None,
            RelaunchLimit(window="day", relaunches_today=3, next_at=datetime(2026, 9, 26, 21, 0, tzinfo=UTC)),
        ),
        (
            [("runner", 20), ("runner", 9), ("runner", 6), ("runner", 3)],
            0,
            RelaunchLimit(window="day", relaunches_today=3, next_at=datetime(2026, 9, 26, 21, 0, tzinfo=UTC)),
        ),
    ],
    ids=[
        "no-lease",
        "the-first-lease",
        "a-relaunch-hours-ago",
        "a-relaunch-within-the-hour",
        "a-launch-by-hand-within-the-hour",
        "an-after-wait-that-ended-after-the-relaunch",
        "an-after-wait-that-ended-in-the-second-of-the-relaunch",
        "an-after-wait-that-ended-before-the-relaunch",
        "an-old-wedge-resume",
        "two-relaunches-today-one-yesterday",
        "three-relaunches-today",
        "new-input-after-three-relaunches-today",
    ],
)
def test_a_relaunch_by_the_pass_waits_an_hour_and_any_relaunch_stops_at_three_a_local_day(
    starts: list[tuple[AcquiredBy, float]], new_input_minutes_ago: int | None, expected: RelaunchLimit | None
) -> None:
    """Each lease starts half an hour after the given hours before now, 10:30 in Jerusalem. The first
    lease started yesterday afternoon, and the relaunch 11.5 hours ago yesterday at 23:00. New input,
    such as a launch by hand at now, came the given minutes before now, or never."""
    leases = [lease(by, NOW - timedelta(hours=hours) + timedelta(minutes=30)) for by, hours in starts]
    new_input_at = None if new_input_minutes_ago is None else NOW - timedelta(minutes=new_input_minutes_ago)
    assert relaunch_limit(leases, NOW, new_input_at) == expected


#: The end reason of a lease whose launch failed at a step of `[setup]`.
SETUP_FAILED = f"{LAUNCH_FAILED}step sync exited 1"
STARTED_FOUR_TIMES = [SESSION_GONE, NEVER_BOUND, f"{START_OUTCOME_UNKNOWN}a timeout", SESSION_GONE]


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("end_reasons", "newest_minutes_ago", "expected"),
    [
        ([SESSION_GONE, *[SETUP_FAILED] * 3], 90, None),
        ([SETUP_FAILED, *STARTED_FOUR_TIMES[1:]], 90, None),
        (
            [*STARTED_FOUR_TIMES, SETUP_FAILED],
            90,
            RelaunchLimit(window="day", relaunches_today=3, next_at=datetime(2026, 9, 26, 21, 0, tzinfo=UTC)),
        ),
        (
            [SESSION_GONE, SETUP_FAILED],
            10,
            RelaunchLimit(window="hour", relaunches_today=0, next_at=NOW + timedelta(minutes=50)),
        ),
    ],
    ids=[
        "three-relaunches-that-started-no-worker",
        "a-first-launch-that-started-no-worker",
        "three-relaunches-that-may-have-started-a-worker",
        "a-pass-within-the-hour-of-a-failed-relaunch",
    ],
)
def test_a_launch_that_started_no_worker_counts_in_the_hour_window_and_not_in_the_day_window(
    end_reasons: list[str], newest_minutes_ago: int, expected: RelaunchLimit | None
) -> None:
    """The runner opened each lease, one minute after the lease before it."""
    newest = NOW - timedelta(minutes=newest_minutes_ago)
    leases = [
        lease("runner", newest - timedelta(minutes=age), reason)
        for age, reason in zip(reversed(range(len(end_reasons))), end_reasons, strict=True)
    ]
    assert relaunch_limit(leases, NOW, None) == expected


def named_item(closed_minutes_ago: int | None) -> Issue:
    """An item of an After line, open when `closed_minutes_ago` is None."""
    closed_at = None if closed_minutes_ago is None else NOW - timedelta(minutes=closed_minutes_ago)
    return Issue(
        title="Item",
        body="",
        created_at=NOW - timedelta(days=1),
        labels=(),
        state="open" if closed_at is None else "closed",
        pull_request=False,
        closing=None if closed_at is None else "closed as completed",
        closed_at=closed_at,
        author="acme",
        author_role="OWNER",
    )


@pytest.mark.parametrize(
    ("closed_minutes_ago", "expected_minutes_ago"),
    [([], None), ([None], None), ([30, None], None), ([30, 10], 10), ([30, "gone"], 30), (["gone"], None)],
    ids=["no-item", "an-open-item", "one-item-still-open", "every-item-closed", "a-number-gone", "only-a-gone-number"],
)
def test_an_after_wait_ends_when_the_last_item_closes(
    closed_minutes_ago: list[int | Literal["gone"] | None], expected_minutes_ago: int | None
) -> None:
    """Each item closed the given minutes before now, is open at None, or is a number that GitHub
    holds nothing under at `gone`."""
    items = [None if minutes == "gone" else named_item(minutes) for minutes in closed_minutes_ago]
    expected = None if expected_minutes_ago is None else NOW - timedelta(minutes=expected_minutes_ago)
    assert after_wait_end(items) == expected


def reading(  # noqa: PLR0913
    running: int | None = 0,
    held_gb: tuple[float, ...] = (),
    starting: int = 0,
    pressure: int | None = 1,
    free_gb: float = 32,
) -> MachineReading:
    return MachineReading(
        running=running,
        held_bytes=tuple(int(held * GIGABYTE) for held in held_gb),
        starting=starting,
        pressure=None if pressure is None else MemoryPressure(pressure),
        memory=PhysicalMemory(free_bytes=int(free_gb * GIGABYTE), total_bytes=64 * GIGABYTE),
    )


CONFIG = MachineConfig(worker_cap=3, memory_floor_gb=3.0, worker_peak_gb=1.5)


@pytest.mark.parametrize(
    ("machine", "expected"),
    [
        (reading(running=2, held_gb=(0.5, 0.5)), None),
        (
            reading(running=2, starting=1),
            MachineRefusal(cause="worker_cap", reason="the worker cap of 3 is reached: 3 run or are starting"),
        ),
        (reading(pressure=2), None),
        (
            reading(pressure=4),
            MachineRefusal(cause="memory", reason="the kernel reports memory pressure level 4, critical"),
        ),
        # The floor, 1.0 GB unreached by the first worker, none by the second, and a whole peak.
        (
            reading(held_gb=(0.5, 2.0), starting=1, free_gb=5.4),
            MachineRefusal(cause="memory", reason="5.4 GB free, needs 5.5 GB"),
        ),
        (reading(held_gb=(0.5, 2.0), starting=1, free_gb=5.5), None),
        (reading(pressure=None), None),
        (
            reading(pressure=None, held_gb=(0.5, 2.0), starting=1, free_gb=5.4),
            MachineRefusal(cause="memory", reason="5.4 GB free, needs 5.5 GB"),
        ),
    ],
    ids=[
        "fine",
        "the-worker-cap",
        "memory-pressure-warning",
        "memory-pressure-critical",
        "short-of-memory",
        "just-enough-memory",
        "no-pressure-level",
        "no-pressure-level-short-of-memory",
    ],
)
def test_the_machine_refuses_a_launch_at_the_cap_under_pressure_or_short_of_memory(
    machine: MachineReading, expected: MachineRefusal | None
) -> None:
    assert machine_refusal(machine, CONFIG) == expected


def test_without_a_worker_cap_only_memory_bounds_the_launches() -> None:
    assert machine_refusal(reading(running=40), MachineConfig()) is None
    assert machine_refusal(reading(running=None), MachineConfig()) is None


def test_a_reading_under_a_worker_cap_must_count_the_workers_that_run() -> None:
    with pytest.raises(ValueError, match="counts the workers that run"):
        machine_refusal(reading(running=None), CONFIG)


@pytest.mark.parametrize(
    ("labels", "pull_request", "expected"),
    [
        pytest.param(("tier:auto", "cleanup"), False, ("tier:auto",), id="an-issue-with-a-tier-label"),
        pytest.param(("tier:human", "backlog", "tier:auto"), False, ("tier:human", "tier:auto"), id="both-tier-labels"),
        pytest.param(("backlog", "cleanup"), False, (), id="an-issue-with-the-mark-alone"),
        pytest.param(("tier:auto",), True, (), id="a-pr-keeps-its-tier-label"),
    ],
)
def test_a_pass_replaces_every_tier_label_of_an_issue_and_none_of_a_pr(
    labels: tuple[str, ...], pull_request: bool, expected: tuple[str, ...]
) -> None:
    item = OpenItem(
        number=7, title="Issue 7", labels=labels, pull_request=pull_request, author="acme", author_role="OWNER"
    )
    assert tier_labels_to_replace(item) == expected


@pytest.mark.parametrize(
    ("api_error", "text", "expected"),
    [
        ("authentication_failed", "Failed to authenticate. API Error: 401 OAuth access token is invalid.", True),
        ("authentication_failed", "Failed to authenticate: OAuth session expired and could not be refreshed", True),
        ("authentication_failed", "Please run /login · API Error: 403 Attention Required! | Cloudflare", False),
        ("rate_limit", "API Error: 429 rate limited", False),
        (None, "Failed to authenticate. API Error: 401 OAuth access token is invalid.", False),
    ],
    ids=["revoked-token", "expired-login", "cloudflare-block", "rate-limit", "a-model-response"],
)
def test_only_a_refused_sign_in_reads_as_a_failed_sign_in(api_error: str | None, text: str, expected: bool) -> None:
    assert failed_on_its_sign_in(api_error, text) is expected
