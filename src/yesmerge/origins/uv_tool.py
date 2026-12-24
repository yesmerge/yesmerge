"""The uv origin: the install of the program `yesmerge` as a tool of uv, which the deploy of
`scripts/release.py` and `yesmerge upgrade` share. The deploy installs a release tag from git, and
`upgrade` installs a release from the package index.

`install_checked` installs one release while the caller holds `MOVE_LOCK` of `yesmerge.cli.service`.
It writes the install marker of `yesmerge.entry`, pauses the scheduled jobs, and installs the release with each add-on of the
receipt. It then installs the standards of the release with `yesmerge standards install`, and runs the
probes of the new program. A failed setup or probe, and a uv call of the install that passed its time
limit, reinstall the release that was installed before, with its standards and with the commits of the
add-ons that were installed before. When `PRAGMA
user_version` of the database moved during the install, a command of the new release migrated the
database, and the release installed before refuses a newer database. The install then keeps the new
release. `install_checked` returns an `InstallResult`, whose `InstallOutcome` names what the install
left on the machine. It raises only when the install could not reach such an outcome, such as after a
failed roll back.

uv records the add-ons of the tool, each with its repository and its ref, in the receipt of the tool.
Each install reads them there. An add-on whose ref is a branch comes at the newest commit of the
branch. uv fetches and builds every package before it removes one, so a package that uv cannot fetch
or build fails the install and leaves the installed tool as it was. uv fetches with the git sign-in of
the machine's user, also when a worker runs the deploy.

Native Windows lets no process replace the file of a running program. There a uv call can fail after
it removed part of the tool. An install whose uv call failed therefore checks that the tool still
answers with the release before. When it does not, the install removes the partial tool and installs
the release before again, as *Install a release* of `docs/manual.md` says."""

import json
import os
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qsl, urlsplit

import psutil
from pydantic import BaseModel

from yesmerge.config.github_apps import without_app
from yesmerge.entry import install_marker
from yesmerge.models import YesMergeError
from yesmerge.models.deliveries import Probe
from yesmerge.models.scheduled_jobs import WaitPassedError, wait_until
from yesmerge.names import TOOL_NAME
from yesmerge.origins.command import CommandTimedOutError
from yesmerge.platform import current_platform, tool_command, uv_tool_folder
from yesmerge.store.connection import open_read_only
from yesmerge.store.migrate import schema_version

TOOL = tool_command(current_platform())
#: The folder of the installed tool's virtual environment.
TOOL_FOLDER = uv_tool_folder(current_platform())
#: The file in which uv records the requirements of the tool: the core, and each package of `--with`.
RECEIPT = TOOL_FOLDER / "uv-receipt.toml"
#: The start of each install of the tool. `--no-sources` keeps an add-on from naming another release
#: of the core in `[tool.uv.sources]`.
TOOL_INSTALL = ("uv", "tool", "install", "--force", "--no-sources")
#: The keys by which the receipt names a source of a requirement other than a package index.
_SOURCE_KEYS = frozenset({"git", "path", "directory", "editable", "url"})
STANDARDS_INSTALL = (str(TOOL), "standards", "install")
#: The commands that set up the machine for the release just installed: its standards.
SETUPS = (STANDARDS_INSTALL,)
#: The hook input of a harmless command, which a working guard allows.
HARMLESS_CALL = {"tool_name": "Bash", "tool_input": {"command": "true"}, "session_id": "release-check"}
#: The exit code of a shell for a command whose program it cannot find.
PROGRAM_MISSING = 127
#: The time limit of each command, the 300 s of `claude.install_plugin`. A hung `uv tool install`
#: would otherwise keep the jobs paused and `MOVE_LOCK` held, and outlive the install marker.
COMMAND_TIMEOUT_SECONDS = 300.0
#: The exit code of `timeout` for a command that passed its time limit.
TIMED_OUT = 124
#: The seconds in a row without a process of the tool after which `wait_for_quiet_tool` lets uv run.
QUIET_SECONDS = 5.0
#: The start of a command that runs a whole program, such as the deploy of the merge commit that
#: `scripts/release.py` runs as `uv run python <the script> deploy`. The timeout of the deploy step in
#: `[deliver]` of `yesmerge.toml` bounds such a command, in place of `COMMAND_TIMEOUT_SECONDS`.
_PROGRAM_RUN = ("uv", "run")


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str
    stderr: str = ""


