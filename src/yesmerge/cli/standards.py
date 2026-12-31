"""`yesmerge standards install`: the standards and the skills of this release, written below the home
folder, and the links of the skills for Codex and for the Antigravity CLI when the PATH finds their
CLI. While a registered project does not enable the Claude Code plugin, or does not load it, the
install also writes the old Claude Code parts. Once every registered project loads the plugin, the
install removes them, except an output style that the user settings file names. The install always
writes the entries of `SESSION_HOOKS`. Last comes the check of each registered project's instruction
files.
`yesmerge doctor` prints the warnings of this module about the installed files and the links.
`yesmerge standards link`: the markdown link of each named place of the standards, the skills and
the prompts of this release."""

import os
import re
import shutil
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import NamedTuple

from yesmerge.cli import guard_install, plugin_check, project_instructions, session_hooks_install
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.config.claude_settings import (
    OUTPUT_STYLE_KEY,
    add_entry,
    entry_hooks,
    event_entries,
    read_settings,
    remove_hooks,
    write_settings,
)
from yesmerge.config.paths import USER_SETTINGS_BELOW_HOME
from yesmerge.domain.glossary import PACKAGE
from yesmerge.domain.guard.entry import read_guard_entries
from yesmerge.domain.places import (
    DEFAULT_BRANCH_REF,
    Checkout,
    RemoteDocuments,
    checkout_package,
    markdown_link,
    places,
)
from yesmerge.domain.session_hooks import SESSION_HOOKS, SessionHookEvent
from yesmerge.domain.vendors import VENDORS
from yesmerge.hooks.message_display import HOOK_SCRIPT_NAME
from yesmerge.models import Project, YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.origins import agent_clis, git
from yesmerge.origins.command import run
from yesmerge.platform import WINDOWS_LONG_PATH_PREFIX, Platform, current_platform
from yesmerge.store.connection import DatabaseError, installed_revision, open_read_only
from yesmerge.store.projects import list_projects

#: The home folder that the install writes below.
HOME = Path.home()
_PACKAGE = Path(__file__).parent.parent
_PACKAGE_STANDARDS = _PACKAGE / "standards"
#: The folder of the package that holds one folder per skill. A package without a skill lacks it.
PACKAGE_SKILLS = _PACKAGE / "skills"
_PACKAGE_HOOK = _PACKAGE / "hooks" / HOOK_SCRIPT_NAME
#: The paths below the home folder.
_INSTALLED_FOLDER = Path(".local") / "share" / TOOL_NAME


class _SkillTool(NamedTuple):
    """An agent CLI that reads the skills of YesMerge from its own skills folder below the home folder."""

    folder: Path
    #: The program that the PATH must find before the install links the skills. None for Claude Code,
    #: whose links are old parts: the install writes them only while it keeps the old parts.
    program: str | None


#: The skills folder of Claude Code, of Codex and of the Antigravity CLI `agy`, the reviewer of the
#: vendor gemini. A run of `agy` on 2026-11-15 listed a skill of `~/.gemini/skills`.
_CLAUDE_SKILLS = _SkillTool(Path(".claude") / "skills", None)
_SKILL_TOOLS = (
    _CLAUDE_SKILLS,
    _SkillTool(Path(".codex") / "skills", VENDORS["codex"].program),
    _SkillTool(Path(".gemini") / "skills", VENDORS["gemini"].program),
)
_OUTPUT_STYLES = Path(".claude") / "output-styles"
#: The longest wait for the program `mklink` of Windows, which makes one link.
_LINK_TIMEOUT_SECONDS = 10


class _OutputStyle(NamedTuple):
    description: str
    #: The standards that the text of the output style holds, in reading order.
    standards: tuple[str, ...]


