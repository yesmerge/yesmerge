"""The instruction documents keep their structure. Each italic section reference resolves to a
heading. Each "the paragraph **…**" reference resolves to a bold lead. No sentence of 12 words or more
stands in two documents, except the first sentence of a term entry, and except a sentence whose
documents each have a reader that loads none of the others. No run of 15 words outside a *Terms*
section stands inside two different sentences of two documents. Each *Terms* section uses its
terms. A term that two documents define in full has the same words in both, apart from a closing
", as … says" clause, as the rule **Term of another document** of the writing standard asks. An entry
that points at a document that defines the term passes that check. Each sentence that defines a
term of a *Terms* section holds the words of the term's full definition there.

`KNOWN_DEFECTS` names each defect that a filed issue owns. A defect on that list fails no check.
`test_each_known_defect_still_stands` fails once the defect is gone, so that the fixing PR removes
its entry."""

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import get_args

import pytest

from yesmerge.cli.standards import output_style_standards
from yesmerge.domain.glossary import term_entries, terms_section_lines
from yesmerge.domain.instruction_text import (
    Sentence,
    describes_a_part,
    heading_titles,
    installed_file_names,
    italic_references,
    names_any,
    normalized_title,
    prose_lines,
)
from yesmerge.domain.instruction_text import described_parts as described_part_titles
from yesmerge.domain.instruction_text import sentences as instruction_sentences
from yesmerge.domain.places import process_documents
from yesmerge.domain.protected_paths import UNPROTECTED_NAMES
from yesmerge.models.board import AskWords
from yesmerge.models.escapes import CAUSES, OTHER_CAUSE, REVIEW_CLASSES, STAGE_LETTERS
from yesmerge.project.templates import TEMPLATE_TARGETS
from yesmerge.prompts import SHARED_FOLDER
from yesmerge.workers import CHALLENGER_SETTINGS_FILE, REVIEWER_SETTINGS_FILE

_REPOSITORY = Path(__file__).parent.parent
_SOURCE = _REPOSITORY / "src" / "yesmerge"

MINIMUM_SHARED_SENTENCE_WORDS = 12
# A run shorter than this inside two different sentences is a common phrase, not a copy.
MINIMUM_SHARED_RUN_WORDS = 15

# Each defect that a filed issue owns, by the key that the failure message prints, with the issue.
KNOWN_DEFECTS: dict[str, int] = {}

# The folder of the prompts. Each subfolder holds the templates of one kind of agent run, such as `reviewer/`.
_PROMPTS = _SOURCE / "prompts"
# The settings file of the agent that reads the prompts of each subfolder of `_PROMPTS`. The output style
# of the settings file names the standards that the agent loads. The reader of every other document is a
# session whose project settings name the output style `yesmerge:yesmerge-standards`, such as a worker.
READER_SETTINGS_FILES = {"reviewer": REVIEWER_SETTINGS_FILE, "challenger": CHALLENGER_SETTINGS_FILE}
_SKILLS = _SOURCE / "skills"
# The sentence of a prompt that makes its reader load a skill, such as "Invoke the `clean-code-review` skill".
_SKILL_INVOCATION = re.compile(r"\binvoke the `[a-z-]+` skill", re.IGNORECASE)
# The confidence words that the `messages-to-the-human` skill gives the worker, that *Questions* of the
# `writing-design-specs` skill gives the writer of a head, and that the prompts of a challenger and of the
# judge give their sessions, which load no skill.
CONFIDENCE_WORDS = "unlikely, likely, very likely, almost certain"
CONFIDENCE_WORD_FILES = (
    _SOURCE / "skills" / "messages-to-the-human" / "SKILL.md",
    _SOURCE / "skills" / "writing-design-specs" / "SKILL.md",
    _SOURCE / "prompts" / "challenger" / "shared" / "report_rules.md",
    _SOURCE / "prompts" / "challenger" / "judge.md",
)
# The documents that define the process documents for their readers, the challenger and every session, and the words
# before the file names that the definition excepts, as `UNPROTECTED_NAMES` does.
PROCESS_DOCUMENT_DEFINITIONS = (
    _SOURCE / "prompts" / "challenger" / "protected_change.md",
    _SOURCE / "standards" / "cycle-standards.md",
)
EXCEPTED_NAMES_LEAD = "leave out each file named"
# The skill whose table gives the causes of `CAUSES` in their order, each with its stage.
ESCAPE_LINE_SKILL = _SOURCE / "skills" / "escape-line" / "SKILL.md"
# The header row of that table.
CAUSE_TABLE_HEADER = "| Cause | Stage | The question |"
# The header row of the skill's table that gives the review classes of `REVIEW_CLASSES` in their order.
REVIEW_CLASS_TABLE_HEADER = "| Review class | The question |"
# The skill whose table says what a session does on the human's answer to each ask of a waiting task.
NEEDS_ME_SKILL = _SOURCE / "skills" / "needs-me" / "SKILL.md"
# The header row of that table.
ASK_TABLE_HEADER = "| The ask | The human's answer | What you do |"
# The status labels of the waiting rows without an ask, which the skill's table names beside the asks.
LABELS_WITHOUT_AN_ASK = {"Look", "Your step"}
# The header row and the separator row stand before the first row of a markdown table.
TABLE_HEAD_LINES = 2
# A stage letter stands as a word of its own in the Stage column, such as "B" or "or C when". The row of
# the cause `other` names no letter, because the agent picks the stage of that cause.
_STAGE_LETTER_WORD = re.compile(r"\b[A-Z]\b")


