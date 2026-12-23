"""The files `yesmerge init` writes into a project, the sample project of `yesmerge sample create`,
and the functions that write them."""

import copy
import json
import re
import shutil
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, cast

from yesmerge.config.claude_settings import read_settings, write_settings
from yesmerge.domain.instruction_text import INSTALLED_ROOT
from yesmerge.models import YesMergeError
from yesmerge.project import PROJECT_CONFIG_FILE
from yesmerge.prompts import PACKAGE_PROMPTS, filled_prompt

_FOLDER = Path(__file__).parent
_CONFIG_TEMPLATE = _FOLDER / PROJECT_CONFIG_FILE
#: The template of `.claude/settings.json`, which enables the plugin and names the output style.
SETTINGS_TEMPLATE = _FOLDER / "claude_settings.json"
_CLAUDE_TEMPLATE = PACKAGE_PROMPTS / "init" / "claude_instructions.md"
#: A markdown file below the installed folder, such as a standard of a reading list.
_INSTALLED_FILE = re.compile(re.escape(INSTALLED_ROOT) + r"[\w./-]+\.md")
#: The template of `AGENTS.md`, which `yesmerge init` fills with the placeholder of the building blocks.
AGENTS_TEMPLATE = PACKAGE_PROMPTS / "init" / "agents_instructions.md"
#: The text that `AGENTS.md` holds in place of the project's list of building blocks, for Claude to
#: replace. No key of `yesmerge.toml` names the list.
BUILDING_BLOCKS_PLACEHOLDER = "<the path of the list>"
#: The rules for the Python code of a project. `yesmerge doctor --project` names the file while a
#: project with Python code names no `[review] coding_standards`, for a copy into the project's own file.
PYTHON_CONVENTIONS_TEMPLATE = _FOLDER / "conventions" / "python.md"
#: Each template file, and the path in the project it becomes. The instruction files are prompts,
#: so they live in `yesmerge.prompts`.
TEMPLATE_TARGETS: dict[Path, Path] = {
    _CONFIG_TEMPLATE: Path(PROJECT_CONFIG_FILE),
    SETTINGS_TEMPLATE: Path(".claude") / "settings.json",
    _CLAUDE_TEMPLATE: Path("CLAUDE.md"),
    AGENTS_TEMPLATE: Path("AGENTS.md"),
}


#: The folder of each sample project, by its language. The Python sample's folder holds no
#: `__init__.py`, so YesMerge's coverage skips the sample's own Python package.
SAMPLE_FOLDERS = {"python": _FOLDER / "sample", "go": _FOLDER / "sample_go"}
#: The name of each git file of a sample in the package, and its name in the sample. A file named
#: `.gitignore` or `.gitattributes` in the package would also apply to the git of the YesMerge
#: repository. Only the Go sample has a `gitattributes`.
SAMPLE_RENAMES = {"gitignore": ".gitignore", "gitattributes": ".gitattributes"}
#: The files that a run of the sample's tests or checks leaves in the package, which the copy leaves out.
_SAMPLE_RUN_FILES = shutil.ignore_patterns(
    "__pycache__", ".pytest_cache", ".ruff_cache", ".coverage", "coverage.xml", "cover.out"
)


def agents_instructions(building_blocks: str = BUILDING_BLOCKS_PLACEHOLDER) -> str:
    """The text of `AGENTS.md`: the reading list, and `building_blocks`, which names the list of
    building blocks."""
    return filled_prompt("init/agents_instructions.md", building_blocks=building_blocks)


def write_sample(folder: Path, language: str) -> None:
    """Copy the sample project of `language`, a key of `SAMPLE_FOLDERS`, into `folder`, which must not
    exist yet."""
    shutil.copytree(SAMPLE_FOLDERS[language], folder, ignore=_SAMPLE_RUN_FILES)
    for name_in_package, name_in_sample in SAMPLE_RENAMES.items():
        if (folder / name_in_package).exists():
            (folder / name_in_package).rename(folder / name_in_sample)


class TemplateOutcome(StrEnum):
    """What `write_template_files` did with one target, in the words that `yesmerge init` prints."""

    WROTE = "wrote"
    MERGED = "merged the template into"
    KEPT = "kept, it exists"


class TemplateWrite(NamedTuple):
    path: Path
    outcome: TemplateOutcome
    #: Each dotted key, such as `outputStyle`, whose own value the project's settings file keeps in
    #: place of the template's value, with the template's value.
    kept_settings: dict[str, object]


class _Merge(NamedTuple):
    #: The new text of the target, or `None` when the merge writes no text. The target keeps its text
    #: when both `text` and `settings` are `None`.
    text: str | None
    kept_settings: dict[str, object]
    #: The merged settings of an existing settings file that the merge changes, which `write_settings`
    #: writes.
    settings: dict[str, object] | None = None


