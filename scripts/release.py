"""The `[deliver]` commands of this repository, run by `yesmerge deliver` in the primary checkout after
the merge.

`deploy` fetches the merge commit that `yesmerge deliver` names in `YESMERGE_MERGE_SHA`,
fast-forwards the checkout to it, and requires `HEAD` to be the merge commit. When the fast-forward
moved `HEAD`, `deploy` runs the `deploy` of the script that the merge commit holds, and exits with its
exit code. So each delivery runs the deploy steps of its own merge commit, not those of the commit
before it. When the deploy started at the merge commit, `deploy` chooses the tag in this order.

1. When release tags `vX.Y.Z` name `HEAD` already, `deploy` takes the tag of the highest version.
2. When `HEAD` reaches no release tag, `deploy` exits with an error.
3. When the package is unchanged since the newest tag that `HEAD` reaches, `deploy` installs nothing
   and exits 0 if the machine holds the release of that tag. Otherwise `deploy` takes that tag. An
   example is the delivery after the maintainer pushed the tag of a PyPI release by hand.
4. Otherwise `deploy` raises the middle number of the newest tag by one, sets the last number to 0,
   and tags `HEAD` with the result.

`deploy` pushes the tag, installs the tag as the machine's tool, with each add-on that the machine's
tool holds, while the runner's launchd job is unloaded and the install marker of `yesmerge.entry`
stands, installs the standards of that release with `yesmerge standards install`, checks the
installed tool against the tag's version, restarts the dashboard, runs the plugin step, and starts a
pass of the runner's job. The plugin step adds or updates the marketplace of this repository, and installs or
updates the Claude Code plugin `yesmerge@yesmerge` in the primary checkout of each registered
project whose committed `.claude/settings.json` enables it. A deploy that installs no new package
still runs the plugin step. A failed plugin step stops the deploy and keeps the new package, which
passed its probes. A failed install of the standards or a failed check reinstalls the release that
was installed before, with its standards and with the commits of the add-ons that were installed
before, and exits 1. When `PRAGMA user_version` of the database
moved during the install, a command of the new release migrated the database, and the release
installed before refuses a newer database. `deploy` then keeps the new release, prints the failure
and exits 1, so that `yesmerge deliver` stops for the human.

uv records the add-ons of the tool, each with its repository and its ref, in the receipt of the tool.
Each install reads them there, so this repository names no add-on. An add-on whose ref is a branch
comes at the newest commit of the branch. uv fetches and builds every package before it removes one,
so an add-on that uv cannot fetch or build fails the install and leaves the installed tool as it was.
uv fetches with the git sign-in of the machine's user, also when a worker runs the deploy.

`reinstall` installs the installed release again with its add-ons, such as after a merge in the
repository of an add-on. It checks the tool and rolls back as `deploy` does, then restarts the
dashboard and starts a pass of the runner's job. It needs no merge commit.

`verify` prints the probes of the installed tool in the form `yesmerge deliver` reads, against the
version of the newest tag that `HEAD` reaches."""

import json
import os
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel

from yesmerge.cli import service
from yesmerge.cli.plugin_check import committed_settings_enable
from yesmerge.cli.service import DASHBOARD_LABEL, RUNNER_LABEL, move_locked
from yesmerge.config import load_machine_config
from yesmerge.config.github_apps import without_app
from yesmerge.domain.guard.state import TOOL_COMMAND, uv_tool_folder
from yesmerge.entry import install_marker
from yesmerge.models import YesMergeError
from yesmerge.models.deliveries import MERGE_SHA_VARIABLE, Probe
from yesmerge.names import MARKETPLACE, PLUGIN_ID, TOOL_NAME
from yesmerge.origins.launchd import gui_domain
from yesmerge.platform import current_platform
from yesmerge.store.connection import open_read_only
from yesmerge.store.migrate import schema_version
from yesmerge.store.projects import list_projects

