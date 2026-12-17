"""The glossary: each term of the *Terms* sections of the standards, the skills and the prompts of the
package and of the list of a project's building blocks, with its definition and its document. `yesmerge terms` prints the glossary, and the
dashboard's Terms tab shows it."""

import re
from collections.abc import Sequence
from pathlib import Path

from yesmerge.domain.instruction_text import HEADING, normalized_title, prose_lines
from yesmerge.models import FrozenModel

PACKAGE = Path(__file__).parent.parent
#: The folders of the package whose markdown documents the glossary reads, in reading order.
DOCUMENT_FOLDERS = ("standards", "skills", "prompts")
TERMS_HEADING = "Terms"
#: The list of a project's building blocks, below the project's checkout.
PROJECT_ARCHITECTURE = Path("docs") / "architecture.md"
_TERM_LINE = re.compile(r"^- (?:the term )?\*{0,2}`?([^:`*]+?)`?\*{0,2}: (.+)$")
#: The indent of a line that continues the entry above it.
_CONTINUATION_INDENT = "  "


class TermEntry(FrozenModel):
    """One entry of a *Terms* section."""

    #: The term, without a leading "the ".
    term: str
    #: The definition, with the entry's continuation lines joined on one line.
    meaning: str
    #: The number of the entry's first line, counted from 1.
    line: int


class GlossaryEntry(FrozenModel):
    """One entry of the glossary."""

    term: str
    meaning: str
    #: The entry's document: its path below the package folder, such as `standards/cycle-standards.md`, or
    #: a project's name and `docs/architecture.md`, such as `acme/widget: docs/architecture.md`.
    document: str


def is_terms_heading(line: str) -> bool:
    """Whether `line` is the heading of a *Terms* section, whatever its level, as `normalized_title` reads
    a title."""
    heading = HEADING.match(line)
    return heading is not None and normalized_title(heading.group(1)) == TERMS_HEADING.casefold()


def terms_section_lines(lines: Sequence[str]) -> frozenset[int]:
    """The numbers, counted from 1, of the lines of each *Terms* section of the document of `lines`, each
    heading included. A section ends at the next heading."""
    found = set[int]()
    inside = False
    for number, line in enumerate(lines, start=1):
        if HEADING.match(line):
            inside = is_terms_heading(line)
        if inside:
            found.add(number)
    return frozenset(found)


def term_entries(lines: Sequence[str]) -> tuple[TermEntry, ...]:
    """Each entry of each *Terms* section of the document of `lines`."""
    found = list[TermEntry]()
    for number in sorted(terms_section_lines(lines)):
        if match := _TERM_LINE.match(lines[number - 1]):
            meaning = " ".join([match.group(2), *_continuation(lines[number:])])
            found.append(TermEntry(term=match.group(1).strip().removeprefix("the "), meaning=meaning, line=number))
    return tuple(found)


def _continuation(following: Sequence[str]) -> list[str]:
    """The indented lines at the start of `following`, stripped."""
    lines = list[str]()
    for text in following:
        if not text.startswith(_CONTINUATION_INDENT) or not text.strip():
            break
        lines.append(text.strip())
    return lines


def package_documents(package: Path = PACKAGE) -> list[Path]:
    """Each markdown document of the folders of `DOCUMENT_FOLDERS` below `package`, in reading order."""
    return [path for folder in DOCUMENT_FOLDERS for path in sorted((package / folder).rglob("*.md"))]


def glossary(projects: Sequence[tuple[str, Path]] = (), package: Path = PACKAGE) -> tuple[GlossaryEntry, ...]:
    """Each entry of the *Terms* sections of the package's documents below `package`, and of the
    `PROJECT_ARCHITECTURE` of each project of `projects`, given by its name and its checkout, in the order
    of the term, then of the document. A project without that file adds no entry."""
    documents = [(path.relative_to(package).as_posix(), path) for path in package_documents(package)]
    documents += [
        (f"{name}: {PROJECT_ARCHITECTURE.as_posix()}", checkout / PROJECT_ARCHITECTURE)
        for name, checkout in projects
        if (checkout / PROJECT_ARCHITECTURE).is_file()
    ]
    entries = [
        GlossaryEntry(term=entry.term, meaning=entry.meaning, document=name)
        for name, path in documents
        for entry in term_entries(prose_lines(path.read_text(encoding="utf-8")))
    ]
    return tuple(sorted(entries, key=lambda entry: (entry.term.casefold(), entry.document)))
