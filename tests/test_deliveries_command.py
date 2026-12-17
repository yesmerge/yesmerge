"""`yesmerge deliveries --json`, from the rows to the printed JSON, in the local time zone
Asia/Jerusalem. The registered repository `acme/widget` holds the work items of PR #701 at tier auto,
PR #702 at tier human and PR #703 at tier auto."""

import json
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from conftest import RegisteredCheckout
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.models import ProcessRow
from yesmerge.models.tier_changes import Tier
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import processes
from yesmerge.store.rows import utc_text
from yesmerge.store.work import add_work_item, set_pr_number

#: The steps of the project, whose timeouts add up to 22 minutes.
DELIVER_SECTION = """[deliver]
deploy = { run = "git pull --ff-only", timeout = "2m" }
migrate = { run = "make migrate", timeout = "15m" }
migrations = "db/migrations/*.py"
verify = { run = "make healthcheck", timeout = "5m" }

[tiers]
auto_daily_cap = 12
"""
LIVE_OWNER = ProcessRow(pid=4242, parent_pid=1, started_at=datetime(2026, 9, 26, 6, 0, tzinfo=UTC), command="yesmerge")
START = datetime(2026, 9, 1, tzinfo=UTC)
TIERS: tuple[tuple[int, Tier], ...] = ((701, "auto"), (702, "human"), (703, "auto"))


@pytest.fixture
def database(jerusalem_time: None, registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    (registered_checkout.folder / "yesmerge.toml").write_text(DELIVER_SECTION)
    connection = registered_checkout.connection
    for pr, tier in TIERS:
        new = NewWorkItem(project_id=1, branch=f"feature-{pr}", intake=Intake(tier=tier, criterion="c"), at=START)
        item = add_work_item(connection, new)
        assert item is not None
        set_pr_number(connection, item, pr)
    return connection


def delivery(  # noqa: PLR0913
    database: sqlite3.Connection, work_item_id: int, stage: int, merged_at: datetime, **columns: object
) -> None:
    insert(
        database,
        "deliveries",
        {
            "work_item_id": work_item_id,
            "evaluated_head": "a" * 40,
            "stage": stage,
            "merge_sha": "b" * 40,
            "merged_at": utc_text(merged_at),
            "migration_files": "[]",
        }
        | columns,
    )


def printed(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    capsys.readouterr()
    assert main(["deliveries", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def process_table(rows: Sequence[ProcessRow]) -> object:
    def table(timeout: float) -> list[ProcessRow]:
        return list(rows)

    return table


def test_each_row_shows_its_pr_its_local_times_and_whether_its_owner_lives(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, "process_table", process_table([LIVE_OWNER]))
    merged = datetime(2026, 9, 26, 6, 13, 2, 500, tzinfo=UTC)
    verification = (
        '{"measured_at": "2026-09-26T06:20:00+00:00", "probes": [{"name": "site", "passed": true, "detail": "ok"}]}'
    )
    delivery(
        database,
        1,
        4,
        merged,
        deployed_at=utc_text(merged + timedelta(minutes=1)),
        verification=verification,
        owner_pid=LIVE_OWNER.pid,
        owner_started_at=utc_text(LIVE_OWNER.started_at),
    )
    delivery(database, 2, 2, merged, owner_pid=4343, owner_started_at=utc_text(LIVE_OWNER.started_at))
    shown = printed(capsys)
    assert shown["deliveries"] == [
        {
            "id": 1,
            "pr": 701,
            "branch": "feature-701",
            "stage": 4,
            "evaluated_head": "a" * 40,
            "merge_sha": "b" * 40,
            "merged_at": "2026-09-26T09:13:02+03:00",
            "deployed_at": "2026-09-26T09:14:02+03:00",
            "migration_files": [],
            "verification": {
                "measured_at": "2026-09-26T09:20:00+03:00",
                "probes": [{"name": "site", "passed": True, "detail": "ok"}],
            },
            "note": None,
            "closed_at": None,
            "owner_pid": 4242,
            "owner_alive": True,
            "outcome": None,
        },
        shown["deliveries"][1] | {"owner_pid": 4343, "owner_alive": False},
    ]
    assert shown["blocking"] == 2


@pytest.mark.parametrize(("since_merge", "stuck"), [(timedelta(minutes=21), False), (timedelta(minutes=23), True)])
def test_the_blocking_row_is_stuck_after_the_sum_of_the_step_timeouts(  # noqa: PLR0913
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], since_merge: timedelta, stuck: bool
) -> None:
    delivery(database, 2, 3, datetime.now(UTC) - since_merge)
    delivery(database, 1, 4, datetime.now(UTC) - timedelta(hours=2))
    shown = printed(capsys)
    assert (shown["blocking"], shown["stuck"]) == (1, stuck)
