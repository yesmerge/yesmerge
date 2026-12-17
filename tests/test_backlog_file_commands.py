"""Each `yesmerge backlog file` command of the instruction documents names only flags that the parser of
`yesmerge backlog file` holds. A command that gives a value, such as `<title>`, holds every required flag
of the parser too. A span of the command's name and flags alone, such as `yesmerge backlog file --help`,
names the command or a flag, and needs no required flag."""

import argparse
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
from test_architecture import subcommands

from yesmerge.cli import command_parser
from yesmerge.domain.instruction_text import prose_lines
from yesmerge.domain.places import process_documents

_REPOSITORY = Path(__file__).parent.parent
COMMAND = "yesmerge backlog file"
_COMMAND_WORDS = len(COMMAND.split())
_CODE_SPAN = re.compile(rf"`({COMMAND}\b[^`]*)`")
FLAG_PREFIX = "-"
# The section of the cycle standard that holds the command, whose flags the rules that send to it name.
SECTION = "Filing a backlog issue"
_FLAG_SPAN = re.compile(r"`(-{1,2}[A-Za-z][\w-]*)")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_LIST_MARKER = re.compile(r"^\s*(?:[-*]|\d+\.)\s")


@dataclass(frozen=True)
class Command:
    words: tuple[str, ...]
    place: str


def commands(text: str, name: str) -> list[Command]:
    """Each command of the document `text`, whose name is `name`: each code span that starts with
    `COMMAND`, also across a line break, and each line of a fenced code block that starts with it."""
    raw_lines = text.splitlines()
    prose = prose_lines(text)
    fenced = [
        Command(tuple(shlex.split(line)), f"{name}:{number}")
        for number, (line, prose_line) in enumerate(zip(raw_lines, prose, strict=True), start=1)
        if line != prose_line and line.strip().startswith(COMMAND)
    ]
    joined = "\n".join(prose)
    spans = [
        Command(tuple(shlex.split(match.group(1))), f"{name}:{joined.count('\n', 0, match.start()) + 1}")
        for match in _CODE_SPAN.finditer(joined)
    ]
    return fenced + spans


def passages(lines: tuple[str, ...]) -> list[tuple[int, str]]:
    """Each heading, paragraph and list item of `lines`, with the number of its first line. A list
    item ends where the next list item starts."""
    found = list[tuple[int, list[str]]]()
    starts_a_passage = True
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            starts_a_passage = True
            continue
        heading = _HEADING.match(line)
        if starts_a_passage or heading or _LIST_MARKER.match(line):
            found.append((number, []))
        found[-1][1].append(line.strip())
        starts_a_passage = bool(heading)
    return [(number, " ".join(texts)) for number, texts in found]


def named_flags(text: str, name: str) -> list[Command]:
    """The flags of each code span that starts with a flag, such as `--label cleanup`, in each passage of
    the section *Filing a backlog issue* and in each passage that names that section, as a command of
    `COMMAND` and those flags alone."""
    found = list[Command]()
    in_section = False
    for number, passage in passages(prose_lines(text)):
        if heading := _HEADING.match(passage):
            in_section = heading.group(1) == SECTION
        elif in_section or f"*{SECTION}*" in passage:
            found.append(Command((*COMMAND.split(), *_FLAG_SPAN.findall(passage)), f"{name}:{number}"))
    return found


def parser_options(parser: argparse.ArgumentParser) -> dict[str, bool]:
    """Each option string of `parser`, with whether the option is required."""
    actions = parser._actions  # pyright: ignore[reportPrivateUsage] - argparse lists its options nowhere else
    return {option: action.required for action in actions for option in action.option_strings}


