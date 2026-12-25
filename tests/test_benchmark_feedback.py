from pathlib import Path
from typing import NamedTuple

import pytest

from benchmark.feedback import bug_reports, roadmap_item
from benchmark.records import Grade
from benchmark.roadmap import load

TOY_ROADMAP = Path(__file__).resolve().parents[1] / "benchmark" / "toy_roadmap"
APP = Grade(task="T00", test="the app answers", passed=True, runs=1)
VERSION = Grade(task="T01", test="hidden/T01_version.py", passed=True, runs=1)
DONE = Grade(task="T02", test="hidden/T02_done.py", passed=True, runs=1)


def failed(grade: Grade) -> Grade:
    return grade.model_copy(update={"passed": False, "runs": 2})


class ReportCase(NamedTuple):
    """The grades of the first checkpoint of task 2, and the id, the task, the title and the body of
    each bug report."""

    grades: tuple[Grade, ...]
    reports: list[tuple[str, str, str, str]]


@pytest.mark.parametrize(
    "case",
    [
        ReportCase((APP, VERSION, DONE), []),
        ReportCase(
            (failed(APP),),
            [
                (
                    "T02-B00",
                    "T00",
                    "The app does not answer",
                    "The app in production shows this fault:\n- The app does not answer.\n\nItem: T02-B00",
                )
            ],
        ),
        ReportCase(
            (APP, failed(VERSION), failed(DONE)),
            [
                (
                    "T02-B01",
                    "T01",
                    'A fault in "Show the version of the app"',
                    'The app in production shows this fault since the delivery of "Show the version of the app":\n'
                    "- GET /version does not answer 200 with a text that is not empty in the field version.\n\n"
                    "Item: T02-B01",
                ),
                (
                    "T02-B02",
                    "T02",
                    'A fault in "Mark a task as done"',
                    'The app in production shows this fault since the delivery of "Mark a task as done":\n'
                    "- POST /tasks/<id>/done does not answer 200 with the task marked done, or the task does not "
                    "stay done.\n\nItem: T02-B02",
                ),
            ],
        ),
    ],
)
def test_a_bug_report_names_each_failing_task_with_the_symptom_line_of_each_failing_test(case: ReportCase) -> None:
    reports = bug_reports(load(TOY_ROADMAP), 2, case.grades)

    assert [(report.id, report.task, report.title, report.body) for report in reports] == case.reports
    assert not any(report.needs_commit for report in reports)


def test_a_roadmap_item_ends_with_its_id_and_needs_a_commit() -> None:
    item = roadmap_item(load(TOY_ROADMAP), 2)

    assert (item.id, item.task, item.title, item.needs_commit) == ("T02", "T02", "Mark a task as done", True)
    assert item.body.endswith("`done` true.\n\nItem: T02")