@dataclass(frozen=True)
class Document:
    path: Path
    lines: tuple[str, ...]

    @property
    def name(self) -> str:
        return self.path.relative_to(_REPOSITORY).as_posix()

    def place(self, line: int) -> str:
        return f"{self.name}:{line}"


def _document_paths() -> list[Path]:
    """The documents of the core's package, the prompts of each add-on, `AGENTS.md` and the architecture."""
    return [
        *process_documents(_SOURCE),
        _REPOSITORY / "AGENTS.md",
        _REPOSITORY / "docs" / "architecture.md",
    ]


@cache
def documents() -> tuple[Document, ...]:
    return tuple(Document(path, prose_lines(path.read_text(encoding="utf-8"))) for path in _document_paths())


def _document_ids() -> list[str]:
    return [document.name for document in documents()]


# --- Headings and names ------------------------------------------------------------------------------

_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_BOLD_LEAD = re.compile(r"^\s*(?:[-*]\s+|\d+\.\s+)?\*\*(.+?)\*\*")


@cache
def headings(document: Document) -> frozenset[str]:
    return heading_titles(document.lines)


@cache
def bold_leads(document: Document) -> frozenset[str]:
    return frozenset(normalized_title(match.group(1)) for line in document.lines if (match := _BOLD_LEAD.match(line)))


def document_names(document: Document) -> tuple[str, ...]:
    """The texts by which a sentence names `document`: its installed path, its skill name, its file
    name, and the name of a standard."""
    relative = document.path.relative_to(_REPOSITORY)
    if relative.parts[:2] != ("src", "yesmerge"):
        return (document.name,)
    if relative.parts[2] == "standards":
        return installed_file_names(PurePosixPath(relative.name))
    if relative.parts[2] == "skills":
        return installed_file_names(PurePosixPath(*relative.parts[2:]))
    return (document.name, "/".join(relative.parts[2:]))


def named_documents(sentence: str, own: Document) -> list[Document]:
    return [document for document in documents() if document != own and names_any(sentence, document_names(document))]


# --- Sentences ---------------------------------------------------------------------------------------


@cache
def sentences(document: Document) -> tuple[Sentence, ...]:
    return instruction_sentences(document.lines)


# --- Check 1: section references ---------------------------------------------------------------------


@cache
def described_parts(document: Document) -> frozenset[str]:
    return described_part_titles(document.lines)


def reference_defects(document: Document) -> list[tuple[str, str]]:
    """Each italic reference of `document` that matches no heading of a document that its sentence
    names, no heading of `document` itself, and no described part, and each "the paragraph **…**"
    reference that matches no bold lead."""
    defects = list[tuple[str, str]]()
    for sentence in sentences(document):
        references = italic_references(sentence.text)
        if not references or describes_a_part(sentence.text):
            continue
        targets = [*named_documents(sentence.text, document), document]
        for reference in references:
            title = normalized_title(reference)
            if any(title in headings(target) or title in described_parts(target) for target in targets):
                continue
            key = f"{document.name}: *{reference}*"
            target_names = ", ".join(target.name for target in targets)
            leads = [target.name for target in targets if title in bold_leads(target)]
            reason = (
                f"names the bold lead **{reference}** of {', '.join(leads)}, which is no heading"
                if leads
                else f"matches no heading of {target_names}"
            )
            defects.append((key, f"{document.place(sentence.line)}: *{reference}* {reason}"))
    return [*defects, *_paragraph_defects(document)]


_PARAGRAPH_REFERENCE = re.compile(r"\bparagraph \*\*(.+?)\*\*", re.IGNORECASE)


def _paragraph_defects(document: Document) -> list[tuple[str, str]]:
    """Each "the paragraph **…**" reference of `document` that matches no bold lead of a document that
    its sentence names and no bold lead of `document` itself."""
    defects = list[tuple[str, str]]()
    for sentence in sentences(document):
        targets = [*named_documents(sentence.text, document), document]
        for match in _PARAGRAPH_REFERENCE.finditer(sentence.text):
            lead = match.group(1)
            if any(normalized_title(lead) in bold_leads(target) for target in targets):
                continue
            target_names = ", ".join(target.name for target in targets)
            defects.append(
                (
                    f"{document.name}: **{lead}**",
                    f"{document.place(sentence.line)}: the paragraph **{lead}** matches no bold lead of {target_names}",
                )
            )
    return defects


# --- Check 2: shared sentences -----------------------------------------------------------------------

_QUOTED = re.compile(r"`[^`]*`|\"[^\"]*\"|“[^”]*”")
_LIST_MARKER = re.compile(r"^(?:[-*]\s+|\d+\.\s+|#{1,6}\s+)")
_EDGE_PUNCTUATION = '.,;:!?()"“”'