_STANDARDS_STYLE = _OutputStyle(
    description="The cycle standard, the writing standard and the coding standard of YesMerge.",
    standards=("cycle-standards.md", "writing-standards.md", "coding-standards.md"),
)
_READER_STYLE = _OutputStyle(
    description="The writing standard and the coding standard of YesMerge, for a reviewer, a challenger, "
    "an inventor and the judge.",
    standards=("writing-standards.md", "coding-standards.md"),
)
#: The output style `yesmerge-standards` loads the three standards into every Claude Code session of a
#: project whose `.claude/settings.json` names the style, or the plugin's copy
#: `yesmerge:yesmerge-standards`, with no import from outside the project.
_OUTPUT_STYLES_BY_NAME = {
    "plain-writing": _OutputStyle(
        description="The writing standard of YesMerge, which governs every text the agent writes for the human.",
        standards=("writing-standards.md",),
    ),
    f"{TOOL_NAME}-standards": _STANDARDS_STYLE,
    f"{TOOL_NAME}-reader": _READER_STYLE,
}
_INSTALL_COMMAND = "`yesmerge standards install`"
#: The start of the line that names why the install keeps the old Claude Code parts.
_KEPT = "old Claude Code parts kept:"
#: Each platform on which a session can run without a hook of the plugin, and why. There the user
#: settings file keeps the guard's entry and the `MessageDisplay` entry, which the plugin's hooks
#: leave to it.
_PLATFORMS_THAT_KEEP_OLD_PARTS: dict[Platform, str] = {
    "windows": (
        "on native Windows without Git for Windows, Claude Code runs the plugin's guard through PowerShell, "
        "so only the exec-form guard entry of the user settings file runs there"
    ),
    "wsl": "no check has shown that a WSL2 session of the Desktop app runs the plugin's hooks",
}
_MESSAGE_DISPLAY_EVENT = "MessageDisplay"
#: The command of the hook's entry. The settings file that `yesmerge init` writes holds the same
#: command, and Claude Code runs a hook that two settings files hold alike once.
MESSAGE_DISPLAY_COMMAND = f'sh "$HOME/{(_INSTALLED_FOLDER / "hooks" / _PACKAGE_HOOK.name).as_posix()}"'
_MESSAGE_DISPLAY_TIMEOUT_SECONDS = 10


def output_style_standards(name: str) -> tuple[str, ...]:
    """The file names of the standards that the text of the output style `name` holds, in reading order.
    The name of the plugin's copy, such as `yesmerge:yesmerge-reader`, names the same text."""
    return _OUTPUT_STYLES_BY_NAME[name.removeprefix(f"{TOOL_NAME}:")].standards


def install(home: Path | None) -> int:
    """Write the installed files below `home`, by default the home folder, and link each skill for
    Codex and for the Antigravity CLI when the PATH finds their CLI. While `old_parts_reasons` names a
    reason, print each reason, and write the old Claude Code parts: the links of the skills for Claude
    Code, the hook's script, the output styles, the hook's `MessageDisplay` entry and the guard's
    entry. Otherwise remove the old parts, except the output style of `_selected_output_style`, which
    gets the text of this release. Then write each entry of `SESSION_HOOKS`. Before anything is written,
    refuse a path of a link that exists and is not a link into the installed folder. A user settings file that is not JSON settings
    is refused before anything is written. Last, print the warnings of the check of each registered
    project's instruction files, and `yesmerge doctor` as the next step."""
    home = (home or HOME).expanduser().resolve()
    reasons = old_parts_reasons()
    tools = _linked_tools(keep_old_parts=bool(reasons))
    links = _skill_links(home, tools)
    _refuse_foreign_paths(links, home)
    settings_path = home / USER_SETTINGS_BELOW_HOME
    read_settings(settings_path)
    write_files(_standards(home))
    _replace_skill_folders(home)
    _replace_links(home, links)
    for tool in _SKILL_TOOLS:
        if tool not in tools and tool.program is not None:
            print(
                f"skipped: the links in {home / tool.folder}, because the PATH does not find `{tool.program}`; "
                f"after you install `{tool.program}`, run {_INSTALL_COMMAND} again"
            )
    if reasons:
        for reason in reasons:
            print(f"{_KEPT} {reason}")
        write_files(_hook(home))
        write_files(_output_styles(home))
        _add_message_display_entry(settings_path)
        guard_install.write_entry(settings_path)
    else:
        selected_style = _selected_output_style(home)
        for path in selected_style:
            print(f"output style kept: the key {OUTPUT_STYLE_KEY} of {settings_path} names {path.stem}")
        write_files(selected_style)
        remove_old_parts(home, kept_events=tuple(SESSION_HOOKS), kept_files=tuple(selected_style))
    session_hooks_install.write_entries(settings_path)
    for line in _registered_project_warnings():
        print(line)
    print(f"next: run `{TOOL_NAME} doctor`, which checks the programs and the sign-ins that YesMerge needs")
    return 0


