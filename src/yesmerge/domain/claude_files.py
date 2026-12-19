"""The rules of `yesmerge claude-file write`: which files of a worktree the command writes, and which
front matter of a Markdown file it refuses. A headless worker runs the command when Claude Code refuses
its own write of such a file, because every worker runs in the permission mode `dontAsk`."""

from typing import cast

import yaml

from yesmerge.models import YesMergeError

#: The folders of a worktree, relative to its top folder, whose Markdown files Claude Code loads as a
#: skill, a command or a subagent, with their front matter.
CLAUDE_CODE_FOLDERS = (".claude/skills/", ".claude/commands/", ".claude/agents/")
#: The folders below which the command writes a file, and the single files that it writes. A settings
#: file, such as `.claude/settings.json`, is in neither: it holds the hooks and the permission rules of
#: each session that starts in the worktree, which loads the file before the human reads the PR.
WRITABLE_FOLDERS = (*CLAUDE_CODE_FOLDERS, ".github/")
WRITABLE_FILES = (".pre-commit-config.yaml",)
#: The front-matter keys that give a skill, a command or a subagent permissions, hooks or programs of
#: its own, as the settings files give them to a session.
REFUSED_KEYS = ("allowed-tools", "hooks", "permissionMode", "mcpServers")
#: The line that opens and closes the front matter of a Markdown file.
FRONT_MATTER_FENCE = "---"
_MARKDOWN_SUFFIX = ".md"
#: The character that an editor may write before the first line of a text file.
_BYTE_ORDER_MARK = "\ufeff"


def check_path(relative: str) -> None:
    """Raise unless `relative`, a path below the top folder of the worktree, is a file of
    `WRITABLE_FILES` or lies below a folder of `WRITABLE_FOLDERS`."""
    if relative not in WRITABLE_FILES and not relative.startswith(WRITABLE_FOLDERS):
        raise YesMergeError(
            f"{relative} lies outside {', '.join((*WRITABLE_FOLDERS, *WRITABLE_FILES))}; the command writes no "
            "other file, such as a settings file"
        )


def check_front_matter(relative: str, text: str) -> None:
    """Raise when `text`, the content of the Markdown file at `relative`, holds front matter that does
    not parse or that sets a key of `REFUSED_KEYS`. Claude Code reads no front matter of a file that
    is not Markdown or that lies outside `CLAUDE_CODE_FOLDERS`, such as an issue template."""
    if not relative.startswith(CLAUDE_CODE_FOLDERS) or not relative.lower().endswith(_MARKDOWN_SUFFIX):
        return
    lines = text.removeprefix(_BYTE_ORDER_MARK).splitlines()
    if not lines or lines[0].rstrip() != FRONT_MATTER_FENCE:
        return
    end = next((number for number, line in enumerate(lines[1:], 1) if line.rstrip() == FRONT_MATTER_FENCE), None)
    if end is None:
        raise YesMergeError(f"the front matter of {relative} has no closing {FRONT_MATTER_FENCE} line")
    try:
        front_matter: object = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as error:
        raise YesMergeError(f"the front matter of {relative} is no YAML: {error}") from error
    if front_matter is None:
        return
    if not isinstance(front_matter, dict):
        raise YesMergeError(f"the front matter of {relative} is no mapping of keys")
    keys = {str(key) for key in cast(dict[object, object], front_matter)}
    refused = [key for key in REFUSED_KEYS if key in keys]
    if refused:
        raise YesMergeError(
            f"the front matter of {relative} sets {', '.join(refused)}, which give the file permissions, hooks or "
            "programs of its own; leave the key out, or ask the human to place the file"
        )