def _quotes_a_sentence(span: str) -> bool:
    return len(span.split()) >= MINIMUM_SHARED_SENTENCE_WORDS


def _comparable(sentence: str) -> str:
    """`sentence` without its list marker, its markup, and each quote of a whole sentence."""
    text = _QUOTED.sub(lambda match: "«quote»" if _quotes_a_sentence(match.group(0)) else match.group(0), sentence)
    text = _LIST_MARKER.sub("", text)
    return " ".join(re.sub(r"[*`]", "", text).casefold().split())


def _template_copies() -> set[frozenset[Path]]:
    """Each pair of a template of `yesmerge init` and the file of this repository that `yesmerge init`
    wrote from it. Such a file holds the template's sentences by design."""
    return {frozenset({template, _REPOSITORY / target}) for template, target in TEMPLATE_TARGETS.items()}


def _reader_folder(path: Path) -> Path | None:
    """The subfolder of `_PROMPTS` that holds `path` when `READER_SETTINGS_FILES` names the subfolder,
    or None for a document whose reader loads the three standards and the skills."""
    if not path.is_relative_to(_PROMPTS):
        return None
    folder = _PROMPTS / path.relative_to(_PROMPTS).parts[0]
    return folder if folder.name in READER_SETTINGS_FILES else None


@cache
def _folder_text(folder: Path) -> str:
    return " ".join(prompt.read_text(encoding="utf-8") for prompt in folder.rglob("*.md"))


def _invokes_a_skill(folder: Path) -> bool:
    """Whether a prompt of `folder` makes its reader invoke a skill. A skill may name further skills, so
    such a reader may load each skill."""
    return _SKILL_INVOCATION.search(_folder_text(folder)) is not None


def _filled_shared_texts(folder: Path) -> set[Path]:
    """Each file of the shared folder of `_PROMPTS` whose slot a prompt of `folder` names, such as
    `shared/reading_list.md` for `$reading_list`."""
    return {shared for shared in (_PROMPTS / SHARED_FOLDER).glob("*.md") if f"${shared.stem}" in _folder_text(folder)}


@cache
def _loaded_documents(path: Path) -> frozenset[Path]:
    """The documents that the reader of `path` loads besides `path`. An agent of `READER_SETTINGS_FILES`
    loads the standards of the output style of its settings file, the shared texts that its prompts fill
    in, and each skill when a prompt of its folder invokes a skill. Such an agent starts in a checkout, so
    it loads `AGENTS.md` too, which `yesmerge init` writes from a template of `TEMPLATE_TARGETS`. Every
    other reader, such as a worker, loads each document outside the folders of `READER_SETTINGS_FILES`,
    because one prompt of a worker can hold another, such as an issue body of `vendors/` in
    `worker/backlog_issue.md`."""
    folder = _reader_folder(path)
    if folder is None:
        return frozenset(document.path for document in documents() if _reader_folder(document.path) is None)
    style: str = json.loads(READER_SETTINGS_FILES[folder.name].read_text(encoding="utf-8"))["outputStyle"]
    standards = {_SOURCE / "standards" / standard for standard in output_style_standards(style)}
    checkout = {_REPOSITORY / "AGENTS.md", *TEMPLATE_TARGETS, *_filled_shared_texts(folder)}
    skills = {document.path for document in documents() if document.path.is_relative_to(_SKILLS)}
    return frozenset(standards | checkout | (skills if _invokes_a_skill(folder) else set()))


def _readers_load_none_of_the_others(paths: frozenset[Path]) -> bool:
    """Whether the reader of each of `paths` loads none of the other paths, so that each reader needs
    its own copy of a sentence that the paths share."""
    return all(other not in _loaded_documents(path) for path in paths for other in paths - {path})


def _one_prompt_folder(paths: frozenset[Path]) -> bool:
    """Whether each of `paths` is a prompt of the same subfolder of `_PROMPTS`, such as `worker/`. Rule 3
    of the docstring of the package `yesmerge.prompts` writes a sentence that two templates share into
    each template."""
    folders = {path.relative_to(_PROMPTS).parts[0] if path.is_relative_to(_PROMPTS) else None for path in paths}
    return len(folders) == 1 and None not in folders


def _copied_between(paths: frozenset[Path]) -> bool:
    """Whether a text that stands in each of `paths` is a copy: two documents, other than a template
    and the file that `yesmerge init` wrote from it."""
    return len(paths) > 1 and paths not in _template_copies()


def _shared_by_two_documents(found: list[tuple[Document, int]]) -> bool:
    """Whether a whole sentence stands as a copy in the documents of `found`. A whole sentence of prompts
    of one subfolder is no copy, and neither is one whose readers each load none of the other documents.
    A run of words inside two different sentences still is, so that a copy that drifted fails."""
    paths = frozenset(document.path for document, _ in found)
    return _copied_between(paths) and not _one_prompt_folder(paths) and not _readers_load_none_of_the_others(paths)


