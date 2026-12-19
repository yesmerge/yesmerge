"""`yesmerge hook guard`, the `PreToolUse` hook. It reads one tool call from standard input, judges
it with the guard's rules, logs the verdict, and exits 0 to let the call run or 2 to refuse it. Any
failure allows the call, logs the failure and prints it on standard error. Another writer's lock
that keeps the guard from writing the row of a call that the guard already stopped keeps the call
stopped, and the session repeats the call. A warning in blocking mode refuses the call once and
prints a code, and the session's confirmation of the code lets one repeat of the call run.

The hook runs before every tool call of every session, so it imports only the store, the guard's
rules and their models, and asks git only for a fact that a rule needs."""

import hashlib
import json
import os
import re
import sys
import time
from collections.abc import Callable, Generator, Iterable, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property, partial
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, PrivateAttr, TypeAdapter, ValidationError

from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.config.github_apps import without_app
from yesmerge.domain.guard import (
    COMMAND_TOOLS,
    FREE_HOLDER_STATES,
    held_by_another,
    judge_call,
    lease_held,
    written_paths,
)
from yesmerge.domain.guard.entry import entry_judges, runs_guard
from yesmerge.domain.guard.production import PRODUCTION_RULES
from yesmerge.domain.guard.verdicts import (
    ALLOW,
    LEASE_HELD_RULE,
    GuardContext,
    Verdict,
    refuses,
    strongest,
)
from yesmerge.entry import GUARD_INSTALL_ERROR_RULE, installing
from yesmerge.models import Project, YesMergeError
from yesmerge.models.guard import (
    RULES_SEPARATOR,
    CallKey,
    GuardLogLine,
    GuardMode,
    NewWarning,
)
from yesmerge.models.work import BranchLease, WorkItem
from yesmerge.origins import git
from yesmerge.origins.command import CommandTimedOutError, run
from yesmerge.platform import current_platform
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.store.connection import (
    Connection,
    DatabaseOperationalError,
    installed_from_index,
    installed_repository,
    is_busy,
    open_database,
    open_unmigrated_database,
)
from yesmerge.store.logs import LogLevel, append_log_line
from yesmerge.store.projects import list_projects
from yesmerge.store.work import find_open_work_item, open_lease_of_branch

if TYPE_CHECKING:
    from yesmerge.hooks.guard_lease import HeldBranch

#: The programs of the tool's environment on Windows: `python.exe`, which runs a command of the tool,
#: and `pythonw.exe`, which runs a job of the Task Scheduler. Each process of the tool runs one of them.
_TOOL_PROGRAMS = ("python.exe", "pythonw.exe")
#: How long the check of the tool's files waits for the other guard runs that hold them to end. The
#: plugin's guard hook ends after 15 seconds at most, and a run that steps aside ends within about
#: one second.
GUARD_RUN_WAIT_SECONDS = 5.0
GUARD_RUN_POLL_SECONDS = 0.2
#: The run of `yesmerge hook guard` that `GUARD_RUNS` of `yesmerge.entry` picks by its arguments.
GuardRun = Literal["guard", "dry-run", "plugin"]
GUARD_LOG = "guard"
GUARD_ERROR_RULE = "guard-error"
#: The tail of a line of a pydantic error that copies the input, which may hold a whole command.
_PYDANTIC_INPUT = re.compile(r" \[type=.*\]$")
#: The start of the line of a pydantic error that links to pydantic's help.
_PYDANTIC_LINK = "For further information visit "
#: The longest wait of each git call and each SQLite lock of the hook, well inside the 15 seconds
#: of the hook's entry, after which Claude Code would run the call.
TIMEOUT_SECONDS = 2.0
#: The longest wait of the read of a repository's visibility on GitHub, inside the 15 seconds of the
#: hook's entry with the git calls and the SQLite locks.
GITHUB_TIMEOUT_SECONDS = 6.0
_EXCERPT_LENGTH = 200
#: What the excerpt keeps in place of the value of a flag of `[guard] masked_flags`.
MASK = "[masked]"
#: One shell word: a run of double-quoted text, single-quoted text, escaped characters and plain
#: characters, up to a blank or an operator. A quote that the command leaves open runs to the end. A
#: command substitution, `$(` or a backtick, also outside a quote, runs to the end of the command,
#: since nesting and inner quotes hide where it ends.
_SHELL_WORD = r"""(?:\$\(.*|`.*|"(?:\$\(.*|`.*|[^"\\]|\\.)*(?:"|\Z)|'[^']*(?:'|\Z)|\\.|[^\s"'\\;&|<>()])+"""
#: The last line of a refusal: no session lifts a refusal, and only the human runs the command.
HUMAN_ROUTE = "Only the human runs this command: in a terminal, or with ! in an interactive session."
#: The line of every warning after its confirm command.
CONFIRM_RULE = "Confirm only when the task needs this exact command. Never respell the command."
#: The lines of a warning of a production rule after `CONFIRM_RULE`.
PRODUCTION_STEPS = (
    "Before you confirm, check the precondition of this production command, such as a green delivery of "
    "the PR that the command waits for. Name in --reason the issue or the PR that holds the command, the "
    "precondition check, and the check you run after the command.",
    "After the command, run that check, and post its result on the issue or the PR.",
)


