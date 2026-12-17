"""`yesmerge escapes classify`: the review class of recorded escapes whose escape line names none."""

import sqlite3
from datetime import UTC, datetime

import pytest
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.models.escapes import EscapeLine, NewEscape
from yesmerge.store.escapes import add_escape, escape_of
from yesmerge.store.rows import utc_text
from yesmerge.store.transaction import write_transaction

#: A finding on causing PR 370, and one on causing PR 371.
FINDING = "https://github.com/acme/widget/pull/370#discussion_r1"
OTHER_FINDING = "https://github.com/acme/widget/pull/371#discussion_r2"
#: A comment on PR 370 of another repository than acme/widget.
FOREIGN_FINDING = "https://github.com/acme/gadget/pull/370#discussion_r3"
#: Each repair PR and its escape line. Each line but the line of repair PR 405 names no review class.
REPAIRS = (
    (402, EscapeLine(introduced_pr=370, stage="D", cause="failure-path")),
    (403, EscapeLine(introduced_pr=371, stage="C", cause="no-test")),
    (404, EscapeLine(introduced_other_repo_pr="acme/gadget#12", stage="D", cause="no-test")),
    (405, EscapeLine(introduced_pr=372, stage="B", cause="requirement", review_class="missed")),
    (406, EscapeLine()),
)


@pytest.fixture(autouse=True)
def repairs(database: sqlite3.Connection) -> None:
    """The work item and the row of each repair PR of `REPAIRS`, in the project acme/widget."""
    for pr, line in REPAIRS:
        insert(
            database,
            "work_items",
            {
                "id": pr,
                "project_id": 1,
                "branch": f"repair-{pr}",
                "pr_number": pr,
                "started_at": utc_text(datetime.now(UTC)),
            },
        )
        with write_transaction(database):
            add_escape(database, NewEscape(**line.model_dump(), work_item_id=pr))


def review_of(connection: sqlite3.Connection, pr: int) -> tuple[str | None, str | None]:
    """The review class and the finding's URL of the row of repair PR `pr`."""
    row = escape_of(connection, pr)
    assert row is not None
    return row.review_class, row.finding_url


def test_the_command_writes_the_class_of_each_named_repair(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["escapes", "classify", "missed", "402", "404"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "#402  introduced by #370  review missed",
        "#404  introduced by acme/gadget#12  review missed",
    ]
    assert [review_of(database, pr) for pr in (402, 403, 404)] == [("missed", None), (None, None), ("missed", None)]


def test_a_class_with_a_finding_writes_the_url(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["escapes", "classify", "declined", "402", "--finding", FINDING]) == 0
    assert capsys.readouterr().out == f"#402  introduced by #370  review declined {FINDING}\n"
    assert review_of(database, 402) == ("declined", FINDING)


def test_the_same_class_again_writes_nothing(database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["escapes", "classify", "missed", "405", "402"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "#405  introduced by #372  review missed, already recorded",
        "#402  introduced by #370  review missed",
    ]


@pytest.mark.parametrize(
    ("arguments", "words"),
    [
        (["unseen", "402", "405"], "#405 already holds the review class missed"),
        (["missed", "402", "499"], "#499 has no recorded escape line in this project"),
        (["missed", "402", "406"], "the escape line of #406 reads `Escape. None.`, which takes no review class"),
        (["declined", "402"], "#402: the review class declined takes the URL of a comment on the causing PR"),
        (["declined", "402", "--finding", OTHER_FINDING], f"#402: the URL `{OTHER_FINDING}` names a comment on"),
        (["declined", "402", "--finding", FOREIGN_FINDING], f"#402: the URL `{FOREIGN_FINDING}` names a comment on"),
        (["fix-caused", "402", "--finding", FINDING], "#402: the review class fix-caused takes no URL"),
        (["declined", "402", "403", "--finding", FINDING], "--finding names the finding of one escape"),
    ],
)
# Pytest passes each parameter and each fixture as an argument, so one object cannot hold the four.
def test_a_refused_repair_writes_no_row(  # noqa: PLR0913
    arguments: list[str], words: str, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["escapes", "classify", *arguments]) == 1
    assert words in capsys.readouterr().err
    assert review_of(database, 402) == (None, None)