@cache
def sentence_places() -> dict[str, list[tuple[Document, int]]]:
    """Each sentence of 12 words or more, in the form that `_comparable` returns, with each of its
    places. The first sentence of a term entry stays out, because the term check owns that sentence."""
    places = defaultdict[str, list[tuple[Document, int]]](list)
    for document in documents():
        entry_lines = {line for _, _, line in term_definitions(document)}
        for sentence in sentences(document):
            if sentence.line in entry_lines and sentence.text.lstrip().startswith("-"):
                continue
            text = _comparable(sentence.text)
            if len(text.split()) >= MINIMUM_SHARED_SENTENCE_WORDS:
                places[text].append((document, sentence.line))
    return places


@cache
def shared_sentences() -> dict[str, list[tuple[Document, int]]]:
    """Each sentence of 12 words or more that stands as a copy in two documents, with each of its
    places."""
    return {text: found for text, found in sentence_places().items() if _shared_by_two_documents(found)}


def shared_sentence_defects(document: Document) -> list[tuple[str, str]]:
    defects = list[tuple[str, str]]()
    for text, found in shared_sentences().items():
        own = [line for owner, line in found if owner == document]
        others = [owner.place(line) for owner, line in found if owner != document]
        key = f"{document.name}: {text}"
        defects.extend((key, f"{document.place(line)} also stands at {', '.join(others)}: {text}") for line in own)
    return defects


def _runs(text: str) -> set[str]:
    """Each run of 15 words of `text`, each word without the punctuation at its edges, so that a comma
    or a period after a word hides no copy, and a path stays one word."""
    words = [word.strip(_EDGE_PUNCTUATION) for word in text.split()]
    count = MINIMUM_SHARED_RUN_WORDS
    return {" ".join(words[start : start + count]) for start in range(len(words) - count + 1)}


def _body_sentences(document: Document) -> list[tuple[int, str]]:
    """The line and the comparable form of each sentence of `document` outside its *Terms* section. A
    term entry may repeat the definition of the document that owns the term, and the term check owns
    that entry."""
    outside = [sentence for sentence in sentences(document) if sentence.line not in terms_lines(document)]
    return [(sentence.line, _comparable(sentence.text)) for sentence in outside]


@cache
def run_places() -> dict[str, list[tuple[Document, int, str]]]:
    """Each run of 15 words inside a sentence, in the form that `_runs` returns, with the document, the
    line and the comparable sentence of each of its places."""
    places = defaultdict[str, list[tuple[Document, int, str]]](list)
    for document in documents():
        for line, text in _body_sentences(document):
            for run in _runs(text):
                places[run].append((document, line, text))
    return places


def shared_run_defects(document: Document) -> list[tuple[str, str]]:
    """Each sentence of `document` outside its *Terms* section that shares a run of 15 words with a
    different sentence of another document. A sentence that stands whole in two documents is the defect of `shared_sentence_defects`."""
    defects = list[tuple[str, str]]()
    for line, text in _body_sentences(document):
        others = sorted(
            {
                other.place(other_line)
                for run in _runs(text)
                for other, other_line, other_text in run_places()[run]
                if other_text != text and _copied_between(frozenset({document.path, other.path}))
            }
        )
        if others:
            defects.append(
                (
                    f"{document.name}: run in {text}",
                    f"{document.place(line)} shares a run of {MINIMUM_SHARED_RUN_WORDS} words with "
                    f"{', '.join(others)}: {text}",
                )
            )
    return defects


# --- Check 3: Terms sections -------------------------------------------------------------------------


@cache
def term_definitions(document: Document) -> tuple[tuple[str, str, int], ...]:
    """Each term of the *Terms* section of `document`, without a leading "the ", with its meaning and its
    line."""
    return tuple((entry.term, entry.meaning, entry.line) for entry in term_entries(document.lines))


@cache
def terms_lines(document: Document) -> frozenset[int]:
    """The numbers of the lines of the *Terms* sections of `document`, each heading included."""
    return terms_section_lines(document.lines)


def _outside_terms(document: Document) -> str:
    inside = terms_lines(document)
    kept = [line for number, line in enumerate(document.lines, start=1) if number not in inside]
    return " ".join(" ".join(kept).split())


def _defines(document: Document, term: str) -> bool:
    return any(defined.casefold() == term.casefold() for defined, _, _ in term_definitions(document))


def _pointed_documents(term: str, meaning: str, document: Document) -> list[Document]:
    """The documents that `meaning` names and that define `term` in their own *Terms* section. An entry
    with such a document is a pointer."""
    return [named for named in named_documents(meaning, document) if _defines(named, term)]


def _owner_definitions(term: str, among: Iterable[Document]) -> list[tuple[Document, str, int]]:
    """Each entry of `term` in `among` that points at no other definition of `term`, with its document,
    its meaning and its line."""
    return [
        (document, meaning, line)
        for document in among
        for defined, meaning, line in term_definitions(document)
        if defined.casefold() == term.casefold() and not _pointed_documents(defined, meaning, document)
    ]


def _owner_places(term: str, among: Iterable[Document]) -> list[str]:
    """The place of each entry of `term` in `among` that points at no other definition of `term`."""
    return [document.place(line) for document, _, line in _owner_definitions(term, among)]


