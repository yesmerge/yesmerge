"""The list of keeps: `yesmerge challenge list`, and the line of `yesmerge inbox` that counts the
list's rows of the report window. Each command acts on the project whose repository holds the
current folder."""

from datetime import datetime

from yesmerge.cli.note import project_database
from yesmerge.domain.direction import answer_words, verdict_sentence
from yesmerge.models.challenges import ListedChallenge
from yesmerge.models.guard import REPORT_WINDOW, REPORT_WINDOW_TEXT
from yesmerge.store.challenges import keeps_count, list_of_keeps
from yesmerge.store.connection import Connection

_SEPARATOR = " · "


def challenge_list() -> int:
    """Print one line for each row of the project's list of keeps, newest first."""
    with project_database() as (connection, project):
        rows = list_of_keeps(connection, project.id)
    print("\n".join(_row_line(row) for row in rows) if rows else "the list of keeps is empty")
    return 0


def keeps_line(connection: Connection, project_id: int, now: datetime) -> str | None:
    """The line of the count of the project's list of keeps in the report window, or None for none."""
    count = keeps_count(connection, project_id, now - REPORT_WINDOW)
    if count == 0:
        return None
    rows = "1 new answer" if count == 1 else f"{count} new answers"
    return f"{rows} on the list of keeps {REPORT_WINDOW_TEXT}: `yesmerge challenge list` lists them"


def _row_line(row: ListedChallenge) -> str:
    """The id, the pull request or the path, the signal, the answer and the first sentence of the
    verdict."""
    assert row.answer is not None, f"answer {row.id} is on the list of keeps without an answer"
    answer = answer_words(row.signal, row.answer)
    if row.cause is not None:
        answer += f", cause {row.cause}"
    return _SEPARATOR.join(
        (
            str(row.id),
            f"PR #{row.pr_number}" if row.kind == "pr" else f"{row.path}",
            f"{row.signal}",
            answer,
            verdict_sentence(row.report) or "the report has no sentence under a Verdict heading",
        )
    )