def command_defects(command: Command, options: Mapping[str, bool]) -> list[str]:
    """One line for each flag of `command` that `options` does not hold, and, when the command gives a
    value, one line for each required option that the command lacks."""
    arguments = command.words[_COMMAND_WORDS:]
    flags = {word.split("=", 1)[0] for word in arguments if word.startswith(FLAG_PREFIX)}
    defects = [f"{command.place}: {flag} is no flag of {COMMAND}" for flag in sorted(flags - options.keys())]
    if any(not word.startswith(FLAG_PREFIX) or "=" in word for word in arguments):
        required = {option for option, is_required in options.items() if is_required}
        defects += [f"{command.place}: the command lacks the required flag {flag}" for flag in sorted(required - flags)]
    return defects


def _file_parser() -> argparse.ArgumentParser:
    return subcommands(subcommands(command_parser())["backlog"])["file"]


def _document_commands() -> list[Command]:
    found = list[Command]()
    for path in process_documents():
        text, name = path.read_text(encoding="utf-8"), path.relative_to(_REPOSITORY).as_posix()
        found += commands(text, name) + named_flags(text, name)
    return found


def test_each_backlog_file_command_matches_the_parser() -> None:
    found = _document_commands()
    options = parser_options(_file_parser())

    defects = [defect for command in found for defect in command_defects(command, options)]

    assert any(command.place.startswith("src/yesmerge/standards/cycle-standards.md") for command in found)
    assert not defects, "Fix each command below, or the parser of `yesmerge backlog file`:\n" + "\n".join(defects)


OPTIONS = {"--title": True, "--why": True, "--label": False, "--help": False}


@pytest.mark.parametrize(
    ("words", "defects"),
    [
        (f"{COMMAND} --title <t> --why <w> --label cleanup", []),
        (f"{COMMAND} --title=<t> --why=<w>", []),
        (f"{COMMAND} --title <t>", ["a.md:1: the command lacks the required flag --why"]),
        (f"{COMMAND} --title=<t>", ["a.md:1: the command lacks the required flag --why"]),
        (
            f"{COMMAND} --title <t> --why <w> --from-pr <pr>",
            [f"a.md:1: --from-pr is no flag of {COMMAND}"],
        ),
        (f"{COMMAND} --title <t> --why <w> -x", [f"a.md:1: -x is no flag of {COMMAND}"]),
        (COMMAND, []),
        (f"{COMMAND} --help", []),
        (f"{COMMAND} --from-pr", [f"a.md:1: --from-pr is no flag of {COMMAND}"]),
    ],
)
def test_a_command_names_known_flags_and_each_required_one(words: str, defects: list[str]) -> None:
    assert command_defects(Command(tuple(words.split()), "a.md:1"), OPTIONS) == defects


def test_commands_read_spans_across_a_line_break_and_fenced_lines() -> None:
    text = (
        "# Real\n\nFile it with `yesmerge backlog file --title\n  <t>`, or `yesmerge backlog seen`.\n\n"
        "```bash\nyesmerge backlog file --why <w>\n```\n"
    )
    assert commands(text, "a.md") == [
        Command(("yesmerge", "backlog", "file", "--why", "<w>"), "a.md:7"),
        Command(("yesmerge", "backlog", "file", "--title", "<t>"), "a.md:3"),
    ]


def test_named_flags_read_the_section_and_each_passage_that_names_it() -> None:
    text = (
        "# Real\n\n## Other\n\n- Run `yesmerge x --on <n>` with `--reason`.\n"
        "- File it as *Filing a backlog issue* says,\n  with `--label cleanup`.\n\n"
        "## Filing a backlog issue\n\n- `--parent <issue>` files a sub-issue.\n\n## Next\n\nAdd `--json`.\n"
    )
    assert named_flags(text, "a.md") == [
        Command((*COMMAND.split(), "--label"), "a.md:6"),
        Command((*COMMAND.split(), "--parent"), "a.md:11"),
    ]


def test_the_options_hold_the_parser_s_required_flags() -> None:
    options = parser_options(_file_parser())

    assert {option for option, required in options.items() if required} == {"--title", "--why", "--where", "--source"}
