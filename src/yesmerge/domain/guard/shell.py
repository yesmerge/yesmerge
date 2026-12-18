"""How the guard reads a shell command: the simple commands of a compound command, the assignments
and wrappers before each, whether a pipe feeds each, the variables an earlier command assigned and the
folder each runs in. The reader reads no second shell dialect, so a command hidden by an unusual
spelling passes. A pipe into a group, as in `echo x | (cd /tmp && cat)`, feeds only the group's
first command in the reader. The reader drops the descriptor before a redirect, so `cat 2< draft.md`
reads as a command whose stdin a redirect feeds. `targets` reads the paths that a simple command
writes or destroys."""

import re
import shlex
from dataclasses import dataclass, field, replace

from yesmerge.domain.guard.paths import folder_after, program_name
from yesmerge.domain.guard.verdicts import GuardContext

_HEREDOC = r"""(?<!<)<<(?P<strip_tabs>-?)(?!<)[ \t]*(?P<delimiter>'[^'\n]*'|"[^"\n]*"|[^\s;&|<>()'"]+)"""
_COMMON_PIECES = rf"""(?P<continuation>\\\n) | \\. | {_HEREDOC} | (?P<line_break>\n) | (?P<double_quote>")"""
#: The pieces of shell text that the reader looks for outside and inside double quotes: a
#: single-quoted run, a comment that starts a word, a line continuation, an escaped character, a
#: heredoc operator with its delimiter, a line break and a double quote. A heredoc inside double
#: quotes is the heredoc of a command substitution, as in `"$(cat <<'EOF'`.
_PIECES = {
    False: re.compile(rf"""'[^']*' | (?P<comment>(?<![^\s;&|()])\#[^\n]*) | {_COMMON_PIECES}""", re.VERBOSE),
    True: re.compile(_COMMON_PIECES, re.VERBOSE),
}
_PUNCTUATION = "();<>|&\n"
#: The punctuation that opens a substitution inside a command: `(` after `$`, and `<(` and `>(`.
_SUBSTITUTION_OPENERS = ("(", "<(", ">(")
_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", ">&", "<", "<<", "<<<", "<>", "<&"})
_DESCRIPTOR = re.compile(r"\d+|-")
_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
#: The option cluster that hands a shell its command text, such as `-c` or `-lc`.
_COMMAND_OPTION = re.compile(r"-[a-z]*c[a-z]*")
#: The wrappers that run the words after their options, with the options that take a value.
_WRAPPERS = {
    "sudo": ("-u", "-g", "--user", "--group"),
    "env": ("-u", "-C", "--unset", "--chdir"),
    "timeout": ("-s", "-k", "--signal", "--kill-after"),
    "nice": ("-n", "--adjustment"),
    "caffeinate": ("-t", "-w"),
    "xargs": (
        *("-a", "-d", "-E", "-I", "-J", "-L", "-n", "-P", "-R", "-S", "-s"),
        *("--arg-file", "--delimiter", "--max-args", "--max-procs", "--max-chars", "--process-slot-var"),
    ),
    **dict.fromkeys(("nohup", "time", "command", "exec"), ()),
}
#: The wrappers that take operands after their options and before the program, with the count of
#: operands: the duration of `timeout`.
_WRAPPER_OPERANDS = {"timeout": 1}
_OPENERS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{"})
SHELLS = frozenset({"bash", "sh", "zsh"})


@dataclass(frozen=True)
class SimpleCommand:
    """One simple command with its variables spelled out: the leading assignments, the program and
    its words after every prefix, its redirects, and the context whose folder is where it runs."""

    assignments: dict[str, str]
    words: list[str]
    redirects: list[tuple[str, str]]
    context: GuardContext
    #: Whether a pipe feeds the command's stdin, as in `echo x | tee notes.md`.
    after_pipe: bool
    #: Whether a substitution cut the command, as `$(` cuts `python3 - $(name) <<'EOF'`, so that a
    #: later word or redirect of the command, such as the heredoc, lies in another simple command.
    cut_by_substitution: bool


def _heredocs_apart(command: str) -> tuple[str, list[str]]:
    """The command without each heredoc body, each comment and each line continuation, and the heredoc
    bodies. A heredoc body runs from the next line break to the first line that holds the delimiter
    alone."""
    kept, removed = list[str](), list[str]()
    bodies: list[re.Pattern[str]] = []
    position, in_double_quotes = 0, False
    while (piece := _PIECES[in_double_quotes].search(command, position)) is not None:
        found = piece.groupdict()
        kept.append(command[position : piece.start()])
        position = piece.end()
        in_double_quotes ^= found["double_quote"] is not None
        if found["delimiter"] is not None:
            delimiter = re.escape(re.sub(r"['\"\\]", "", found["delimiter"]))
            tabs = r"\t*" if found["strip_tabs"] else ""
            bodies.append(re.compile(rf"^{tabs}{delimiter}$\n?", re.MULTILINE))
        if found["continuation"] is None and found.get("comment") is None:
            kept.append(piece.group())
        if found["line_break"] is not None:
            for body in bodies:
                end = body.search(command, position)
                start, stop = (len(command), len(command)) if end is None else (end.start(), end.end())
                removed.append(command[position:start])
                position = stop
            bodies = []
    return "".join([*kept, command[position:]]), removed


def heredoc_bodies(command: str) -> list[str]:
    """The body of each heredoc of the command, such as the text that `--body "$(cat <<'EOF'` posts."""
    return _heredocs_apart(command)[1]


def split_commands(command: str) -> list[list[str]] | None:
    """The words of each simple command without its redirects, or None for a command that `shlex`
    cannot split. A run of punctuation other than a redirect ends a simple command."""
    split = _split_after_pipes(command)
    return None if split is None else [_separate_redirects(piece.words)[0] for piece in split]


@dataclass
class _SplitCommand:
    """The words of one simple command, whether a pipe feeds its stdin, and whether a substitution,
    such as `$(...)` or `<(...)`, cut the command, so that its later words lie in other commands."""

    words: list[str] = field(default_factory=list[str])
    after_pipe: bool = False
    cut_by_substitution: bool = False


def _split_after_pipes(command: str) -> list[_SplitCommand] | None:
    """Each simple command, or None for a command that `shlex` cannot split. A pipe before an opening
    parenthesis feeds the first command inside, and a pipe after a closing parenthesis feeds the next
    command."""
    lexer = shlex.shlex(_heredocs_apart(command)[0], posix=True, punctuation_chars=_PUNCTUATION)
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    commands = [_SplitCommand()]
    try:
        for token in lexer:
            if token and token not in _REDIRECTS and set(token) <= set(_PUNCTUATION):
                current = commands[-1]
                current.cut_by_substitution = bool(current.words) and token.startswith(_SUBSTITUTION_OPENERS)
                after_closers = token.lstrip(")")
                pipe = after_closers.startswith("|") and not after_closers.startswith("||")
                commands.append(_SplitCommand(after_pipe=pipe or (current.after_pipe and not current.words)))
            else:
                commands[-1].words.append(token)
    except ValueError:
        return None
    return [piece for piece in commands if piece.words]


def strip_prefixes(tokens: list[str]) -> tuple[dict[str, str], list[str]]:
    """The leading assignments, and the command after them, after a wrapper with its options and its
    operands, such as the duration of `timeout`, and after an opening word such as `then`. The
    program reads as its name, so `/usr/bin/git` is `git`."""
    assignments: dict[str, str] = {}
    rest = list(tokens)
    while rest:
        before_assignment = 1 if rest[0] == "export" and len(rest) > 1 else 0
        if _ASSIGNMENT.match(rest[before_assignment]):
            name, _, value = rest[before_assignment].partition("=")
            assignments[name] = value
            rest = rest[before_assignment + 1 :]
        elif (wrapper := program_name(rest[0])) in _WRAPPERS:
            rest = rest[1:]
            while rest and rest[0].startswith("-"):
                takes_value = rest[0] in _WRAPPERS[wrapper]
                rest = rest[2 if takes_value else 1 :]
            rest = rest[_WRAPPER_OPERANDS.get(wrapper, 0) :]
        elif rest[0] in _OPENERS:
            rest = rest[1:]
        else:
            break
    return assignments, [program_name(rest[0]), *rest[1:]] if rest else []


def spell_out(word: str, variables: dict[str, str]) -> str:
    """The word with each `$NAME` and `${NAME}` of `variables` spelled out."""
    return _VARIABLE.sub(lambda match: variables.get(match[1] or match[2], match[0]), word)


def _nested_shell_command(words: list[str]) -> str | None:
    """The command text that `bash -c`, `sh -c` or `zsh -c` runs, or None for any other command."""
    option = next((index for index, word in enumerate(words) if _COMMAND_OPTION.fullmatch(word)), len(words))
    return words[option + 1] if words[0] in SHELLS and option + 1 < len(words) else None


def _separate_redirects(words: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """The words without the redirects, and each redirect with its target. A descriptor number before
    a redirect, as in `2>`, and a duplicated output descriptor, as in `>&2`, name no word and no path.
    A duplicated input descriptor, as in `<&3`, stays as the redirect that feeds stdin."""
    plain: list[str] = []
    redirects: list[tuple[str, str]] = []
    pairs = iter(zip(words, [*words[1:], ""], strict=False))
    for word, following in pairs:
        if word in _REDIRECTS:
            next(pairs, None)
            if not (word == ">&" and _DESCRIPTOR.fullmatch(following)):
                redirects.append((word, following))
        elif not (word.isdigit() and following in _REDIRECTS):
            plain.append(word)
    return plain, redirects


def simple_commands(command: str, context: GuardContext, *, nested: bool = False) -> list[SimpleCommand] | None:
    """Each simple command in the folder where it runs, with each known `$NAME` and `${NAME}` spelled
    out, or None for a command that the reader cannot split. The command text of a shell's `-c` is
    read one level deep, under the shell's inline assignments, beside the shell's own command. `cd -`
    moves into no folder. A `cd` inside parentheses also moves the folder of the commands after them."""
    if (split := _split_after_pipes(command)) is None:
        return None
    variables = {**context.environment, "PWD": str(context.cwd)}
    found: list[SimpleCommand] = []
    for piece in split:
        assignments, prefixed = strip_prefixes([spell_out(word, variables) for word in piece.words])
        words, redirects = _separate_redirects(prefixed)
        if not words:
            variables.update(assignments)
        elif not nested and (text := _nested_shell_command(words)) is not None:
            inherited = replace(context, environment={**context.environment, **assignments})
            if (inner := simple_commands(text, inherited, nested=True)) is None:
                return None
            found += inner
        found.append(SimpleCommand(assignments, words, redirects, context, piece.after_pipe, piece.cut_by_substitution))
        if (folder := folder_after(words, context.cwd)) != context.cwd:
            context = replace(context, cwd=folder)
            variables["PWD"] = str(folder)
    return found
