"""`yesmerge hook session-start`, the SessionStart hook. It gives a Claude session that the human
opens the GitHub App of the owner of the session's repository, as `yesmerge.config.github_apps` says:
it appends the variables of `app_variables` to the file that `CLAUDE_ENV_FILE` names, with an `unset`
of each token variable of gh that the session holds. Claude Code runs that file before each Bash
command of the session, so the session's own `gh` calls and `git push` run as the App. The hook writes
the lines before it asks for a renewal of the token. So after a failed renewal, the session uses the
last token while it lives, then fails with `HTTP 401`, and never writes as the human.

A session can start in a folder without a repository of an owner with an App, such as the parent
folder of the checkout, and enter such a repository later. The hook then writes the lines of
`folder_exports`, which pick the App by the repository of the shell's folder, at the start of each Bash
command and after each `cd` in the command, and at a `gh` call by the repository of its arguments. The event CwdChanged of Claude Code cannot do this job,
because the next Bash command does not wait for its hook. A `git -C <the checkout> push` from a folder
outside the repository still signs in as the human, and it writes no comment.

The hook writes nothing when this machine has no App, and when the session already runs with the App,
such as a worker. When Claude Code names no such file, or the hook cannot write it, the hook gives the agent
`UNEXPORTED_APP_LINE`. A failed step appends its error to the month's hook log, and the hook still exits
0. The run of the plugin's hook steps aside while the session's user settings file holds the
`SessionStart` entry, as `yesmerge.domain.session_hooks` says.

Before the App, each run takes the upgrade steps of `yesmerge.hooks.upgrade_steps`, also a run that
steps aside. The hook prints at most one JSON object: the line of the upgrade steps for the human goes
into `systemMessage`, and each text for the agent into `additionalContext`, which Claude Code adds to
the session's context."""

import json
import os
import shlex
from collections.abc import Iterable, Mapping
from pathlib import Path

from yesmerge.config import load_machine_config
from yesmerge.config.github_apps import GH_TOKEN_VARIABLES, app_folder, app_variables, registered_apps
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.hooks.session_end import logged_failure
from yesmerge.hooks.upgrade_steps import upgrade_steps
from yesmerge.origins.git import origin_owner
from yesmerge.origins.github_app_token import renew_every_app, renewed_gh_folder

#: The variable by which Claude Code names a SessionStart hook's file of exported variables.
ENVIRONMENT_FILE_VARIABLE = "CLAUDE_ENV_FILE"
#: The shell function that gives the session the App of the repository that its argument names, such as the
#: address of a remote, `acme/widget` or `repos/acme/widget/issues`. `{cases}` holds the lines of each
#: owner. An argument with a blank, such as the text of a comment, names no repository. The case is
#: lower, as the folders of the Apps spell an owner.
_PICK_APP = """yesmerge_pick_app() {{
case "$(printf %s "$1" | tr '[:upper:]' '[:lower:]')" in
*[[:space:]]*) ;;
{cases}
esac
}}"""
_PICK_APP_OF_FOLDER = 'yesmerge_pick_app "$(git remote get-url origin 2> /dev/null)"'
#: The shell lines that pick the App after each `cd`, at each `gh` call and at once.
_PICK_APP_CALLS = (
    f'function cd {{ builtin cd "$@" && {_PICK_APP_OF_FOLDER}; }}',
    'function gh { ( for word in "$@"; do yesmerge_pick_app "$word"; done; command gh "$@" ) }',
    _PICK_APP_OF_FOLDER,
)
#: The line for the agent of a session that the hook could not give the App of `{owner}`.
UNEXPORTED_APP_LINE = (
    "The gh and git calls of this session sign in to GitHub as the human, because the session start "
    "could not give the session the GitHub App of {owner}. Post to GitHub only through yesmerge commands, "
    "which write as the App."
)


