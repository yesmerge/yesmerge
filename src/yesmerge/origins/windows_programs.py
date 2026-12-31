"""The program that Windows starts for a command. Windows starts only a program file by itself, so a
`.cmd` or `.bat` shim, such as `codex.cmd`, needs another program in front. `runnable` holds the
one entry, which `yesmerge.origins.windows_children` calls."""

import errno
import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from yesmerge.models import YesMergeError
from yesmerge.platform import program_on_path

#: The endings of a Windows program that only `cmd` runs, such as the npm shim `codex.cmd`.
_CMD_SCRIPT_SUFFIXES = frozenset({".cmd", ".bat"})
#: The characters that `cmd.exe` reads in an argument of `cmd /c`, so that the shim would get another
#: argument or `cmd.exe` would run another command: a line break ends the command, `%` and `!` expand
#: a variable, and the rest quote, chain or redirect.
_CMD_SPECIAL_CHARACTERS = frozenset('\r\n"%!&|<>^')
#: The command line by which a shim of npm starts its node script, such as
#: `"%_prog%"  "%dp0%\node_modules\@openai\codex\bin\codex.js" %*`. `_prog` is `node.exe` beside the
#: shim, or else `node` by the PATH, and `dp0` is the shim's folder. A shim that passes node an
#: option of the script's first line puts the option between the two quoted parts, so it does not
#: match.
_NPM_SHIM_SCRIPT = re.compile(r'"%_prog%"[ \t]+"%dp0%\\(?P<script>[^"%\r\n]+)" %\*[ \t]*\r?$', re.MULTILINE)
#: The program file of node on Windows. With the ending, `shutil.which` finds no `node.js` file,
#: which npm's shim keeps out of its own search too.
_NODE_PROGRAM = "node.exe"


def runnable(command: Sequence[str], environment: Mapping[str, str] | None) -> list[str] | str:
    """`command` with its program by the full path that the PATH of `environment`, or of this process,
    gives, as `program_on_path` finds it without the current folder. A `.cmd` or `.bat` shim that npm
    wrote for a node script, such as `codex.cmd`, runs as node on the script, as `_npm_node_command`
    says, so that a prompt of many lines reaches the script unchanged. Every other shim runs through
    `cmd /c`, as `_through_cmd` says. A program that the PATH does not hold raises
    `FileNotFoundError`, as its start would raise it. Windows would search the current folder for the
    bare name of such a program."""
    path = None if environment is None else environment.get("PATH")
    found = program_on_path(command[0], path)
    if found is None:
        raise _not_on_the_path(command[0])
    if Path(found).suffix.lower() not in _CMD_SCRIPT_SUFFIXES:
        return [found, *command[1:]]
    node_command = _npm_node_command(Path(found), path)
    if node_command is not None:
        return [*node_command, *command[1:]]
    return _through_cmd([found, *command[1:]])


def _npm_node_command(shim: Path, path: str | None) -> list[str] | None:
    """The program and the script with which the npm shim `shim` starts its node script, as
    `_NPM_SHIM_SCRIPT` reads them: `node.exe` beside the shim, or else `node.exe` by the PATH `path`,
    and the script under the shim's folder. A node that the PATH does not hold raises
    `FileNotFoundError`, as `runnable` says. Return None for a shim of another form, such as a shim of pnpm, and for a
    shim whose script is no file."""
    named = _NPM_SHIM_SCRIPT.search(shim.read_text(encoding="utf-8", errors="replace"))
    if named is None:
        return None
    script = shim.parent.joinpath(*named["script"].split("\\"))
    if not script.is_file():
        return None
    beside = shim.parent / _NODE_PROGRAM
    node = str(beside) if beside.is_file() else program_on_path(_NODE_PROGRAM, path)
    if node is None:
        raise _not_on_the_path(_NODE_PROGRAM)
    return [node, str(script)]


def _not_on_the_path(program: str) -> FileNotFoundError:
    """The error of the start of `program`, which no folder of the PATH holds."""
    return FileNotFoundError(errno.ENOENT, "no folder of the PATH holds the program", program)


def _through_cmd(found_command: Sequence[str]) -> str:
    """The shim command `found_command`, whose first part is the shim's full path, as one command
    line, `cmd /d /s /c "<the command line>"`, with `cmd` by the path of `COMSPEC`, so that no
    `cmd.exe` of the current folder runs. `/d` keeps the `AutoRun` command of the registry from
    writing into the output or changing the folder, and with `/s` `cmd.exe` strips the outer pair of
    quotes and keeps the quotes of a path or an argument with a space. A shim path or argument that
    holds a character of `_CMD_SPECIAL_CHARACTERS`, such as the line break of a prompt, raises
    `YesMergeError`, because `cmd.exe` would change it."""
    if special := _CMD_SPECIAL_CHARACTERS.intersection("".join(found_command)):
        raise YesMergeError(
            f"`{found_command[0]}` runs through cmd, which would change a part that holds {sorted(special)}"
        )
    return f'"{os.environ["COMSPEC"]}" /d /s /c "{subprocess.list2cmdline(found_command)}"'
