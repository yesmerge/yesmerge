"""The list of keeps: `yesmerge challenge list`, and the line
of `yesmerge inbox` that counts the list's rows of 24 hours."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from conftest import RegisteredCheckout

from yesmerge.cli import main
from yesmerge.cli.list_of_keeps import keeps_line
from yesmerge.domain.direction import verdict_sentence
from yesmerge.models.challenges import Answer, Cause, NewChallenge
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.store.challenges import add_challenge
from yesmerge.store.work import add_work_item, set_pr_number

pytestmark = pytest.mark.usefixtures("claude_home")

PR = 7
NOW = datetime.now(UTC)
VERDICT = "## 11. Verdict\n\nThe fix belongs here, likely. It is small.\n\nANSWER: keep\n"


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    """The registered repository `acme/widget` as the current folder, with the work item of PR #7."""
    connection = registered_checkout.connection
    intake = Intake(tier="auto", criterion="criterion 1: a bug with a confirmed cause")
    item = add_work_item(connection, NewWorkItem(project_id=1, branch="feature", intake=intake, at=NOW))
    assert item is not None
    set_pr_number(connection, item, PR)
    return connection


def answer(  # noqa: PLR0913
    connection: sqlite3.Connection,
    answered: Answer,
    *,
    file_cause: Cause | None = None,
    ended_at: datetime = NOW,
    report: str = VERDICT,
) -> int:
    """Store one answer of a run and return its id. The answer is of the work item of PR #7, or of a
    file with the cause `file_cause` when the call names one."""
    of_pull_request = file_cause is None
    return add_challenge(
        connection,
        NewChallenge(
            project_id=1,
            kind="pr" if of_pull_request else "file",
            work_item_id=1 if of_pull_request else None,
            signal="second-review" if of_pull_request else "issue-count",
            path=None if of_pull_request else "src/shell.py",
            issue=None if of_pull_request else 40,
            model="claude-opus-5-5",
            session_id=None,
            answer=answered,
            cause=file_cause,
            outside_path=None,
            report=report,
            started_at=ended_at,
            ended_at=ended_at,
        ),
    ).id


def printed(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[str]:
    assert main(["challenge", *arguments]) == 0
    return capsys.readouterr().out.splitlines()


def test_the_list_prints_the_keeps_and_the_changes_of_a_file_in_its_code_newest_first(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert printed(capsys, "list") == ["the list of keeps is empty"]
    fix, same_time = answer(database, "keep-fix"), answer(database, "keep")
    answer(database, "change")
    answer(database, "change-rewrite")
    answer(database, "change", file_cause="design")
    code = answer(database, "change", file_cause="code", ended_at=NOW - timedelta(hours=1), report="no heading.")
    older = answer(database, "keep", ended_at=NOW - timedelta(hours=2))
    assert printed(capsys, "list") == [
        f"{same_time} · PR #{PR} · second-review · keep · The fix belongs here, likely.",
        f"{fix} · PR #{PR} · second-review · keep, apply the fix · The fix belongs here, likely.",
        f"{code} · src/shell.py · issue-count · change, cause code · the report has no sentence under a Verdict heading",
        f"{older} · PR #{PR} · second-review · keep · The fix belongs here, likely.",
    ]


def test_the_list_shows_a_keep_of_the_small_change_check_as_small(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    kept = answer(database, "keep")
    database.execute("UPDATE challenges SET signal = 'protected-change' WHERE id = ?", (kept,))
    assert printed(capsys, "list") == [f"{kept} · PR #{PR} · protected-change · small · The fix belongs here, likely."]


def test_the_inbox_line_counts_the_list_of_keeps_of_24_hours(database: sqlite3.Connection) -> None:
    assert keeps_line(database, 1, NOW) is None
    answer(database, "keep", ended_at=NOW - timedelta(hours=25))
    answer(database, "change")
    assert keeps_line(database, 1, NOW) is None
    answer(database, "keep-without-fix")
    assert keeps_line(database, 1, NOW) == (
        "1 new answer on the list of keeps in the last 24 hours: `yesmerge challenge list` lists them"
    )
    answer(database, "change", file_cause="code")
    assert keeps_line(database, 1, NOW) == (
        "2 new answers on the list of keeps in the last 24 hours: `yesmerge challenge list` lists them"
    )


@pytest.mark.parametrize(
    ("report", "sentence"),
    [
        (VERDICT, "The fix belongs here, likely."),
        ("## Verdict\nKeep the change\nas it is, likely! More.\n", "Keep the change as it is, likely!"),
        ("### Verdict\n\nOld.\n## 11. verdict\n\nNew? Yes.", "New?"),
        ("## The verdict\n\nNo heading.\nANSWER: keep", None),
        ("## Verdict\n\n", None),
    ],
)
def test_the_verdict_sentence_is_the_first_sentence_under_the_last_verdict_heading(
    report: str, sentence: str | None
) -> None:
    assert verdict_sentence(report) == sentence