class ToolCall(BaseModel):
    """The fields of Claude Code's `PreToolUse` hook input that the guard reads. A subagent's call
    carries its parent session's id. Only the logs read `tool_use_id`."""

    session_id: str
    tool_use_id: str = ""
    cwd: Path
    tool_name: str
    tool_input: dict[str, object] = {}
    #: The flags of `[guard] masked_flags` of the call's project, once the guard has read the project.
    _masked_flags: tuple[str, ...] = PrivateAttr(default=())

    def mask_flags(self, flags: Iterable[str]) -> None:
        """Mask the value of each of `flags` in every later excerpt of the call, also in the log line
        of a guard that fails after it read the project."""
        self._masked_flags = tuple(flags)

    def _named(self) -> str:
        """The command of the call, or the path it writes."""
        named = (
            self.tool_input.get("command") or self.tool_input.get("file_path") or self.tool_input.get("notebook_path")
        )
        return str(named or "")

    def excerpt(self) -> str:
        """The start of the command or of the path the call names, with `MASK` in place of the value
        of each masked flag. The guard masks before it cuts, so a value across the cut stays hidden."""
        return masked(self._named(), self._masked_flags)[:_EXCERPT_LENGTH]

    def fingerprint(self) -> str:
        """The hash that names the call: of the tool, the folder and the command text for a shell
        command, and of the tool and the path for a file write."""
        folder = (str(self.cwd),) if self.tool_name in COMMAND_TOOLS else ()
        return hashlib.sha256("\0".join((self.tool_name, *folder, self._named())).encode()).hexdigest()

    def log_fields(self) -> dict[str, str]:
        """What a log line keeps of the call."""
        return {
            "session_id": self.session_id,
            "tool_use_id": self.tool_use_id,
            "tool": self.tool_name,
            "folder": str(self.cwd),
            "excerpt": self.excerpt(),
        }


def masked(command: str, flags: Sequence[str]) -> str:
    """The command with `MASK` in place of the word after each of `flags`, as in `--name "Jane Doe"`
    or `--name=Jane`. A value that holds a command substitution is masked to the end of the command.
    A flag counts only as a whole word, so `--names` keeps its value."""
    if not flags:
        return command
    names = "|".join(re.escape(flag) for flag in sorted(flags, key=len, reverse=True))
    pattern = rf"(?<!\S)(?P<flag>{names})(?P<separator>=|(?:[ \t]|\\\n)+){_SHELL_WORD}"
    return re.sub(pattern, rf"\g<flag>\g<separator>{MASK}", command, flags=re.DOTALL)


@dataclass(frozen=True)
class Judgement:
    """The verdict on one call, what the log keeps of it, the code of its warning and its note."""

    line: GuardLogLine
    verdict: Verdict
    #: The code that confirms the warning, or empty for a call that got no warning row.
    code: str = ""
    #: What the session reads beside an allowed call, or empty for a call without a note.
    note: str = ""
    #: The error that kept the guard from writing the row of a stopped call, or empty.
    unwritten_error: str = ""
    #: Whether the guard failed on a command that passed its timeout, such as a git read on a loaded
    #: machine, which the next call repeats.
    timed_out: bool = False


