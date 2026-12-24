"""The upgrade steps of each session start, `upgrade_steps`, which `yesmerge.hooks.session_start` runs
in a step of its own. This release takes one step, the pin: when the plugin and the program differ,
the step starts `yesmerge upgrade --pin` as a detached process, and returns the line that tells the
human and the agent. The steps do nothing when the program does not come from a package index, such
as on the maintainer's machine, whose program and plugin come from `main`."""

import os
import re
import sys
from pathlib import Path

from yesmerge import tool_version
from yesmerge.config import load_machine_config
from yesmerge.domain.plugin_source import RELEASE_VERSION, pinned_source
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.models import YesMergeError
from yesmerge.names import MARKETPLACE, TOOL_NAME
from yesmerge.origins import claude
from yesmerge.origins.command import start_detached
from yesmerge.store.connection import installed_from_index
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.upgrade_state import read_state

#: The variable by which Claude Code names the folder of the plugin that runs a hook.
PLUGIN_ROOT_VARIABLE = "CLAUDE_PLUGIN_ROOT"
#: The file of the plugin that names the version of the program that the plugin needs.
PROGRAM_VERSION_FILE = "program-version"
#: The whole text of `PROGRAM_VERSION_FILE`: one version `X.Y.Z` and its line end.
_PROGRAM_VERSION_TEXT = re.compile(f"({RELEASE_VERSION.pattern})\n")
#: The pin, run by the interpreter of this program, so that the pin runs the same release.
PIN_COMMAND = (
    sys.executable,
    "-I",
    "-c",
    "import sys; from yesmerge.entry import main; sys.exit(main())",
    "upgrade",
    "--pin",
)
#: The line for the human and the agent while a pin runs.
PIN_LINE = (
    "The plugin {tool} comes from {named}, and the program {tool} is {version}. YesMerge moves the plugin to "
    "the release {version} in the background; the next session or /reload-plugins loads it."
)


def upgrade_steps(*, plugin: bool) -> str | None:
    """Start the pin, and return its line, when the state file holds a pin, or when the run of the
    plugin's hook, `plugin`, finds that the plugin differs from the program, as `differing_plugin`
    says. Otherwise None. The run of the user settings entry resumes only a pin of the state file,
    because a pin that removed the marketplace leaves no plugin to run the hook. While that entry
    runs, the plugin's run leaves such a pin to it, so the session shows the line once."""
    if not installed_from_index():
        return None
    version = tool_version()
    pin = read_state().pin
    if (pin is None and not plugin) or (pin is not None and plugin and user_entry_runs("SessionStart")):
        return None
    named = differing_plugin(version) if pin is None else pin.named
    if named is None:
        return None
    start_detached(PIN_COMMAND, Path.home(), Path(os.devnull), purpose=RunPurpose(name="the pin of the plugin"))
    return PIN_LINE.format(tool=TOOL_NAME, named=named, version=version)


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
    root = Path(os.environ.get(PLUGIN_ROOT_VARIABLE, ""))
    # The plugin cache holds a plugin in `<marketplace>/<plugin>/<version>`.
    if root.parent.parent.name != MARKETPLACE:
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
