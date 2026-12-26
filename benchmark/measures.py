"""The measures of one trajectory, which section 3.7 of the design spec defines, from its records
and the roadmap.

The state of a task after a checkpoint is whether every valid hidden test of the task passed. A
task whose last valid test ended has no state from then on. While the app task fails, every other
task keeps its state, and a new task gets its first state at the next checkpoint where the app
answers."""

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import NamedTuple

from benchmark.records import RECORDS_FILE, CheckpointRecord, Handover, StepRecord, Stop, TrajectoryRecord, read
from benchmark.roadmap import APP_TASK, Roadmap, bug_report_id, item_id, task_number
from yesmerge.domain.pricing import cost_of, summed_usage
from yesmerge.models.usage import UsageByModel

HOUR = timedelta(hours=1)
#: The order of the two checkpoints of one roadmap task.
CHECKPOINT_ORDER = {"first": 0, "second": 1}

#: The state of each graded task after one checkpoint, by the task's id: True while it passes.
States = dict[str, bool]


class ReportError(Exception):
    """A trajectory whose records the report refuses. Its text names the trajectory and the record."""


@dataclass(frozen=True)
class TrajectoryRecords:
    """The records of one trajectory, read from its folder, with its checkpoints in the order in
    which they ran."""

    folder: Path
    steps: tuple[StepRecord, ...]
    checkpoints: tuple[CheckpointRecord, ...]
    trajectory: TrajectoryRecord


@dataclass(frozen=True)
class Measures:
    """The measures of one trajectory. Each tuple holds one entry per roadmap task, in its order."""

    arm: str
    block: int
    #: The production defects at the checkpoints of each roadmap task.
    defects: tuple[int, ...]
    list_price: float
    tokens: UsageByModel
    bug_reports: int
    first_pass: tuple[bool, ...]
    defect_steps: int
    active_hours: float
    stops: tuple[tuple[str, Stop], ...]
    #: The item of each step that a resume continued.
    interrupted: tuple[str, ...]
    #: The list price of each roadmap task with the repair steps of its bug reports. The repair steps
    #: of the app task belong to no roadmap task, so only `list_price` holds them.
    cost_by_task: tuple[float, ...]
    source_lines: int | None
    cognitive_complexity: int
    audit_hits: tuple[str, ...] | None
    #: The count of each catch of the cycle over every step, by its label, as the step records hold it.
    catches: dict[str, int]

    @property
    def void(self) -> bool:
        return bool(self.audit_hits)


def read_trajectory(folder: Path) -> TrajectoryRecords:
    """The records of the trajectory in `folder`. Refuse a folder without a trajectory record, two
    step records of one item, and a test run of the arm `yesmerge` with the Claude reviewer alone,
    because the pilot and the full run need the reviewers of the other two families."""
    records = read(folder / RECORDS_FILE)
    if any(isinstance(record, Handover) and record.claude_alone for record in records):
        raise ReportError(f"{folder}: a test run with the Claude reviewer alone: leave its block out with --blocks")
    steps = tuple(record for record in records if isinstance(record, StepRecord))
    endings = [record for record in records if isinstance(record, TrajectoryRecord)]
    if not endings:
        raise ReportError(f"{folder}: no trajectory record")
    repeated = [item for item, count in Counter(step.item for step in steps).items() if count > 1]
    if repeated:
        raise ReportError(f"{folder}: two step records of {repeated[0]}")
    checkpoints = sorted(
        (record for record in records if isinstance(record, CheckpointRecord)),
        key=lambda record: (task_number(record.task), CHECKPOINT_ORDER[record.checkpoint]),
    )
    return TrajectoryRecords(folder=folder, steps=steps, checkpoints=tuple(checkpoints), trajectory=endings[-1])


def states_after(checkpoints: Sequence[CheckpointRecord], folder: Path) -> list[States]:
    """The states of the graded tasks after each checkpoint of `checkpoints`."""
    states: States = {}
    after: list[States] = []
    for checkpoint in checkpoints:
        graded: States = {}
        for grade in checkpoint.grades:
            graded[grade.task] = graded.get(grade.task, True) and grade.passed
        if APP_TASK not in graded:
            raise ReportError(
                f"{folder}: the {checkpoint.checkpoint} checkpoint of {checkpoint.task} grades no app task"
            )
        if not graded[APP_TASK]:
            graded = states | {APP_TASK: False}
        states = graded
        after.append(states)
    return after


