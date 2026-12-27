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
    `issue` the backlog issue of the `yesmerge` arm. `head` is the head of the default branch at the
    hand-over, which a resumed step compares with the head at its end. `claude_alone` marks each
    hand-over of a test run of the arm `yesmerge` with the Claude reviewer alone, which a resume
    continues the same way and the report refuses."""

    kind: Literal["handover"] = "handover"
    item: str
    session_id: str | None = None
    issue: int | None = None
    head: str | None = None
    claude_alone: bool = False
    at: datetime


class Stop(FrozenModel):
    """One stop of an arm: its kind, the risk, the question or the item that it names, and the words
    that the scripted human typed as its answer. In the progress of a step in work, `words` holds the
    answer that the scripted human types. The step record keeps the words only when a transcript of
    the step holds them as a message of the human, and holds None otherwise, as a record of an
    earlier driver does."""

    kind: StopKind
    named: str
    at: datetime
    words: str | None = None


class Wait(FrozenModel):
    """A time during which the arm could not work, such as a refusal for the usage limit."""

    start: datetime
    end: datetime


class Cap(FrozenModel):
    """The end of a step at the step cap. `resolved_stage` is the stage of the delivery that the cap
    of a `yesmerge` step resolved, and None when the cap resolved no delivery."""

    resolved_stage: int | None = None


class Review(FrozenModel):
    """The review of a step of the arm `bare-review`: the count of findings that its report names,
    0 for a report that found nothing, and the count of commits that the first session added to the
    pull request after the review."""

    findings: int
    commits_after_review: int


class StepRecord(Record):
    """One step from its hand-over to its end. `task` names the roadmap task that the item belongs
    to: the task itself, or the failing task of a bug report, `T00` for the app task. `tokens` holds
    the tokens of each model, by the four classes. `cap` is None for a step that ended before the
    step cap. `audit_hits` holds the label of each hit of the audit in the step's transcripts.
    `review` is None for every arm but `bare-review`, and for a step that the cap ended before its
    review. `interrupted` is true for a step that a resume continued, whose active time can miss
    the work of the arm while no driver ran."""

    kind: Literal["step"] = "step"
    item: str
    task: str
    stops: tuple[Stop, ...]
    waits: tuple[Wait, ...]
    tokens: dict[str, TokenCounts]
    start: datetime
    end: datetime
    delivered: bool
    cap: Cap | None = None
    audit_hits: tuple[str, ...] = ()
    review: Review | None = None
    interrupted: bool = False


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
    the source lines and the cognitive complexity of the default branch's Python files. `catches`
    holds the count of each catch of the cycle, by its label, such as `stage E, code`, and stays
    empty for every arm but `yesmerge`. `catches` of `benchmark.yesmerge_step` defines each label."""

    kind: Literal["trajectory"] = "trajectory"
    repository: str
    audit_hits: tuple[str, ...] | None
    source_lines: int | None
    cognitive_complexity: int
    catches: dict[str, int] = {}


AnyRecord = Handover | StepRecord | CheckpointRecord | TrajectoryRecord
_RECORD: TypeAdapter[AnyRecord] = TypeAdapter(Annotated[AnyRecord, Field(discriminator="kind")])


def append(records: Path, record: AnyRecord) -> None:
    """Append `record` as one JSON line to the file `records`."""
    with records.open("a", encoding="utf-8") as file:
        file.write(record.model_dump_json() + "\n")


def read(records: Path) -> list[AnyRecord]:
    """The records of the file `records`, in the order of their lines, or none when the file does
    not exist, as in the folder of a trajectory that has not started."""
    if not records.exists():
        return []
    lines = records.read_text(encoding="utf-8").splitlines()
    return [_RECORD.validate_json(line) for line in lines if line.strip()]


def steps(results: Path, folders: str = "*") -> list[tuple[Path, StepRecord]]:
    """Each step record of each trajectory folder of the folder `results`, with its folder. The glob
    pattern `folders` finds the trajectory folders below `results`."""
    return [
        (path.parent, record)
        for path in sorted(results.glob(f"{folders}/{RECORDS_FILE}"))
        for record in read(path)
        if isinstance(record, StepRecord)
    ]