class _UnwrittenRowError(Exception):
    """The guard stopped the call, and another writer's lock kept the guard from writing the row of
    the stop: its code, or the use of its confirmation."""

    def __init__(self, verdict: Verdict, error: Exception) -> None:
        super().__init__(f"{type(error).__name__}: {error}")
        self.verdict = verdict


#: The registered project that holds a folder, with its `yesmerge.toml`, or None.
ProjectOf = Callable[[Path], tuple[Project, ProjectConfig] | None]


@dataclass(frozen=True)
class _Checkout:
    """The git facts of the checkout that a call runs in, each read from git on its first request."""

    folder: Path
    primary_checkout: Path
    #: `[project] default_branch` of `yesmerge.toml`, or None to read the branch from git.
    configured_default_branch: str | None
    project_of: ProjectOf

    @cached_property
    def _read_head(self) -> tuple[Path, str | None] | None:
        """The top folder and the branch of the checkout. A folder of no repository, such as the
        worktrees folder itself, is its own top folder, with no branch. None for a repository that
        git cannot read."""
        if git.nearest_top_folder(self.folder) is None:
            return self.folder, None
        return git.top_folder_and_branch(self.folder, TIMEOUT_SECONDS)

    @property
    def _head(self) -> tuple[Path, str | None]:
        """The top folder and the branch of the checkout. A folder of no repository, such as the
        worktrees folder itself, and a repository that git cannot read are each their own top
        folder, with no branch."""
        return self._read_head or (self.folder, None)

    def readable(self) -> bool:
        """Whether git can read the repository that holds the folder."""
        return self._read_head is not None

    def top_folder(self) -> Path:
        return self._head[0]

    def branch(self) -> str | None:
        return self._head[1]

    def push_target(self) -> str | None:
        return git.push_target(self.folder, TIMEOUT_SECONDS)

    @cached_property
    def _default_branch(self) -> str:
        # Unlike `default_branch_of`, the guard reads the clone's own refs, and asks the remote only
        # when the clone has no `origin/HEAD` yet.
        return self.configured_default_branch or git.fetched_default_branch(self.primary_checkout, TIMEOUT_SECONDS)

    def default_branch(self) -> str:
        return self._default_branch

    def checkout_at(self, folder: Path) -> _Checkout | None:
        """The checkout that holds `folder`, which a `cd` or a `-C` may have moved a git command into.
        A repository that no registered project holds, such as a stage-D check's scratch
        repository, has none, and so has a repository that git cannot read."""
        top = git.nearest_top_folder(folder)
        if top is None:
            return None
        if top.resolve() == self.top_folder().resolve():
            return self if self.readable() else None
        found = self.project_of(top)
        if found is None:
            return None
        project, config = found
        other = _Checkout(top, project.primary_checkout, config.project.default_branch, self.project_of)
        return other if other.readable() else None


def guard(run: GuardRun) -> int:
    """Judge the call on standard input. The guard logs a verdict that names a rule, and exits 2 when
    it refuses the call. The dry run prints the verdict, writes no log line and no row, and exits 0.
    Both open the database the same way, so the dry run takes the guard's time. The run of the
    plugin's hook exits 0 at once, and writes nothing, while the guard's entry in the session's user
    settings file judges every call. A guard that judged one call twice would spend the confirmation
    of a warning on the first judgement and refuse the call on the second."""
    if run == "plugin" and entry_judges():
        return 0
    at = datetime.now(UTC)
    judgement = judged(sys.stdin.buffer.read(), consume=run != "dry-run")
    if run == "dry-run":
        print(judgement.line.model_dump_json())
        return 0
    if judgement.line.rule:
        append_log_line(GUARD_LOG, at, _log_level(judgement), judgement.line)
    return _answer(judgement)


def _log_level(judgement: Judgement) -> LogLevel:
    """ERROR for a failed guard, WARNING for a guard that failed on a timeout or while a release
    installs and for a stopped call whose row a lock kept unwritten, and INFO for every other verdict.
    The next call repeats the command that timed out, and the installed release reads the
    `yesmerge.toml` that the deploy fast-forwarded, so *Log levels* of the coding standard gives both
    failures WARNING."""
    if judgement.line.rule == GUARD_INSTALL_ERROR_RULE:
        return "WARNING"
    if judgement.line.rule == GUARD_ERROR_RULE:
        return "WARNING" if judgement.timed_out else "ERROR"
    return "WARNING" if judgement.unwritten_error else "INFO"


