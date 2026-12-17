"""The parts of an instruction document that a check reads: its prose lines, its headings, its
sentences, the words of a sentence and the italic section references of a sentence. The tests of
YesMerge's own documents, the project check of `yesmerge doctor --project` and the check of
`scripts/check_sentence_words.py` read a document through this module."""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from yesmerge.names import TOOL_NAME

#: The folder below the home folder that holds the installed files, as a document names it.
INSTALLED_ROOT = f"~/.local/share/{TOOL_NAME}/"
#: The names that a sentence gives a standard besides its path and its file name.
STANDARD_NAMES = {
    "cycle-standards.md": ("development-cycle standard", "cycle standard"),
    "writing-standards.md": ("writing standard",),
    "coding-standards.md": ("coding standard",),
}
#: A reference in a sentence with one of these words names a part of a text that the document
#: describes, such as a section of a completion note, and not a section of an instruction document.
DESCRIBED_PART_WORDS = (
    "part",
    "section of the page",
    "section of the brief",
    "column",
    "row",
    "tab",
    "table",
    "completion note",
    "page's",
    "request's",
)


@dataclass(frozen=True)
class Sentence:
    text: str
    line: int


def prose_lines(text: str) -> tuple[str, ...]:
    """The lines of `text`, with the front matter and each fenced code block blanked, so that each line
    keeps its number."""
    lines = text.splitlines()
    if lines and lines[0] == "---":
        end = lines.index("---", 1)
        lines[: end + 1] = [""] * (end + 1)
    inside_fence = False
    for number, line in enumerate(lines):
        if line.lstrip().startswith("```"):
            inside_fence = not inside_fence
            lines[number] = ""
        elif inside_fence:
            lines[number] = ""
    return tuple(lines)


HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_STAGE_PREFIX = re.compile(r"^[A-G]\d?\.\s+")
_TRAILING_PARENTHESIS = re.compile(r"\s*\([^)]*\)$")


def normalized_title(title: str) -> str:
    """`title` without its stage letter, a trailing parenthesis, markup and the closing period."""
    title = re.sub(r"[`*]", "", title).strip().rstrip(".:").strip()
    title = _STAGE_PREFIX.sub("", title)
    return _TRAILING_PARENTHESIS.sub("", title).casefold()


def heading_titles(lines: tuple[str, ...]) -> frozenset[str]:
    """The normalized title of each heading of `lines`."""
    return frozenset(normalized_title(match.group(1)) for line in lines if (match := HEADING.match(line)))


#: The marker that opens a list item or a heading.
_MARKER = r"(?:[-*]|\d+\.|#{1,6})\s+"
_BLOCK_START = re.compile(rf"^\s*(?:{_MARKER}|\|)")
_BLOCKQUOTE = re.compile(r"^>\s?")
#: The line break of a table cell, which ends one item of the cell.
CELL_LINE_BREAK = "<br>"
#: A sentence end: blanks, or a line break of a table cell, after a period, an exclamation mark or a
#: question mark. A line break ends a sentence only before a sentence or a list item, so that a
#: sentence that goes on after a line break, such as after "e.g.", stays one sentence.
_SENTENCE_END = re.compile(rf"(?<=[.!?])(?:\s+(?=[A-Z`*\"(])|{CELL_LINE_BREAK}\s*(?=[-A-Z`*\"(]))")
_CODE_SPAN = re.compile(r"`[^`]*`")


def _blocks(lines: tuple[str, ...]) -> Iterator[list[tuple[int, str]]]:
    """Each paragraph, list item, heading and table row of `lines`, as its lines with their numbers,
    each line stripped of its indent and its blockquote marker."""
    block = list[tuple[int, str]]()
    for number, line in enumerate(lines, start=1):
        if block and (not line.strip() or _BLOCK_START.match(line)):
            yield block
            block = []
        if line.strip():
            block.append((number, _BLOCKQUOTE.sub("", line.strip())))
    if block:
        yield block


def _texts(block: list[tuple[int, str]]) -> list[str]:
    """The texts of `block` that hold sentences: each cell of a table row, or the block on one line."""
    joined = " ".join(text for _, text in block)
    if joined.startswith("|"):
        return [cell.strip() for cell in joined.strip("|").split("|")]
    return [joined]


def _line_at(block: list[tuple[int, str]], offset: int) -> int:
    """The number of the line of `block` that holds the character at `offset` of the joined block."""
    for number, text in block:
        if offset <= len(text):
            return number
        offset -= len(text) + 1
    return block[-1][0]


