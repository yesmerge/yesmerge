"""The pydantic models and the error type that every package of the tool shares."""

from enum import IntEnum
from pathlib import Path
from typing import Literal, TypedDict

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, ValidationError


class YesMergeError(Exception):
    """A refusal or failure the command prints for the human, then exits non-zero."""


def refused_file(path: Path, error: ValidationError) -> YesMergeError:
    """The error for a file whose values a model refused. It names the file and each refused value."""
    return YesMergeError(f"{path} is refused: {validation_problems(error)}")


def validation_problems(error: ValidationError) -> str:
    """Each value a model refused, by its dotted key, such as `setup.steps.0.timeout`, and why."""
    return "; ".join(
        f"{'.'.join(map(str, problem['loc']))}: {problem['msg']}" if problem["loc"] else problem["msg"]
        for problem in error.errors()
    )


class FrozenModel(BaseModel):
    """A model whose fields never change after it is built, as every stored row is. Pydantic builds
    its validator on its first use, not at import, so the guard hook does not pay for the models it
    never uses."""

    model_config = ConfigDict(frozen=True, defer_build=True)


class Project(FrozenModel):
    """One registered repository."""

    id: int
    repo: str
    primary_checkout: Path


#: The daily start cap of a project that the human did not change on the dashboard.
DEFAULT_DAILY_CAP = 30
#: The highest daily cap that the dashboard and `yesmerge project set` take, the most that the four
#: digits of the dashboard's input hold.
MAX_DAILY_CAP = 9999


class ProjectSettings(FrozenModel):
    """The values of a project on this machine, which its row in the database holds and
    `yesmerge project set` changes."""

    #: The runner's pass covers the project, and `yesmerge complete` hands off to the runner: it prints
    #: what the merge unblocked, opens the PR that archives a finished plan, and runs a pass.
    runner_enabled: bool = False
    #: Each runner pass starts one backlog issue of the project.
    backlog_auto_start: bool = False
    #: The most new backlog and tier-auto work items that the runner starts in one local day, from one
    #: local midnight of the machine's time zone to the next, as `domain/clock.py` says.
    daily_cap: NonNegativeInt = DEFAULT_DAILY_CAP


class ProjectSettingsChange(TypedDict, total=False):
    """The values of `ProjectSettings` that one change names, of the dashboard or of `yesmerge project set`."""

    runner_enabled: bool
    backlog_auto_start: bool
    daily_cap: int


class ProcessRow(FrozenModel):
    """One process of the process table."""

    pid: int
    parent_pid: int
    #: In UTC, to the second, which is all `ps` prints.
    started_at: AwareDatetime
    command: str
    #: Whether the process listens on a TCP port, as a server does. `ps` does not print it.
    listens: bool = False


class PhysicalMemory(FrozenModel):
    """The machine's physical memory and the part of it that the kernel counts as free."""

    free_bytes: NonNegativeInt
    total_bytes: NonNegativeInt


class MemoryPressure(IntEnum):
    """The kernel's memory pressure level, the level Activity Monitor's pressure graph draws."""

    NORMAL = 1
    WARNING = 2
    CRITICAL = 4


#: The permission mode of every Claude session that YesMerge starts without a person at its
#: terminal: the CLI refuses at once each call that the settings do not allow, instead of waiting
#: for an approval that no one gives.
HEADLESS_PERMISSION_MODE = "dontAsk"


class ResponseText(FrozenModel):
    """The text of one model response of a session's transcript, and the time of the response's last
    record."""

    text: str
    at: AwareDatetime
    #: This is the session's newest model response, and no Stop hook refused its turn, so the session
    #: ended its turn here and has not answered in another turn since.
    last_response: bool


class ClaudeSession(FrozenModel):
    """One session of the Claude session list, read from `claude agents --json` under the CLI's
    own field names, or built from the names below."""

    model_config = ConfigDict(validate_by_name=True, val_temporal_unit="milliseconds")

    session_id: str = Field(validation_alias="sessionId")
    #: The id `claude stop` takes, which also names the job timeline folder. Only a background
    #: session has one.
    short_id: str | None = Field(default=None, validation_alias="id")
    name: str
    kind: Literal["interactive", "background"]
    #: None for a background session whose process has exited.
    pid: PositiveInt | None = None
    #: A background session's state, such as `working`, `blocked` or `done`.
    state: str | None = None
    #: What the session's process does: `idle`, `busy`, `shell` or `waiting`. None without a process.
    status: str | None = None
    #: What a `waiting` session waits on, such as `permission prompt`.
    waiting_for: str | None = Field(default=None, validation_alias="waitingFor")
    cwd: Path
    started_at: AwareDatetime = Field(validation_alias="startedAt")


#: A value SQLite returns.
type SqlValue = int | float | str | bytes | None


class QueryResult(FrozenModel):
    """The column names and the rows of one SQL statement. A statement that returns nothing, such
    as `ATTACH`, has no columns."""

    columns: tuple[str, ...]
    rows: tuple[tuple[SqlValue, ...], ...]