def link(names: Sequence[str]) -> int:
    """Print the markdown link of each place that a name of `names` names, one link per line, in the
    order of `names`. Inside a checkout of YesMerge's repository, such as a worktree, the places come
    from the checkout's documents. The link holds the file's path below the checkout and the line,
    which the desktop app opens in the primary checkout. When the primary checkout lacks the document
    or holds another text of it, the link holds the file on GitHub at the checkout's branch, or at its
    commit when its HEAD is detached. Elsewhere the places come from the installed release, and the
    link holds the file on GitHub. A name that names no place raises before anything is printed."""
    machine = load_machine_config()
    found = git.top_folder_and_branch(Path.cwd(), machine.call_timeout_seconds)
    package = checkout_package(None if found is None else found[0])
    checkout = None if found is None or package is None else _checkout(*found, machine)
    release = RemoteDocuments(
        repository=machine.supervisor.home_repository, ref=installed_revision() or DEFAULT_BRANCH_REF
    )
    links = list[str]()
    for name in names:
        matches = places(name, package or PACKAGE)
        if not matches:
            raise YesMergeError(
                f"no heading, stage step, paragraph lead, table row or term named {name!r} "
                "in the standards, the skills and the prompts"
            )
        links += [markdown_link(place, checkout, release) for place in matches]
    print("\n".join(links))
    return 0


def _checkout(top: Path, branch: str | None, machine: MachineConfig) -> Checkout:
    """The checkout of YesMerge's repository whose top folder is `top`, on `branch`, or on its HEAD's
    commit when `branch` is None. The checkout's documents on GitHub are in the home repository of
    the supervisor of `machine`."""
    timeout = machine.call_timeout_seconds
    return Checkout(
        top_folder=top,
        primary_checkout=git.primary_checkout(top, timeout),
        on_github=RemoteDocuments(
            repository=machine.supervisor.home_repository, ref=branch or git.head_commit(top, timeout)
        ),
    )


def warnings(keep_old_parts: bool) -> list[str]:
    """One line for each installed file that is missing or differs from the file of the package, and
    one line for each link of a skill that an install would write and that does not point at its
    installed folder. With `keep_old_parts`, the old Claude Code parts count among the installed files
    and the links, and one more line says when the user settings file lacks the hook's
    `MessageDisplay` entry. Without `keep_old_parts`, the output style of `_selected_output_style`
    counts among the installed files. One more line names each missing entry of
    `SESSION_HOOKS`."""
    found: list[str] = []
    try:
        old_files = _hook(HOME) | _output_styles(HOME) if keep_old_parts else _selected_output_style(HOME)
    except YesMergeError as error:
        old_files = dict[Path, bytes]()
        found.append(f"warning: {error}")
    for path, content in (_standards(HOME) | skill_files(HOME) | old_files).items():
        if not path.is_file():
            found.append(f"warning: the installed file {path} is missing; {_INSTALL_COMMAND} writes it")
        elif path.read_bytes() != content:
            found.append(
                f"warning: the installed file {path} differs from the file of this release; "
                f"{_INSTALL_COMMAND} replaces it"
            )
    found += [
        f"warning: the skill link {link} does not point at {target}; {_INSTALL_COMMAND} links it"
        for link, target in _skill_links(HOME, _linked_tools(keep_old_parts)).items()
        if not _points_into_installed(link, HOME, target.relative_to(HOME / _INSTALLED_FOLDER))
    ]
    settings_path = HOME / USER_SETTINGS_BELOW_HOME
    if keep_old_parts:
        found += _message_display_warnings(settings_path)
    # Each check gives the same line for a settings file that cannot be read.
    return list(dict.fromkeys(found + session_hooks_install.warnings(settings_path)))


