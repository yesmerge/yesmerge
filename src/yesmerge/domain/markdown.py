"""The markdown that YesMerge prints for an agent or a pull request."""

from collections.abc import Iterable, Sequence


def markdown_table(header: Sequence[object], rows: Iterable[Sequence[object]]) -> str:
    """A markdown table of `header` and `rows`. A `|` inside a cell is escaped, and a line break
    becomes a space, so that a cell never splits the row."""
    lines = [_cells(header), "|" + "---|" * len(header), *(_cells(row) for row in rows)]
    return "\n".join(lines)


def markdown_quote(text: str) -> str:
    """`text` as a markdown quote, one `>` per line."""
    return "\n".join(f"> {line}".rstrip() for line in text.splitlines())


def _cells(values: Sequence[object]) -> str:
    texts = (" ".join(str(value).split()).replace("|", "\\|") for value in values)
    return "| " + " | ".join(texts) + " |"
