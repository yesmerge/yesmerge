"""The row of `complexity_checkpoints`: one complexity measurement of one work item, and the
measurement of a tree that a row stores."""

from typing import Annotated, Literal

from pydantic import AwareDatetime, Field

from yesmerge.models import FrozenModel
from yesmerge.models.toml_file import ConfigTable

CheckpointKind = Literal["feature", "review_round", "review_fix"]
#: The kinds whose rows describe a commit. The gate reads the newest of them.
GATE_KINDS: tuple[CheckpointKind, ...] = ("feature", "review_round")


class FileTotals(FrozenModel):
    """The two complexity numbers and the size counts of one file."""

    cognitive: int = 0
    cyclomatic: int = 0
    #: The lines of a source file. None for a test file, whose lines YesMerge does not count, and on
    #: a row recorded before YesMerge counted the lines of each file.
    lines: int | None = None
    #: The lines of a source file that hold code, outside a comment and a docstring that holds no
    #: doctest. None for a test file, and on a row recorded before YesMerge counted them.
    code_lines: int | None = None
    #: The functions, the classes and the parameters of a source file. None for a test file, and on a
    #: row recorded before YesMerge counted them for each file.
    functions: int | None = None
    classes: int | None = None
    parameters: int | None = None


#: The totals of a file that does not exist on one side of a change.
MISSING_FILE = FileTotals(lines=0, code_lines=0, functions=0, classes=0, parameters=0)


class FileChange(FrozenModel):
    """The totals of one changed file at the merge base and at the head."""

    base: FileTotals
    head: FileTotals


class Totals(FrozenModel):
    """The numbers of one measured tree. The four size counts cover source files only, and are None
    on a row measured before they existed."""

    cognitive_src: int
    cognitive_tests: int
    cyclomatic_src: int
    source_lines: int | None
    source_functions: int | None
    source_classes: int | None
    source_parameters: int | None


class Measurement(FrozenModel):
    """One tree measured: its totals, and the totals of each measured file by path."""

    totals: Totals
    per_file: dict[str, FileTotals]


class NewCheckpoint(Totals):
    """One complexity measurement of one work item at one head, before the store gives it an id."""

    work_item_id: int
    kind: CheckpointKind
    #: Empty, a round label such as `round2-simplified`, or the review comment URL a fix answers.
    label: str
    base_sha: str
    head_sha: str
    recorded_at: AwareDatetime
    #: Each Python file the work item changed, with its totals at `base_sha` and at the head.
    per_file: dict[str, FileChange]
    #: The net lines that the files other than Python gained from `base_sha` to the measured tree,
    #: which holds the uncommitted fix of a review_fix row. None on a row measured before YesMerge
    #: counted them.
    other_line_growth: int | None = None


class ComplexityCheckpoint(NewCheckpoint):
    """One stored complexity measurement."""

    id: int


class AlarmNumbers(ConfigTable):
    """The numbers of the alarms a checkpoint prints, which `[complexity]` of `yesmerge.toml` sets."""

    #: Review fixes below this cognitive cost never alarm.
    review_fix_floor: Annotated[int, Field(ge=0)] = 8
    #: Review fixes alarm above this share of the feature's cost.
    review_fix_ratio: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 0.20
    #: A tier-human PR whose head − baseline reaches this cognitive cost is told once.
    size_smell: Annotated[int, Field(ge=0)] = 45


class CheckpointDelta(FrozenModel):
    """What `yesmerge complexity delta --json` prints: the newest feature or review_round row of a
    PR, and its source cognitive delta against the baseline at its merge base."""

    pr: int
    kind: CheckpointKind
    label: str
    head_sha: str
    base_sha: str
    recorded_at: AwareDatetime
    delta: int