def term_defects(document: Document) -> list[tuple[str, str]]:
    defects = list[tuple[str, str]]()
    body = re.sub(r"[*`]", "", _outside_terms(document))
    for term, meaning, line in term_definitions(document):
        if not re.search(rf"(?<!\w){re.escape(term)}", body, re.IGNORECASE):
            defects.append(
                (f"{document.name}: term {term}", f"{document.place(line)}: the document never uses the term {term!r}")
            )
        if pointed := _pointed_documents(term, meaning, document):
            if not _owner_places(term, pointed):
                defects.append(
                    (
                        f"{document.name}: term {term} points at no owner",
                        f"{document.place(line)}: the term {term!r} points at "
                        f"{', '.join(other.name for other in pointed)}, which defines the term only by a "
                        "pointer; point at the document that holds the full definition",
                    )
                )
            continue
        others = (other for other in documents() if other != document)
        owners = [
            other.place(other_line)
            for other, other_meaning, other_line in _owner_definitions(term, others)
            if comparable_meaning(other_meaning) != comparable_meaning(meaning)
        ]
        if owners:
            defects.append(
                (
                    f"{document.name}: term {term} twice",
                    f"{document.place(line)}: the term {term!r} has a second full definition in other words at "
                    f"{', '.join(owners)}; keep one definition and copy its line word for word",
                )
            )
    return defects


# --- Check 4: body definitions -----------------------------------------------------------------------

# The first word of the meaning of a sentence that defines a term, such as "a" of "A lease is a record of
# the one session". A sentence such as "The PR is documentation-only" states a fact and defines no term.
DEFINING_WORDS = ("a", "an", "the", "one", "what", "each")
_POINTER_CLAUSE = re.compile(r",? as (?:(?! as ).)+ says$")


@cache
def _body_definition() -> re.Pattern[str]:
    """A sentence that defines a term of a *Terms* section, such as "A lease is a record of …"."""
    terms = sorted(
        {term.casefold() for document in documents() for term, _, _ in term_definitions(document)},
        key=len,
        reverse=True,
    )
    alternatives = "|".join(re.escape(term) for term in terms)
    return re.compile(
        rf"^(?:[-*]\s+|\d+\.\s+)?(?:a|an|the)\s+(?P<term>{alternatives})\s+(?:is|are)\s+"
        rf"(?P<meaning>(?:{'|'.join(DEFINING_WORDS)})\s.+)$",
        re.IGNORECASE,
    )


def comparable_meaning(meaning: str) -> str:
    """`meaning` without its markup, its closing period and a closing pointer such as ", as … says"."""
    text = " ".join(re.sub(r"[*`]", "", meaning).casefold().split()).rstrip(".")
    return _POINTER_CLAUSE.sub("", text)


def _holds_the_words(body: str, entry: str) -> bool:
    """Whether the meaning `body` of a body definition starts with every word of the meaning `entry` of a
    *Terms* entry, so that the body only adds to the entry, such as an example."""
    body, entry = comparable_meaning(body), comparable_meaning(entry)
    return body == entry or body.startswith(f"{entry} ") or body.startswith(f"{entry},")


def body_definition_defects(document: Document) -> list[tuple[str, str]]:
    """Each sentence outside the *Terms* sections of `document` that defines a term without every word of
    the full definition of a *Terms* section."""
    defects = list[tuple[str, str]]()
    for sentence in sentences(document):
        if sentence.line in terms_lines(document):
            continue
        match = _body_definition().match(re.sub(r"[*`]", "", sentence.text))
        if match is None:
            continue
        term = match.group("term")
        for owner, meaning, line in _owner_definitions(term, documents()):
            if not _holds_the_words(match.group("meaning"), meaning):
                defects.append(
                    (
                        f"{document.name}: body definition {term.casefold()} at {owner.name}",
                        f"{document.place(sentence.line)}: the body defines {term!r} as "
                        f"{comparable_meaning(match.group('meaning'))!r}, and {owner.place(line)} defines it as "
                        f"{comparable_meaning(meaning)!r}; write the words of one definition in both places",
                    )
                )
    return defects


# --- Tests -------------------------------------------------------------------------------------------


def _new_defects(defects: list[tuple[str, str]]) -> list[str]:
    return [message for key, message in defects if key not in KNOWN_DEFECTS]


@pytest.mark.parametrize("document", documents(), ids=_document_ids())
def test_each_section_reference_resolves(document: Document) -> None:
    assert _new_defects(reference_defects(document)) == []


@pytest.mark.parametrize("document", documents(), ids=_document_ids())
def test_no_sentence_stands_in_two_documents(document: Document) -> None:
    assert _new_defects(shared_sentence_defects(document)) == []


@pytest.mark.parametrize("document", documents(), ids=_document_ids())
def test_no_run_of_words_stands_in_two_documents(document: Document) -> None:
    assert _new_defects(shared_run_defects(document)) == []


@pytest.mark.parametrize("document", documents(), ids=_document_ids())
def test_each_term_is_defined_once_and_used(document: Document) -> None:
    assert _new_defects(term_defects(document)) == []


