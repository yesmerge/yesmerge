"""The upgrade steps of each session start, `upgrade_steps`, which `yesmerge.hooks.session_start` runs
in a step of its own. The steps do nothing when uv did not install the program from a package index,
such as on the maintainer's machine, whose program and plugin come from `main`.

The run of the plugin's hook takes the daily check always, and the other steps in this order, until
the first that returns a notice:

1. **Outcome**: In a session of the human, show the outcome of the last Windows upgrade once.
2. **Pin**: When the state file holds a pin, or when the plugin differs from the program, start
   `yesmerge upgrade --pin` as a detached process.
3. **Directory offer**: In a session of the human, when the plugin of another marketplace, such as
   Anthropic's directory, needs a newer program, and no yes of a Windows upgrade waits, offer that
   release, in each session.
4. **Offer**: In a session of the human, when the daily check found a newer release, no snooze runs,
   and no yes of a Windows upgrade waits, offer the release in the first session of the day. While
   such a yes waits from an earlier day, remind the human in the first session of the day instead.

The daily check starts `yesmerge upgrade --check` as a detached process in the first session start of
the day. The run of the user settings entry takes only the pin of the state file. While that entry
runs, the plugin's run leaves such a pin to it, so the session shows the pin once.

On native Windows, the agent's text of an offer says that the upgrade waits for the next sign-in, as
`yesmerge.cli.upgrade` says."""

import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

from yesmerge import tool_version
from yesmerge.config import load_machine_config
from yesmerge.domain.plugin_source import RELEASE_VERSION, pinned_source, release_key
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.hooks.message_display import headless_session
from yesmerge.hooks.session_end import logged_failure
from yesmerge.models import YesMergeError
from yesmerge.names import MARKETPLACE, TOOL_NAME
from yesmerge.origins import claude, uv_tool
from yesmerge.origins.command import start_detached
from yesmerge.platform import current_platform
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.upgrade_state import UpgradeState, WaitingYes, claimed, local_day, read_state, release_claim

#: The variable by which Claude Code names the folder of the plugin that runs a hook.
PLUGIN_ROOT_VARIABLE = "CLAUDE_PLUGIN_ROOT"
#: The file of the plugin that names the version of the program that the plugin needs.
PROGRAM_VERSION_FILE = "program-version"
#: The whole text of `PROGRAM_VERSION_FILE`: one version `X.Y.Z` and its line end.
_PROGRAM_VERSION_TEXT = re.compile(f"({RELEASE_VERSION.pattern})\n")
#: A command of `yesmerge upgrade`, run by the interpreter of this program, so that it runs the same
#: release.
_UPGRADE_COMMAND = (
    sys.executable,
    "-I",
    "-c",
    "import sys; from yesmerge.entry import main; sys.exit(main())",
    "upgrade",
)
PIN_COMMAND = (*_UPGRADE_COMMAND, "--pin")
CHECK_COMMAND = (*_UPGRADE_COMMAND, "--check")
#: The line for the human and the agent while a pin runs.
PIN_LINE = (
    "The plugin {tool} comes from {named}, and the program {tool} is {version}. YesMerge moves the plugin to "
    "the release {version} in the background; the next session or /reload-plugins loads it."
)
#: The page of the release notes of the release `{version}`. The file at the tag holds the section of
#: each release, also of each release between the installed one and `{version}`.
RELEASE_NOTES = "https://github.com/{repository}/blob/v{version}/CHANGELOG.md"
#: The line for the human of an offer.
OFFER_LINE = "YesMerge {new} is available (you have {installed}). What's new: {notes}"
#: The agent's text of an offer, before its answers.
_OFFER_TEXT = (
    "YesMerge {new} is available, and this machine has {installed}. Tell the human both versions and the "
    "link of the release notes, {notes}."
)
#: The days of the snooze of `yesmerge upgrade --later` without a number.
SNOOZE_DAYS = 7
#: The agent's text of the answers of an offer of the daily check.
_LATER_ANSWERS = (
    ' Ask the human whether to upgrade, with the answers "upgrade", "later", which stops the question for '
    '{snooze_days} days, and "later <days>", such as "later 30". On "later", run `yesmerge upgrade --later`. On "later '
    '<days>", run `yesmerge upgrade --later <days>`.'
)
#: The agent's text of the answer of a directory offer, which has no "later".
_DIRECTORY_ANSWERS = (
    " Tell the human that a command of the plugin can fail until the upgrade, and ask the human whether to "
    'upgrade, with the answer "upgrade".'
)
#: The agent's text of the answer "upgrade" on macOS and Linux.
_UPGRADE_ANSWER = (
    ' On "upgrade", first tell the human: YesMerge installs {new} now, in about a minute; a session that runs '
    "a command meanwhile sees a refused call; the new plugin loads at the next session or after "
    "/reload-plugins. Then run `yesmerge upgrade {new}`, and tell the human its outcome."
)
#: The agent's text of the answer "upgrade" on native Windows.
_WINDOWS_UPGRADE_ANSWER = (
    ' On "upgrade", first tell the human: YesMerge installs {new} at the next Windows sign-in; it first stops '
    "its own jobs, and a session that the human opens in that minute sees refused or failed calls until the "
    'install ends; until the sign-in nothing changes; "upgrade now" installs at once, and open sessions then see '
    "refused calls for about a minute. Then run `yesmerge upgrade {new}`, and tell the human its outcome. On "
    '"upgrade now", run `yesmerge upgrade {new} --now`.'
)
#: The line for the human of the reminder of a Windows upgrade that waits.
REMINDER_LINE = 'YesMerge installs {new} at your next Windows sign-in. To install it now, say "upgrade now".'
#: The agent's text of the reminder.
_REMINDER_TEXT = (
    "The upgrade of YesMerge to {new} waits for the next Windows sign-in. Tell the human so. On "
    '"upgrade now", first tell the human that open sessions then see refused calls for about a minute, then '
    "run `yesmerge upgrade {new} --now`."
)
#: The agent's text of the outcome of a Windows upgrade.
_OUTCOME_TEXT = "Tell the human the outcome of the Windows upgrade of YesMerge: {line}"
#: The agent's text of a directory offer when the guard refuses the upgrade.
_REFUSED_UPGRADE = " When the guard refuses `yesmerge upgrade {new}`, ask the human to run it in a terminal."


