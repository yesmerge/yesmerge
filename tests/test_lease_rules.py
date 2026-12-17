import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from yesmerge.domain.leases import (
    LAUNCH_FAILED,
    NEVER_BOUND,
    SESSION_GONE,
    START_OUTCOME_UNKNOWN,
    Holder,
    late_worker,
    no_worker_started,
    stale_lease_reason,
    takeover,
)
from yesmerge.models import ClaudeSession, YesMergeError
from yesmerge.models.work import AcquiredBy, BranchLease, Lease, LeaseEnd, LeaseHeldError

NOW = datetime(2026, 9, 25, 10, 0, tzinfo=UTC)
BIND_TIMEOUT = timedelta(minutes=10)
YOUNG = BIND_TIMEOUT - timedelta(seconds=1)


@pytest.mark.parametrize(
    ("session_id", "acquired_by", "age", "expected"),
    [
        ("running", "human", timedelta(days=3), None),
        ("gone", "human", timedelta(seconds=1), SESSION_GONE),
        (None, "runner", YOUNG, None),
        (None, "runner", BIND_TIMEOUT, NEVER_BOUND),
        (None, "resume", BIND_TIMEOUT, NEVER_BOUND),
        ("starting", "runner", YOUNG, None),
        ("starting", "resume", YOUNG, None),
        ("starting", "runner", BIND_TIMEOUT, SESSION_GONE),
        ("running", "runner", timedelta(days=3), None),
    ],
    ids=[
        "running-holder",
        "gone-holder",
        "claim-inside-the-age",
        "claim-at-the-age",
        "resume-claim-at-the-age",
        "bound-worker-starting-inside-the-age",
        "resumed-worker-starting-inside-the-age",
        "bound-worker-without-a-process-at-the-age",
        "running-worker",
    ],
)
def test_an_open_lease_holds_while_its_session_runs_or_the_runner_opened_it_recently(  # noqa: PLR0913
    session_id: str | None, acquired_by: AcquiredBy, age: timedelta, expected: str | None
) -> None:
    lease = Lease(
        id=1,
        work_item_id=1,
        session_id=session_id,
        acquired_by=acquired_by,
        started_at=NOW - age,
        ended_at=None,
        end_reason=None,
    )
    assert stale_lease_reason(lease, {"running"}, NOW, BIND_TIMEOUT) == expected


#: The end reason of a lease whose launch failed before its worker started.
NOT_TRUSTED = f"{LAUNCH_FAILED}`claude --bg` exited 1: Workspace not trusted"


@pytest.mark.parametrize(
    ("end_reasons", "expected"),
    [
        ((), False),
        ((NOT_TRUSTED,), True),
        ((NOT_TRUSTED, NOT_TRUSTED), True),
        ((NEVER_BOUND,), False),
        ((f"{START_OUTCOME_UNKNOWN}`claude --bg` did not finish within 30.0 s",), False),
        ((NOT_TRUSTED, SESSION_GONE), False),
        ((NOT_TRUSTED, None), False),
    ],
    ids=[
        "no-lease",
        "one-failed-launch",
        "two-failed-launches",
        "never-bound",
        "a-start-of-unknown-outcome",
        "a-worker-ran",
        "an-open-lease",
    ],
)
def test_no_worker_started_when_each_lease_ended_at_a_launch_that_failed_before_its_worker(
    end_reasons: tuple[str | None, ...], expected: bool
) -> None:
    leases = [
        Lease(
            id=number,
            work_item_id=1,
            session_id=None,
            acquired_by="runner",
            started_at=NOW,
            ended_at=None if reason is None else NOW,
            end_reason=reason,
        )
        for number, reason in enumerate(end_reasons, start=1)
    ]
    assert no_worker_started(leases) == expected


WORKTREE = Path("/worktrees/plan/T1")


def listed(session_id: str, kind: Literal["interactive", "background"], name: str, cwd: Path) -> ClaudeSession:  # noqa: PLR0913
    return ClaudeSession(session_id=session_id, name=name, kind=kind, cwd=cwd, started_at=NOW)


