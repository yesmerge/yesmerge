"""The check of a project's instruction files, which `yesmerge doctor --project` and `yesmerge
standards install` print: the references from the project's files into the installed files, the drift
of `AGENTS.md` from the template of `yesmerge init`, the keys of `yesmerge.toml` that YesMerge does
not define, and the plugin that the committed settings enable and the primary checkout does not load."""

import re
import typing
from collections.abc import Iterator, Mapping
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from pydantic import BaseModel

from yesmerge.cli import plugin_check
from yesmerge.config import load_machine_config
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
from yesmerge.names import TOOL_NAME
from yesmerge.project import ProjectConfig, project_config_path
from yesmerge.project.templates import BUILDING_BLOCKS_PLACEHOLDER, agents_instructions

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