def _split_sentences(text: str) -> list[str]:
    """The sentences of `text`, split at each sentence end outside a code span, so that a code span
    such as `Escape. None.` stays in one sentence."""
    masked = _CODE_SPAN.sub(lambda span: "`" * len(span.group()), text)
    found = list[str]()
    start = 0
    for end in _SENTENCE_END.finditer(masked):
        found.append(text[start : end.start()])
        start = end.end()
    found.append(text[start:])
    return found


def sentences(lines: tuple[str, ...]) -> tuple[Sentence, ...]:
    """Each sentence of `lines`, with the number of the line on which the sentence starts."""
    found = list[Sentence]()
    for block in _blocks(lines):
        joined = " ".join(text for _, text in block)
        offset = 0
        for text in _texts(block):
            for sentence in _split_sentences(text):
                offset = joined.index(sentence, offset)
                found.append(Sentence(sentence, _line_at(block, offset)))
                offset += len(sentence)
    return tuple(found)


#: The most words of a sentence, as the rule **One idea** of the writing standard sets it.
MAXIMUM_SENTENCE_WORDS = 30
_LEADING_MARKER = re.compile(rf"^{_MARKER}")
_WORD = re.compile(r"\w")


def word_count(sentence: str) -> int:
    """The words of `sentence`: each text between blanks that holds a letter or a digit. A code span,
    such as a command, counts as one word, and the marker of a list item or a heading counts as none.
    A line break of a table cell counts as a blank."""
    text = _CODE_SPAN.sub("code", _LEADING_MARKER.sub("", sentence)).replace(CELL_LINE_BREAK, " ")
    return sum(1 for token in text.split() if _WORD.search(token))


def long_new_sentences(text: str, earlier_texts: tuple[str, ...]) -> tuple[Sentence, ...]:
    """Each sentence of the document `text` that holds more than `MAXIMUM_SENTENCE_WORDS` words and
    that no document of `earlier_texts` holds, such as the document at the merge base of a branch. A
    sentence that only moves to other lines stands in the earlier document, and a code block holds no
    sentence. A sentence whose list marker alone changes, such as a renumbered step, is no new sentence."""
    earlier = {
        _LEADING_MARKER.sub("", sentence.text)
        for earlier_text in earlier_texts
        for sentence in sentences(prose_lines(earlier_text))
    }
    return tuple(
        sentence
        for sentence in sentences(prose_lines(text))
        if _LEADING_MARKER.sub("", sentence.text) not in earlier and word_count(sentence.text) > MAXIMUM_SENTENCE_WORDS
    )


_ITALIC = re.compile(r"(?<![*\w])\*(?!\*)([^*\s][^*]*?)(?<!\s)\*(?![*\w])")


def italic_references(sentence: str) -> list[str]:
    """The italic spans of `sentence` that start with a capital letter. A span in lower case stresses
    a word and names no section."""
    spans = (match.group(1) for match in _ITALIC.finditer(_CODE_SPAN.sub("``", sentence)))
    return [span for span in spans if span[0].isupper()]


_TABLE_LABEL = re.compile(r"^\|\s*(?:\d+\.\s+)?(\*\*?)([^*|]+)\1\s*\|")


def describes_a_part(sentence: str) -> bool:
    """Whether `sentence` holds a word of `DESCRIBED_PART_WORDS`."""
    return any(re.search(rf"\b{word}s?\b", sentence, re.IGNORECASE) for word in DESCRIBED_PART_WORDS)


def described_parts(lines: tuple[str, ...]) -> frozenset[str]:
    """The titles that `lines` give to parts of another text, such as a section of a proposal page
    or a column of a table: the bold or italic label that opens a table row, and each italic span of
    a sentence that says "part", "row", "column" or another word of `DESCRIBED_PART_WORDS`."""
    labels = {normalized_title(match.group(2)) for line in lines if (match := _TABLE_LABEL.match(line))}
    spans = {
        normalized_title(reference)
        for sentence in sentences(lines)
        if describes_a_part(sentence.text)
        for reference in italic_references(sentence.text)
    }
    return frozenset(labels | spans)


def installed_file_names(installed: PurePosixPath) -> tuple[str, ...]:
    """The texts by which a sentence names the installed file at `installed` below the installed folder,
    such as `skills/messages-to-the-human/SKILL.md`: its installed path, and its file name, its skill
    name or the name of its standard."""
    path = f"~/.local/share/{TOOL_NAME}/{installed.as_posix()}"
    if installed.parts[0] != "skills":
        return (path, installed.name, *STANDARD_NAMES.get(installed.name, ()))
    if installed.name == "SKILL.md":
        return (path, f"`{installed.parts[1]}` skill")
    return (path, installed.name)


def names_any(sentence: str, names: tuple[str, ...]) -> bool:
    """Whether `sentence` holds one of `names` as a whole word, in any case."""
    return any(re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", sentence, re.IGNORECASE) for name in names)