def release_documents() -> dict[Path, bytes]:
    """Each standard and each skill file of this release, by its path below the installed folder, such
    as `skills/messages-to-the-human/SKILL.md`, with its content."""
    installed_folder = HOME / _INSTALLED_FOLDER
    return {
        path.relative_to(installed_folder): content for path, content in (_standards(HOME) | skill_files(HOME)).items()
    }


def old_parts_reasons() -> list[str]:
    """One reason for each registered project that keeps the old Claude Code parts, as
    `plugin_check.old_parts_reasons` gives it. A database or a machine config that cannot be read gives
    one reason, so the old parts stay. A `platform_reason` is the one reason, whatever the registered
    projects enable. An empty list means that the old parts can go."""
    reason = platform_reason()
    if reason is not None:
        return [reason]
    try:
        projects = registered_projects()
        if not projects:
            return []
        timeout = load_machine_config().call_timeout_seconds
    except (DatabaseError, YesMergeError) as error:
        return [f"no registered project was checked: {error}"]
    return plugin_check.old_parts_reasons(projects, timeout)


def platform_reason() -> str | None:
    """Why this platform keeps the old Claude Code parts, as `_PLATFORMS_THAT_KEEP_OLD_PARTS` names
    it, or None on a platform whose every session loads the plugin's hooks."""
    return _PLATFORMS_THAT_KEEP_OLD_PARTS.get(current_platform())


def registered_projects() -> list[Project]:
    """Each registered project. No database means that no project is registered. A database that
    cannot be read raises `DatabaseError`."""
    try:
        with open_read_only() as connection:
            return list_projects(connection)
    except YesMergeError:
        # `open_read_only` raises YesMergeError only for a missing database file.
        return []


def _registered_project_warnings() -> list[str]:
    """The warnings of the check of the instruction files of each registered project, against the files
    of this release. No database means that no project is registered, so the call prints nothing. A
    database that cannot be read, or a project whose files the check cannot read, gives one line
    instead."""
    try:
        projects = registered_projects()
    except DatabaseError as error:
        return [f"warning: no registered project was checked: {error}"]
    documents = release_documents()
    found = list[str]()
    for project in projects:
        try:
            found += project_instructions.warnings(project.primary_checkout, documents)
        except YesMergeError as error:
            found.append(f"warning: {project.repo} was not checked: {error}")
    return found


def _add_message_display_entry(settings_path: Path) -> None:
    """Give the settings file one hook that runs `MESSAGE_DISPLAY_COMMAND` on `MessageDisplay`, so
    every session of the OS user runs the hook once. The install finds the hook by the file name of
    the hook's script, so a command of either folder of the tool counts. The first such hook gets the
    command of this release, and the install removes each other such hook. A file without such a hook
    gets a new entry, and a file whose one such hook runs the command already stays as it is. The file
    is read right before the write, so a change that Claude Code saved during the install stays."""
    settings = read_settings(settings_path)
    hooks = _message_display_hooks(settings)
    if [hook.get("command") for hook in hooks] == [MESSAGE_DISPLAY_COMMAND]:
        print(f"the {_MESSAGE_DISPLAY_EVENT} entry is present in {settings_path}")
        return
    if hooks:
        hooks[0]["command"] = MESSAGE_DISPLAY_COMMAND
        remove_hooks(settings, _MESSAGE_DISPLAY_EVENT, hooks[1:])
        change = f"rewrote the {_MESSAGE_DISPLAY_EVENT} entry in {settings_path}"
    else:
        hook = {"type": "command", "command": MESSAGE_DISPLAY_COMMAND, "timeout": _MESSAGE_DISPLAY_TIMEOUT_SECONDS}
        add_entry(settings, _MESSAGE_DISPLAY_EVENT, {"hooks": [hook]})
        change = f"added the {_MESSAGE_DISPLAY_EVENT} entry to {settings_path}"
    write_settings(settings_path, settings)
    print(change)


