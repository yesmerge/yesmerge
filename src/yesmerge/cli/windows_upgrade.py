"""The upgrade of YesMerge on native Windows, at the next sign-in.

On native Windows, a process of the tool holds its files, so `yesmerge upgrade <version>` installs
nothing itself. It checks that uv can run the release from its cache, registers the upgrade task of
`yesmerge.origins.task_scheduler`, and records the yes. At the next sign-in, the task runs
`yesmerge upgrade <version> --from-cache` from uv's cache, outside the tool's folder. That process
pauses the jobs, waits until no process of the tool runs, installs with `install_newer` of
`yesmerge.cli.upgrade` as on macOS and Linux, records the outcome for the next session, clears the yes
and deletes the task. `--now` runs the task at once."""

import os
from functools import partial
from uuid import uuid4

from yesmerge.cli import service
from yesmerge.cli.upgrade import (
    INDEX_SOURCE,
    OUTCOMES,
    UpgradeOutcome,
    check_installable,
    index_requirement,
    install_newer,
    log_outcome,
    log_upgrade_failure,
)
from yesmerge.config import load_machine_config
from yesmerge.domain.plugin_source import release_key
from yesmerge.hooks.upgrade_steps import RELEASE_NOTES
from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.origins import task_scheduler, uv_tool
from yesmerge.origins.command import run
from yesmerge.platform import program_on_path
from yesmerge.store.upgrade_state import SignInOutcome, WaitingYes, local_day, update_state

#: The line of a Windows yes, by whether an upgrade task waited already.
_YES_LINES = {
    False: "{tool} installs {version} at your next Windows sign-in",
    True: "an upgrade of {tool} waits for the next Windows sign-in already",
}


def approve(version: str, *, now: bool) -> int:
    """Register the upgrade task of `version` and record the yes, under `MOVE_LOCK`, unless the task
    exists already. Then run the task at once when `now` asks for it. An elevated process registers
    nothing, because the task's run could not delete the task, and would run again at each sign-in."""
    check_installable(version)
    if task_scheduler.elevated():
        raise YesMergeError(
            f"this process runs as an elevated administrator; run `yesmerge upgrade {version}` in a terminal "
            "that is not elevated, because the upgrade task cannot delete itself otherwise"
        )
    timeout = load_machine_config().call_timeout_seconds
    with service.move_locked(service.MOVE_LOCK, timeout):
        waits = task_scheduler.upgrade_task_state(timeout) is not None
        if not waits:
            _register_task(version, timeout)
        print(_YES_LINES[waits].format(tool=TOOL_NAME, version=version))
    if now:
        _run_task_now(timeout)
    return 0


def _register_task(version: str, timeout: float) -> None:
    """Check that uv runs `version` from its cache, which also fills the cache, then register the
    upgrade task and record the yes. A failed check registers nothing. `UV_FIND_LINKS` goes to the
    task twice: to its `uv tool run`, and as the folder of `--from-cache`, for each uv call of the
    install."""
    find_links = os.environ.get("UV_FIND_LINKS")
    links = ("--find-links", find_links) if find_links else ()
    uv = program_on_path("uv")
    if uv is None:
        raise YesMergeError("uv is not on PATH, and the upgrade task runs the release with uv")
    cached = (uv, "tool", "run", *INDEX_SOURCE.options, *links, "--from", index_requirement(version), TOOL_NAME)
    run((*cached, "version"), uv_tool.COMMAND_TIMEOUT_SECONDS)
    task_scheduler.install_upgrade_task((*cached, "upgrade", version, "--from-cache", *links[1:]), timeout)
    update_state(waiting=WaitingYes(version=version, day=local_day()))


def _run_task_now(timeout: float) -> None:
    """Run the upgrade task at once, unless it runs already."""
    if task_scheduler.upgrade_task_state(timeout) == task_scheduler.RUNNING:
        print(f"the upgrade of {TOOL_NAME} runs already")
        return
    task_scheduler.start_upgrade_task(timeout)
    print(f"the upgrade of {TOOL_NAME} runs now; the calls of open sessions wait for about a minute")


