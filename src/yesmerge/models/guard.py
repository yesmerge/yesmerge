"""The `[guard]` table of `yesmerge.toml`, the project's own guard rules, and the lines of the guard's
logs. The tool's general rules apply whatever the table says."""

import shlex
from datetime import timedelta
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, StringConstraints

from yesmerge.models import FrozenModel
from yesmerge.models.toml_file import ConfigTable, ExpandedPath, Text

#: A warning refuses the call once in blocking mode, and a confirmation lets its repeat run. A refusal
#: refuses in both modes, and nothing lifts it, so only the human runs the command.
Decision = Literal["allow", "warn", "refuse"]
GuardMode = Literal["advisory", "blocking"]
#: How long the code of a warning takes a confirmation, counted from the warning. The confirmed
#: repeat of the call runs inside the same length of time, counted from the confirmation.
CONFIRMATION_WINDOW = timedelta(minutes=10)
#: How far back the inbox counts the confirmations, the guard's failures and the list of keeps.
REPORT_WINDOW = timedelta(hours=24)
REPORT_WINDOW_TEXT = f"in the last {REPORT_WINDOW // timedelta(hours=1)} hours"

#: One inline assignment, `NAME=value`.
Assignment = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*=")]


def _refuse_unsplittable(command: str) -> str:
    """Refuse a command that `shlex` cannot split into words, such as one with an unclosed quote."""
    shlex.split(command)
    return command


#: A command that the guard splits into words.
ShellCommand = Annotated[Text, AfterValidator(_refuse_unsplittable)]


class GuardRoutes(ConfigTable):
    """The command that a refusal names in place of the refused call, each as it must be typed."""

    merge: Text = "yesmerge deliver <pr>"
    demote: Text = 'yesmerge tier demote <pr> --trigger <trigger> --reason "..."'
    promote: Text = 'yesmerge tier promote <pr> --ground <misread-list|scope-reduced> --reason "..."'


class GuardState(ConfigTable):
    """The project's own state, which only the human writes, beside the tool's own folders."""

    paths: list[ExpandedPath] = []


class ProductionMigrate(ConfigTable):
    """The project's migration command, which writes production when it names the production target."""

    module: Text
    target: Text
    #: The subcommands that only read.
    read_commands: list[Text] = []


class GuardProduction(ConfigTable):
    #: The assignments that reach production as its owner role. Any command under one is warned.
    environment: list[Assignment] = []
    database: Text | None = None
    #: The database roles that cannot write production.
    read_only_roles: list[Text] = []
    migrate: ProductionMigrate | None = None
    #: The project's production reads: each entry is the words that start a command which changes no
    #: production data, such as `shop-app probe`, also when the command logs in. The guard gives such a
    #: command no warning of the production rules. A command whose run can change production data stays out.
    read_commands: list[ShellCommand] = []


class GuardSection(ConfigTable):
    """The project's own guard rules. The tool's general rules apply whatever this section says."""

    #: Path prefixes relative to the top folder: a whole folder `.agent/`, a file `CLAUDE.md`, or
    #: the start of a name, `.claude/settings`.
    protected_paths: list[Text] = []
    #: Path prefixes that no session writes in the primary checkout, whatever its branch.
    primary_checkout_live_paths: list[Text] = []
    #: The flags whose values may be private, such as `--name`. The guard masks the value of each
    #: such flag in what it keeps of a command: the log line, the row of a warning and the reports.
    masked_flags: list[Text] = []
    routes: GuardRoutes = GuardRoutes()
    state: GuardState = GuardState()
    production: GuardProduction = GuardProduction()


#: The text between two rule names in the `rules` field of a confirmation row.
RULES_SEPARATOR = ", "


class GuardLogLine(FrozenModel):
    """One judged tool call, as a line of `guard-<year>-<month>.jsonl` holds it and `--dry-run` prints
    it. The fields of the call are empty when the guard could not read the call."""

    session_id: str = ""
    tool_use_id: str = ""
    tool: str = ""
    #: The folder the call runs in.
    folder: str = ""
    rule: str
    decision: Decision
    #: None when the guard failed before it read the mode.
    mode: GuardMode | None
    refused: bool
    #: The start of the command or the path the call names.
    excerpt: str = ""
    reason: str


class CallKey(FrozenModel):
    """The session and the call that a warning, its confirmation and the one repeat that the
    confirmation lets run share."""

    session_id: str
    #: The hash that names the call, the same for each repeat of the call.
    fingerprint: str


class NewWarning(CallKey):
    """A warned call of a session, before the store gives it a row and a code."""

    project_id: int
    #: The names of the rules that warned on the call, joined by ", ".
    rules: str
    excerpt: str
    warned_at: AwareDatetime


class NewConfirmation(FrozenModel):
    """A session's confirmation of the code of a warning."""

    code: str
    session_id: str
    reason: str
    at: AwareDatetime


class GuardConfirmation(NewWarning):
    """One row of `guard_confirmations`: a warning, its confirmation and the one repeat it let run."""

    id: int
    code: str
    reason: str | None
    confirmed_at: AwareDatetime | None
    used_at: AwareDatetime | None

    def confirmable_until(self) -> AwareDatetime:
        """The last moment at which the session can confirm the code."""
        return self.warned_at + CONFIRMATION_WINDOW

    def passes_until(self) -> AwareDatetime:
        """The last moment at which the confirmed repeat of the call runs."""
        if self.confirmed_at is None:
            raise ValueError(f"the code {self.code} is not confirmed, so no repeat of its call passes")
        return self.confirmed_at + CONFIRMATION_WINDOW


class ListedConfirmation(FrozenModel):
    """A confirmed warning as the override list shows it."""

    repo: str
    session_id: str
    #: The branch of the session's lease at the warning, or None for a session that held no lease.
    branch: str | None
    rules: str
    excerpt: str
    reason: str
    confirmed_at: AwareDatetime

    def rule_names(self) -> list[str]:
        return self.rules.split(RULES_SEPARATOR)
