"""`yesmerge history`: the closed work items of the window, each with its cost priced from the
table of model prices."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.domain.display import local_time
from yesmerge.store.rows import utc_text

NOW = datetime.now(UTC)
#: Each closed work item's id, branch, PR, outcome, usage, days before the test began, and tiers.
CLOSED = (
    (
        2,
        "feature",
        7,
        "completed",
        '{"claude-opus-5-5": {"input": 1000000, "output": 100000}, "claude-new": {"input": 1234, "output": 1000}}',
        0.5,
        ("auto", "human"),
    ),
    (3, "old", None, "dropped", "{}", 40, ("auto",)),
    (4, "imported", None, "resolved", None, 2, ("human",)),
    (5, "past", 9, "completed", None, 3, ()),
)


@pytest.fixture
def closed_items(connection: sqlite3.Connection, pinned_opus_price: None) -> dict[str, str]:
    """The closed items. Returns the expected row of each item by branch."""
    rows: dict[str, str] = {}
    for item_id, branch, pr_number, outcome, usage, days_ago, tiers in CLOSED:
        closed_at = NOW - timedelta(days=days_ago)
        started_at = closed_at - timedelta(hours=5)
        row = {
            "id": item_id,
            "project_id": 1,
            "branch": branch,
            "pr_number": pr_number,
            "started_at": utc_text(started_at),
        }
        insert(connection, "work_items", row | {"closed_at": utc_text(closed_at), "outcome": outcome, "usage": usage})
        for tier in tiers:
            change = {
                "work_item_id": item_id,
                "tier": tier,
                "cause": "list-item",
                "reason": "",
                "at": row["started_at"],
            }
            insert(connection, "tier_changes", change)
        tier = f"tier {tiers[-1]}" if tiers else "no tier"
        rows[branch] = f"{local_time(closed_at)}  {outcome}  {tier}  acme/widget {branch}  "
    rows["feature"] += f"PR #7  started {local_time(NOW - timedelta(hours=17))}  $22.50, 2 k claude-new"
    rows["old"] += f"no PR  started {local_time(NOW - timedelta(days=40, hours=5))}  $0.00"
    rows["imported"] += f"no PR  started {local_time(NOW - timedelta(days=2, hours=5))}  no usage recorded"
    rows["past"] += f"PR #9  started {local_time(NOW - timedelta(days=3, hours=5))}  no usage recorded"
    return rows


@pytest.mark.parametrize(
    ("days", "branches"),
    [
        ([], ["past", "imported", "feature"]),
        (["--days", "60"], ["old", "past", "imported", "feature"]),
        (["--days", "1"], ["feature"]),
    ],
    ids=["the-machine-config-s-window", "sixty-days", "one-day"],
)
def test_the_history_lists_the_items_closed_in_the_window_with_their_newest_tier_or_no_tier_and_cost(  # noqa: PLR0913
    closed_items: dict[str, str], capsys: pytest.CaptureFixture[str], days: list[str], branches: list[str]
) -> None:
    assert main(["history", *days]) == 0
    assert capsys.readouterr().out.splitlines() == [closed_items[branch] for branch in branches]


@pytest.mark.usefixtures("connection")
def test_an_empty_history_says_so(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["history"]) == 0
    assert capsys.readouterr().out == "no work item closed in the last 30 days\n"


def test_a_number_of_days_below_one_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["history", "--days", "0"])
    assert "a number below one" in capsys.readouterr().err
