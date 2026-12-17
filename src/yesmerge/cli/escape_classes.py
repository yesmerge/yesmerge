"""`yesmerge escapes classify`: write the review class of recorded escapes whose escape line came
before the review class, such as the 71 escapes that the trace of 2026-11-14 classified."""

from collections.abc import Sequence
from dataclasses import dataclass

from yesmerge.cli.note import project_database
from yesmerge.domain.escapes import EscapeProblem, causing_pr_name, review_class_words, review_fields
from yesmerge.models import YesMergeError
from yesmerge.models.escapes import EscapeLine
from yesmerge.store.connection import Connection
from yesmerge.store.escapes import escape_of, set_review_class
from yesmerge.store.transaction import write_transaction
from yesmerge.store.work import find_work_item_of_pr


@dataclass(frozen=True)
class _Request:
    """What the command writes: the project of the current checkout and its repository
    `<owner>/<repo>`, the review class, and the URL of the finding for a class that takes one."""

    project_id: int
    repo: str
    review_class: str
    finding_url: str | None


def classify(review_class: str, repairs: Sequence[int], finding_url: str | None) -> int:
    """Write `review_class`, and `finding_url` for a class that takes the URL, on the row of each
    repair PR of the project of the current checkout. A refusal of one repair PR writes no row."""
    if finding_url is not None and len(repairs) > 1:
        raise YesMergeError("--finding names the finding of one escape, so give one repair PR")
    with project_database() as (connection, project), write_transaction(connection):
        request = _Request(project.id, project.repo, review_class, finding_url)
        lines = [_classify_repair(connection, request, repair) for repair in repairs]
    print("\n".join(lines))
    return 0


def _classify_repair(connection: Connection, request: _Request, repair: int) -> str:
    """Write the review class of `request` on the row of repair PR `repair`, and return the line that
    the command prints for the PR."""
    item = find_work_item_of_pr(connection, request.project_id, repair)
    row = None if item is None else escape_of(connection, item.id)
    if item is None or row is None:
        raise YesMergeError(f"#{repair} has no recorded escape line in this project")
    if row.introduced_pr is None and row.introduced_other_repo_pr is None:
        raise YesMergeError(f"the escape line of #{repair} reads `Escape. None.`, which takes no review class")
    # The form `<owner>/<repo>#<n>` makes `review_fields` compare the repository of the URL too, as the gate does.
    causing_pr = row.introduced_other_repo_pr or f"{request.repo}#{row.introduced_pr}"
    fields = review_fields(request.review_class, request.finding_url, causing_pr)
    if isinstance(fields, EscapeProblem):
        raise YesMergeError(f"#{repair}: {fields.words}")
    wanted = EscapeLine.model_validate(fields)
    line = f"#{repair}  introduced by {causing_pr_name(row)}  review {review_class_words(wanted)}"
    if row.review_class is None:
        set_review_class(connection, item.id, wanted)
        return line
    written = EscapeLine(review_class=row.review_class, finding_url=row.finding_url)
    if written != wanted:
        raise YesMergeError(f"#{repair} already holds the review class {review_class_words(written)}")
    return f"{line}, already recorded"
