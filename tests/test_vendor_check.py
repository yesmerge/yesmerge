"""The vendor step of the runner pass: the weekly vendor-check issue of a project whose `yesmerge.toml`
holds a `[vendors]` section, and YesMerge's own opt-in. A fake stands in for GitHub."""

import sqlite3
from collections.abc import Generator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from conftest import CALL_TIMEOUT, FakeGithub

from yesmerge.cli.gate import GateRun
from yesmerge.cli.vendor_check import VENDOR_CHECK_LABEL, check_vendors, last_check_day, pin_files_text
from yesmerge.config.files import load_toml_model
from yesmerge.models import Project
from yesmerge.models.github import NO_SUB_ISSUES, Closing, ListedIssue
from yesmerge.project import ProjectConfig, VendorsSection
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

ROOT = Path(__file__).parent.parent
#: A Thursday, in the week whose check is due on Sunday 2026-09-27.
NOW = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
TITLE = "Weekly vendor check of acme/widget, 2026-09-27"
VENDORS = VendorsSection(pin_files=[Path("src/app/models.py")])
#: 00:30 of Monday 2026-09-21 in Jerusalem, the local time of the tests.
LAST_CHECK_CLOSED = datetime(2026, 9, 20, 21, 30, tzinfo=UTC)


@pytest.fixture
def project(
    tmp_path: Path, fake_github: FakeGithub, jerusalem_time: None
) -> Generator[tuple[sqlite3.Connection, Project]]:
    with open_database() as connection:
        project, _ = add_project(connection, "acme/widget", tmp_path / "widget")
        yield connection, project


def check_issue(number: int, closing: Closing | None, closed: datetime = LAST_CHECK_CLOSED) -> ListedIssue:
    """Vendor-check issue `number` of an earlier week. A `closing` closes the issue at `closed`."""
    return ListedIssue(
        number=number,
        title=f"Weekly vendor check of acme/widget, week {number}",
        body="",
        labels=("backlog", VENDOR_CHECK_LABEL),
        created_at=datetime(2026, 9, 1, tzinfo=UTC),
        repo="acme/widget",
        parent=None,
        sub_issues=NO_SUB_ISSUES,
        closed_at=None if closing is None else closed,
        closing=closing,
        author="acme",
        author_role="OWNER",
    )


def check(  # noqa: PLR0913
    project: tuple[sqlite3.Connection, Project], config: ProjectConfig, now: datetime = NOW, *, dry_run: bool = False
) -> None:
    connection, registered = project
    run = GateRun(
        connection=connection,
        project=registered,
        config=config,
        timeout=CALL_TIMEOUT,
        now=now,
        cache=None,
        max_age=timedelta(minutes=5),
    )
    check_vendors(run, dry_run=dry_run)


def test_the_first_pass_of_the_week_files_the_check_s_issue_once(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    config = ProjectConfig(vendors=VENDORS)
    check(project, config)
    check(project, config, NOW + timedelta(days=2))
    assert list(fake_github.issues) == [1]
    title, body = fake_github.issues[1]
    assert title == TITLE
    assert fake_github.labels[1] == ["backlog", VENDOR_CHECK_LABEL]
    assert "`[vendors] pin_files` of `yesmerge.toml` names the files that hold pins: `src/app/models.py`." in body
    assert "uses for the changes since 2026-06-29, and file one backlog issue" in body
    assert "`yesmerge attention notify vendor-check:2026-09-27 --text" in body
    assert "Add `--label urgent` for a task that the retirement date of a pinned model asks for." in body
    assert "- clear: every other task." in body


def test_the_check_reads_the_vendors_since_the_local_day_of_the_last_completed_check(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    fake_github.put_issue(check_issue(1, "closed as completed"))
    fake_github.put_issue(check_issue(2, "closed as not planned", LAST_CHECK_CLOSED + timedelta(days=3)))
    check(project, ProjectConfig(vendors=VENDORS))
    _, body = fake_github.issues[3]
    assert "uses for the changes since 2026-09-21, and file one backlog issue" in body
    assert "of each vendor for these changes since 2026-09-21:" in body


@pytest.mark.parametrize(
    ("issues", "expected"),
    [
        ([], None),
        ([check_issue(1, None)], None),
        ([check_issue(1, "closed as not planned")], None),
        (
            [
                check_issue(1, "closed as completed", LAST_CHECK_CLOSED - timedelta(days=7)),
                check_issue(2, "closed as completed"),
                check_issue(3, None),
            ],
            date(2026, 9, 21),
        ),
    ],
    ids=["none", "open", "not-planned", "newest-completed"],
)
def test_the_last_check_day_is_the_local_day_of_the_newest_completed_check(
    issues: list[ListedIssue], expected: date | None, jerusalem_time: None
) -> None:
    assert last_check_day(issues) == expected


def test_the_next_sunday_files_the_next_week_s_check(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    config = ProjectConfig(vendors=VENDORS)
    check(project, config)
    check(project, config, datetime(2026, 10, 4, 3, 0, tzinfo=UTC))
    assert [title for title, _ in fake_github.issues.values()] == [
        TITLE,
        "Weekly vendor check of acme/widget, 2026-10-04",
    ]


def test_a_project_without_a_vendors_section_gets_no_issue(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub
) -> None:
    check(project, ProjectConfig())
    assert fake_github.issues == {}


def test_a_dry_run_prints_the_check_it_would_file(
    project: tuple[sqlite3.Connection, Project], fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    check(project, ProjectConfig(vendors=VENDORS), dry_run=True)
    assert capsys.readouterr().out.splitlines()[-1].endswith(f"vendors: would file in acme/widget: {TITLE}")
    assert fake_github.issues == {}


@pytest.mark.parametrize(
    ("pin_files", "expected"),
    [
        ([], "none"),
        ([Path("a.py"), Path("b/c.py")], "`a.py`, `b/c.py`"),
    ],
    ids=["none", "two"],
)
def test_the_pin_files_text_names_each_file(pin_files: list[Path], expected: str) -> None:
    assert pin_files_text(pin_files) == expected


def test_yesmerge_s_own_vendors_section_names_files_that_exist() -> None:
    section = load_toml_model(ROOT / "yesmerge.toml", ProjectConfig).vendors
    assert section is not None
    assert section.pin_files
    assert all((ROOT / path).is_file() for path in section.pin_files)