@pytest.mark.parametrize("document", documents(), ids=_document_ids())
def test_each_body_definition_has_the_words_of_its_terms_entry(document: Document) -> None:
    assert _new_defects(body_definition_defects(document)) == []


@pytest.mark.parametrize("path", PROCESS_DOCUMENT_DEFINITIONS, ids=lambda path: path.name)
def test_the_process_documents_except_the_names_that_the_code_excepts(path: Path) -> None:
    text = " ".join(path.read_text(encoding="utf-8").split())
    excepted = text.split(f"{EXCEPTED_NAMES_LEAD} ", 1)[1].split(". ", 1)[0]
    assert set(re.findall(r"`([^`]+)`", excepted)) == UNPROTECTED_NAMES


@pytest.mark.parametrize("path", CONFIDENCE_WORD_FILES, ids=lambda path: path.name)
def test_the_confidence_words_stand_alike_for_the_worker_and_the_challenger(path: Path) -> None:
    assert CONFIDENCE_WORDS in " ".join(path.read_text(encoding="utf-8").split())


def _table_rows(skill: Path, header: str) -> list[tuple[str, str]]:
    """The first two cells of each row of the skill's table under `header`."""
    lines = [line.strip() for line in skill.read_text(encoding="utf-8").splitlines()]
    start = lines.index(header) + TABLE_HEAD_LINES
    rows: list[tuple[str, str]] = []
    for line in lines[start:]:
        if not line.startswith("|"):
            break
        name, second = (cell.strip() for cell in line.strip("|").split("|")[:2])
        rows.append((name, second))
    return rows


def test_the_review_class_table_of_the_escape_line_skill_holds_the_review_classes_of_the_code() -> None:
    rows = _table_rows(ESCAPE_LINE_SKILL, REVIEW_CLASS_TABLE_HEADER)
    assert tuple(name.strip("`") for name, _ in rows) == REVIEW_CLASSES


def test_the_cause_table_of_the_escape_line_skill_holds_the_causes_and_the_stage_letters_of_the_code() -> None:
    rows = [(cause.strip("`"), stage) for cause, stage in _table_rows(ESCAPE_LINE_SKILL, CAUSE_TABLE_HEADER)]
    assert tuple(cause for cause, _ in rows) == CAUSES
    stage_words = {cause: _STAGE_LETTER_WORD.findall(stage) for cause, stage in rows}
    assert {cause: words for cause, words in stage_words.items() if not words} == {OTHER_CAUSE: []}
    assert {cause: words for cause, words in stage_words.items() if not set(words) <= set(STAGE_LETTERS)} == {}


def test_the_ask_table_of_the_needs_me_skill_holds_each_ask_of_the_code() -> None:
    asks = {
        name for cell, _ in _table_rows(NEEDS_ME_SKILL, ASK_TABLE_HEADER) for name in re.findall(r"`([^`]+)`", cell)
    }
    assert asks == {*get_args(AskWords), *LABELS_WITHOUT_AN_ASK}


_SYNTHETIC_DOCUMENT = _REPOSITORY / "synthetic.md"


def _synthetic(text: str) -> Document:
    return Document(_SYNTHETIC_DOCUMENT, prose_lines(text))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# Real\n\nSee *Real*.\n", []),
        ("# B1. Real (any stage)\n\nSee *Real*.\n", []),
        ("# Real\n\nSee *Missing*.\n", ["synthetic.md:3: *Missing* matches no heading of synthetic.md"]),
        (
            "# Real\n\n**Lead.** Text.\n\nSee *Lead*.\n",
            ["synthetic.md:5: *Lead* names the bold lead **Lead** of synthetic.md, which is no heading"],
        ),
        ("# Real\n\nSee *Task tiers* of the cycle standard.\n", []),
        (
            "# Real\n\nSee *Task tiers* of the writing standard.\n",
            [
                "synthetic.md:3: *Task tiers* matches no heading of src/yesmerge/standards/writing-standards.md, synthetic.md"
            ],
        ),
        ("# Real\n\n```\nSee *Missing*.\n```\n", []),
        ("# Real\n\nThe row *Missing* holds a stress on *missing*.\n", []),
        ("# Real\n\nSee *Requirements*.\n", ["synthetic.md:3: *Requirements* matches no heading of synthetic.md"]),
        ("# Real\n\n**Lead.** Text.\n\nSee the paragraph **Lead.** of *Real*.\n", []),
        ("# Real\n\nSee the paragraph **Demotion.** of *Task tiers* of the cycle standard.\n", []),
        (
            "# Real\n\nSee the paragraph **Missing** of *Real*.\n",
            ["synthetic.md:3: the paragraph **Missing** matches no bold lead of synthetic.md"],
        ),
    ],
)
def test_the_reference_check_reads_a_document(text: str, expected: list[str]) -> None:
    assert [message for _, message in reference_defects(_synthetic(text))] == expected


def test_the_term_check_finds_an_unused_term_and_a_second_definition() -> None:
    text = "# Real\n\nA lease holds a branch.\n\n## Terms\n\n- lease: a record of a session.\n- unused: a term.\n"
    # The second definition of "lease" is the one of `docs/architecture.md`.
    assert any(term == "lease" for document in documents() for term, _, _ in term_definitions(document))
    assert [key for key, _ in term_defects(_synthetic(text))] == [
        "synthetic.md: term lease twice",
        "synthetic.md: term unused",
    ]


