"""The four record kinds of a trajectory, which section 3.7 of the design spec gives. The driver
appends them as JSON lines to `records.jsonl` of the trajectory's folder. `example_records.jsonl`
holds one example record of each kind."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from yesmerge.models import FrozenModel
from yesmerge.models.usage import TokenCounts

RECORDS_FILE = "records.jsonl"

StopKind = Literal["risk", "question", "approval", "decision"]


class Record(FrozenModel):
    """The fields of every record: its arm and its block."""

    arm: str
    block: int


class Handover(Record):
    """The driver handed out an item. `session_id` names the first session of a session arm, and
    `issue` the backlog issue of the `yesmerge` arm."""

    kind: Literal["handover"] = "handover"
    item: str
    session_id: str | None = None
    issue: int | None = None
    at: datetime


class Stop(FrozenModel):
    """One stop of an arm: its kind, and the risk, the question or the item that it names."""

    kind: StopKind
    named: str
    at: datetime


class Wait(FrozenModel):
    """A time during which the arm could not work, such as a refusal for the usage limit."""

    start: datetime
    end: datetime


class StepRecord(Record):
    """One step from its hand-over to its end. `task` names the roadmap task that the item belongs
    to: the task itself, or for a bug report the roadmap task after which the driver filed it, such
    as `T07` for `T07-B03`. `tokens` holds the tokens of each model, by the four classes."""

    kind: Literal["step"] = "step"
    item: str
    task: str
    stops: tuple[Stop, ...]
    waits: tuple[Wait, ...]
    tokens: dict[str, TokenCounts]
    start: datetime
    end: datetime
    delivered: bool


class Grade(FrozenModel):
    """The grade of one hidden test at a checkpoint: its task, its file, whether it passed, and how
    many runs it took. A test fails only when both of its runs failed. Every checkpoint holds one
    grade of the app task, whose `task` is `benchmark.roadmap.APP_TASK`."""

    task: str
    test: str
    passed: bool
    runs: int


class CheckpointRecord(Record):
    """One checkpoint after roadmap task `task`. `served_commit` is None when the driver could not
    tell which commit the app runs."""

    kind: Literal["checkpoint"] = "checkpoint"
    task: str
    checkpoint: Literal["first", "second"]
    grades: tuple[Grade, ...]
    served_commit: str | None


class TrajectoryRecord(Record):
    """The end of a trajectory: its repository, the hits of the audit, None while no audit ran, and
    the source lines and the cognitive complexity of the default branch's Python files."""

    kind: Literal["trajectory"] = "trajectory"
    repository: str
    audit_hits: tuple[str, ...] | None
    source_lines: int | None
    cognitive_complexity: int


AnyRecord = Handover | StepRecord | CheckpointRecord | TrajectoryRecord
_RECORD: TypeAdapter[AnyRecord] = TypeAdapter(Annotated[AnyRecord, Field(discriminator="kind")])


def append(records: Path, record: AnyRecord) -> None:
    """Append `record` as one JSON line to the file `records`."""
    with records.open("a", encoding="utf-8") as file:
        file.write(record.model_dump_json() + "\n")


def read(records: Path) -> list[AnyRecord]:
    """The records of the file `records`, in the order of their lines."""
    lines = records.read_text(encoding="utf-8").splitlines()
    return [_RECORD.validate_json(line) for line in lines if line.strip()]
