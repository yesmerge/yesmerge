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

`deploy` pushes the tag, and installs the tag as the machine's tool with `install_checked` of
`yesmerge.origins.uv_tool`, which keeps each add-on of the tool, pauses the scheduled jobs, installs
the standards of the release, runs the probes, and rolls back a failed install. `deploy` then restarts
the dashboard, runs the plugin step, and starts a pass of the runner's job. The plugin step adds or
updates the marketplace of this repository, and installs or updates the Claude Code plugin
`yesmerge@yesmerge` in the primary checkout of each registered project whose committed
`.claude/settings.json` enables it. A deploy that installs no new package still runs the plugin step.
A failed plugin step stops the deploy and keeps the new package, which passed its probes. A failed
install exits 1. The install marker of `yesmerge.entry` stands from the fetch of the merge commit
until the install ends.

`reinstall` installs the installed release again with its add-ons, such as after a merge in the
repository of an add-on. It checks the tool and rolls back as `deploy` does, then restarts the
dashboard and starts a pass of the runner's job. It needs no merge commit.

`verify` prints the probes of the installed tool in the form `yesmerge deliver` reads, against the
version of the newest tag that `HEAD` reaches."""

import json
import os
import sys
import tomllib
from collections.abc import Sequence
from contextlib import AbstractContextManager
from pathlib import Path

from yesmerge.cli import service
from yesmerge.cli.plugin_check import committed_settings_enable
from yesmerge.cli.service import DASHBOARD_LABEL, RUNNER_LABEL, move_locked
from yesmerge.config import load_machine_config
from yesmerge.models import YesMergeError
from yesmerge.models.deliveries import MERGE_SHA_VARIABLE
from yesmerge.names import MARKETPLACE, PLUGIN_ID
from yesmerge.origins import uv_tool
from yesmerge.origins.launchd import gui_domain
from yesmerge.origins.uv_tool import (
    InstallOutcome,
    InstallRequest,
    Run,
    ToolSource,
    install_marked,
    probes,
    required,
    run_command,
)
from yesmerge.store.connection import open_read_only
from yesmerge.store.projects import list_projects

REPOSITORY = "https://github.com/yesmerge/yesmerge"
#: The exit code of `launchctl print` for a job that launchd does not hold.
NO_SUCH_JOB = 113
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
#: The `pyproject.toml` of the checkout that holds this script, the checkout that `yesmerge deliver`
#: deploys from.
PYPROJECT = Path(__file__).parents[1] / "pyproject.toml"
#: The `deploy` of this script file in the checkout, run again after the fast-forward, so that the
#: script of the merge commit and the packages of its `uv.lock` run the deploy steps.
DEPLOY_OF_HEAD = ("uv", "run", "python", str(Path(__file__).resolve()), "deploy")
#: The window of new package uploads that uv ignores, from `[tool.uv]` of `PYPROJECT`.
EXCLUDE_NEWER: str = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["uv"]["exclude-newer"]


def _git_requirement(tag: str) -> str:
    """The release tag `tag` of this repository from git."""
    return f"git+{REPOSITORY}@{tag}"


#: The release tags of this repository from git. `uv tool install` ignores `[tool.uv]` of the
#: checkout, so the install passes the window itself.
GIT_SOURCE = ToolSource(options=("--exclude-newer", EXCLUDE_NEWER), requirement=_git_requirement)
#: The command of Claude Code that installs and updates its plugins and marketplaces.
CLAUDE_PLUGIN = ("claude", "plugin")


def deploy(run: Run, folder: Path, merge_sha: str) -> int:
    """Install the release of the merge commit `merge_sha`, as `_install_checked` says. The install marker
    stands from the fetch of the merge commit until the install ends, since the release installed
    before may refuse the fast-forwarded `yesmerge.toml`. The steps after the install hold the lock of
    the install, as `_release_locked` says."""
    with install_marked():
        if _fast_forward(run, merge_sha):
            return _deploy_of_the_merge_commit(run)
        tag = _tag_of_head(run, folder) or _tag_to_install(run, folder, merge_sha)
        if tag is not None:
            # Also pushes a tag that an earlier run made and failed to push. Pushing a tag that origin has
            # is a no-op.
            required(run, ["git", "push", "origin", tag])
            with _release_locked():
                if not _install_checked(run, folder, tag):
                    return 1
                # The install removed the marker when it ended, so these steps run without the marker.
                _restart_dashboard(run)
                _plugin_step(run)
                _start_runner_pass(run)
            return 0
    _plugin_step(run)
    return 0


def reinstall(run: Run, folder: Path) -> int:
    """Install the installed release again with its add-ons, as `_install_checked` says."""
    with _release_locked():
        if not _install_checked(run, folder, None):
            return 1
        _restart_dashboard(run)
        _start_runner_pass(run)
    return 0


def _release_locked() -> AbstractContextManager[None]:
    """Hold `service.MOVE_LOCK` from the install of a release to the last start of a job, so that no
    `service install` loads a job during an install, and so that a `deploy`, a `reinstall` and an
    upgrade at the same time do not undo each other's release. Each install unloads the jobs, and
    `launchctl kickstart` fails on an unloaded job, so the starts of the jobs need the lock too."""
    return move_locked(service.MOVE_LOCK, service.PAUSE_WAIT_SECONDS)


def _install_checked(run: Run, folder: Path, tag: str | None) -> bool:
    """Install the release `tag`, or the installed release again when `tag` is None, as
    `install_checked` of `yesmerge.origins.uv_tool` says, and return whether the release passed its
    checks. The caller holds the lock of `_release_locked`."""
    request = InstallRequest(tag=tag, source=GIT_SOURCE, paused=service.jobs_paused)
    return uv_tool.install_checked(run, folder, request).outcome is InstallOutcome.INSTALLED


def _restart_dashboard(run: Run) -> None:
    required(run, ["launchctl", "kickstart", "-k", f"{gui_domain()}/{DASHBOARD_LABEL}"])
    print("restarted the dashboard")


def _plugin_step(run: Run) -> None:
    """Add the marketplace of the home repository and update it, then install the plugin and update it
    in the primary checkout of each registered project whose committed settings enable it. A second
    add and a second install leave what Claude Code holds as it is."""
    required(run, [*CLAUDE_PLUGIN, "marketplace", "add", load_machine_config().supervisor.home_repository])
    required(run, [*CLAUDE_PLUGIN, "marketplace", "update", MARKETPLACE])
    checkouts = _checkouts_that_enable_the_plugin()
    for checkout in checkouts:
        for action in ("install", "update"):
            required(run, ["env", "-C", str(checkout), *CLAUDE_PLUGIN, action, PLUGIN_ID, "--scope", "project"])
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
    required(run, [*FETCH, merge_sha])
    before = _head(run)
    required(run, ["git", "merge", "--ff-only", merge_sha])
    head = _head(run)
    if head != merge_sha:
        raise SystemExit(
            f"after the fast-forward, HEAD is {head[:8]}, not the merge commit {merge_sha[:8]}; the deploy tags "
            "and installs nothing"
        )
    return head != before


def _head(run: Run) -> str:
    return required(run, ["git", "rev-parse", "HEAD"]).strip()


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
    required(run, ["launchctl", "kickstart", job])
    print(f"started a pass of {RUNNER_LABEL}")


def verify(run: Run, folder: Path) -> int:
    found = probes(run, _newest_tag(run, folder).removeprefix("v"), folder)
    print(json.dumps({"probes": [probe.model_dump() for probe in found]}))
    return 0


def _release_tags(run: Run, folder: Path, selector: str) -> list[str]:
    """The release tags that `git tag <selector> HEAD` lists, the highest version first."""
    return required(run, ["git", "-C", str(folder), "tag", selector, "HEAD", *RELEASE_TAGS]).split()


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
        installed = uv_tool.installed_tag(run)
        if installed != newest:
            print(f"the package is unchanged since {newest}, and the machine holds {installed or 'no release'}")
            return newest
        tagged = required(run, ["git", "-C", str(folder), "rev-parse", f"{newest}^{{commit}}"]).strip()
        print(f"the package is unchanged since {newest} at {tagged[:12]}; nothing to install")
        return None
    tag = next_tag(newest)
    required(run, ["git", "-C", str(folder), "tag", tag, head])
    print(f"tagged {head[:12]} as {tag}")
    return tag


def next_tag(tag: str) -> str:
    """The tag after `tag`, with the middle number raised by one and the last number set to 0."""
    first, middle, _ = _version_key(tag.removeprefix("v"))
    return f"v{first}.{middle + 1}.0"


def _package_changes(run: Run, folder: Path, since: str) -> list[str]:
    """The files of the package that the commit `HEAD` of `folder` changes since the commit `since`.
    The diff reads two commits, so an uncommitted edit in `folder` changes no release."""
    names = required(run, ["git", "-C", str(folder), "diff", "--name-only", since, "HEAD", "--", *PACKAGE])
    return names.split()


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _job_description(run: Run, job: str) -> str | None:
    """What `launchctl print` says of the job, or None when launchd holds no such job."""
    printed = run(["launchctl", "print", job], None)
    if printed.returncode == NO_SUCH_JOB:
        return None
    if printed.returncode != 0:
        raise SystemExit(f"`launchctl print {job}` exited {printed.returncode}: {printed.stderr.strip()}")
    return printed.stdout


def main(arguments: Sequence[str]) -> int:
    """Run the step that `arguments` names, and exit with the message of a `YesMergeError`."""
    try:
        return _run_step(arguments)
    except YesMergeError as error:
        raise SystemExit(str(error)) from error


def _run_step(arguments: Sequence[str]) -> int:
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