class UpgradeNotice(NamedTuple):
    """What a step of the session start tells: the line for the human, and the text for the agent."""

    human: str
    agent: str


def upgrade_steps(*, plugin: bool) -> UpgradeNotice | None:
    """Take the upgrade steps of the module's docstring for the run of the plugin's hook, `plugin`, or
    of the user settings entry, and return the notice of the step that has one. None when no step has
    one."""
    if not uv_tool.from_package_index():
        return None
    version = tool_version()
    state = read_state()
    if not plugin:
        return _pin_notice(version, state) if state.pin is not None else None
    with logged_failure("session-start"):
        _start_daily_check()
    if state.pin is not None and user_entry_runs("SessionStart"):
        return None
    return (
        _outcome_notice(state)
        or _pin_notice(version, state)
        or _directory_offer(version, state)
        or _offer(version, state)
    )


def _outcome_notice(state: UpgradeState) -> UpgradeNotice | None:
    """The outcome of the last Windows upgrade, when this session of the human claims it first."""
    outcome = state.outcome
    if outcome is None or headless_session() or not claimed("outcome", outcome.id):
        return None
    return UpgradeNotice(human=outcome.line, agent=_OUTCOME_TEXT.format(line=outcome.line))


def _pin_notice(version: str, state: UpgradeState) -> UpgradeNotice | None:
    """Start the pin, and return its notice, when the state file holds a pin, or when the plugin differs
    from the program's `version`, as `differing_plugin` says."""
    named = differing_plugin(version) if state.pin is None else state.pin.named
    if named is None:
        return None
    start_detached(PIN_COMMAND, Path.home(), Path(os.devnull), purpose=RunPurpose(name="the pin of the plugin"))
    line = PIN_LINE.format(tool=TOOL_NAME, named=named, version=version)
    return UpgradeNotice(human=line, agent=line)


def _start_daily_check() -> None:
    """Start the check of the newest release when this session start claims the day's check. A start
    that fails gives the claim back, so that the next session start tries again."""
    today = local_day()
    if not claimed("check", today):
        return
    try:
        start_detached(CHECK_COMMAND, Path.home(), Path(os.devnull), purpose=RunPurpose(name="the check of releases"))
    except YesMergeError:
        release_claim("check", today)
        raise


def _directory_offer(version: str, state: UpgradeState) -> UpgradeNotice | None:
    """The offer of the release that the running plugin needs, when the plugin comes from another
    marketplace than `yesmerge`, such as Anthropic's directory, that release is newer than the
    program's `version`, and no yes of a Windows upgrade waits. None outside a session of the human."""
    root = _plugin_root()
    if root is None or _of_marketplace(root) or headless_session() or state.waiting is not None:
        return None
    needed = read_program_version(root)
    if needed is None or release_key(needed) <= release_key(version):
        return None
    return _offer_notice(needed, version, _DIRECTORY_ANSWERS + _upgrade_answer() + _REFUSED_UPGRADE)