REPOSITORY = "https://github.com/yesmerge/yesmerge"
TOOL = TOOL_COMMAND
#: The folder of the installed tool's virtual environment.
TOOL_FOLDER = uv_tool_folder(current_platform())
#: The file in which uv records the requirements of the tool: the core, and each package of `--with`.
RECEIPT = TOOL_FOLDER / "uv-receipt.toml"
#: The line of `launchctl print` that a job shows while its process runs.
RUNNER_PASS_RUNNING = "state = running"
#: The start of the line of `launchctl print` that names the job's property list file.
PROPERTY_LIST_PREFIX = "path = "
#: The exit code of `launchctl print` for a job that launchd does not hold.
NO_SUCH_JOB = 113
#: How long an install waits for a running runner pass to end before the deploy stops.
RUNNER_PASS_WAIT_SECONDS = 300.0
#: How long an install waits for launchd to drop a job after `launchctl bootout`.
JOB_UNLOAD_WAIT_SECONDS = 10.0
RUNNER_POLL_SECONDS = 1.0
#: The paths whose files the installed tool is built from. A change there needs a new version. The
#: package's `skills` folder and its `message_display_hook.sh` are links into `plugin/`. The release PR
#: writes `plugin/program-version`, which the tool does not hold, so a change of that file needs no tag.
PACKAGE = ("src/", "pyproject.toml", "plugin/", ":(exclude)plugin/program-version")
#: The `git tag` options that list the release tags `vX.Y.Z`, the highest version first.
RELEASE_TAGS = ("--list", "v[0-9]*", "--sort=-v:refname")
#: The fetch of the tags of `origin`, which also takes the commit that follows it on the command line.
#: Other fetches run at the same time, in the checkout and in its worktrees. So the fetch leaves
#: `FETCH_HEAD`, which `git pull` merges, and the branch refs, which the other fetches lock, as they are.
FETCH = ("git", "fetch", "--no-write-fetch-head", "--tags", "--force", "origin")
STANDARDS_INSTALL = (str(TOOL), "standards", "install")
#: The commands that set up the machine for the release just installed: its standards.
SETUPS = (STANDARDS_INSTALL,)
#: The hook input of a harmless command, which a working guard allows.
HARMLESS_CALL = {"tool_name": "Bash", "tool_input": {"command": "true"}, "session_id": "release-check"}
#: The `pyproject.toml` of the checkout that holds this script, the checkout that `yesmerge deliver`
#: deploys from.
PYPROJECT = Path(__file__).parents[1] / "pyproject.toml"
#: The `deploy` of this script file in the checkout, run again after the fast-forward, so that the
#: script of the merge commit and the packages of its `uv.lock` run the deploy steps.
DEPLOY_OF_HEAD = ("uv", "run", "python", str(Path(__file__).resolve()), "deploy")
#: The window of new package uploads that uv ignores, from `[tool.uv]` of `PYPROJECT`.
EXCLUDE_NEWER: str = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["uv"]["exclude-newer"]
#: `uv tool install` ignores `[tool.uv]` of the checkout, so the install passes the window itself.
#: `--no-sources` keeps an add-on from naming another release of the core in `[tool.uv.sources]`.
TOOL_INSTALL = ("uv", "tool", "install", "--force", "--no-sources", "--exclude-newer", EXCLUDE_NEWER)
#: The exit code of a shell for a command whose program it cannot find.
PROGRAM_MISSING = 127
#: The command of Claude Code that installs and updates its plugins and marketplaces.
CLAUDE_PLUGIN = ("claude", "plugin")


@dataclass(frozen=True)
class Result:
    returncode: int
    stdout: str
    stderr: str = ""


Run = Callable[[Sequence[str], str | None], Result]


def run_command(command: Sequence[str], stdin: str | None = None) -> Result:
    """The exit code and the output of the command. A program that `PATH` lacks exits with
    `PROGRAM_MISSING`, so that `_required` names it. An install runs without the GitHub App of a worker,
    because the App of this repository's owner cannot read a private repository of another owner, which
    can hold an add-on. Every other command, such as the push of the tag, keeps the environment."""
    is_install = tuple(command[: len(TOOL_INSTALL)]) == TOOL_INSTALL
    environment = without_app(os.environ) if is_install else None
    try:
        done = subprocess.run(command, input=stdin, capture_output=True, text=True, check=False, env=environment)
    except FileNotFoundError:
        return Result(PROGRAM_MISSING, "", f"the program {command[0]} is not on PATH")
    return Result(done.returncode, done.stdout, done.stderr)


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