#: The outcome of a Windows upgrade for the next session, by the outcome of `install_newer`.
_SIGN_IN_LINES = {
    "installed": "YesMerge upgraded from {before} to {version} at the Windows sign-in. What's new: {notes}",
    "current": "YesMerge {before} is not older than {version}, so the Windows sign-in installed nothing",
}
#: The outcome of a Windows upgrade for the next session, for each other outcome of `install_newer`.
_SIGN_IN_FAILED = (
    "The upgrade of YesMerge from {before} to {version} at the Windows sign-in failed: {error}. Install "
    "the release as the section Install a release of the manual says: {manual}"
)
#: The end of the outcome of an install whose move of the plugin failed. The pin's record stays, so the
#: next session start resumes the pin.
_PIN_FAILED = " The move of the plugin to {version} failed, and the next session start tries again: {error}"
#: The section of the manual that repairs a failed upgrade, at the tag of the release `{version}`.
_MANUAL = "https://github.com/{repository}/blob/v{version}/docs/manual.md#install-a-release"
#: The installed release before a sign-in install that no tool answered.
_NO_RELEASE = "a release that did not answer"


def from_cache(version: str, find_links: str) -> int:
    """Install the release `version` as the upgrade task does, from the process of that release that uv
    runs from its cache, under `MOVE_LOCK`, and record the outcome for the next session. A non-empty
    `find_links` names the folder of packages for each uv call: it goes into `UV_FIND_LINKS` of this
    process, which ends after the install. Exit 1 when the install failed. A `MOVE_LOCK` that another
    run holds past the wait keeps the yes and the task for the next sign-in."""
    release_key(version)
    if find_links:
        os.environ["UV_FIND_LINKS"] = find_links
    line = UpgradeOutcome(before=_NO_RELEASE, version=version, outcome="failed")
    try:
        with service.move_locked(service.MOVE_LOCK, service.PAUSE_WAIT_SECONDS):
            _install_at_sign_in(line)
    except YesMergeError as error:
        log_upgrade_failure(line, error)
        if isinstance(error, service.MoveLockHeldError):
            held = f"another run held {service.MOVE_LOCK} for {service.PAUSE_WAIT_SECONDS:g} seconds"
            _record_wait(version, f"installed nothing: {held}")
        raise
    level, exit_code, _printed = OUTCOMES[line.outcome]
    log_outcome(line, level)
    return exit_code


def _install_at_sign_in(line: UpgradeOutcome) -> None:
    """Install the release of `line` once no process of the tool runs, record the outcome, clear the
    yes and delete the task. Only the outcome `WAITED`, a passed wait before the install, keeps the yes
    and the task for the next sign-in."""
    quiet = partial(uv_tool.wait_for_quiet_tool, service.PAUSE_WAIT_SECONDS)
    try:
        install_newer(line, quiet)
    except YesMergeError as error:
        _end_task(_sign_in_line(line, str(error)) + _pin_failure(line, error))
        raise
    if line.outcome == uv_tool.InstallOutcome.WAITED:
        _record_wait(line.version, line.detail)
        return
    _end_task(_sign_in_line(line, line.detail))


def _record_wait(version: str, detail: str) -> None:
    """Record the outcome of an upgrade to `version` whose wait passed, as `detail` says, and keep the
    yes and the task for the next sign-in."""
    waited = f"The upgrade of YesMerge to {version} at the Windows sign-in {detail}. "
    update_state(outcome=_outcome(waited + "It runs again at the next sign-in."))


def _pin_failure(line: UpgradeOutcome, error: YesMergeError) -> str:
    """The end of the outcome when `error` came after the install of `line`, from the move of the
    plugin, and an empty text otherwise."""
    return _PIN_FAILED.format(version=line.version, error=error) if line.outcome == "installed" else ""


def _sign_in_line(line: UpgradeOutcome, error: str) -> str:
    """The line for the human of the outcome of `line`, with `error` when the install failed."""
    repository = load_machine_config().supervisor.home_repository
    return _SIGN_IN_LINES.get(line.outcome, _SIGN_IN_FAILED).format(
        before=line.before,
        version=line.version,
        error=error,
        notes=RELEASE_NOTES.format(repository=repository, version=line.version),
        manual=_MANUAL.format(repository=repository, version=line.version),
    )


def _end_task(text: str) -> None:
    """Record the outcome `text`, clear the yes, and delete the upgrade task."""
    update_state(waiting=None, outcome=_outcome(text))
    task_scheduler.delete_upgrade_task(load_machine_config().call_timeout_seconds)


def _outcome(text: str) -> SignInOutcome:
    """A new outcome of `text`, whose new id gives it a claim of its own."""
    return SignInOutcome(id=uuid4().hex, line=text)
