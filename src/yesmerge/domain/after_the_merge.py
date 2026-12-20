"""The section "After the merge" of a PR body, which lists the commands to run after the merge. Each
fenced code block of the section holds one command."""

import re

#: The heading of the section.
_AFTER_THE_MERGE = re.compile(r"^#+\s*After the merge\b", re.IGNORECASE | re.MULTILINE)
#: A Markdown heading, with its `#` marks as group `marks`.
_HEADING = re.compile(r"^(?P<marks>#+)\s.*$", re.MULTILINE)
#: A fenced code block with its text as group `text`. A block that never closes runs to the end.
_CODE_BLOCK = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,}).*?\n(?P<text>.*?)(?:^[ \t]*(?P=fence)[`~]*[ \t]*$|\Z)",
    re.MULTILINE | re.DOTALL,
)
#: The mark of a command of the section that is a destructive or irreversible operation, item 6 of the
#: tier-human list, in lower case.
_DESTRUCTIVE_MARK = "(destructive)"
#: The marks of a command, which do not say what the command does.
_MARKS = frozenset({_DESTRUCTIVE_MARK, "(human)"})
#: An SQL statement that deletes rows, a column or a table: item 6 even without the mark.
_DELETING_SQL = re.compile(r"\b(?:DROP\s+(?:TABLE|DATABASE|SCHEMA|COLUMN)|DELETE\s+FROM|TRUNCATE)\b", re.IGNORECASE)


def has_after_the_merge(body: str) -> bool:
    """Whether the body holds the section "After the merge" outside every code block."""
    return _section_span(_without_code_blocks(body)) is not None


def has_destructive_command(body: str) -> bool:
    """Whether the body's section "After the merge" holds the mark `(destructive)` anywhere, or holds
    a command with an SQL statement that deletes rows, a column or a table, which needs no mark."""
    normalized = body.replace("\r\n", "\n")
    span = _section_span(_without_code_blocks(normalized))
    if span is None:
        return False
    if _DESTRUCTIVE_MARK in normalized[span[0] : span[1]].lower():
        return True
    return any(_DELETING_SQL.search(command) for command in after_the_merge_commands(body))


def after_the_merge_commands(body: str) -> tuple[str, ...]:
    """The text of each fenced code block of the body's section "After the merge", in order, without
    a block that holds only blank lines. The section ends at the next heading of its level or a
    higher level. A `#` line inside a code block is no heading."""
    return tuple(command for _, command in _described_commands(body))


def lines_above_the_commands(body: str) -> tuple[str, ...]:
    """The last line of text above each command of `after_the_merge_commands`, in the same order, which
    says what the command does. The line is empty for a command with no text between its code block
    and the code block above, or the heading of the section. A line that holds only a mark, such as `(human)`, is no such text."""
    return tuple(line for line, _ in _described_commands(body))


def _described_commands(body: str) -> list[tuple[str, str]]:
    """Each command of the section "After the merge", with the last line of text above it."""
    span = _section_span(_without_code_blocks(body))
    if span is None:
        return []
    section = body.replace("\r\n", "\n")[slice(*span)]
    blocks = list(_CODE_BLOCK.finditer(section))
    text_starts = [0, *(block.end() for block in blocks)]
    described = (
        (_last_text_line(section[start : block.start()]), block["text"].strip())
        for start, block in zip(text_starts, blocks, strict=False)
    )
    return [(line, command) for line, command in described if command]


def _last_text_line(text: str) -> str:
    """The last line of `text` that holds more than a mark of a command, or empty."""
    lines = [line.strip() for line in text.splitlines()]
    return next((line for line in reversed(lines) if line.lower() not in {"", *_MARKS}), "")


def fenced(command: str) -> str:
    """The command as a fenced code block, whose fence of backticks is longer than every run of
    backticks in the command."""
    fence = "`" * max([3, *(len(run) + 1 for run in re.findall(r"`+", command))])
    return f"{fence}\n{command}\n{fence}"


def _without_code_blocks(body: str) -> str:
    """The body with Unix line ends, and with a space in place of each character of a code block
    other than a line end, so that each offset stays the same."""
    return _CODE_BLOCK.sub(lambda block: re.sub(r"[^\n]", " ", block[0]), body.replace("\r\n", "\n"))


def _section_span(text: str) -> tuple[int, int] | None:
    """The start and the end of the section "After the merge" in the text, whose code blocks are
    blank. None when the text holds no such section."""
    headings = list(_HEADING.finditer(text))
    first = next((index for index, heading in enumerate(headings) if _AFTER_THE_MERGE.match(heading[0])), None)
    if first is None:
        return None
    level = len(headings[first]["marks"])
    ends = (heading.start() for heading in headings[first + 1 :] if len(heading["marks"]) <= level)
    return headings[first].end(), next(ends, len(text))