def deploy(run: Run, folder: Path, merge_sha: str) -> int:
    """Install the release of the merge commit `merge_sha`, as `_install_checked` says. The install marker
    stands from the fetch of the merge commit until the install ends, since the release installed
    before may refuse the fast-forwarded `yesmerge.toml`."""
    with install_marked():
        if _fast_forward(run, merge_sha):
            return _deploy_of_the_merge_commit(run)
        tag = _tag_of_head(run, folder) or _tag_to_install(run, folder, merge_sha)
        if tag is not None:
            # Also pushes a tag that an earlier run made and failed to push. Pushing a tag that origin has
            # is a no-op.
            _required(run, ["git", "push", "origin", tag])
            if not _install_checked(run, folder, tag):
                return 1
    if tag is None:
        _plugin_step(run)
        return 0
    _restart_dashboard(run)
    _plugin_step(run)
    _start_runner_pass(run)
    return 0


def reinstall(run: Run, folder: Path) -> int:
    """Install the installed release again with its add-ons, as `_install_checked` says."""
    if not _install_checked(run, folder, None):
        return 1
    _restart_dashboard(run)
    _start_runner_pass(run)
    return 0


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


def _install_checked(run: Run, folder: Path, tag: str | None) -> bool:
    """Install the release `tag` with the add-ons of the installed tool, or the installed release again
    when `tag` is None, and return whether the setups and the probes passed. When one failed, roll back
    to what was installed before, unless the database schema moved during the install. The whole change
    holds `service.MOVE_LOCK`, so that no `service install` loads the runner's job during an install,
    and so that a `deploy` and a `reinstall` at the same time do not undo each other's release."""
    with move_locked(service.MOVE_LOCK, RUNNER_PASS_WAIT_SECONDS):
        with install_marked():
            before = _installed_tool(run)
            release = tag or before.tag
            if not release:
                raise SystemExit(f"`{TOOL} version` names no installed release; install one with `uv tool install`")
            _install(run, release, before.addons)
        setups = {command: run(command, None) for command in SETUPS}
        failed = _failures(setups, probes(run, release.removeprefix("v"), folder))
        if failed:
            print("; ".join(failed), file=sys.stderr)
            if before.tag:
                _roll_back_unless_migrated(run, before)
            return False
    print(f"installed {release} with {len(before.addons)} add-ons")
    return True


def _installed_tag(run: Run) -> str:
    """The tag of the installed release, empty when no tool answers."""
    version = run([str(TOOL), "version"], None).stdout.strip()
    return f"v{version}" if version else ""


