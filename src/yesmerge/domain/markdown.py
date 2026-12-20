"""The markdown that YesMerge prints for an agent or a pull request, and the plain text of markdown."""

import re
from collections.abc import Iterable, Sequence

#: The most characters of a `plain_line`.
PLAIN_LINE_LENGTH = 160
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MARKDOWN_MARKS = re.compile(r"(\*\*|__|`+|^#{1,6}\s+|^>\s+)", re.MULTILINE)


def markdown_table(header: Sequence[object], rows: Iterable[Sequence[object]]) -> str:
    """A markdown table of `header` and `rows`. A `|` inside a cell is escaped, and a line break
    becomes a space, so that a cell never splits the row."""
    lines = [_cells(header), "|" + "---|" * len(header), *(_cells(row) for row in rows)]
    return "\n".join(lines)


def markdown_quote(text: str) -> str:
    """`text` as a markdown quote, one `>` per line."""
    return "\n".join(f"> {line}".rstrip() for line in text.splitlines())


def plain_line(text: str) -> str:
    """One line of readable text from markdown: a link keeps its words, the marks of bold, code, a
    heading and a quote go, the spaces collapse, and a long line stops at a word."""
    flat = " ".join(_MARKDOWN_MARKS.sub("", _MARKDOWN_LINK.sub(r"\1", text)).split())
    return flat if len(flat) <= PLAIN_LINE_LENGTH else f"{flat[:PLAIN_LINE_LENGTH].rsplit(' ', 1)[0]}…"


def _cells(values: Sequence[object]) -> str:
    texts = (" ".join(str(value).split()).replace("|", "\\|") for value in values)
    return "| " + " | ".join(texts) + " |"