def _message_display_hooks(settings: dict[str, object]) -> list[dict[str, object]]:
    """Each command hook of a `MessageDisplay` entry whose command names the file of the hook's script,
    in the order of the file. Claude Code ignores a hook without a `type`."""
    return [
        hook
        for entry in event_entries(settings, _MESSAGE_DISPLAY_EVENT)
        for hook in entry_hooks(entry)
        if hook.get("type") == "command" and _PACKAGE_HOOK.name in str(hook.get("command", ""))
    ]


def old_parts(home: Path) -> list[str]:
    """One line per old Claude Code part below `home` that `remove_old_parts` would remove, by a read
    only. A user settings file that is not JSON settings is refused."""
    settings_path = home / USER_SETTINGS_BELOW_HOME
    settings, guard_entries = read_guard_entries(settings_path)
    entries = [
        f"the {name} entry of {settings_path}"
        for name, present in ((_MESSAGE_DISPLAY_EVENT, _message_display_hooks(settings)), ("guard", guard_entries))
        if present
    ] + [f"the {event} entry of {settings_path}" for event in session_hooks_install.present_events(settings)]
    return [*map(str, _old_part_paths(home)), *entries]


def _old_part_paths(home: Path) -> list[Path]:
    """Each link of the skills folder of Claude Code that points into the installed skills folder, and
    the hook's script and each output style that exists."""
    files = [path for path in (*_hook(home), *_output_styles(home)) if path.is_file()]
    return [*_links_into_installed(home, [_CLAUDE_SKILLS]), *files]


def reviewer_skill_links(home: Path) -> list[Path]:
    """Each link of the skills folder of Codex and of the Antigravity CLI that points into the
    installed skills folder."""
    return _links_into_installed(home, [tool for tool in _SKILL_TOOLS if tool.program is not None])


def _links_into_installed(home: Path, tools: Iterable[_SkillTool]) -> list[Path]:
    """Each link of the skills folder of each of `tools` that points into the installed skills folder."""
    return [
        path
        for tool in tools
        for path in sorted((home / tool.folder).glob("*"))
        if _points_into_installed(path, home, Path("skills"))
    ]


def installed_folder(home: Path) -> Path:
    """The folder below `home` that holds the installed standards and skills."""
    return home / _INSTALLED_FOLDER


def remove_old_parts(home: Path, kept_events: Sequence[SessionHookEvent] = (), kept_files: Sequence[Path] = ()) -> None:
    """Remove each link of the skills folder of Claude Code that points into the installed skills
    folder, the hook's script and the output styles except `kept_files`, each hook's `MessageDisplay`
    entry, the guard's entry, and the `SessionStart`, the `Stop` and the `SessionEnd` entry except those
    of `kept_events`. Print one line per removed thing. The user settings file is read right before its
    write, as `_add_message_display_entry` reads it."""
    for path in _old_part_paths(home):
        if path in kept_files:
            continue
        path.unlink()
        print(f"removed: {path}")
    settings_path = home / USER_SETTINGS_BELOW_HOME
    settings = read_settings(settings_path)
    message_display_hooks = _message_display_hooks(settings)
    remove_hooks(settings, _MESSAGE_DISPLAY_EVENT, message_display_hooks)
    removed = [_MESSAGE_DISPLAY_EVENT] if message_display_hooks else []
    removed += ["guard"] if guard_install.remove_entry(settings) else []
    removed += session_hooks_install.remove_entries(settings, kept_events)
    if not removed:
        return
    write_settings(settings_path, settings)
    for name in removed:
        print(f"removed the {name} entry from {settings_path}")


def _message_display_warnings(settings_path: Path) -> list[str]:
    """One line when the user settings file lacks the hook's entry."""
    try:
        settings = read_settings(settings_path)
    except YesMergeError as error:
        return [f"warning: {error}"]
    if _runs_message_display_hook(settings):
        return []
    return [
        f"warning: {settings_path} lacks the {_MESSAGE_DISPLAY_EVENT} entry of YesMerge; {_INSTALL_COMMAND} adds it"
    ]