def judged(hook_input: bytes, *, consume: bool) -> Judgement:
    """The verdict on the call, with what the logs keep of the call. Any failure allows the call under
    the rule `guard-error`. The one exception is another writer's lock that keeps the guard from
    writing the row of a call that the guard already stopped, which keeps the call stopped. A lock
    that keeps the guard from migrating the database is no failure, as `_judging_database` says."""
    call: ToolCall | None = None
    mode: GuardMode | None = None
    code = note = unwritten_error = ""
    timed_out = False
    try:
        call = ToolCall.model_validate_json(hook_input)
        machine = load_machine_config()
        mode = machine.guard_mode
        verdict, code, note = _verdict(call, machine, consume=consume)
        refused = refuses(verdict, mode)
    except _UnwrittenRowError as failure:
        verdict, refused, unwritten_error = failure.verdict, True, str(failure)
    except Exception as error:  # noqa: BLE001 - any failure allows the call
        verdict = Verdict(
            decision="allow", rule=GUARD_ERROR_RULE, reason=_error_summary(f"{type(error).__name__}: {error}")
        )
        refused = False
        timed_out = isinstance(error, CommandTimedOutError)
    line = GuardLogLine(
        **(call.log_fields() if call else {}),
        rule=_logged_rule(verdict.rule),
        decision=verdict.decision,
        mode=mode,
        refused=refused,
        reason=f"{_unwritten_text(unwritten_error)} {verdict.reason}" if unwritten_error else verdict.reason,
    )
    return Judgement(line, verdict, code, note, unwritten_error, timed_out)


def _logged_rule(rule: str) -> str:
    """The rule `guard-error-during-install` for a failure under the install marker of
    `yesmerge.entry`, as the program's own failure line takes it, and `rule` otherwise. The deploy
    holds the marker from the fetch of the merge commit until the new release is installed. Meanwhile
    the release installed before may refuse the fast-forwarded `yesmerge.toml`."""
    return GUARD_INSTALL_ERROR_RULE if rule == GUARD_ERROR_RULE and installing(datetime.now(UTC)) else rule


def windows_tool_files_held(timeout: float) -> bool:
    """Whether this machine runs native Windows and a process of YesMerge may hold the files of the
    installed tool: the Task Scheduler holds the jobs of YesMerge, or a process outside the guard's
    own line of parents runs a program of the tool, such as a review round. Only Windows lets no
    process delete the file of a running program. The imports wait until a `uv tool` command of the
    tool asks for the check.

    Claude Code starts the guard's entry and the plugin's guard hook of one call at the same time, so
    each run sees the other as such a process. A guard run ends within seconds, and before the call
    runs. So the check waits up to `GUARD_RUN_WAIT_SECONDS` while every such process runs the guard
    or has no command yet, and counts the processes that still run after the wait. A process with a
    command other than the guard's counts at once."""
    if current_platform() != "windows":
        return False
    from yesmerge.origins import task_scheduler  # noqa: PLC0415 -- see the docstring

    if task_scheduler.jobs_registered():
        return True
    deadline = time.monotonic() + GUARD_RUN_WAIT_SECONDS
    commands = _other_tool_processes(timeout)
    while commands and all(not command or runs_guard(command) for command in commands) and time.monotonic() < deadline:
        time.sleep(GUARD_RUN_POLL_SECONDS)
        commands = _other_tool_processes(timeout)
    return bool(commands)


def _other_tool_processes(timeout: float) -> list[str]:
    """The command of each process outside the guard's own line of parents that runs a program of
    the tool. The command is empty for a process that the process table lacks, such as one that
    started after the table's read. The table
    comes first, so a guard run that ends between the two reads holds no file in the second read
    and is left out."""
    from yesmerge.origins import processes  # noqa: PLC0415 -- see `windows_tool_files_held`

    table = processes.process_table(timeout)
    programs = Path(sys.executable).parent
    running = {pid for name in _TOOL_PROGRAMS for pid in processes.holders(programs / name, timeout)}
    commands = {row.pid: row.command for row in table}
    return [commands.get(pid, "") for pid in running - processes.lineage(os.getpid(), table)]


