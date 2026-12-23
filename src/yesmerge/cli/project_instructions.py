"""The check of a project's instruction files, which `yesmerge doctor --project` and `yesmerge
standards install` print: the references from the project's files into the installed files, the drift
of `AGENTS.md` from the template of `yesmerge init`, the keys of `yesmerge.toml` that YesMerge does
not define, and the plugin that the committed settings enable and the primary checkout does not load.
Also the setup warnings, which `yesmerge doctor --project` and `yesmerge project add` print: a
`yesmerge.toml` without `[checks]` or with the old key `[complexity] test_paths`, settings without the
output style, and a `CLAUDE.md` without the import of `AGENTS.md`."""

import json
import re
import typing
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from pydantic import BaseModel

from yesmerge.cli import plugin_check
from yesmerge.config import load_machine_config
from yesmerge.config.claude_settings import read_settings
from yesmerge.config.files import load_toml_model_without_unknown_keys
from yesmerge.domain.instruction_text import (
    INSTALLED_ROOT,
    described_parts,
    describes_a_part,
    heading_titles,
    installed_file_names,
    italic_references,
    names_any,
    normalized_title,
    prose_lines,
    sentences,
)
from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.project import NO_COMMAND, ProjectConfig, project_config_path
from yesmerge.project.templates import (
    BUILDING_BLOCKS_PLACEHOLDER,
    SETTINGS_TEMPLATE,
    TEMPLATE_TARGETS,
    agents_instructions,
)

#: The instruction files that the check starts from. The check also reads each file that one of them
#: names, and each file that such a file names.
ENTRY_FILES = ("AGENTS.md", "CLAUDE.md")
#: A path below the installed folder.
_INSTALLED_PATH = re.compile(rf"~/\.local/share/{TOOL_NAME}/([\w./-]+\.md)")
#: A project file that an instruction file includes with `@`.
_INCLUDED_FILE = re.compile(r"^@(\S+\.md)\s*$", re.MULTILINE)
#: A project file that an instruction file names as a markdown path in backticks.
_BACKTICKED_FILE = re.compile(r"`([\w./-]+\.md)`")
#: A name in a comment of `yesmerge.toml` that has the form of a key, such as `auto_daily_cap`: two or
#: more words in lower case joined by `_`, and no part of a path, a variable or a call.
#: A basic or a literal TOML string on one line, whose `#` starts no comment.
_TOML_STRING = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'')
_KEY_IN_COMMENT = re.compile(r"(?<![\w./$-])[a-z]+(?:_[a-z0-9]+)+(?![\w./(-])")
#: The key of a Claude Code settings file that names the output style.
_OUTPUT_STYLE_KEY = "outputStyle"
#: The warning of a project without `[checks]`, with `{path}` for the path of its `yesmerge.toml`.
NO_CHECKS_LINE = (
    f"warning: {{path}} sets no [checks], so `{TOOL_NAME} evidence run` refuses every PR of the project; write the "
    f"commands precommit, tests and coverage in [checks], or {NO_COMMAND} for a project without a precommit or a "
    "coverage command"
)
#: The warning of a `[checks] precommit` of `NO_COMMAND`, with `{path}` as in `NO_CHECKS_LINE`.
NO_PRECOMMIT_LINE = f"warning: [checks] precommit of {{path}} is {NO_COMMAND}, so no lint or format check runs on a PR"
#: The warning of a `[checks] coverage` of `NO_COMMAND`, with `{path}` as in `NO_CHECKS_LINE`.
NO_COVERAGE_LINE = (
    f"warning: [checks] coverage of {{path}} is {NO_COMMAND}, so the gate demands no changed-line coverage, and a "
    "PR with untested lines can merge at tier auto"
)