def _runs_message_display_hook(settings: dict[str, object]) -> bool:
    """Whether a `MessageDisplay` entry holds a command hook that runs exactly `MESSAGE_DISPLAY_COMMAND`.
    Claude Code runs one command that the user file and a project file hold alike once, runs two
    different commands twice, and ignores a hook without a `type`."""
    return any(
        hook.get("type") == "command" and hook.get("command") == MESSAGE_DISPLAY_COMMAND
        for entry in event_entries(settings, _MESSAGE_DISPLAY_EVENT)
        for hook in entry_hooks(entry)
    )


def _refuse_foreign_paths(links: Iterable[Path], home: Path) -> None:
    """Refuse each path of a link that exists and is not a link into the installed folder."""
    foreign = [
        link for link in links if (_is_link(link) or link.exists()) and not _points_into_installed(link, home, Path())
    ]
    if foreign:
        raise YesMergeError(
            f"{', '.join(map(str, foreign))} exists and is not a link into {home / _INSTALLED_FOLDER}; "
            f"move it away and run {_INSTALL_COMMAND} again"
        )


def _points_into_installed(path: Path, home: Path, below: Path) -> bool:
    """Whether `path` is a link whose target is inside the folder `below` of the installed folder."""
    if not _is_link(path):
        return False
    target = str(path.readlink()).removeprefix(WINDOWS_LONG_PATH_PREFIX)
    return Path(os.path.normpath(path.parent / target)).is_relative_to(home / _INSTALLED_FOLDER / below)


def _is_link(path: Path) -> bool:
    """Whether the path is a symbolic link, or a directory junction of Windows."""
    return path.is_symlink() or path.is_junction()


def _make_link(link: Path, target: Path) -> None:
    """Link `link` to the folder `target`. Windows gets a directory junction, because a symbolic link
    there needs Developer Mode."""
    if current_platform() == "windows":
        run(["cmd", "/c", "mklink", "/J", str(link), str(target)], _LINK_TIMEOUT_SECONDS)
    else:
        link.symlink_to(target, target_is_directory=True)


def _replace_skill_folders(home: Path) -> None:
    """Write the skill folders of the package, in place of every installed skill folder. The new tree
    goes to `skills.new` first, and two renames swap it in. A session that reads a skill during the
    install finds the old tree or the new tree, except in the gap between the two renames. A failed
    write leaves the installed tree as it was."""
    installed_skills = home / _INSTALLED_FOLDER / "skills"
    new_skills = installed_skills.with_name("skills.new")
    old_skills = installed_skills.with_name("skills.old")
    for leftover in (new_skills, old_skills):
        if leftover.exists():
            shutil.rmtree(leftover)
    write_files(
        {new_skills / path.relative_to(installed_skills): content for path, content in skill_files(home).items()}
    )
    if installed_skills.exists():
        installed_skills.rename(old_skills)
    if new_skills.exists():
        new_skills.rename(installed_skills)
        print(f"moved: {new_skills} to {installed_skills}")
    if old_skills.exists():
        shutil.rmtree(old_skills)


def _replace_links(home: Path, links: Mapping[Path, Path]) -> None:
    """Remove each link of a tool's skills folder that points into the installed skills folder and
    names no skill of the package. Only an install creates such a link. A tool whose CLI the PATH does
    not find keeps its links of the package's skills, because the PATH of the install can lack a CLI
    that the PATH of a reviewer run finds.
    Then link each skill of the package. A rename of a new link replaces each link, so a session that
    reads a skill never finds the link missing. On Windows a rename cannot replace a junction, so the
    old junction goes first, and a session that reads the skill in that moment fails to load it once."""
    skills = set(_skill_names())
    for tool in _SKILL_TOOLS:
        for path in (home / tool.folder).glob("*"):
            if path.name not in skills and _points_into_installed(path, home, Path("skills")):
                path.unlink()
    for link, target in links.items():
        link.parent.mkdir(parents=True, exist_ok=True)
        new_link = link.with_name(f".{link.name}.new")
        new_link.unlink(missing_ok=True)
        _make_link(new_link, target)
        if current_platform() == "windows":
            link.unlink(missing_ok=True)
        new_link.replace(link)
        print(f"linked: {link}")