def _installed_tool(run: Run) -> _InstalledTool:
    tag = _installed_tag(run)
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
            raise SystemExit(
                f"{RECEIPT} names the add-on {self.name} in a form that the release script cannot install again: "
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


def _addons(receipt: str) -> list[_ReceiptRequirement]:
    """Each requirement of the receipt other than the core. A machine without the tool has an empty
    receipt, and no add-on."""
    if not receipt:
        return []
    requirements = _Receipt.model_validate(tomllib.loads(receipt)).tool.requirements
    return [requirement for requirement in requirements if requirement.name != TOOL_NAME]


def _installed_commits(run: Run, addons: Sequence[_ReceiptRequirement]) -> list[str]:
    """Each add-on at its installed commit, in the form that `--with` reads. `uv pip freeze` prints a
    package from git as `<name> @ git+<repository>@<commit>#subdirectory=<folder>`."""
    if not addons:
        return []
    frozen = _required(run, ["uv", "pip", "freeze", "--python", str(TOOL_FOLDER)])
    sources = dict(line.split(" @ ", 1) for line in frozen.splitlines() if " @ " in line)
    missing = [addon.name for addon in addons if addon.name not in sources]
    if missing:
        raise SystemExit(f"{RECEIPT} names add-ons that {TOOL_FOLDER} does not hold: {', '.join(missing)}")
    return [sources[addon.name] for addon in addons]


def _restart_dashboard(run: Run) -> None:
    _required(run, ["launchctl", "kickstart", "-k", f"{gui_domain()}/{DASHBOARD_LABEL}"])
    print("restarted the dashboard")


def _plugin_step(run: Run) -> None:
    """Add the marketplace of the home repository and update it, then install the plugin and update it
    in the primary checkout of each registered project whose committed settings enable it. A second
    add and a second install leave what Claude Code holds as it is."""
    _required(run, [*CLAUDE_PLUGIN, "marketplace", "add", load_machine_config().supervisor.home_repository])
    _required(run, [*CLAUDE_PLUGIN, "marketplace", "update", MARKETPLACE])
    checkouts = _checkouts_that_enable_the_plugin()
    for checkout in checkouts:
        for action in ("install", "update"):
            _required(run, ["env", "-C", str(checkout), *CLAUDE_PLUGIN, action, PLUGIN_ID, "--scope", "project"])
    print(f"updated the marketplace {MARKETPLACE}, and the plugin in {len(checkouts)} projects that enable it")


def _checkouts_that_enable_the_plugin() -> list[Path]:
    """The primary checkout of each registered project whose committed `.claude/settings.json` enables
    the plugin, as `committed_settings_enable` reads it. A machine without a database registers no
    project. A checkout whose folder is gone, such as a moved one, enables nothing."""
    try:
        with open_read_only() as connection:
            projects = list_projects(connection)
    except YesMergeError:
        # `open_read_only` raises YesMergeError only for a missing database file.
        return []
    timeout = load_machine_config().call_timeout_seconds
    checkouts = [project.primary_checkout for project in projects]
    return [checkout for checkout in checkouts if checkout.is_dir() and committed_settings_enable(checkout, timeout)]


def _fast_forward(run: Run, merge_sha: str) -> bool:
    """Fast-forward the checkout to the merge commit `merge_sha`, and return whether `HEAD` moved."""
    _required(run, [*FETCH, merge_sha])
    before = _head(run)
    _required(run, ["git", "merge", "--ff-only", merge_sha])
    head = _head(run)
    if head != merge_sha:
        raise SystemExit(
            f"after the fast-forward, HEAD is {head[:8]}, not the merge commit {merge_sha[:8]}; the deploy tags "
            "and installs nothing"
        )
    return head != before


def _head(run: Run) -> str:
    return _required(run, ["git", "rev-parse", "HEAD"]).strip()


def _deploy_of_the_merge_commit(run: Run) -> int:
    """Run the `deploy` of the script that the fast-forward brought, and pass on its output and its exit
    code. The script that runs now is the one of the commit before the merge. The caller's install
    marker stands until the new deploy takes the marker over."""
    print("fast-forwarded to the merge commit; running the deploy of its release script", flush=True)
    deployed = run(DEPLOY_OF_HEAD, None)
    print(deployed.stdout, end="", flush=True)
    print(deployed.stderr, end="", file=sys.stderr)
    return deployed.returncode


def _start_runner_pass(run: Run) -> None:
    """Start a runner pass now, when launchd holds the runner's job. Each load of the job starts its
    `StartInterval` again, so deploys less than one interval apart would otherwise let no scheduled pass
    run, and the watchdog would find the heartbeat stale."""
    job = f"{gui_domain()}/{RUNNER_LABEL}"
    if _job_description(run, job) is None:
        return
    _required(run, ["launchctl", "kickstart", job])
    print(f"started a pass of {RUNNER_LABEL}")


def verify(run: Run, folder: Path) -> int:
    found = probes(run, _newest_tag(run, folder).removeprefix("v"), folder)
    print(json.dumps({"probes": [probe.model_dump() for probe in found]}))
    return 0


def _release_tags(run: Run, folder: Path, selector: str) -> list[str]:
    """The release tags that `git tag <selector> HEAD` lists, the highest version first."""
    return _required(run, ["git", "-C", str(folder), "tag", selector, "HEAD", *RELEASE_TAGS]).split()


def _tag_of_head(run: Run, folder: Path) -> str | None:
    """The release tag that names `HEAD`, the highest when several do, or None when none does."""
    return next(iter(_release_tags(run, folder, "--points-at")), None)


def _newest_tag(run: Run, folder: Path) -> str:
    """The release tag of the highest version that `HEAD` reaches."""
    tags = _release_tags(run, folder, "--merged")
    if not tags:
        raise SystemExit("HEAD reaches no release tag vX.Y.Z; push the tag of the last release first")
    return tags[0]


def _tag_to_install(run: Run, folder: Path, head: str) -> str | None:
    """The next tag of the newest tag, made on `head`. When the package is unchanged since the newest
    tag, the newest tag itself, or None when the machine holds its release already."""
    newest = _newest_tag(run, folder)
    if not _package_changes(run, folder, newest):
        installed = _installed_tag(run)
        if installed != newest:
            print(f"the package is unchanged since {newest}, and the machine holds {installed or 'no release'}")
            return newest
        tagged = _required(run, ["git", "-C", str(folder), "rev-parse", f"{newest}^{{commit}}"]).strip()
        print(f"the package is unchanged since {newest} at {tagged[:12]}; nothing to install")
        return None
    tag = next_tag(newest)
    _required(run, ["git", "-C", str(folder), "tag", tag, head])
    print(f"tagged {head[:12]} as {tag}")
    return tag


def next_tag(tag: str) -> str:
    """The tag after `tag`, with the middle number raised by one and the last number set to 0."""
    first, middle, _ = _version_key(tag.removeprefix("v"))
    return f"v{first}.{middle + 1}.0"


def _package_changes(run: Run, folder: Path, since: str) -> list[str]:
    """The files of the package that the commit `HEAD` of `folder` changes since the commit `since`.
    The diff reads two commits, so an uncommitted edit in `folder` changes no release."""
    names = _required(run, ["git", "-C", str(folder), "diff", "--name-only", since, "HEAD", "--", *PACKAGE])
    return names.split()


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _install(run: Run, tag: str, addons: Sequence[str]) -> None:
    """Install the release `tag` with `addons` while the runner's job is unloaded. `uv tool install
    --force` rewrites the tool's files in place. A runner pass that starts meanwhile fails on a missing
    module, and a guard that runs meanwhile fails to import, so the caller holds the install marker of
    `yesmerge.entry`."""
    with_addons = [option for addon in addons for option in ("--with", addon)]
    with _runner_unloaded(run):
        _required(run, [*TOOL_INSTALL, *with_addons, f"git+{REPOSITORY}@{tag}"])


@contextmanager
def install_marked() -> Generator[None]:
    """Hold the install marker, so that the guard logs a failure meanwhile as one of the install."""
    marker = install_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


def _runner_unloaded(run: Run) -> AbstractContextManager[None]:
    """Unload the runner's job, after its running pass ends, and load the job again on exit."""
    return job_unloaded(run, RUNNER_LABEL, no_running_process)


def no_running_process(description: str | None) -> bool:
    """Whether `launchctl print` shows no running process of a job, or no job."""
    return description is None or RUNNER_PASS_RUNNING not in description


@contextmanager
def job_unloaded(run: Run, label: str, ready: Callable[[str | None], bool]) -> Generator[None]:
    """Unload the job `label` once `ready` holds of what `launchctl print` says of it, and load the job
    again on exit. A machine where launchd holds no such job unloads nothing. A job that is not ready
    within `RUNNER_PASS_WAIT_SECONDS` stops the caller."""
    job = f"{gui_domain()}/{label}"
    description = _await_job(run, job, ready, RUNNER_PASS_WAIT_SECONDS)
    if description is None:
        yield
        return
    property_list = _property_list_path(description, job)
    _required(run, ["launchctl", "bootout", job])
    try:
        _await_job(run, job, lambda found: found is None, JOB_UNLOAD_WAIT_SECONDS)
        yield
    finally:
        _required(run, ["launchctl", "bootstrap", gui_domain(), property_list])


def _await_job(  # noqa: PLR0913 -- one object of the condition and its wait would serve only this function
    run: Run, job: str, settled: Callable[[str | None], bool], wait_seconds: float
) -> str | None:
    """What `launchctl print` says of the job once `settled` holds of it, polled for at most
    `wait_seconds`."""
    deadline = time.monotonic() + wait_seconds
    description = _job_description(run, job)
    while not settled(description):
        if time.monotonic() >= deadline:
            raise SystemExit(f"`launchctl print {job}` still says, after {wait_seconds:g} seconds:\n{description}")
        time.sleep(RUNNER_POLL_SECONDS)
        description = _job_description(run, job)
    return description


def _job_description(run: Run, job: str) -> str | None:
    """What `launchctl print` says of the job, or None when launchd holds no such job."""
    printed = run(["launchctl", "print", job], None)
    if printed.returncode == NO_SUCH_JOB:
        return None
    if printed.returncode != 0:
        raise SystemExit(f"`launchctl print {job}` exited {printed.returncode}: {printed.stderr.strip()}")
    return printed.stdout


def _property_list_path(description: str, job: str) -> str:
    """The property list file that `launchctl print` names for the job."""
    for line in description.splitlines():
        if line.strip().startswith(PROPERTY_LIST_PREFIX):
            return line.strip().removeprefix(PROPERTY_LIST_PREFIX)
    raise SystemExit(f"`launchctl print {job}` names no property list file")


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


def _roll_back_unless_migrated(run: Run, before: _InstalledTool) -> None:
    """Roll back to the tool `before`, unless the database left the schema that the tool had. The
    release of `before` refuses a database newer than its own schema."""
    schema_after = _schema_version()
    if schema_after != before.schema:
        print(
            f"kept the new release: the database moved from schema {before.schema} to {schema_after}, "
            f"which {before.tag} refuses",
            file=sys.stderr,
        )
        return
    _roll_back(run, before)
    print(f"rolled back to {before.tag}", file=sys.stderr)


def _roll_back(run: Run, before: _InstalledTool) -> None:
    """Install the release installed before with the commits of its add-ons, because the newest commit of
    an add-on's branch can be the cause of the failure. Then write the receipt of before again, so that
    the next install follows the branch, not the commit. Run each command of `SETUPS` of that release
    when it has the command of the standards. So the hooks call the command of that release."""
    with install_marked():
        _install(run, before.tag, before.addon_commits)
        if before.addon_commits:
            RECEIPT.write_text(before.receipt, encoding="utf-8")
    if run([*STANDARDS_INSTALL, "--help"], None).returncode == 0:
        for command in SETUPS:
            _required(run, command)


def _required(run: Run, command: Sequence[str]) -> str:
    result = run(command, None)
    if result.returncode != 0:
        raise SystemExit(f"`{' '.join(command)}` exited {result.returncode}: {result.stderr.strip()}")
    return result.stdout


def main(arguments: Sequence[str]) -> int:
    match arguments:
        case ["deploy"]:
            return deploy(run_command, Path.cwd(), _merge_sha())
        case ["verify"]:
            return verify(run_command, Path.cwd())
        case ["reinstall"]:
            return reinstall(run_command, Path.cwd())
        case _:
            raise SystemExit("usage: release.py deploy|reinstall|verify")


def _merge_sha() -> str:
    """The merge commit that `yesmerge deliver` gives the deploy command."""
    merge_sha = os.environ.get(MERGE_SHA_VARIABLE)
    if not merge_sha:
        raise SystemExit(f"{MERGE_SHA_VARIABLE} is unset; run the deploy through `yesmerge deliver`")
    return merge_sha


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