def warnings(checkout: Path, release_documents: Mapping[Path, bytes]) -> list[str]:
    """One line for each key of the project's config file that YesMerge does not define, for each
    name in a comment of the file that has the form of a key and names no key, for the drift of
    `AGENTS.md` from the template of `yesmerge init` that `_drift_warnings` finds, for each
    reference into the installed files that names a file or a section that this release lacks, and for
    the plugin that `plugin_check.warnings` finds. A
    checkout without a config file is refused, as `project_config_path` refuses it.
    `release_documents` holds each standard and each skill file of this release, by its path below
    the installed folder."""
    config_path = project_config_path(checkout)
    _, unknown_keys = load_toml_model_without_unknown_keys(config_path, ProjectConfig)
    key_lines = [
        f"warning: {config_path} sets {key}, which this release of YesMerge does not define" for key in unknown_keys
    ]
    return [
        *key_lines,
        *_comment_key_warnings(config_path),
        *_drift_warnings(checkout, agents_instructions()),
        *_placeholder_warnings(checkout),
        *_reference_warnings(checkout, _named_documents(release_documents)),
        *plugin_check.warnings(checkout, load_machine_config().call_timeout_seconds),
    ]


#: The warning of a `yesmerge.toml` that still sets the old key `[complexity] test_paths`.
OLD_TEST_PATHS_LINE = (
    "warning: yesmerge.toml sets [complexity] test_paths, which moved to [project] test_paths. YesMerge still "
    "reads the old key; move the patterns to [project] test_paths."
)


def setup_warnings(checkout: Path, project_config: ProjectConfig) -> list[str]:
    """The lines of `_checks_warnings` for `project_config`, the `yesmerge.toml` of the primary
    checkout `checkout`, `OLD_TEST_PATHS_LINE` while it sets `[complexity] test_paths`, one line while
    the project's settings file names another output style than the template of `yesmerge init`, and
    the lines of `_import_warnings`."""
    old_key_lines = [] if project_config.old_test_paths is None else [OLD_TEST_PATHS_LINE]
    return [
        *_checks_warnings(checkout, project_config),
        *old_key_lines,
        *_output_style_warnings(checkout),
        *_import_warnings(checkout),
    ]


def _checks_warnings(checkout: Path, project_config: ProjectConfig) -> list[str]:
    """One line while the project sets no `[checks]`, and one line for each of `[checks] precommit`
    and `[checks] coverage` that the project sets to `NO_COMMAND`."""
    path = project_config_path(checkout)
    checks = project_config.checks
    if checks is None:
        return [NO_CHECKS_LINE.format(path=path)]
    lines = [NO_PRECOMMIT_LINE] if checks.precommit_command() is None else []
    if checks.coverage_command() is None:
        lines.append(NO_COVERAGE_LINE)
    return [line.format(path=path) for line in lines]


def _output_style_warnings(checkout: Path) -> list[str]:
    """One line while the settings file of `checkout` names another output style than the template of
    `yesmerge init`, or none. A file that cannot be read or is no settings file gives one line with the
    reason."""
    expected = read_settings(SETTINGS_TEMPLATE)[_OUTPUT_STYLE_KEY]
    settings = checkout / TEMPLATE_TARGETS[SETTINGS_TEMPLATE]
    try:
        found = read_settings(settings).get(_OUTPUT_STYLE_KEY)
    except (YesMergeError, OSError) as error:
        return [f"warning: the check of the output style failed: {error}"]
    if found == expected:
        return []
    named = "no outputStyle" if found is None else f"the outputStyle {json.dumps(found)}"
    return [
        f"warning: {settings} names {named}, so a session of the project gets the standards only when it "
        f'follows the reading list of AGENTS.md; set "{_OUTPUT_STYLE_KEY}": {json.dumps(expected)} in the file'
    ]