@pytest.mark.parametrize(
    ("sessions", "expected"),
    [
        ([listed("running", "background", "plan/T1", WORKTREE)], "running"),
        ([listed("gone", "background", "plan/T1", WORKTREE)], None),
        ([listed("running", "interactive", "plan/T1", WORKTREE)], None),
        ([listed("running", "background", "plan/T2", WORKTREE)], None),
        ([listed("running", "background", "plan/T1", Path("/elsewhere/plan/T1"))], None),
    ],
    ids=["its-worker", "process-gone", "interactive", "other-name", "other-folder"],
)
def test_the_late_worker_is_the_one_live_background_session_named_after_the_branch_in_its_worktree(
    sessions: list[ClaudeSession], expected: str | None
) -> None:
    assert late_worker("plan/T1", WORKTREE, sessions, {"running", "also-running"}) == expected


def test_the_late_worker_is_found_through_a_symlink_to_its_worktree(tmp_path: Path) -> None:
    worktree = tmp_path / "worktrees" / "plan" / "T1"
    worktree.mkdir(parents=True)
    linked = tmp_path / "linked"
    linked.symlink_to(tmp_path / "worktrees")
    sessions = [listed("running", "background", "plan/T1", linked / "plan" / "T1")]
    assert late_worker("plan/T1", worktree, sessions, {"running"}) == "running"


def test_two_late_workers_refuse_because_neither_can_be_told_for_the_worker() -> None:
    sessions = [
        listed("running", "background", "plan/T1", WORKTREE),
        listed("also-running", "background", "plan/T1", WORKTREE),
    ]
    with pytest.raises(YesMergeError, match=re.escape(f"2 live background sessions named plan/T1 run in {WORKTREE}:")):
        late_worker("plan/T1", WORKTREE, sessions, {"running", "also-running"})


def holder(  # noqa: PLR0913
    acquired_by: AcquiredBy,
    *,
    idle: bool,
    turn_end_line: str | None,
    human_stop: bool,
    rested: timedelta = timedelta(minutes=5),
) -> Holder:
    held = BranchLease(
        id=1,
        work_item_id=1,
        session_id="worker-1",
        acquired_by=acquired_by,
        started_at=NOW - timedelta(hours=1),
        project_id=1,
        ended_at=None,
        end_reason=None,
        branch="plan/T1",
    )
    return Holder(lease=held, idle=idle, turn_end_line=turn_end_line, human_stop=human_stop, rested=rested)


IDLE_AT_A_WAIT = "takeover by runner: idle at GATE: waiting CI"


@pytest.mark.parametrize(
    ("live", "expected"),
    [
        (holder("runner", idle=True, turn_end_line="GATE: waiting CI", human_stop=False), IDLE_AT_A_WAIT),
        (holder("resume", idle=True, turn_end_line="GATE: waiting CI", human_stop=False), IDLE_AT_A_WAIT),
        (
            holder("runner", idle=True, turn_end_line="GATE: done", human_stop=False),
            "takeover by runner: idle at GATE: done",
        ),
        (holder("runner", idle=True, turn_end_line="GATE: done", human_stop=False, rested=timedelta(minutes=30)), None),
        (holder("runner", idle=True, turn_end_line="GATE: approval #7", human_stop=True), None),
        (holder("runner", idle=True, turn_end_line=None, human_stop=False), None),
        (holder("runner", idle=False, turn_end_line="GATE: waiting CI", human_stop=False), None),
        (holder("runner", idle=False, turn_end_line=None, human_stop=False), None),
        (holder("takeover", idle=True, turn_end_line="GATE: waiting CI", human_stop=False), None),
    ],
    ids=[
        "own-idle-at-a-wait",
        "own-resumed-idle-at-a-wait",
        "own-idle-at-done",
        "own-idle-at-done-past-the-idle-stop",
        "idle-at-a-wanted-approval",
        "idle-without-a-turn-end-line",
        "in-a-turn",
        "in-a-turn-without-a-turn-end-line",
        "a-takeover-s-idle-session",
    ],
)
def test_the_runner_takes_over_only_its_own_idle_worker(live: Holder, expected: str | None) -> None:
    if expected is None:
        with pytest.raises(LeaseHeldError):
            takeover(live)
        return
    assert takeover(live) == LeaseEnd(lease=live.lease, reason=expected)