def test_the_term_check_accepts_a_word_for_word_copy_of_the_owners_line() -> None:
    # `docs/architecture.md` defines a lease as "the record of the one session that holds a branch at a time".
    text = "# Real\n\nA lease holds a branch.\n\n## Terms\n\n- lease: the record of the one session that holds a branch at a time.\n"
    assert term_defects(_synthetic(text)) == []


def test_the_term_check_compares_terms_without_a_leading_the() -> None:
    text = "# Real\n\nA runner starts workers.\n\n## Terms\n\n- the runner: a job that starts workers.\n"
    # The second definition of "runner" is "the runner" of the cycle standard.
    assert any(term == "runner" for document in documents() for term, _, _ in term_definitions(document))
    assert [key for key, _ in term_defects(_synthetic(text))] == ["synthetic.md: term runner twice"]


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        # The `independent-review` skill holds the full definition of "round".
        ("- round: one review of one PR head, as the `independent-review` skill says.\n", []),
        # The `escape-line` skill defines no "round", so the entry is a second full definition.
        (
            "- round: one review of one PR head, as the `escape-line` skill says.\n",
            ["synthetic.md: term round twice"],
        ),
    ],
)
def test_the_term_check_follows_a_pointer_to_its_owner(entry: str, expected: list[str]) -> None:
    text = f"# Real\n\nA round reviews a head.\n\n## Terms\n\n{entry}"
    assert [key for key, _ in term_defects(_synthetic(text))] == expected


def test_the_term_check_refuses_a_pointer_at_a_document_that_defines_the_term_only_by_a_pointer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pointer_only = Document(
        _REPOSITORY / "src" / "yesmerge" / "skills" / "pointer-only" / "SKILL.md",
        prose_lines(
            "# Pointer\n\nA round reviews a head.\n\n## Terms\n\n- round: one review, as the `independent-review` skill says.\n"
        ),
    )
    every_document = (*documents(), pointer_only)
    monkeypatch.setitem(globals(), "documents", lambda: every_document)
    text = "# Real\n\nA round reviews a head.\n\n## Terms\n\n- round: one review of one PR head, as the `pointer-only` skill says.\n"
    assert [key for key, _ in term_defects(_synthetic(text))] == ["synthetic.md: term round points at no owner"]


@pytest.mark.parametrize(
    ("sentence", "expected"),
    [
        # `docs/architecture.md` defines a lease as "the record of the one session that holds a branch at a time".
        ("A lease is the record of the one session that holds a branch at a time.", []),
        ("A `lease` is the record of the one session that holds a branch at a time, such as a worker's.", []),
        (
            "- A lease is the record of the one session that holds a branch at a time, as `docs/architecture.md` says.",
            [],
        ),
        (
            "A lease is the record of the one session that holds a branch.",
            ["synthetic.md: body definition lease at docs/architecture.md"],
        ),
        ("The lease is held by the worker.", []),
        ("A lease is a lock on a branch.", ["synthetic.md: body definition lease at docs/architecture.md"]),
    ],
)
def test_the_body_definition_check_compares_the_words_of_the_terms_entry(sentence: str, expected: list[str]) -> None:
    assert any(term == "lease" for term, _, _ in term_definitions(_architecture()))
    text = f"# Real\n\n{sentence}\n\n## Terms\n\n- other: a term. {sentence}\n"
    assert [key for key, _ in body_definition_defects(_synthetic(text))] == expected


@pytest.mark.parametrize(
    ("meaning", "expected"),
    [
        ("the `record` of a session.", "the record of a session"),
        ("the record of a session, as `docs/architecture.md` says.", "the record of a session"),
        (
            "the record of a session, such as a worker's, as *Terms* says.",
            "the record of a session, such as a worker's",
        ),
    ],
)
def test_a_comparable_meaning_drops_the_markup_and_only_the_closing_pointer(meaning: str, expected: str) -> None:
    assert comparable_meaning(meaning) == expected


def _architecture() -> Document:
    return next(document for document in documents() if document.name == "docs/architecture.md")


@pytest.mark.parametrize(
    ("first", "second", "shared"),
    [
        (
            "- **Run** the gate before any merge of a pull request to the main branch.",
            "Run the gate before any merge of a pull request to the main branch.",
            True,
        ),
        (
            "Run the gate before any merge of a pull request to the main branch.",
            'Write "Run the gate before any merge of a pull request to the main branch." here.',
            False,
        ),
    ],
)
def test_two_sentences_compare_without_markup_and_quotes(first: str, second: str, shared: bool) -> None:
    assert (_comparable(first) == _comparable(second)) is shared


_CYCLE_STANDARD = _SOURCE / "standards" / "cycle-standards.md"


