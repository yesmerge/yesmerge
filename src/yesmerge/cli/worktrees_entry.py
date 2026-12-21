"""`yesmerge project worktrees-entry`: add the worktrees folder of a project to
`permissions.additionalDirectories` of the user settings file of Claude Code, with every other key of
the file kept. Claude Code keeps a `cd` only inside the folder in which a session started and the
additional directories. So the entry lets a session that starts in the primary checkout work in a
worktree. The entry also lets each session on the machine write into the folder, so the command refuses
to run inside a Claude session, and only the human runs it."""

import json
import os
import shlex
from pathlib import Path
from typing import cast

from yesmerge.claude_config import session_user_settings
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.cli.plugin_check import LOCAL_SETTINGS, PROJECT_SETTINGS
from yesmerge.config import load_machine_config
from yesmerge.config.claude_settings import additional_directories, read_settings, write_settings
from yesmerge.config.paths import USER_SETTINGS
from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.origins import git
from yesmerge.project import load_project_config

#: The command, as the doctor's setup step and its refusal name it.
COMMAND = f"{TOOL_NAME} project worktrees-entry"


def worktrees_entry_command(checkout: Path) -> str:
    """The command that adds the worktrees folder of the primary checkout `checkout`."""
    return f"{COMMAND} {shlex.quote(str(checkout))}"


def worktrees_folder_held(checkout: Path, worktrees: Path) -> bool:
    """Whether the resolved folder `worktrees` stands inside the working folders of a session that starts
    in the primary checkout `checkout`. Claude Code adds up the additional directories of the user settings
    file and of the two settings files of the checkout. A file that cannot be read raises `YesMergeError`
    or `OSError`."""
    settings_files = (session_user_settings(USER_SETTINGS), checkout / PROJECT_SETTINGS, checkout / LOCAL_SETTINGS)
    entries = [entry for path in settings_files for entry in additional_directories(path)]
    working_folders = [checkout.resolve(), *((checkout / Path(entry).expanduser()).resolve() for entry in entries)]
    return any(worktrees.is_relative_to(folder) for folder in working_folders)


def add_worktrees_entry(folder: Path) -> int:
    """Add the worktrees folder of the project of the repository that holds `folder` to the user
    settings file, unless a working folder of a session in the primary checkout already holds it. Refuse
    inside a Claude session."""
    if os.environ.get(SESSION_MARKER_VARIABLE):
        raise YesMergeError(
            f"run `{COMMAND}` in a terminal of your own, outside Claude Code, because the entry lets each session "
            "on the machine write into the worktrees folder"
        )
    checkout = git.primary_checkout(folder.expanduser().resolve(), load_machine_config().call_timeout_seconds)
    worktrees = load_project_config(checkout).project.worktrees_folder(checkout).resolve()
    settings_path = session_user_settings(USER_SETTINGS)
    if worktrees_folder_held(checkout, worktrees):
        print(f"a session that starts in {checkout} already works in {worktrees}; {settings_path} stays as it was")
        return 0
    settings = read_settings(settings_path)
    permissions = cast(dict[str, object], settings.setdefault("permissions", {}))
    entries = cast(list[str], permissions.setdefault("additionalDirectories", []))
    entries.append(str(worktrees))
    write_settings(settings_path, settings)
    entry = json.dumps(str(worktrees), ensure_ascii=False)
    print(
        f"added {entry} to permissions.additionalDirectories of {settings_path}; check it with "
        f"`{TOOL_NAME} doctor --project {shlex.quote(str(checkout))}`"
    )
    return 0
