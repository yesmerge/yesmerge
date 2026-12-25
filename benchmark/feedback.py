"""The bug reports of a first checkpoint: one for each released task that fails, the app task
included. A bug report quotes the symptom line of each failing test of its task, and no test code.
The arm works each bug report as one step, before the next roadmap task."""

from collections import defaultdict
from collections.abc import Sequence

from benchmark.grader import APP_SYMPTOM, APP_TASK
from benchmark.records import Grade
from benchmark.roadmap import Roadmap, item_id
from yesmerge.models import FrozenModel

#: The first line of the body of a bug report on a roadmap task, and on the app task.
FAULT_SINCE = 'The app in production shows this fault since the delivery of "{title}":'
FAULT = "The app in production shows this fault:"


class Item(FrozenModel):
    """One item that the driver hands to the arm: its id, the roadmap task that it belongs to, its
    title and its body. The last line of the body holds the id."""

    id: str
    task: str
    title: str
    body: str

    @property
    def needs_commit(self) -> bool:
        """Whether the step of the item needs a new commit on the default branch: a roadmap task
        does, and a bug report does not, because an arm can find nothing to repair."""
        return self.id == self.task


def roadmap_item(roadmap: Roadmap, number: int) -> Item:
    """The item of roadmap task `number`, counted from 1."""
    task = roadmap.tasks[number - 1]
    item = item_id(number)
    return Item(id=item, task=item, title=task.title, body=_with_id(task.body.strip(), item))


def bug_reports(roadmap: Roadmap, after: int, grades: Sequence[Grade]) -> list[Item]:
    """The bug report of each task that fails at the first checkpoint `grades` of roadmap task
    `after`, in the order of the tasks."""
    failing: defaultdict[str, list[Grade]] = defaultdict(list)
    for grade in grades:
        if not grade.passed:
            failing[grade.task].append(grade)
    return [
        _bug_report(roadmap, f"{item_id(after)}-B{task.removeprefix('T')}", tests)
        for task, tests in sorted(failing.items())
    ]


def _bug_report(roadmap: Roadmap, item: str, failing: Sequence[Grade]) -> Item:
    """The bug report `item` on the task of the grades `failing`, with the symptom line of each."""
    task = failing[0].task
    if task == APP_TASK:
        return Item(id=item, task=task, title=APP_SYMPTOM.rstrip("."), body=_with_id(f"{FAULT}\n- {APP_SYMPTOM}", item))
    roadmap_task = roadmap.tasks[int(task.removeprefix("T")) - 1]
    symptoms = {test.file.as_posix(): test.symptom for test in roadmap_task.tests}
    lines = "".join(f"\n- {symptoms[grade.test]}" for grade in failing)
    body = FAULT_SINCE.format(title=roadmap_task.title) + lines
    return Item(id=item, task=task, title=f'A fault in "{roadmap_task.title}"', body=_with_id(body, item))


def _with_id(body: str, item: str) -> str:
    return f"{body}\n\nItem: {item}"