def _import_warnings(checkout: Path) -> list[str]:
    """One line while `CLAUDE.md` of `checkout` is missing, and one line while no `@` import of it names
    `AGENTS.md` of `checkout`, unless `CLAUDE.md` is a link to `AGENTS.md`. Claude Code reads an import
    below the folder of its file, such as `@./AGENTS.md`. A file that cannot be read gives one line with
    the reason."""
    claude_instructions = checkout / "CLAUDE.md"
    if not claude_instructions.exists():
        return [f"warning: {checkout} has no CLAUDE.md, so Claude Code reads no AGENTS.md; `yesmerge init` writes it"]
    try:
        text = claude_instructions.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return [f"warning: the check of the import of AGENTS.md failed: {error}"]
    agents = (checkout / "AGENTS.md").resolve()
    imported = {(checkout / name).resolve() for name in _INCLUDED_FILE.findall(text)}
    # A `CLAUDE.md` that is a link to `AGENTS.md` loads `AGENTS.md` itself, as `yesmerge init` reads it.
    if agents in imported or claude_instructions.resolve() == agents:
        return []
    return [
        f"warning: {claude_instructions} imports no AGENTS.md, so Claude Code reads no reading list; "
        "add the line @AGENTS.md"
    ]


def _comment_key_warnings(config_path: Path) -> list[str]:
    """One line for each name in a comment of `config_path` that has the form of a key and that no
    table and no field of `ProjectConfig` holds."""
    known = _field_names(ProjectConfig)
    found = list[str]()
    for number, line in enumerate(config_path.read_text(encoding="utf-8").splitlines(), start=1):
        comment = _TOML_STRING.sub("", line).partition("#")[2]
        found += [
            f"warning: {config_path}:{number} names {name} in a comment, and YesMerge defines no key {name}"
            for name in _KEY_IN_COMMENT.findall(comment)
            if name not in known
        ]
    return found


def _field_names(model: type[BaseModel]) -> set[str]:
    """The name of each field of `model` and of each model that a field of `model` holds, at any depth."""
    held_models = {
        member
        for field in model.model_fields.values()
        for member in _annotation_members(field.annotation)
        if isinstance(member, type) and issubclass(member, BaseModel)
    }
    return set(model.model_fields).union(*map(_field_names, held_models))


def _annotation_members(annotation: object) -> Iterator[object]:
    """`annotation` and each type that it holds, such as both members of `Section | None` and the item of
    `list[Step]`, at any depth."""
    yield annotation
    for argument in typing.get_args(annotation):
        yield from _annotation_members(argument)


def _drift_warnings(checkout: Path, template: str) -> list[str]:
    """One line for the first line of `AGENTS.md` that differs from the head of `template`. The project
    writes its own text in place of the template's last paragraph, which names the list of building
    blocks, and may add lines after it."""
    agents = checkout / "AGENTS.md"
    if not agents.is_file():
        return [f"warning: {checkout} has no AGENTS.md; `yesmerge init` writes the template"]
    expected_lines = _template_head(template)
    found_lines = agents.read_text(encoding="utf-8").splitlines()
    # A line that AGENTS.md lacks compares as empty.
    compared_lines = found_lines + [""] * (len(expected_lines) - len(found_lines))
    drifted = [
        f"warning: {agents}:{number} drifts from the AGENTS.md template of `yesmerge init`, "
        f"whose line {number} reads: {expected}"
        for number, (expected, actual) in enumerate(zip(expected_lines, compared_lines, strict=False), start=1)
        if expected != actual
    ]
    return drifted[:1]


def building_blocks_named(checkout: Path) -> bool:
    """Whether the checkout's `AGENTS.md` exists and no line of it still holds the placeholder of the
    building blocks."""
    return (checkout / "AGENTS.md").is_file() and not _placeholder_warnings(checkout)


def _placeholder_warnings(checkout: Path) -> list[str]:
    """One line for each line of `AGENTS.md` that still holds the placeholder of the building blocks."""
    agents = checkout / "AGENTS.md"
    lines = agents.read_text(encoding="utf-8").splitlines() if agents.is_file() else []
    return [
        f"warning: {agents}:{number} still holds {BUILDING_BLOCKS_PLACEHOLDER}; "
        "write the path of the project's list of building blocks in its place"
        for number, line in enumerate(lines, start=1)
        if BUILDING_BLOCKS_PLACEHOLDER in line
    ]