def _verdict(call: ToolCall, machine: MachineConfig, *, consume: bool) -> tuple[Verdict, str, str]:
    """The strongest verdict of the rules and of the lease rule, with the code of its warning and the
    note of a lease. A refusal has no code, since only the human runs a refused command. A warning in
    blocking mode goes through the confirmation. A call that runs takes at most one lease of a written
    branch that another session holds, as `moved_leases` says, or opens a lease of a written branch
    that no session holds. A folder of no registered project is allowed at once. Before any rule runs,
    the call takes the flags of the project's `[guard] masked_flags`, so every later excerpt of the
    call, such as the one of the log line, masks their values."""
    mode = machine.guard_mode
    with _judging_database() as connection:
        found = _project_of(connection, call.cwd)
        if found is None:
            return ALLOW, "", ""
        project, config = found
        call.mask_flags(config.guard.masked_flags)
        checkout = _Checkout(
            call.cwd, project.primary_checkout, config.project.default_branch, partial(_project_of, connection)
        )
        context = GuardContext(
            rules=config.guard,
            cwd=call.cwd,
            primary_checkout=project.primary_checkout,
            git=checkout,
            environment=os.environ,
            tool_repository=installed_repository,
            tool_from_index=installed_from_index,
            tool_files_held=partial(windows_tool_files_held, machine.call_timeout_seconds),
            repository_is_private=repository_is_private,
            worker_environment_file=machine.usage.worker_environment_file,
        )
        folders = _project_folders(project, config)
        # In the order of the call's writes, which decides the lease that moves to a writer of two branches.
        written = dict.fromkeys(
            _branch_of(path, checkout)
            for path in written_paths(call.tool_name, call.tool_input, context)
            if _inside(path, folders)
        )
        leases = {
            branch: open_lease_of_branch(connection, project.id, branch) for branch in written if branch is not None
        }
        held = [lease for open_lease in leases.values() if (lease := held_by_another(open_lease, call.session_id))]
        holders = _held_branches(held, config)
        warnings = [lease_held(holder.lease, holder.state) for holder in holders]
        verdict = strongest([judge_call(call.tool_name, call.tool_input, context), *warnings]) or ALLOW
        code = ""
        if consume and verdict.decision == "warn" and mode == "blocking":
            verdict, code = _confirmed_or_warned(connection, project.id, call, verdict)
        # A warned holder loses its lease only on a confirmed repeat, which advisory mode never asks for.
        movable = [holder for holder in holders if mode == "blocking" or holder.state in FREE_HOLDER_STATES]
        if not consume or refuses(verdict, mode):
            return verdict, code, ""
        writes = _LeaseWrites(call.session_id, movable, _free_work_items(connection, project.id, leases))
        if not writes.movable and not writes.free:
            return verdict, code, ""
        moved, note = _with_lease_changes(connection, writes, verdict)
        return moved, "", note


def repository_is_private(repository: str, folder: Path) -> bool:
    """Whether GitHub names `repository` private, read by `gh` in `folder`, where `{owner}/{repo}`
    names the repository of the folder's checkout. The read runs under gh's own sign-in, as each read
    of the GitHub origin does, because the App of a session reaches only the repositories of its owner.
    A failed read counts as a public repository, so that the rule `public-text` still warns or refuses.
    Unlike `repository_is_private` of the GitHub origin, the read runs once, inside the time of the
    hook, and in the folder of the call."""
    command = ["gh", "api", f"repos/{repository}", "--jq", ".private"]
    try:
        answer = run(command, GITHUB_TIMEOUT_SECONDS, folder=folder, environment=without_app(os.environ))
        return TypeAdapter(bool).validate_json(answer)
    except YesMergeError, ValidationError:
        return False


