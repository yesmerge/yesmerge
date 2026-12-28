"""The rows of the health monitor's tables: a sample of a signature, a signature row, a day count of
a row and the cursor of a source. Also the log line that a source's reader gives the monitor, and
one source of `[health]` in `yesmerge.toml`."""

import re
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, StringConstraints, model_validator

from yesmerge.models import FrozenModel
from yesmerge.models.toml_file import ConfigTable, ExpandedPath, Text

#: Where a signature row stands. `SIGNATURE_STATE_MEANINGS` gives the meaning of each state.
SignatureState = Literal["waiting", "issued", "ignored", "counting", "closed"]
#: The kind of a signature row. `LEVEL_CLASS_MEANINGS` gives the meaning of each class.
LevelClass = Literal["issue", "count"]

#: The meaning of each level class, which `yesmerge weekly-report numbers` prints below its table of signatures.
LEVEL_CLASS_MEANINGS: dict[LevelClass, str] = {
    "issue": "the row's lines are at a level of `[health] error_levels` of `yesmerge.toml`, and YesMerge files "
    "an issue for the row",
    "count": "the row's lines are at a level of `[health] warning_levels` of `yesmerge.toml`, and YesMerge only "
    "counts them",
}
#: The meaning of each state, which `yesmerge weekly-report numbers` prints below its table of signatures.
SIGNATURE_STATE_MEANINGS: dict[SignatureState, str] = {
    "waiting": "yesmerge has not filed the row's issue yet",
    "issued": "the row's issue is open",
    "ignored": "the row's issue closed as not planned or no longer exists, and the row only counts its lines. "
    "A line at a level of `[health] urgent_levels` more than 14 days after the close starts a new row",
    "counting": "a row of the class `count`, which has no issue",
    "closed": "the row's issue closed as completed, or an urgent line returned more than 14 days after the issue "
    "closed as not planned",
}


class Sample(FrozenModel):
    """One of the newest records of a signature: its time, its level, its service, its raw text, and
    the name of its log file, or None for a source without files or a sample stored before the name."""

    at: AwareDatetime
    level: str
    service: str | None
    text: str
    file: str | None = None


class Record(FrozenModel):
    """One log line as the health monitor reads it: its source, its time, its level in capitals, its
    message, its service, its raw text, and the name of its log file. A `loki` and a `command` source
    read no file, so their records name none."""

    source: str
    at: AwareDatetime
    level: str
    message: str
    service: str | None
    text: str
    file: str | None = None

    def sample(self) -> Sample:
        return Sample(at=self.at, level=self.level, service=self.service, text=self.text, file=self.file)


class SignatureRow(FrozenModel):
    """A row of the table `health_signatures`: one signature of one project in one level class, for
    the life of one issue. `reported_count` is the count at the last recurrence comment. `samples`
    holds the newest ten records, the newest last."""

    id: int
    project_id: int
    hash: str
    signature: str
    source: str
    level_class: LevelClass
    first_at: AwareDatetime
    last_at: AwareDatetime
    count: int
    reported_count: int
    state: SignatureState
    issue_number: int | None
    #: When the row's issue closed as completed, for a row in `closed`. A row in `closed` that an urgent
    #: line's return ended holds its `ignored_at` here.
    closed_at: AwareDatetime | None
    urgent: bool
    samples: tuple[Sample, ...]
    #: The title of the row's newest filing, until the row takes its issue. A row in `waiting` that
    #: holds a title had a filing fail, and GitHub may have made that issue.
    filing_title: str | None
    #: The repository of the row's filing and of its issue, as `<owner>/<name>`. A row whose filing
    #: came before the column holds None, and its issue lies in the project's own repository.
    issue_repo: str | None
    #: When the row's issue closed as not planned, for a row in `ignored`, and for a row in `closed` that
    #: was in `ignored` before. A close without a time, such as that of a deleted issue, takes the time
    #: of the pass that read the close.
    ignored_at: AwareDatetime | None


class SignedRecord(FrozenModel):
    """One record of a source, as the store adds it to a row of its signature and to that row's count
    of the record's local day."""

    project_id: int
    hash: str
    signature: str
    source: str
    level_class: LevelClass
    sample: Sample
    #: Whether the record's level is one of `[health] urgent_levels`.
    urgent: bool
    #: The local day of the record, as `YYYY-MM-DD`.
    day: str


class SignatureDay(FrozenModel):
    """A row of the table `health_signature_days`: the lines of a signature row on one local day."""

    signature_id: int
    #: The local day, as `YYYY-MM-DD`.
    day: str
    count: int