def _template_head(template: str) -> list[str]:
    """The lines of `template` above the paragraph that holds the placeholder of the building blocks:
    the reading list and the two paragraphs after it, which every project keeps word for word."""
    above_placeholder = template[: template.index(BUILDING_BLOCKS_PLACEHOLDER)]
    return above_placeholder.rsplit("\n\n", 1)[0].splitlines()


class _InstalledDocument(NamedTuple):
    #: The texts by which a sentence names the file.
    names: tuple[str, ...]
    #: The normalized titles of the file's headings and of the parts of another text that it describes.
    titles: frozenset[str]


def _named_documents(release_documents: Mapping[Path, bytes]) -> dict[str, _InstalledDocument]:
    """Each standard and each skill file of this release, by its installed path, such as
    `~/.local/share/yesmerge/cycle-standards.md`."""
    documents = dict[str, _InstalledDocument]()
    for path, content in release_documents.items():
        names = installed_file_names(PurePosixPath(path))
        lines = prose_lines(content.decode())
        documents[names[0]] = _InstalledDocument(names, heading_titles(lines) | described_parts(lines))
    return documents


def _reference_warnings(checkout: Path, documents: Mapping[str, _InstalledDocument]) -> list[str]:
    """One line for each installed path that a project's instruction file names and that `documents`
    lacks, and for each section reference that `_section_defects` finds."""
    found = list[str]()
    for path in _instruction_files(checkout):
        lines = prose_lines(path.read_text(encoding="utf-8"))
        place = checkout / path.relative_to(checkout.resolve())
        defects = [*_missing_path_defects(lines, documents), *_section_defects(lines, documents)]
        found += [f"warning: {place}:{defect}" for defect in defects]
    return found


def _missing_path_defects(lines: tuple[str, ...], documents: Mapping[str, _InstalledDocument]) -> list[str]:
    """Each installed path that `lines` name and that `documents` lacks."""
    return [
        f"{number} names {match.group(0)}, which this release does not install"
        for number, line in enumerate(lines, start=1)
        for match in _INSTALLED_PATH.finditer(line)
        if INSTALLED_ROOT + match.group(1) not in documents
    ]


def _section_defects(lines: tuple[str, ...], documents: Mapping[str, _InstalledDocument]) -> Iterator[str]:
    """Each italic reference of a sentence that names an installed file and that matches no heading
    and no described part of the files that the sentence names, and no heading of `lines` itself."""
    own_headings = heading_titles(lines)
    for sentence in sentences(lines):
        references = italic_references(sentence.text)
        if not references or describes_a_part(sentence.text):
            continue
        targets = {path: document for path, document in documents.items() if names_any(sentence.text, document.names)}
        if not targets:
            continue
        titles = own_headings.union(*(document.titles for document in targets.values()))
        target_names = ", ".join(sorted(targets))
        yield from (
            f"{sentence.line} names *{reference}*, which matches no heading of {target_names}"
            for reference in references
            if normalized_title(reference) not in titles
        )


def _instruction_files(checkout: Path) -> list[Path]:
    """`ENTRY_FILES` of the checkout, and each markdown file of the checkout that one of the read files
    names, in the order the check meets them. An `@` include names a path below the folder of its file,
    as Claude Code reads it, and a path in backticks names a path below the checkout."""
    checkout = checkout.resolve()
    pending = [checkout / name for name in ENTRY_FILES]
    read = list[Path]()
    while pending:
        path = pending.pop(0).resolve()
        if path in read or not path.is_file() or not path.is_relative_to(checkout):
            continue
        read.append(path)
        text = path.read_text(encoding="utf-8")
        pending += [path.parent / name for name in _INCLUDED_FILE.findall(text)]
        pending += [checkout / name for name in _BACKTICKED_FILE.findall(text)]
    return read