@contextmanager
def _judging_database() -> Generator[Connection]:
    """The migrated database, or the database at the schema version it has when the migration waits
    past the timeout for another writer's lock, such as another process that migrates the database
    after a tool upgrade. WAL mode lets the guard read through that lock, so a refused call stays
    refused, and the write of a stopped call's row meets the lock as `_stopped_while_busy` says."""
    with ExitStack() as stack:
        try:
            connection = stack.enter_context(open_database(TIMEOUT_SECONDS))
        except DatabaseOperationalError as error:
            if not is_busy(error):
                raise
            connection = stack.enter_context(open_unmigrated_database(TIMEOUT_SECONDS))
        yield connection


@dataclass(frozen=True)
class _LeaseWrites:
    """The writer of a call that runs, the held branches whose leases may move to the writer, and the
    open work items of the written branches that no lease holds."""

    session_id: str
    movable: list[HeldBranch]
    free: list[WorkItem]


def _free_work_items(connection: Connection, project_id: int, leases: dict[str, BranchLease | None]) -> list[WorkItem]:
    """The open work item of each written branch without an open lease, such as the branch of a worker
    whose lease ended and whose session the human resumed. A branch without an open work item is no
    work of YesMerge's, and gets no lease."""
    return [
        item
        for branch, lease in leases.items()
        if lease is None and (item := find_open_work_item(connection, project_id, branch)) is not None
    ]


def _with_lease_changes(connection: Connection, writes: _LeaseWrites, verdict: Verdict) -> tuple[Verdict, str]:
    """Move the held leases of a call that runs, or else open a lease of a free work item for the
    writer, and return the verdict that the log keeps with the note. A plain allow becomes an allow
    of the lease rule, so the log records the change."""
    # Only a call that met a lease or a free work item changes one.
    from yesmerge.hooks.guard_lease import moved_leases, opened_lease

    notes = [
        moved_leases(connection, writes.movable, writes.session_id),
        opened_lease(connection, writes.free, writes.session_id),
    ]
    note = " ".join(note for note in notes if note)
    if not note or verdict.rule:
        return verdict, note
    return Verdict(decision="allow", rule=LEASE_HELD_RULE, reason=note), note


def _held_branches(leases: list[BranchLease], config: ProjectConfig) -> list[HeldBranch]:
    """Each lease with the state of its holder. Only a write into a branch that another session
    holds reads the session list."""
    if not leases:
        return []
    from yesmerge.hooks.guard_lease import held_branches

    return held_branches(leases, config.runner.job_command_markers, TIMEOUT_SECONDS)


def _confirmed_or_warned(  # noqa: PLR0913
    connection: Connection, project_id: int, call: ToolCall, warning: Verdict
) -> tuple[Verdict, str]:
    """The allow of the session's confirmed warning of the same call, which this call uses up, or the
    warning with the code of its row."""
    # Only a warning in blocking mode reads the confirmations of warnings.
    from yesmerge.store.guard_confirmations import use_confirmation

    same = CallKey(session_id=call.session_id, fingerprint=call.fingerprint())
    with _stopped_while_busy(warning):
        used = use_confirmation(connection, same, datetime.now(UTC))
    if used is None:
        return warning, _new_code(connection, project_id, call, warning)
    return Verdict(decision="allow", rule=warning.rule, reason=f"confirmed {used.code}: {used.reason}"), ""


def _new_code(connection: Connection, project_id: int, call: ToolCall, verdict: Verdict) -> str:  # noqa: PLR0913
    """The code of the row of this warning of the call."""
    from yesmerge.store.guard_confirmations import warning_row  # only a warned call writes a row

    warning = NewWarning(
        project_id=project_id,
        session_id=call.session_id,
        rules=RULES_SEPARATOR.join(verdict.warned_rules()),
        fingerprint=call.fingerprint(),
        excerpt=call.excerpt(),
        warned_at=datetime.now(UTC),
    )
    with _stopped_while_busy(verdict):
        return warning_row(connection, warning).code


@contextmanager
def _stopped_while_busy(verdict: Verdict) -> Generator[None]:
    """Keep the call stopped by `verdict` when the write of the stop's row waits past the timeout
    for another writer's lock, such as the runner's. Every other failure allows the call."""
    try:
        yield
    except DatabaseOperationalError as error:
        if not is_busy(error):
            raise
        raise _UnwrittenRowError(verdict, error) from error


