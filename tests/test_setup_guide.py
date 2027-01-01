"""Each `yesmerge` command that the setup guide `docs/setup.md` names exists in the parser of this checkout,
with each of its flags."""

import re
from pathlib import Path

import pytest
from test_architecture import subcommands
from test_backlog_file_commands import parser_options

from yesmerge.cli import command_parser

GUIDE = Path(__file__).parents[1] / "docs" / "setup.md"
#: A code span that starts with `yesmerge`, such as `yesmerge project add .`.
_COMMAND_SPAN = re.compile(r"`(yesmerge [^`]+)`")
FLAG_PREFIX = "--"


def guide_commands(text: str) -> list[list[str]]:
    """The words after `yesmerge` of each command span of `text`."""
    return [span.split()[1:] for span in _COMMAND_SPAN.findall(text)]


def command_defects(words: list[str]) -> list[str]:
    """One line for each word of `words` that names no subcommand where the parser wants one, and for
    each flag that the named command lacks."""
    parser = command_parser()
    position = 0
    names = [word for word in words if not word.startswith(FLAG_PREFIX)]
    while (choices := subcommands(parser)) and position < len(names):
        if names[position] not in choices:
            return [f"yesmerge {' '.join(words)}: {names[position]} is no command"]
        parser = choices[names[position]]
        position += 1
    flags = {word.split("=", 1)[0] for word in words if word.startswith(FLAG_PREFIX)}
    return [f"yesmerge {' '.join(words)}: {flag} is no flag" for flag in sorted(flags - parser_options(parser).keys())]


def test_the_guide_names_commands() -> None:
    assert len(guide_commands(GUIDE.read_text(encoding="utf-8"))) > 1


def test_each_command_of_the_guide_exists_in_the_parser() -> None:
    defects = [
        defect for words in guide_commands(GUIDE.read_text(encoding="utf-8")) for defect in command_defects(words)
    ]
    assert defects == []


@pytest.mark.parametrize(
    ("words", "defects"),
    [
        (["project", "add", "."], []),
        (["project", "set", "acme/widget", "--runner", "on"], []),
        (["project", "launch"], ["yesmerge project launch: launch is no command"]),
        (["doctor", "--projects", "."], ["yesmerge doctor --projects .: --projects is no flag"]),
        (["inbox", "--all"], []),
        (["inbox", "--all", "launch"], ["yesmerge inbox --all launch: launch is no command"]),
        (["inbox", "--every"], ["yesmerge inbox --every: --every is no flag"]),
        (["setup"], ["yesmerge setup: setup is no command"]),
    ],
)
def test_command_defects_names_an_unknown_command_and_an_unknown_flag(words: list[str], defects: list[str]) -> None:
    assert command_defects(words) == defects
