"""`domain.stop_notices`: the text and the link of the notice of a stop for the human."""

from datetime import UTC, datetime

import pytest

from yesmerge.domain.stop_notices import (
    SESSION_TITLE_CHARACTERS,
    StopNotice,
    approval_notice,
    decision_notice,
    session_name,
)
from yesmerge.models.notices import NoticeLink
from yesmerge.models.work import WorkItem

REPO = "acme/widget"
SESSION = '"backlog/12"'


def work_item(branch: str, pr_number: int | None) -> WorkItem:
    at = datetime(2026, 11, 21, tzinfo=UTC)
    return WorkItem(
        id=1, project_id=1, branch=branch, pr_number=pr_number, started_at=at, closed_at=None, outcome=None, usage=None
    )


@pytest.mark.parametrize(
    ("title", "name"),
    [
        ("backlog/12", '"backlog/12"'),
        (None, "3166686d-51fc-4ed0-bc1b-77917ee7983c"),
        ("x" * 100, f'"{"x" * (SESSION_TITLE_CHARACTERS - 1)}…"'),
    ],
    ids=["title", "no-title", "long-title"],
)
def test_a_notice_names_the_session_by_its_title_else_by_its_id(title: str | None, name: str) -> None:
    assert session_name("3166686d-51fc-4ed0-bc1b-77917ee7983c", title) == name


def test_an_approval_notice_names_the_repository_the_pr_and_the_session_and_links_the_pr() -> None:
    assert approval_notice(REPO, 5, SESSION) == StopNotice(
        'acme/widget: PR #5 waits for your yes, in the session "backlog/12"',
        NoticeLink(name="PR #5", url="https://github.com/acme/widget/pull/5"),
    )


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        (
            work_item("backlog/12", 40),
            StopNotice(
                'acme/widget: a decision on PR #40 waits for you, in the session "backlog/12"',
                NoticeLink(name="PR #40", url="https://github.com/acme/widget/pull/40"),
            ),
        ),
        (
            work_item("backlog/12", None),
            StopNotice(
                'acme/widget: a decision on issue #12 waits for you, in the session "backlog/12"',
                NoticeLink(name="issue #12", url="https://github.com/acme/widget/issues/12"),
            ),
        ),
        (
            work_item("plan/T7", None),
            StopNotice(
                'acme/widget: a decision on the branch plan/T7 waits for you, in the session "backlog/12"', None
            ),
        ),
        (None, StopNotice('acme/widget: a decision waits for you, in the session "backlog/12"', None)),
    ],
    ids=["pr", "backlog-issue", "other-branch", "no-lease"],
)
def test_a_decision_notice_names_and_links_the_pr_else_the_issue_of_the_work_item(
    item: WorkItem | None, expected: StopNotice
) -> None:
    assert decision_notice(REPO, item, SESSION) == expected