def _project_of(connection: Connection, folder: Path) -> tuple[Project, ProjectConfig] | None:
    """The registered project whose primary checkout or worktrees folder holds `folder`, with its
    `yesmerge.toml`, or None."""
    for project in list_projects(connection):
        config = load_project_config(project.primary_checkout)
        if _inside(folder.resolve(), _project_folders(project, config)):
            return project, config
    return None


def _project_folders(project: Project, config: ProjectConfig) -> tuple[Path, Path]:
    checkout = project.primary_checkout
    return checkout.resolve(), config.project.worktrees_folder(checkout).resolve()


def _inside(path: Path, folders: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(folder) for folder in folders)


def _branch_of(path: Path, checkout: _Checkout) -> str | None:
    """The branch of the checkout that holds `path`, which a write may be about to create. A path in
    the call's own checkout takes the branch that git already named for the rules. A repository that
    git cannot read has no branch."""
    top = git.nearest_top_folder(next(parent for parent in (path, *path.parents) if parent.is_dir()))
    if top is None:
        return None
    if top.resolve() == checkout.top_folder().resolve():
        return checkout.branch()
    head = git.top_folder_and_branch(top, TIMEOUT_SECONDS)
    return None if head is None else head[1]


def _answer(judgement: Judgement) -> int:
    """Print the text that Claude Code shows for a refused call, and return the exit status, 2 for a
    refusal. An allowed call prints its note as the context that Claude Code shows the session, and
    prints nothing on standard output without one. A failed guard prints its error as that context,
    since Claude Code shows a session no standard error of an exit 0, and on standard error for a
    session that probes the guard by hand."""
    if not judgement.line.refused:
        note = judgement.note
        if judgement.verdict.rule == GUARD_ERROR_RULE:
            note = _failure_text(judgement.verdict.reason)
            print(note, file=sys.stderr)
        if note:
            context = {"hookEventName": "PreToolUse", "additionalContext": note}
            print(json.dumps({"hookSpecificOutput": context}))
        return 0
    print("\n".join(_refusal_text(judgement)), file=sys.stderr)
    return 2


def _error_summary(reason: str) -> str:
    """The lines of a failure's error on one line: the error, and each field of an unreadable input
    with what is wrong with the field, without the input and the help links that pydantic adds."""
    lines = (_PYDANTIC_INPUT.sub("", line.strip()) for line in reason.splitlines())
    return "; ".join(line for line in lines if line and not line.startswith(_PYDANTIC_LINK))


def _failure_text(reason: str) -> str:
    """The line that tells the session that the guard failed, since the exit status 0 of the failure
    reads as an allow."""
    return (
        f"GUARD FAILED ({GUARD_ERROR_RULE}), so the call was allowed: {reason.rstrip('.')}. "
        "To see the verdict on the same input, run yesmerge hook guard --dry-run."
    )


def _unwritten_text(error: str) -> str:
    """The line that tells the session to repeat a stopped call whose row the guard could not write."""
    return f"The guard could not write the code ({error}); repeat the call."


def _refusal_text(judgement: Judgement) -> list[str]:
    """The lines of a refused call: the fact, what goes wrong and the usual route. A warning ends with
    the confirm command, `CONFIRM_RULE` and, for a production rule, `PRODUCTION_STEPS`. A refusal ends
    with the human's route."""
    verdict, code = judgement.verdict, judgement.code
    label = "WARNING" if verdict.decision == "warn" else "REFUSED"
    lines = [f"{label} ({verdict.rule}): {verdict.reason}"]
    lines += [f"  {verdict.consequence}"] if verdict.consequence else []
    lines += [f"  Usual route: {verdict.route}"] if verdict.route else []
    if judgement.unwritten_error:
        lines.append(f"  {_unwritten_text(judgement.unwritten_error)}")
    elif verdict.decision == "refuse":
        lines.append(f"  {HUMAN_ROUTE}")
    elif code:
        lines.append(
            f'  If the call is intended: yesmerge confirm {code} --reason "<why it is needed and safe>", '
            "then repeat the call unchanged."
        )
        lines.append(f"  {CONFIRM_RULE}")
        production = not PRODUCTION_RULES.isdisjoint(verdict.warned_rules())
        lines += [f"  {step}" for step in PRODUCTION_STEPS] if production else []
    return lines