Run = Callable[[Sequence[str], str | None], Result]


class CommandFailedError(YesMergeError):
    """A command that `required` runs exited with an error, such as `uv tool install` without a
    network."""


class InstallOutcome(StrEnum):
    """What an install left on the machine."""

    #: The release of the request, which passed its setups and its probes.
    INSTALLED = "installed"
    #: The tool as it was: a wait before the uv call passed, such as the pause of a job.
    WAITED = "waited"
    #: The release before, or no release when none answered before: the uv call failed, and the tool
    #: still answers with the release before, or no release answered before the install.
    UNCHANGED = "unchanged"
    #: The release before: the uv call failed after it removed part of the tool, and the install
    #: removed the partial tool and installed the release before again.
    REPAIRED = "repaired"
    #: The release before: the new release failed a setup or a probe, or its uv call passed its time
    #: limit, and the install rolled back.
    ROLLED_BACK = "rolled back"
    #: What the failed install left, without a roll back, after a failure as for `ROLLED_BACK`: the
    #: database left the schema of the release before, or no release answered before.
    KEPT = "kept"


@dataclass(frozen=True)
class InstallResult:
    """The outcome of an install, and its detail for the human: what failed, and what the install did
    after it. The detail of `INSTALLED` names the release and its add-ons."""

    outcome: InstallOutcome
    detail: str


class ToolSource(NamedTuple):
    """Where an install takes a release from: the options of `uv tool install` for the source, and the
    requirement of a release tag, such as `git+<repository>@v0.1220.1` or `yesmerge==0.1220.1`."""

    options: tuple[str, ...]
    requirement: Callable[[str], str]


def no_wait() -> None:
    """The wait before a uv call where a running program does not block the call, such as on POSIX."""


class InstallRequest(NamedTuple):
    """One install: the release tag, or None for the installed release again, its source, the pause
    of the scheduled jobs, and the wait before the install's uv call and before the repair of a partial
    tool, such as `wait_for_quiet_tool`. The roll back after a failed probe takes no such wait."""

    tag: str | None
    source: ToolSource
    paused: Callable[[], AbstractContextManager[None]]
    quiet: Callable[[], None] = no_wait


def run_command(command: Sequence[str], stdin: str | None = None) -> Result:
    """The exit code and the output of the command. A program that `PATH` lacks exits with
    `PROGRAM_MISSING`, and a command other than a `uv run` that passes `COMMAND_TIMEOUT_SECONDS` ends
    with `TIMED_OUT`, so that `required` names it. An install runs without the GitHub App of a worker,
    because the App of this repository's owner cannot read a private repository of another owner, which
    can hold an add-on. Every other command, such as the push of a tag, keeps the environment."""
    is_install = tuple(command[: len(TOOL_INSTALL)]) == TOOL_INSTALL
    environment = without_app(os.environ) if is_install else None
    timeout = None if tuple(command[: len(_PROGRAM_RUN)]) == _PROGRAM_RUN else COMMAND_TIMEOUT_SECONDS
    try:
        done = subprocess.run(
            command,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            env=environment,
            timeout=timeout,
        )
    except FileNotFoundError:
        return Result(PROGRAM_MISSING, "", f"the program {command[0]} is not on PATH")
    except subprocess.TimeoutExpired:
        return Result(TIMED_OUT, "", f"the command passed its time limit of {COMMAND_TIMEOUT_SECONDS:g} s")
    return Result(done.returncode, done.stdout, done.stderr)