def session_start(*, plugin: bool) -> int:
    """Take the upgrade steps, give the session the App of the owner of its repository, or every App
    for a later folder, renew the token of each App given, print the lines for the human and the agent,
    and return 0 whatever happened. The run of the plugin's hook, `plugin`, gives no App while the user
    settings file runs the hook."""
    human_lines = list[str]()
    agent_lines = list[str]()
    with logged_failure("session-start"):
        if notice := upgrade_steps(plugin=plugin):
            human_lines.append(notice.human)
            agent_lines.append(notice.agent)
    with logged_failure("session-start"):
        if not (plugin and user_entry_runs("SessionStart")):
            _give_app(agent_lines)
    _print_output(human_lines, agent_lines)
    return 0


def _give_app(agent_lines: list[str]) -> None:
    """Give the session the App of the owner of its repository, or every App for a later folder, and
    renew the token of each App given. Append to `agent_lines` the line for the agent when the session
    lacks the App, before the renewal, which can raise."""
    timeout = load_machine_config().call_timeout_seconds
    owner = origin_owner(Path.cwd(), timeout)
    if owner is not None and app_folder(owner).app_file.is_file():
        agent_lines += _export(app_exports(os.environ, app_folder(owner).gh), owner)
        renewed_gh_folder(owner, timeout)
    elif owners := list(registered_apps()):
        agent_lines += _export(folder_exports(os.environ, owners), ", ".join(owners))
        renew_every_app(timeout)


def _print_output(human_lines: list[str], agent_lines: list[str]) -> None:
    """Print the one JSON object of the hook, with `human_lines` in `systemMessage` and `agent_lines`
    in `additionalContext`. Without a line, print nothing."""
    if not agent_lines:
        return
    output: dict[str, object] = {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "\n".join(agent_lines)}
    }
    if human_lines:
        output["systemMessage"] = "\n".join(human_lines)
    print(json.dumps(output))


def app_exports(environment: Mapping[str, str], gh_folder: Path) -> list[str]:
    """The shell lines that export the variables of the App whose `gh` folder is `gh_folder`, and unset
    each variable of `GH_TOKEN_VARIABLES` that `environment` holds. None when `environment` already
    holds every one of the variables and no token variable."""
    exports = app_variables(gh_folder)
    held_tokens = [name for name in GH_TOKEN_VARIABLES if name in environment]
    if not held_tokens and all(environment.get(name) == value for name, value in exports.items()):
        return []
    lines = [f"export {name}={shlex.quote(value)}" for name, value in exports.items()]
    return lines + ([f"unset {' '.join(held_tokens)}"] if held_tokens else [])


def folder_exports(environment: Mapping[str, str], owners: Iterable[str]) -> list[str]:
    """The lines for bash and zsh that run the lines of `app_exports` for the owner, among `owners` in
    lower case, of the `origin` remote of the shell's folder. The lines run them at once, and again after
    each `cd`. A `gh` call runs them for the repository that its arguments name. In a folder without such a repository they change nothing. None when `environment`
    already holds the App of each of `owners`."""
    cases = [
        line
        for owner in owners
        if (lines := app_exports(environment, app_folder(owner).gh))
        for line in (
            f"*github.com[:/]{owner}/*|{owner}/*|--repo={owner}/*|repos/{owner}/*|/repos/{owner}/*)",
            *lines,
            ";;",
        )
    ]
    return [_PICK_APP.format(cases="\n".join(cases)), *_PICK_APP_CALLS] if cases else []


def _export(lines: list[str], owners: str) -> list[str]:
    """Give the session `lines`, or return the line for the agent that the session lacks the App of
    `owners`."""
    if lines and not _exported(lines):
        return [UNEXPORTED_APP_LINE.format(owner=owners)]
    return []


def _exported(lines: list[str]) -> bool:
    """Append `lines` to the file that `ENVIRONMENT_FILE_VARIABLE` names, and return whether they are
    there. False when Claude Code names no file, or the file cannot be written, whose error goes to the
    month's hook log."""
    environment_file = os.environ.get(ENVIRONMENT_FILE_VARIABLE)
    if not environment_file:
        return False
    with logged_failure("session-start"):
        with Path(environment_file).open("a", encoding="utf-8", newline="\n") as file:
            file.write("".join(f"{line}\n" for line in lines))
        return True
    return False
