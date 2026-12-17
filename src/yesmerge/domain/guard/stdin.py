"""The rule `stdin-read` warns on a command that reads stdin and gets no input from the command. The
rule covers `cat` without a file operand or with `-`, `tee` and `python3 -`. The Bash tool of Claude
Code connects stdin to a socket that never ends, so such a read waits forever."""

import re

from yesmerge.domain.guard.shell import SimpleCommand
from yesmerge.domain.guard.verdicts import RuleText, Verdict, warn

STDIN_READ_RULE = "stdin-read"
#: The redirects that give a command its stdin, such as a heredoc.
_STDIN_REDIRECTS = frozenset({"<", "<<", "<<<", "<>", "<&"})
#: The operand that names stdin as the input file.
_STDIN_OPERAND = "-"
#: The words that start the operands: `-`, and `--`, after which a word such as `-notes.md` is a file.
_OPERAND_STARTS = frozenset({_STDIN_OPERAND, "--"})
_PYTHON = re.compile(r"python3?(\.\d+)?")


def stdin_read(command: SimpleCommand) -> Verdict | None:
    """A warning on a command that reads stdin when no pipe and no redirect of stdin feeds it. A command
    that a substitution cut gets no warning, because its heredoc may lie after the substitution."""
    redirected = any(operator in _STDIN_REDIRECTS for operator, _ in command.redirects)
    if command.after_pipe or command.cut_by_substitution or redirected or not _reads_stdin(command.words):
        return None
    return warn(
        STDIN_READ_RULE,
        RuleText(
            fact=f"`{command.words[0]}` reads stdin, and the command feeds it no pipe, no `<` and no heredoc.",
            consequence="The Bash tool connects stdin to a socket that never ends, so the command waits forever, "
            "and no later command of the call runs.",
            route=f"Write the file with the Write tool, or feed `{command.words[0]}` by a heredoc, such as "
            "`<<'EOF'`, by a pipe or by `< <the input file>`.",
        ),
    )


def _reads_stdin(words: list[str]) -> bool:
    """Whether the program reads stdin by its words: `tee` always, `cat` without a file operand or with
    `-`, and Python when its first operand is `-`."""
    program, arguments = words[0], words[1:]
    first_operand = next((word for word in arguments if word in _OPERAND_STARTS or not word.startswith("-")), None)
    if program == "tee":
        return True
    if program == "cat":
        return first_operand is None or _STDIN_OPERAND in arguments
    return bool(_PYTHON.fullmatch(program)) and first_operand == _STDIN_OPERAND