def required(run: Run, command: Sequence[str]) -> str:
    """The output of the command, which raises `CommandFailedError` when it exits with an error, and
    `CommandTimedOutError` when it passed its time limit: a killed uv call may leave the tool's files
    half rewritten."""
    result = run(command, None)
    if result.returncode != 0:
        failure = CommandTimedOutError if result.returncode == TIMED_OUT else CommandFailedError
        raise failure(f"`{' '.join(command)}` exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def probes(run: Run, version: str, folder: Path) -> list[Probe]:
    """Whether the installed tool is `version`, and whether its guard allows a harmless command."""
    installed = run([str(TOOL), "version"], None)
    version_probe = Probe(
        name="version",
        passed=installed.returncode == 0 and installed.stdout.strip() == version,
        detail=f"installed {installed.stdout.strip() or installed.stderr.strip()}, expected {version}",
    )
    call = json.dumps(HARMLESS_CALL | {"cwd": str(folder)})
    verdict = run([str(TOOL), "hook", "guard", "--dry-run"], call)
    try:
        decision = json.loads(verdict.stdout)["decision"]
    except json.JSONDecodeError, KeyError, TypeError:
        decision = None
    guard_probe = Probe(
        name="guard",
        passed=verdict.returncode == 0 and decision == "allow",
        detail=f"the guard's dry run of `true` exited {verdict.returncode} with decision {decision} "
        f"and wrote to stderr: {verdict.stderr.strip() or 'nothing'}",
    )
    return [version_probe, guard_probe]


def installed_tag(run: Run) -> str:
    """The tag of the installed release, empty when no tool answers."""
    version = run([str(TOOL), "version"], None).stdout.strip()
    return f"v{version}" if version else ""


def from_package_index() -> bool:
    """Whether uv installed the core of the tool from a package index, such as PyPI: the receipt names
    no source for the core, such as `git` or `path`. False on a machine without the receipt, such as
    one that runs the program from a checkout. `installed_from_index` of `yesmerge.store.connection`
    answers for the running distribution, which pip can also install from PyPI. An upgrade needs the
    receipt, because only uv's tool takes `uv tool install`."""
    try:
        receipt = RECEIPT.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    core = next((requirement for requirement in _requirements(receipt) if requirement.name == TOOL_NAME), None)
    if core is None:
        raise YesMergeError(f"{RECEIPT} names no requirement {TOOL_NAME}")
    return not (_SOURCE_KEYS & {*core.model_fields_set, *(core.model_extra or {})})


def install_checked(run: Run, folder: Path, request: InstallRequest) -> InstallResult:
    """Install the release of `request` with the add-ons of the installed tool, and run the setups and
    the probes, whose guard probe runs in `folder`. When one failed, roll back to what was installed
    before, unless the database schema moved during the install. When the uv call passed its time
    limit, roll back in the same way. Print the detail of the result, and return the result. The caller
    holds `MOVE_LOCK`."""
    with install_marked(), ExitStack() as paused:
        before = _installed_tool(run)
        release = request.tag or before.tag
        if not release:
            raise YesMergeError(f"`{TOOL} version` names no installed release; install one with `uv tool install`")
        try:
            paused.enter_context(request.paused())
            request.quiet()
        except WaitPassedError as error:
            return _printed(InstallResult(InstallOutcome.WAITED, f"installed nothing: {error}"))
        try:
            _install(run, _install_command(request.source, release, before.addons))
        except CommandTimedOutError as error:
            # uv may have rewritten part of the tool, and a passed probe cannot show that the rest of
            # the tool works, so the install rolls back without the setups and the probes.
            return _printed(_after(error, partial(_roll_back_unless_migrated, run, before, request.source)))
        except CommandFailedError as error:
            return _printed(_after(error, partial(_repaired, run, before, request)))
        setups = {command: run(command, None) for command in SETUPS}
        failed = _failures(setups, probes(run, release.removeprefix("v"), folder))
        if failed:
            return _printed(_after("; ".join(failed), partial(_roll_back_unless_migrated, run, before, request.source)))
    return _printed(InstallResult(InstallOutcome.INSTALLED, f"installed {release} with {len(before.addons)} add-ons"))


def _printed(result: InstallResult) -> InstallResult:
    """Print the detail of `result`, on stdout for `INSTALLED` and on stderr otherwise, and return it."""
    print(result.detail, file=sys.stdout if result.outcome is InstallOutcome.INSTALLED else sys.stderr)
    return result


def _after(failure: object, action: Callable[[], InstallResult]) -> InstallResult:
    """Run `action`, which `failure` started, and return its result, whose detail names `failure` first.
    When `action` raises, raise `YesMergeError` with `failure` in front of its message, so that the
    cause of a failed roll back or repair stays in the message."""
    try:
        result = action()
    except YesMergeError as error:
        raise YesMergeError(f"{failure}; {error}") from error
    return InstallResult(result.outcome, f"{failure}; {result.detail}")


def _repaired(run: Run, before: _InstalledTool, request: InstallRequest) -> InstallResult:
    """After a failed uv call, install the release `before` again when the tool no longer answers with
    it. The result is `REPAIRED` then, and `UNCHANGED` when the tool is whole, or when no release was
    installed before. A failed repair raises `CommandFailedError`, also a wait before it that passes,
    because the partial tool then stays. The version check, the wait and the uninstall can each take 300
    seconds while the tool may be partial. So the repair writes the install marker again before each of
    them."""
    if not before.tag:
        return InstallResult(InstallOutcome.UNCHANGED, "repaired nothing: no release answered before the install")
    install_marker().touch()
    if installed_tag(run) == before.tag:
        return InstallResult(InstallOutcome.UNCHANGED, f"the tool still answers with {before.tag}")
    install_marker().touch()
    try:
        request.quiet()
    except WaitPassedError as error:
        raise CommandFailedError(
            f"the failed call left part of the tool, and the wait before its repair passed: {error}"
        ) from error
    install_marker().touch()
    required(run, ("uv", "tool", "uninstall", TOOL_NAME))
    _install(run, _install_command(request.source, before.tag, before.addons))
    return InstallResult(
        InstallOutcome.REPAIRED,
        f"the failed call left part of the tool, so the install removed it and installed {before.tag} again",
    )


def wait_for_quiet_tool(wait_seconds: float) -> None:
    """Wait until no process runs a program of the tool's folder for `QUIET_SECONDS` in a row, for at
    most `wait_seconds`, and raise `WaitPassedError` after that. A process of the tool, such as the
    guard of a session, holds its files, which a uv call on native Windows then cannot replace."""
    quiet_since = time.monotonic()

    def quiet() -> bool:
        nonlocal quiet_since
        if _tool_processes_run():
            quiet_since = time.monotonic()
            return False
        return time.monotonic() - quiet_since >= QUIET_SECONDS

    wait_until(quiet, wait_seconds, f"{QUIET_SECONDS:g} seconds in a row without a process of {TOOL_FOLDER}")


def _tool_processes_run() -> bool:
    """Whether a process runs a program of the tool's folder. A process whose program this user may not
    read gets the empty path, and runs no program of this user's tool."""
    return any(
        Path(process.info["exe"]).is_relative_to(TOOL_FOLDER) for process in psutil.process_iter(["exe"], ad_value="")
    )


class _InstalledTool(NamedTuple):
    """What the machine held before an install. `tag` is the tag of the installed release, empty when no
    tool answers. `addons` are the add-ons as the receipt names them, such as by a branch, and
    `addon_commits` the same add-ons at their installed commits. `receipt` is the receipt's text, and
    `schema` the database schema."""

    tag: str
    addons: list[str]
    addon_commits: list[str]
    receipt: str
    schema: int


def _installed_tool(run: Run) -> _InstalledTool:
    tag = installed_tag(run)
    receipt = RECEIPT.read_text(encoding="utf-8") if TOOL_FOLDER.exists() else ""
    addons = _addons(receipt)
    return _InstalledTool(
        tag=tag,
        addons=[addon.requirement() for addon in addons],
        # Only a roll back reads the commits, and a tool that does not answer gets no roll back.
        addon_commits=_installed_commits(run, addons) if tag else [],
        receipt=receipt,
        schema=_schema_version(),
    )


class _ReceiptRequirement(BaseModel, extra="allow"):
    """One requirement of the receipt. uv writes the ref and the subdirectory of a git requirement into
    the query of its URL."""

    name: str
    git: str = ""

    def requirement(self) -> str:
        """The requirement in the form that `--with` reads. Stop at a requirement with a part that this
        form would lose, such as a version of a package index."""
        url = urlsplit(self.git)
        options = dict(parse_qsl(url.query))
        ref = options.pop("rev", "")
        subdirectory = options.pop("subdirectory", "")
        if not self.git or options or self.model_extra:
            raise YesMergeError(
                f"{RECEIPT} names the add-on {self.name} in a form that an install cannot install again: "
                f"{self.model_dump_json()}; install the add-on from a git URL with a ref"
            )
        repository = url._replace(query="").geturl()
        return (
            f"git+{repository}" + (f"@{ref}" if ref else "") + (f"#subdirectory={subdirectory}" if subdirectory else "")
        )


class _ReceiptTool(BaseModel):
    requirements: list[_ReceiptRequirement]


class _Receipt(BaseModel):
    """The part of `RECEIPT` that the install reads."""

    tool: _ReceiptTool


def _requirements(receipt: str) -> list[_ReceiptRequirement]:
    return _Receipt.model_validate(tomllib.loads(receipt)).tool.requirements


def _addons(receipt: str) -> list[_ReceiptRequirement]:
    """Each requirement of the receipt other than the core. A machine without the tool has an empty
    receipt, and no add-on."""
    if not receipt:
        return []
    return [requirement for requirement in _requirements(receipt) if requirement.name != TOOL_NAME]


def _installed_commits(run: Run, addons: Sequence[_ReceiptRequirement]) -> list[str]:
    """Each add-on at its installed commit, in the form that `--with` reads. `uv pip freeze` prints a
    package from git as `<name> @ git+<repository>@<commit>#subdirectory=<folder>`."""
    if not addons:
        return []
    frozen = required(run, ["uv", "pip", "freeze", "--python", str(TOOL_FOLDER)])
    sources = dict(line.split(" @ ", 1) for line in frozen.splitlines() if " @ " in line)
    missing = [addon.name for addon in addons if addon.name not in sources]
    if missing:
        raise YesMergeError(f"{RECEIPT} names add-ons that {TOOL_FOLDER} does not hold: {', '.join(missing)}")
    return [sources[addon.name] for addon in addons]


def _install(run: Run, command: Sequence[str]) -> None:
    """Run the install `command`. `uv tool install --force` rewrites the tool's files in place. A job
    that starts meanwhile fails on a missing module, and a guard that runs meanwhile fails to import,
    so the caller pauses the scheduled jobs and holds the install marker of `yesmerge.entry`. The pause
    can take minutes, so the install writes the marker again before uv runs, and the marker's life
    counts from there."""
    install_marker().touch()
    required(run, command)


def _install_command(source: ToolSource, tag: str, addons: Sequence[str]) -> list[str]:
    """The `uv tool install` of the release `tag` from `source` with `addons`."""
    with_addons = [option for addon in addons for option in ("--with", addon)]
    return [*TOOL_INSTALL, *source.options, *with_addons, source.requirement(tag)]


@contextmanager
def install_marked() -> Generator[None]:
    """Hold the install marker, so that the launcher of the plugin's hooks refuses each guard call
    meanwhile, and the guard logs a failure meanwhile as one of the install."""
    marker = install_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


def _failures(setups: Mapping[tuple[str, ...], Result], found: Sequence[Probe]) -> list[str]:
    """What failed of the release just installed: each command of `SETUPS`, and each probe."""
    failed = [
        f"`{TOOL_NAME} {' '.join(command[1:])}` exited {setup.returncode}: {setup.stderr.strip()}"
        for command, setup in setups.items()
        if setup.returncode != 0
    ]
    return failed + [probe.detail for probe in found if not probe.passed]


def _schema_version() -> int:
    """`PRAGMA user_version` of the database, read without migrating the database. A machine without a
    database file has schema 0, the schema of a new database."""
    try:
        with open_read_only() as connection:
            return schema_version(connection)
    except YesMergeError:
        # `open_read_only` raises YesMergeError only for a missing database file.
        return 0


def _roll_back_unless_migrated(run: Run, before: _InstalledTool, source: ToolSource) -> InstallResult:
    """Roll back to the tool `before`, and return `ROLLED_BACK`. Return `KEPT` without a roll back when
    no tool answered before, or when the database left the schema that the tool had. The release of
    `before` refuses a database newer than its own schema."""
    if not before.tag:
        return InstallResult(InstallOutcome.KEPT, "rolled back nothing: no release answered before the install")
    schema_after = _schema_version()
    if schema_after != before.schema:
        return InstallResult(
            InstallOutcome.KEPT,
            f"kept the new release: the database moved from schema {before.schema} to {schema_after}, "
            f"which {before.tag} refuses",
        )
    _roll_back(run, before, source)
    return InstallResult(InstallOutcome.ROLLED_BACK, f"rolled back to {before.tag}")


def _roll_back(run: Run, before: _InstalledTool, source: ToolSource) -> None:
    """Install the release installed before with the commits of its add-ons, because the newest commit of
    an add-on's branch can be the cause of the failure. Then write the receipt of before again, so that
    the next install follows the branch, not the commit. Run each command of `SETUPS` of that release
    when it has the command of the standards. So the hooks call the command of that release. The caller
    keeps the jobs paused and the marker in place."""
    _install(run, _install_command(source, before.tag, before.addon_commits))
    if before.addon_commits:
        RECEIPT.write_text(before.receipt, encoding="utf-8")
    if run([*STANDARDS_INSTALL, "--help"], None).returncode == 0:
        for command in SETUPS:
            required(run, command)
