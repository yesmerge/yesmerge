"""The reviewer step of the runner pass: the notice of a reviewer vendor that failed on more than a
quarter of its runs of stage E in the last 24 hours. A fake stands in for the desktop banner."""

import itertools
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

import pytest
from conftest import CALL_TIMEOUT, FakeDesktop, RegisteredCheckout
from sample_rows import VALID_ROWS, insert

from yesmerge.cli.gate import GateRun
from yesmerge.cli.reviewer_failures import notify_reviewer_failures
from yesmerge.domain.reviewer_failures import VendorFailures, failing_vendors
from yesmerge.models.process_counts import ReviewerRunFact
from yesmerge.models.reviews import RunStatus, Vendor
from yesmerge.project import ProjectConfig
from yesmerge.project.templates import write_template_files
from yesmerge.store.projects import add_project, project_of_id
from yesmerge.store.rows import utc_text

#: 11:00 in Jerusalem, the local time of the tests.
NOW = datetime(2026, 10, 31, 9, 0, tzinfo=UTC)
CODEX_NOTICE = "reviewers: acme/widget: the reviewer vendor codex failed on 3 of its 8 runs in the last 24 hours: "


def fact(vendor: Vendor, status: RunStatus) -> ReviewerRunFact:
    return ReviewerRunFact(at=NOW, vendor=vendor, model="model", status=status, duration_s=None)


@pytest.mark.parametrize(
    ("statuses", "failing"),
    [
        # Exactly a quarter is no more than a quarter.
        (["quota", "ok", "ok", "ok"], []),
        (["quota", "timeout", "ok", "ok"], [VendorFailures("codex", 4, {"quota": 1, "timeout": 1})]),
        # Fewer runs than the minimum send no notice, also when every run failed.
        (["auth", "auth", "auth"], []),
        (["ok", "ok", "ok", "ok", "ok"], []),
    ],
)
def test_a_vendor_fails_often_on_more_than_a_quarter_of_at_least_four_runs(
    statuses: list[RunStatus], failing: list[VendorFailures]
) -> None:
    assert failing_vendors([fact("codex", status) for status in statuses]) == failing


def test_each_vendor_is_judged_on_its_own_runs() -> None:
    runs = [fact("claude", "error"), *(fact("claude", "ok") for _ in range(3)), fact("codex", "quota")]
    runs += [fact("codex", "quota"), fact("codex", "ok"), fact("codex", "ok")]
    assert [failures.vendor for failures in failing_vendors(runs)] == ["codex"]


@pytest.fixture
def database(registered_checkout: RegisteredCheckout, jerusalem_time: None) -> sqlite3.Connection:
    """Project 1, with work item 1, and a second project with work item 2."""
    write_template_files(registered_checkout.folder)
    connection = registered_checkout.connection
    add_project(connection, "acme/other", registered_checkout.folder.parent / "other")
    for item_id, project_id in ((1, 1), (2, 2)):
        insert(
            connection,
            "work_items",
            {"id": item_id, "project_id": project_id, "branch": "b", "started_at": utc_text(NOW)},
        )
    return connection


#: The head of each added run, so that no two runs share the unique key of `review_runs`.
_HEADS = itertools.count(1)


def add_run(connection: sqlite3.Connection, changed: Mapping[str, object]) -> None:
    """One reviewer run of stage E of work item 1, recorded an hour before `NOW`, with the `changed`
    columns, such as the vendor and the status."""
    recorded = utc_text(NOW - timedelta(hours=1))
    row = VALID_ROWS["review_runs"] | {"head_sha": f"h{next(_HEADS)}", "page": 0, "role": "scheduled"}
    row |= {"started_at": recorded, "recorded_at": recorded}
    insert(connection, "review_runs", row | dict(changed))


def notify(connection: sqlite3.Connection, now: datetime = NOW, *, dry_run: bool = False) -> None:
    run = GateRun(
        connection=connection,
        project=project_of_id(connection, 1),
        config=ProjectConfig(),
        timeout=CALL_TIMEOUT,
        now=now,
        cache=None,
        max_age=timedelta(minutes=5),
    )
    notify_reviewer_failures(run, dry_run=dry_run)


def test_the_step_sends_one_notice_a_day_for_a_vendor_that_fails_often(
    database: sqlite3.Connection, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    for status in ("quota", "quota", "timeout", "ok", "ok", "ok", "ok", "ok"):
        add_run(database, {"vendor": "codex", "status": status})
    for _ in range(4):
        add_run(database, {"vendor": "claude", "status": "ok"})
    # None of these runs counts: a run before the window, a run of another project, a run that round 1
    # skipped, and a run of the removed page review.
    failed = {"vendor": "claude", "status": "error"}
    add_run(database, failed | {"recorded_at": utc_text(NOW - timedelta(hours=25))})
    add_run(database, failed | {"work_item_id": 2})
    add_run(database, {"vendor": "claude", "status": "skipped"})
    add_run(database, failed | {"page": 1})
    notify(database, dry_run=True)
    assert fake_desktop.banners == []
    assert f"reviewers: would send: {CODEX_NOTICE}2 quota, 1 timeout" in capsys.readouterr().out
    notify(database)
    notify(database, NOW + timedelta(hours=2))
    assert fake_desktop.banners == [f"{CODEX_NOTICE}2 quota, 1 timeout"]
    # A dry run after the day's notice prints no notice that the pass would not send.
    capsys.readouterr()
    notify(database, NOW + timedelta(hours=2), dry_run=True)
    assert "would send" not in capsys.readouterr().out
    # The next local day sends the notice again while the vendor still fails often.
    add_run(database, {"vendor": "codex", "status": "quota", "recorded_at": utc_text(NOW + timedelta(hours=14))})
    notify(database, NOW + timedelta(hours=15))
    assert len(fake_desktop.banners) == 2
