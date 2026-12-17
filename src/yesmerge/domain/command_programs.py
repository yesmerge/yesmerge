"""The programs that a shell command runs, in their order, as the strip of a Bash call names them,
such as `pytest → git commit → git push`. The reader splits the command as the guard does."""

import re
from itertools import takewhile

from yesmerge.domain.guard.shell import split_commands, strip_prefixes
from yesmerge.names import TOOL_NAME

#: The programs that a strip leaves out, because they say nothing of what the call ran: the programs
#: that only shape the output of the program before them in a pipe, such as `tail -1`, and `cd`.
_LEFT_OUT = frozenset({"tail", "head", "cut", "tee", "sort", "uniq", "wc", "cd"})
#: The programs whose name needs their first words, with the count of those words, such as
#: `git commit` or `gh pr edit`.
_SUBCOMMAND_WORDS = {"git": 1, "gh": 2, TOOL_NAME: 2, "uv": 1}
#: A word that can name a subcommand. An option, a number, a path or a query text ends the name.
_SUBCOMMAND = re.compile(r"[a-z][a-z-]*")
#: The programs that run the program after a word of their own, such as `uv run pytest`. Any other
#: `uv` command, such as `uv sync`, names `uv` with its subcommand.
_RUNNERS = {"uv": "run", "uvx": None}


def programs_of(command: str) -> tuple[str, ...]:
    """The name of each program that `command` runs, in order, without the programs of `_LEFT_OUT`.
    An empty tuple for a command that the reader cannot split, such as one with an open quote."""
    simple_commands = split_commands(command)
    if simple_commands is None:
        return ()
    names = (_name_of(strip_prefixes(words)[1]) for words in simple_commands)
    return tuple(name for name in names if name is not None and name not in _LEFT_OUT)


def _name_of(words: list[str]) -> str | None:
    """The name of the program of one simple command, with up to the count of words that
    `_SUBCOMMAND_WORDS` gives, such as `yesmerge deliver` of `yesmerge deliver 2584`. None for a
    command of assignments only."""
    if words and words[0] in _RUNNERS and _RUNNERS[words[0]] in (None, *words[1:2]):
        words = words[1 if _RUNNERS[words[0]] is None else 2 :]
        while words and words[0].startswith("-"):
            words = words[1:]
    if not words:
        return None
    count = _SUBCOMMAND_WORDS.get(words[0], 0)
    subcommand = takewhile(_SUBCOMMAND.fullmatch, words[1 : 1 + count])
    return " ".join([words[0], *subcommand])