def write_template_files(folder: Path) -> list[TemplateWrite]:
    """Write each template into the working tree at `folder`, or merge it into the existing target as
    `_merged` says, and return what this call did with each target."""
    if not (folder / ".git").exists():
        raise YesMergeError(f"{folder} is not the top folder of a git working tree")
    # Every text is ready before the first write, so a settings file that cannot be read stops the
    # command before it changes any file.
    merges = {folder / target: _merged(folder, template, target) for template, target in TEMPLATE_TARGETS.items()}
    _refuse_shared_files(merges)
    # A target that an earlier write of this call created through a link still counts as new, so
    # `open("x")` fails loud where a merge would replace that write.
    new_files = {path for path in merges if not path.exists()}
    writes = list[TemplateWrite]()
    for path, merge in merges.items():
        if merge.settings is not None:
            outcome = TemplateOutcome.MERGED
            write_settings(path, merge.settings)
        elif merge.text is None:
            outcome = TemplateOutcome.KEPT
        elif path not in new_files:
            outcome = TemplateOutcome.MERGED
            path.write_text(merge.text, encoding="utf-8")
        else:
            outcome = TemplateOutcome.WROTE
            # A link to a missing file takes up the path, so the new file goes to the link's target.
            new_file = path.resolve()
            new_file.parent.mkdir(parents=True, exist_ok=True)
            with new_file.open("x", encoding="utf-8") as file:
                file.write(merge.text)
        writes.append(TemplateWrite(path, outcome, merge.kept_settings))
    return writes


def _refuse_shared_files(merges: dict[Path, _Merge]) -> None:
    """Refuse two merges that would write one file through a link, such as a `yesmerge.toml` that
    links to `AGENTS.md`, because the second write would replace the first. The comparison ignores
    case, because the usual volume of macOS or Windows ignores it."""
    targets_by_file = dict[str, list[str]]()
    for path, merge in merges.items():
        if merge.text is not None or merge.settings is not None:
            targets_by_file.setdefault(str(path.resolve()).casefold(), []).append(str(path))
    shared = [" and ".join(targets) for targets in targets_by_file.values() if len(targets) > 1]
    if shared:
        raise YesMergeError(
            f"two templates of `yesmerge init` would go to one file through a link: {'; '.join(shared)}"
        )


def _merged(folder: Path, template: Path, target: Path) -> _Merge:
    """The text of `target` after the merge of `template`. A missing target gets the whole template.
    An existing `yesmerge.toml` stays as it is. Each other existing target keeps its own text and
    gains the template's part that it lacks."""
    path = folder / target
    template_text = agents_instructions() if template == AGENTS_TEMPLATE else template.read_text(encoding="utf-8")
    # A `CLAUDE.md` that is a link to `AGENTS.md` already loads `AGENTS.md`, also while `AGENTS.md`
    # does not exist yet.
    if template == _CLAUDE_TEMPLATE and path.resolve() == (folder / "AGENTS.md").resolve():
        return _Merge(None, {})
    if not path.exists():
        return _Merge(template_text, {})
    if template == SETTINGS_TEMPLATE:
        return _merged_settings(path, cast(dict[str, object], json.loads(template_text)))
    existing = path.read_text(encoding="utf-8")
    if template == AGENTS_TEMPLATE:
        # A file that names a file below the installed folder already holds a reading list, such as one
        # of an older release. The drift check of `yesmerge doctor --project` reports where it differs.
        return _Merge(None if _INSTALLED_FILE.search(existing) else f"{template_text}\n{existing}", {})
    if template == _CLAUDE_TEMPLATE:
        imports = template_text.strip() in (line.rstrip() for line in existing.splitlines())
        return _Merge(None if imports else f"{template_text}\n{existing}", {})
    return _Merge(None, {})


def _merged_settings(path: Path, template: dict[str, object]) -> _Merge:
    """The settings of `path` with each key of `template` that they lack, at any depth."""
    settings = read_settings(path)
    merged = copy.deepcopy(settings)
    kept = _add_missing_keys(merged, template, "")
    return _Merge(None, kept, None if merged == settings else merged)


def _add_missing_keys(settings: dict[str, object], template: dict[str, object], prefix: str) -> dict[str, object]:
    """Add to `settings` each key of `template` that `settings` lacks, at any depth. Return each dotted
    key, below `prefix`, whose value in `settings` differs from the template's value, with the
    template's value."""
    kept = dict[str, object]()
    for key, value in template.items():
        own = settings.get(key)
        if key not in settings:
            settings[key] = copy.deepcopy(value)
        elif isinstance(value, dict) and isinstance(own, dict):
            kept |= _add_missing_keys(cast(dict[str, object], own), cast(dict[str, object], value), f"{prefix}{key}.")
        elif own != value:
            kept[f"{prefix}{key}"] = value
    return kept