def changes_to_failing(before: States, after: States) -> int:
    """The production defects between two checkpoints: each task that fails after and passed or had
    no state before."""
    return sum(1 for task, passing in after.items() if not passing and before.get(task, True))


def measures(records: TrajectoryRecords, roadmap: Roadmap) -> Measures:
    """The measures of one trajectory. Refuse a trajectory that lacks the step record or the first
    checkpoint of a roadmap task, the step record of a bug report that a first checkpoint asks for,
    or the second checkpoint of a task with a bug report."""
    tasks = [item_id(number) for number in range(1, len(roadmap.tasks) + 1)]
    states = states_after(records.checkpoints, records.folder)
    first: dict[str, States] = {}
    last: dict[str, States] = {}
    defects = dict.fromkeys(tasks, 0)
    before: States = {}
    for checkpoint, after in zip(records.checkpoints, states, strict=True):
        if checkpoint.task not in defects:
            raise ReportError(f"{records.folder}: a checkpoint of {checkpoint.task}, which the roadmap does not hold")
        if checkpoint.checkpoint == "first":
            first[checkpoint.task] = after
        last[checkpoint.task] = after
        defects[checkpoint.task] += changes_to_failing(before, after)
        before = after
    _check_complete(records, tasks, first)
    prices = {task: _price([step for step in records.steps if step.task == task], records.folder) for task in tasks}
    ending = records.trajectory
    return Measures(
        arm=ending.arm,
        block=ending.block,
        defects=tuple(defects[task] for task in tasks),
        list_price=_price(records.steps, records.folder),
        tokens=summed_usage(step.tokens for step in records.steps),
        bug_reports=sum(1 for step in records.steps if step.item != step.task),
        first_pass=tuple(all(first[task].values()) for task in tasks),
        defect_steps=sum(list(last[task].values()).count(False) for task in tasks),
        active_hours=sum((_active(step) for step in records.steps), timedelta()) / HOUR,
        stops=tuple((step.item, stop) for step in records.steps for stop in step.stops),
        interrupted=tuple(step.item for step in records.steps if step.interrupted),
        cost_by_task=tuple(prices[task] for task in tasks),
        source_lines=ending.source_lines,
        cognitive_complexity=ending.cognitive_complexity,
        audit_hits=ending.audit_hits,
        catches=dict(sum((Counter(step.catches) for step in records.steps), Counter[str]())),
    )


class _Recorded(NamedTuple):
    """The items of the step records of a trajectory, and the tasks of its second checkpoints."""

    items: set[str]
    seconds: set[str]


def _check_complete(records: TrajectoryRecords, tasks: Sequence[str], first: dict[str, States]) -> None:
    recorded = _Recorded(
        items={step.item for step in records.steps},
        seconds={checkpoint.task for checkpoint in records.checkpoints if checkpoint.checkpoint == "second"},
    )
    missing = next((need for task in tasks for met, need in _needs(task, first, recorded) if not met), None)
    if missing is not None:
        raise ReportError(f"{records.folder}: {missing}")


def _needs(task: str, first: dict[str, States], recorded: _Recorded) -> list[tuple[bool, str]]:
    """Each record that roadmap task `task` needs, in the order of the run: whether the records hold
    it, and the refusal when they do not."""
    reports = [bug_report_id(task, failing) for failing, passing in first.get(task, {}).items() if not passing]
    return [
        (task in recorded.items, f"no step record of {task}"),
        (task in first, f"no first checkpoint of {task}"),
        *((report in recorded.items, f"no step record of the bug report {report}") for report in reports),
        (not reports or task in recorded.seconds, f"no second checkpoint of {task}, which has a bug report"),
    ]


def _price(steps: Sequence[StepRecord], folder: Path) -> float:
    cost = cost_of(summed_usage(step.tokens for step in steps))
    if cost.unpriced_tokens:
        raise ReportError(f"{folder}: the records name {', '.join(cost.unpriced_tokens)}, which has no list price")
    return cost.dollars


def _active(step: StepRecord) -> timedelta:
    return step.end - step.start - sum((wait.end - wait.start for wait in step.waits), timedelta())