def _standards(home: Path) -> dict[Path, bytes]:
    return {
        home / _INSTALLED_FOLDER / source.name: source.read_bytes()
        for source in sorted(_PACKAGE_STANDARDS.glob("*.md"))
    }


def _skill_names() -> list[str]:
    if not PACKAGE_SKILLS.is_dir():
        return []
    return sorted(folder.name for folder in PACKAGE_SKILLS.iterdir() if (folder / "SKILL.md").is_file())


def skill_files(home: Path) -> dict[Path, bytes]:
    """Each file that an install writes for the skills, at its installed path under `home`, with its
    content. The mapping holds only the files of a folder that holds a `SKILL.md`."""
    return {
        home / _INSTALLED_FOLDER / "skills" / source.relative_to(PACKAGE_SKILLS): source.read_bytes()
        for skill in _skill_names()
        for source in sorted((PACKAGE_SKILLS / skill).rglob("*"))
        if source.is_file()
    }


def _linked_tools(keep_old_parts: bool) -> list[_SkillTool]:
    """The tools whose skills folder the install links: Claude Code with `keep_old_parts`, and each
    other tool whose CLI the PATH of this process finds."""
    return [
        tool
        for tool in _SKILL_TOOLS
        if (keep_old_parts if tool.program is None else agent_clis.on_the_path(tool.program, os.environ))
    ]


def _skill_links(home: Path, tools: Iterable[_SkillTool]) -> dict[Path, Path]:
    """The link of each skill in the skills folder of each of `tools`, with the installed folder it
    points at."""
    return {
        home / tool.folder / skill: home / _INSTALLED_FOLDER / "skills" / skill
        for tool in tools
        for skill in _skill_names()
    }


def _hook(home: Path) -> dict[Path, bytes]:
    return {home / _INSTALLED_FOLDER / "hooks" / _PACKAGE_HOOK.name: _PACKAGE_HOOK.read_bytes()}


def _output_styles(home: Path) -> dict[Path, bytes]:
    return output_styles_in(home / _OUTPUT_STYLES)


def _selected_output_style(home: Path) -> dict[Path, bytes]:
    """The output style of YesMerge that the user settings file names, by its file, or nothing when the
    file names no such style. A session outside a YesMerge project loads no plugin, so only a file of
    the user's output styles folder gives it the style. A style whose name another file of the folder
    holds, such as a copy that the human made, needs no file of YesMerge."""
    selected = read_settings(home / USER_SETTINGS_BELOW_HOME).get(OUTPUT_STYLE_KEY)
    return {
        path: content
        for path, content in _output_styles(home).items()
        if path.stem == selected and not _another_file_holds_style(path)
    }


def _another_file_holds_style(path: Path) -> bool:
    """Whether the front matter of a file beside `path`, other than a link to `path`, has a `name:`
    line with the name of the output style of `path`. Claude Code finds a style by that line, whatever
    the file's name."""
    name_line = re.compile(
        rf"""\A---\n(?:(?!---$).*\n)*name:[ \t]*["']?{re.escape(path.stem)}["']?[ \t]*$""", re.MULTILINE
    )
    return any(
        name_line.match(other.read_text(encoding="utf-8", errors="replace"))
        for other in path.parent.glob("*.md")
        if other.is_file() and other.resolve() != path.resolve()
    )


def output_styles_in(folder: Path) -> dict[Path, bytes]:
    """The text of each output style, by its file in `folder`, such as the plugin's folder
    `plugin/output-styles`."""
    return {
        folder / f"{name}.md": _front_matter(name, style.description) + _joined_standards(style.standards)
        for name, style in _OUTPUT_STYLES_BY_NAME.items()
    }


def _front_matter(name: str, description: str) -> bytes:
    return f"---\nname: {name}\ndescription: {description}\nkeep-coding-instructions: true\n---\n\n".encode()


def _joined_standards(standard_names: Iterable[str]) -> bytes:
    return b"\n".join((_PACKAGE_STANDARDS / standard).read_bytes() for standard in standard_names)


def write_files(files: dict[Path, bytes]) -> None:
    """Write each file of `files` with its content, and print its path."""
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        print(f"wrote: {path}")