class SourceCursor(FrozenModel):
    """A row of the table `health_cursors`. A source has no row until its first read succeeds. A row
    that an older failed first read wrote holds the cursor None. The cursor's form is the kind's own.
    The rows `repeated problems`, `weekly report` and `previous read` hold no source. The cursor of
    `repeated problems` is the first day of the newest week whose direction checks the health step
    opened, and the cursor of `weekly report` the first day of the newest week whose report issue a
    pass step filed or found. The cursor of `previous read` is the time after which the first read of
    a new source reads."""

    project_id: int
    source: str
    cursor: str | None


SourceKind = Literal["jsonl", "text", "loki", "command"]
#: A field reference: `json:<key>` reads a key of the line's JSON object, `label:<key>` a Loki stream
#: label, `entry` a Loki entry's own time, and `value:<text>` is the constant text.
_FIELD_REFERENCE = re.compile(r"(?:json|label):\S+|entry|value:.*")
#: A `where` condition on a key of the line's JSON object.
WHERE_CONDITION = re.compile(r"(?P<key>[^=!\s]+)(?P<operator>!?=)(?P<value>.*)")
#: The keys that every source takes.
_COMMON_SOURCE_KEYS = frozenset({"name", "kind", "message_pattern", "labels"})
#: The keys that each kind requires, and the further keys that the kind takes.
_KEYS_OF_KIND: dict[SourceKind, tuple[frozenset[str], frozenset[str]]] = {
    "jsonl": (frozenset({"glob", "time", "level", "message"}), frozenset({"service", "where"})),
    "text": (frozenset({"path"}), frozenset({"error_pattern"})),
    "loki": (frozenset({"url", "selector", "time", "level", "message"}), frozenset({"service", "where"})),
    "command": (frozenset({"run"}), frozenset()),
}


def _field_reference(value: str) -> str:
    if _FIELD_REFERENCE.fullmatch(value) is None:
        raise ValueError(f"{value!r} is not a field reference such as json:<key>, label:<key>, entry or value:<text>")
    return value


def _where_condition(value: str) -> str:
    if WHERE_CONDITION.fullmatch(value) is None:
        raise ValueError(f"{value!r} is not a condition such as key=value or key!=value")
    return value


def _regular_expression(value: str) -> str:
    try:
        re.compile(value)
    except re.error as error:
        raise ValueError(f"{value!r} is not a regular expression: {error}") from error
    return value


def _one_group(value: str) -> str:
    if re.compile(value).groups != 1:
        raise ValueError(f"{value!r} must hold exactly one group, the template")
    return value


FieldReference = Annotated[str, AfterValidator(_field_reference)]
RegularExpression = Annotated[str, AfterValidator(_regular_expression)]


class HealthSource(ConfigTable):
    """One source of `[health]`. A key that the kind does not take is refused, and so is a key that
    the kind requires and the source leaves out."""

    name: Annotated[str, StringConstraints(pattern=r"^[\w-]+$")]
    kind: SourceKind
    glob: Text | None = None
    path: ExpandedPath | None = None
    url: Text | None = None
    selector: Text | None = None
    run: Text | None = None
    time: FieldReference | None = None
    level: FieldReference | None = None
    message: FieldReference | None = None
    service: FieldReference | None = None
    error_pattern: RegularExpression | None = None
    where: list[Annotated[str, AfterValidator(_where_condition)]] = []
    message_pattern: Annotated[RegularExpression, AfterValidator(_one_group)] | None = None
    #: The labels, beside `log-error`, of each issue that the health monitor files for the source's
    #: lines, such as `human-action` for a failure that only the human can repair.
    labels: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def _keys_of_the_kind(self) -> HealthSource:
        required, optional = _KEYS_OF_KIND[self.kind]
        given = self.model_fields_set - _COMMON_SOURCE_KEYS
        if missing := sorted(required - given):
            raise ValueError(f"a {self.kind} source requires {', '.join(missing)}")
        if foreign := sorted(given - required - optional):
            raise ValueError(f"a {self.kind} source takes no {', '.join(foreign)}")
        references = {"time": self.time, "level": self.level, "message": self.message, "service": self.service}
        for key, reference in references.items():
            if reference is not None and self.kind != "loki" and reference.startswith("label:"):
                raise ValueError(f"{key}: label:<key> reads a Loki stream label, so only a loki source takes it")
            if reference == "entry" and (self.kind != "loki" or key != "time"):
                raise ValueError(f"{key}: entry is the time of a Loki entry, so only time of a loki source takes it")
        return self
