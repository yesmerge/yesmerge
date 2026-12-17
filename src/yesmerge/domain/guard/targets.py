"""The paths that a simple command writes or destroys."""

from yesmerge.domain.guard.paths import resolvable
from yesmerge.domain.guard.shell import SimpleCommand

#: The redirects whose target a write names, and those whose target a write empties.
_WRITE_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>"})
_DESTROY_REDIRECTS = frozenset({">", ">|"})
#: The programs whose every operand a write names, and those whose every operand it destroys.
_WRITE_OPERANDS = frozenset({"tee", "rm", "rmdir", "truncate", "touch", "mkdir", "chmod", "ln"})
_DESTROY_OPERANDS = frozenset({"rm", "rmdir", "truncate"})
_LAST_OPERAND = frozenset({"cp", "mv", "install"})


def _paths(words: list[str]) -> list[str]:
    """The words that name a path: no device, and no word that `resolvable` rejects."""
    return [word for word in words if not word.startswith("/dev/") and resolvable(word)]


def _operands(words: list[str]) -> list[str]:
    """The words after the program that are no option, and every word after `--`."""
    end = words.index("--") if "--" in words else len(words)
    return [word for word in words[1:end] if not word.startswith("-")] + words[end + 1 :]


def _sed_files(words: list[str]) -> list[str]:
    """The files of `sed -i`: the words after the script. A bare `-i` takes the next word as its
    suffix, and `-e` or `-f` gives the script, which then takes no operand."""
    if not any(word.startswith("-i") for word in words):
        return []
    files, script_given, skip = list[str](), False, False
    for word in words[1:]:
        script_given |= not skip and word in {"-e", "-f"}
        if not skip and not word.startswith("-"):
            files.append(word)
        skip = not skip and word in {"-e", "-f", "-i"}
    return files if script_given else files[1:]


def write_targets(command: SimpleCommand) -> list[str]:
    """The paths that a simple command creates, changes or removes, as far as its words show them."""
    words, operands = command.words, _operands(command.words)
    by_program = {
        **dict.fromkeys(_WRITE_OPERANDS, operands),
        **dict.fromkeys(_LAST_OPERAND, operands[-1:]),
        "sed": _sed_files(words),
        "dd": [word.removeprefix("of=") for word in words if word.startswith("of=")],
    }
    redirected = [target for redirect, target in command.redirects if redirect in _WRITE_REDIRECTS]
    return _paths(redirected + by_program.get(words[0] if words else "", []))


def destroy_targets(command: SimpleCommand) -> list[str]:
    """The paths that a simple command deletes, moves away or empties."""
    words, operands = command.words, _operands(command.words)
    by_program = {
        **dict.fromkeys(_DESTROY_OPERANDS, operands),
        "mv": operands[:-1],
        "find": operands[:1] if "-delete" in words else [],
    }
    redirected = [target for redirect, target in command.redirects if redirect in _DESTROY_REDIRECTS]
    return _paths(redirected + by_program.get(words[0] if words else "", []))