@pytest.mark.parametrize(
    ("paths", "copied"),
    [
        ((_PROMPTS / "challenger" / "file.md", _PROMPTS / "challenger" / "shared" / "path_briefing.md"), False),
        ((_PROMPTS / "challenger" / "file.md", _PROMPTS / "reviewer" / "round1.md"), False),
        ((_PROMPTS / "challenger" / "file.md", _CYCLE_STANDARD), False),
        ((_PROMPTS / "reviewer" / "reuse.md", _CYCLE_STANDARD), False),
        (
            (
                _SOURCE / "skills" / "direction-check" / "SKILL.md",
                _PROMPTS / "challenger" / "pull_request.md",
                _PROMPTS / "challenger" / "file.md",
            ),
            False,
        ),
        ((_PROMPTS / "reviewer" / "reuse.md", _SOURCE / "standards" / "writing-standards.md"), True),
        ((_PROMPTS / "reviewer" / "round1.md", _SKILLS / "clean-code-review" / "SKILL.md"), True),
        ((_PROMPTS / "challenger" / "file.md", _REPOSITORY / "AGENTS.md"), True),
        ((_PROMPTS / "reviewer" / "round1.md", _PROMPTS / "init" / "agents_instructions.md"), True),
        ((_PROMPTS / "challenger" / "file.md", _PROMPTS / "shared" / "reading_list.md"), True),
        ((_PROMPTS / "challenger" / "file.md", _PROMPTS / "shared" / "changes_to_file.md"), False),
        ((_PROMPTS / "shared" / "changes_to_file.md", _CYCLE_STANDARD), True),
        ((_PROMPTS / "worker" / "backlog_issue.md", _PROMPTS / "worker" / "headless_rules.md"), False),
        ((_PROMPTS / "vendors" / "weekly_check.md", _PROMPTS / "worker" / "backlog_issue.md"), True),
        ((_SOURCE / "skills" / "escape-line" / "SKILL.md", _SOURCE / "skills" / "direction-check" / "SKILL.md"), True),
        ((_PROMPTS / "challenger" / "file.md", _CYCLE_STANDARD, _SOURCE / "skills" / "escape-line" / "SKILL.md"), True),
    ],
    ids=[
        "prompts of one subfolder",
        "a challenger prompt and a reviewer prompt",
        "a challenger prompt and the cycle standard",
        "a reviewer prompt and the cycle standard",
        "a skill and two challenger prompts",
        "a reviewer prompt and the writing standard that the reviewer loads",
        "a reviewer prompt and a skill that the reviewer loads",
        "a challenger prompt and AGENTS.md of the checkout",
        "a reviewer prompt and the template of AGENTS.md",
        "a challenger prompt and a shared text that it fills in",
        "a challenger prompt and a shared text that no challenger prompt fills in",
        "a worker prompt and the cycle standard that the worker loads",
        "two worker prompts of one subfolder",
        "an issue body and the worker prompt that holds it",
        "two skills",
        "a challenger prompt, the cycle standard and a skill",
    ],
)
def test_a_sentence_is_a_copy_when_one_reader_loads_another_document(paths: tuple[Path, ...], copied: bool) -> None:
    found = [(Document(path, ()), 1) for path in paths]
    assert _shared_by_two_documents(found) is copied


# The first 15 words of a sentence that stands in the cycle standard and in a challenger prompt.
_BOUNDARY_RUN = "the failing boundary is the first point on the path of the failure where one"
_CHALLENGER_DOCUMENT = _PROMPTS / "challenger" / "synthetic.md"


@pytest.mark.parametrize(
    ("text", "path", "found"),
    [
        (f"# Real\n\nAlways remember that {_BOUNDARY_RUN} good data.\n", _SYNTHETIC_DOCUMENT, True),
        (f"# Real\n\nAlways remember that {_BOUNDARY_RUN.rsplit(' ', 1)[0]} good data.\n", _SYNTHETIC_DOCUMENT, False),
        (f"# Real\n\n## Terms\n\n- boundary: {_BOUNDARY_RUN} good data.\n", _SYNTHETIC_DOCUMENT, False),
        (
            f"# Real\n\nAlways remember that {_BOUNDARY_RUN.replace('failure', 'failure,')} good data.\n",
            _SYNTHETIC_DOCUMENT,
            True,
        ),
        (f"# Real\n\nAlways remember that {_BOUNDARY_RUN} good data.\n", _CHALLENGER_DOCUMENT, True),
    ],
    ids=[
        "a run of 15 words",
        "a run of 14 words",
        "a run inside Terms",
        "a run with another comma",
        "a drifted copy for a reader without the cycle standard",
    ],
)
def test_the_run_check_finds_a_copy_inside_a_longer_sentence(text: str, path: Path, found: bool) -> None:
    assert len(_BOUNDARY_RUN.split()) == MINIMUM_SHARED_RUN_WORDS
    assert bool(shared_run_defects(Document(path, prose_lines(text)))) is found


def test_each_known_defect_still_stands() -> None:
    found = {
        key
        for document in documents()
        for check in (
            reference_defects,
            shared_sentence_defects,
            shared_run_defects,
            term_defects,
            body_definition_defects,
        )
        for key, _ in check(document)
    }
    assert {key: issue for key, issue in KNOWN_DEFECTS.items() if key not in found} == {}