def _offer(version: str, state: UpgradeState) -> UpgradeNotice | None:
    """The offer of the newest release of the state file, when it is newer than the program's
    `version`, no snooze runs, no yes of a Windows upgrade waits, and this session start claims the
    day's offer. While such a yes waits, the reminder of it. None outside a session of the human."""
    if headless_session():
        return None
    if state.waiting is not None:
        return _reminder(version, state.waiting)
    newest = state.newest
    if newest is None or release_key(newest) <= release_key(version):
        return None
    today = local_day()
    if (state.snoozed_through is not None and today <= state.snoozed_through) or not claimed("offer", today):
        return None
    return _offer_notice(newest, version, _LATER_ANSWERS + _upgrade_answer())


def _reminder(version: str, waiting: WaitingYes) -> UpgradeNotice | None:
    """The reminder of the Windows upgrade of `waiting`, from the day after the yes on, when this
    session start claims the day's offer. None when the program's `version` is not older than the
    release of the yes, such as after an install by hand."""
    today = local_day()
    if waiting.day >= today or release_key(waiting.version) <= release_key(version):
        return None
    if not claimed("offer", today):
        return None
    return UpgradeNotice(
        human=REMINDER_LINE.format(new=waiting.version), agent=_REMINDER_TEXT.format(new=waiting.version)
    )


def _upgrade_answer() -> str:
    """The agent's text of the answer "upgrade" on this platform."""
    return _WINDOWS_UPGRADE_ANSWER if current_platform() == "windows" else _UPGRADE_ANSWER


def _offer_notice(new: str, installed: str, answers: str) -> UpgradeNotice:
    """The notice of an offer of the release `new` over the `installed` one, with the agent's text of
    `answers`."""
    notes = RELEASE_NOTES.format(repository=load_machine_config().supervisor.home_repository, version=new)
    return UpgradeNotice(
        human=OFFER_LINE.format(new=new, installed=installed, notes=notes),
        agent=(_OFFER_TEXT + answers).format(new=new, installed=installed, notes=notes, snooze_days=SNOOZE_DAYS),
    )


def _plugin_root() -> Path | None:
    """The folder of the plugin that runs the hook, or None when Claude Code names none."""
    root = os.environ.get(PLUGIN_ROOT_VARIABLE)
    return Path(root) if root else None


def _of_marketplace(plugin_root: Path) -> bool:
    """Whether the plugin at `plugin_root` comes from the marketplace `yesmerge`. The plugin cache
    holds a plugin in `<marketplace>/<plugin>/<version>`."""
    return plugin_root.parent.parent.name == MARKETPLACE


def differing_plugin(version: str) -> str | None:
    """Where the plugin comes from, when Claude Code knows the marketplace `yesmerge` and the plugin
    differs from the program's `version`: the marketplace's source when it is not the program's tag,
    such as `yesmerge/yesmerge#release`, or else the release that the running plugin names. None when
    the two match, or when Claude Code knows no such marketplace, such as for a plugin of Anthropic's
    directory."""
    machine = load_machine_config()
    row = claude.marketplace(machine.call_timeout_seconds)
    if row is None:
        return None
    if row.source() != pinned_source(machine.supervisor.home_repository, version):
        return f"the marketplace source {row.source()}"
    return _differing_running_plugin(version)


def _differing_running_plugin(version: str) -> str | None:
    """The release that the running plugin of the marketplace `yesmerge` names, when it is not the
    program's `version`. None for a plugin of another marketplace, such as Anthropic's directory, and
    for a plugin without `PROGRAM_VERSION_FILE`: a pin to a tag without the file would install the
    same plugin, and start again at each session start."""
    root = _plugin_root()
    if root is None or not _of_marketplace(root):
        return None
    named = read_program_version(root)
    return None if named in (None, version) else f"the release {named}"


def read_program_version(plugin_root: Path) -> str | None:
    """The version that `PROGRAM_VERSION_FILE` of the plugin at `plugin_root` names, or None for a
    plugin without the file, such as a plugin of a release before the file. A file that holds anything
    but one line `X.Y.Z` with its line end raises `YesMergeError`, such as a file with a second line or
    a blank line."""
    path = plugin_root / PROGRAM_VERSION_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    match = _PROGRAM_VERSION_TEXT.fullmatch(text)
    if match is None:
        raise YesMergeError(f"{path} holds {text!r}, not one line X.Y.Z with its line end")
    return match[1]
