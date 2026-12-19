"""Unit tests of the backlog statuses of `yesmerge.dashboard.board`."""

from datetime import UTC, datetime, timedelta

import pytest
from board_samples import IDLE, LIVES, RUNS, turn

from yesmerge.dashboard.board import _lease_status  # pyright: ignore[reportPrivateUsage]
from yesmerge.domain.display import local_time
from yesmerge.models.board import BranchFacts, Holder
from yesmerge.models.work import BranchLease

OPENED = datetime(2026, 11, 8, 12, 0, tzinfo=UTC)
LEASE = BranchLease(
    id=7,
    work_item_id=1,
    session_id="session-40",
    acquired_by="runner",
    started_at=OPENED,
    ended_at=None,
    end_reason=None,
    project_id=1,
    branch="backlog/40",
)
RUNNING = ("Running", f"lease 7 open since {local_time(OPENED)}", False)
WEDGED = Holder(runs_as_worker=False, interactive=False, in_turn=True, wedge="no progress for 40 minutes")


def facts(holder: Holder | None, **fields: object) -> BranchFacts:
    """The facts of `backlog/40`, held since the lease opened, with `fields`."""
    return BranchFacts.model_validate({"branch": "backlog/40", "holder": holder, "held_since": OPENED} | fields)


@pytest.mark.parametrize(
    ("branch_facts", "expected"),
    [
        pytest.param(None, RUNNING, id="not-read-yet"),
        pytest.param(facts(LIVES, held_since=OPENED - timedelta(hours=1)), RUNNING, id="an-earlier-lease"),
        pytest.param(facts(None), RUNNING, id="no-listed-session"),
        pytest.param(facts(RUNS), RUNNING, id="driven"),
        pytest.param(
            facts(LIVES, last_turn=turn("GATE: hold")), ("Waits", "its session ended at GATE: hold", True), id="ended"
        ),
        pytest.param(facts(LIVES), ("Waits", "its session holds it between turns", True), id="no-turn"),
        pytest.param(facts(IDLE), ("Waits", "no session holds it", False), id="keeps-nothing"),
        pytest.param(
            facts(WEDGED),
            ("Waits", "no session holds it · wedged: no progress for 40 minutes", False),
            id="wedged",
        ),
    ],
)
def test_an_open_lease_reads_running_unless_the_board_read_that_its_session_drives_nothing(
    branch_facts: BranchFacts | None, expected: tuple[str, str, bool]
) -> None:
    status = _lease_status(LEASE, branch_facts)
    assert status is not None
    assert (status.status.label, status.status.detail, status.launch_refused) == expected


def test_a_branch_without_an_open_lease_takes_no_lease_status() -> None:
    assert _lease_status(None, facts(LIVES)) is None
