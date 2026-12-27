"""The tables of the hot files and of the keep answers that later escaped: the cap of the hot files per
category, their order, and a PR with two keep answers of one signal. Also the problems on each file, one
per escalated defect, and the signal `repeated-problems` on them."""

from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.domain.repeated_problems import (
    HOT_FILE_REPAIRS,
    HOT_FILES_PER_CATEGORY,
    NO_HOT_FILE,
    FileProblem,
    file_problems,
    hot_files_table,
    kept_escapes_table,
    repeated_problems_firing,
)
from yesmerge.models.escapes import ListedEscape
from yesmerge.models.process_counts import FindingFact, KeepAnswerFact
from yesmerge.models.reviews import FixDisposition
from yesmerge.project import ProjectConfig


def files_of(table: str) -> list[str]:
    """The file of each row of the table."""
    return [row.split(" | ")[1] for row in table.splitlines()[2:]]


def test_a_category_keeps_its_files_with_the_most_repairs_and_ties_by_path() -> None:
    paths = [f"src/m{number}.py" for number in range(HOT_FILES_PER_CATEGORY + 1)]
    # src/m5.py goes into one more repair than the other files, so it ranks first.
    repair_files = dict.fromkeys(range(1, HOT_FILE_REPAIRS + 1), paths) | {99: ["src/m5.py", "src/once.py"]}
    shown = files_of(hot_files_table(repair_files, [], ProjectConfig()))
    assert shown == ["src/m5.py", *paths[: HOT_FILES_PER_CATEGORY - 1]]


def test_a_file_that_one_repair_names_twice_counts_once() -> None:
    table = hot_files_table({1: ["src/app.py", "src/app.py"], 2: ["src/other.py"]}, [], ProjectConfig())
    assert table == NO_HOT_FILE


def test_the_repairs_of_two_keep_answers_on_one_pr_join() -> None:
    answers = [
        KeepAnswerFact(signal="escalation", pr=7, later_repairs=(9,)),
        KeepAnswerFact(signal="escalation", pr=7, later_repairs=(8, 9)),
    ]
    assert kept_escapes_table(answers).splitlines()[2:] == ["| escalation | 2 | 1 | 1 | #7 (repairs #8, #9) |"]


AT = datetime(2026, 11, 10, 9, 0, tzinfo=UTC)


def escape(repair_pr: int, merged_at: datetime = AT) -> ListedEscape:
    return ListedEscape(work_item_id=repair_pr, repair_pr=repair_pr, merged_at=merged_at)


def finding(path: str | None, disposition: FixDisposition, key: str = "1-code-01") -> FindingFact:
    return FindingFact(
        at=AT,
        vendor="claude",
        model="m",
        work_item_id=1,
        dedup_key=key,
        same_defect_as=None,
        path=path,
        gate_failed="none",
        score=8,
        fix_disposition=disposition,
    )


def test_a_repair_pr_counts_once_per_file_and_only_an_escalated_finding_with_a_file_counts() -> None:
    # Two escapes of repair 12 count once; repair 13 lacks the files of its merge.
    escapes = [escape(12), escape(12), escape(13)]
    findings = [
        finding("src/a.py", "escalated"),
        finding("src/a.py", "escalated", "1-code-02"),
        finding(None, "escalated", "1-code-03"),
    ]
    problems = file_problems(escapes, {12: ["src/a.py", "src/b.py"]}, [*findings, finding("src/a.py", "as-proposed")])
    assert problems == [
        FileProblem(path="src/a.py", at=AT, repair_pr=12),
        FileProblem(path="src/b.py", at=AT, repair_pr=12),
        FileProblem(path="src/a.py", at=AT, repair_pr=None),
        FileProblem(path="src/a.py", at=AT, repair_pr=None),
    ]


def test_the_escalated_findings_of_one_defect_on_one_file_make_one_problem_at_the_first_finding() -> None:
    later = AT + timedelta(hours=1)
    findings = [
        # Two reviewers report 1-code-01, and 1-code-02 names it as its first finding: one defect.
        finding("src/a.py", "escalated").model_copy(update={"at": later}),
        finding("src/a.py", "escalated"),
        finding("src/a.py", "escalated", "1-code-02").model_copy(update={"same_defect_as": "1-code-01"}),
        # The same defect on another file is a problem of that file.
        finding("src/b.py", "escalated"),
        # The same dedup key on another work item is another defect.
        finding("src/a.py", "escalated").model_copy(update={"work_item_id": 2}),
        finding("src/a.py", "escalated", "1-code-03"),
    ]
    assert file_problems([], {}, findings) == [
        FileProblem(path="src/a.py", at=AT, repair_pr=None),
        FileProblem(path="src/b.py", at=AT, repair_pr=None),
        FileProblem(path="src/a.py", at=AT, repair_pr=None),
        FileProblem(path="src/a.py", at=AT, repair_pr=None),
    ]


@pytest.mark.parametrize(
    ("since", "line"),
    [
        (
            AT - timedelta(days=1),
            "3 problems on src/a.py since 2026-11-09 09:00 UTC: the escape repairs #12, #14, and 1 escalated defect",
        ),
        (AT, None),
    ],
    ids=["three-since-the-start", "two-at-or-after-the-start"],
)
def test_the_signal_fires_on_the_needed_problems_at_or_after_the_start(since: datetime, line: str | None) -> None:
    problems = [
        FileProblem(path="src/a.py", at=AT - timedelta(hours=1), repair_pr=12),
        FileProblem(path="src/a.py", at=AT, repair_pr=14),
        FileProblem(path="src/a.py", at=AT + timedelta(hours=1), repair_pr=None),
        FileProblem(path="src/b.py", at=AT, repair_pr=15),
    ]
    firing = repeated_problems_firing("src/a.py", problems, since, 3)
    assert (None if firing is None else firing.line) == line
