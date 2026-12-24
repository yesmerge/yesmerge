"""The platform that the tool runs on: macOS, Linux, Linux inside WSL2, or Windows, the lookup of a
program on the PATH there, the shell that runs a project's steps there, and the `openssl` there."""

import ntpath
import os
import shutil
import sys
from functools import cache
from pathlib import Path
from typing import Literal

from yesmerge.models import YesMergeError
from yesmerge.names import TOOL_NAME

#: The programs that the tool calls, which the PATH of the doctor and of each scheduled job must find.
REQUIRED_PROGRAMS = ("git", "gh", "claude", "uv")
#: The platforms that the tool runs on. `wsl` is Linux inside WSL2.
Platform = Literal["macos", "linux", "wsl", "windows"]
#: The file whose text names the kernel on Linux. Under WSL2 the text holds the word `microsoft`.
KERNEL_VERSION_FILE = Path("/proc/version")
_WSL_KERNEL_WORD = "microsoft"
#: The option of bash that runs its next argument as the command of a login shell.
_LOGIN_COMMAND = "-lc"
#: The bash and the openssl of Git for Windows, under the folder of its install.
_GIT_BASH = Path("bin", "bash.exe")
_GIT_OPENSSL = Path("usr", "bin", "openssl.exe")
#: The folder of the temporary folders of a headless run on POSIX, and below the home folder on Windows.
_POSIX_TEMPORARY_ROOT = Path("/tmp")
_WINDOWS_TEMPORARY_ROOT = Path("AppData", "Local", "Temp")
#: The start of the long-path form of a Windows path, which lets a path pass 260 characters also on a
#: machine with the Windows default of no long paths. Windows also gives this start to the target of
#: a directory junction.
WINDOWS_LONG_PATH_PREFIX = "\\\\?\\"
#: The start of a network path of Windows, such as `\\server\share`, and of its long-path form.
_WINDOWS_NETWORK_PREFIX = "\\\\"
_WINDOWS_LONG_NETWORK_PREFIX = "\\\\?\\UNC\\"


@cache
def current_platform() -> Platform:
    """The platform of this process, from `sys.platform` and, on Linux, from the text of
    `KERNEL_VERSION_FILE`. Raises on a platform that the tool does not run on, such as FreeBSD."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "linux":
        return "wsl" if _WSL_KERNEL_WORD in KERNEL_VERSION_FILE.read_text(encoding="utf-8").lower() else "linux"
    raise YesMergeError(f"YesMerge runs on macOS, Linux, WSL2 and Windows, not on the platform {sys.platform}")


def program_on_path(program: str, path: str | None = None) -> str | None:
    """The path of the file of `program` that `path`, or the PATH of this process, finds, as
    `shutil.which` finds it, or None when no folder of the PATH holds the program. On Windows, look
    only in the absolute folders of the PATH. There `shutil.which` looks in the current folder first,
    so a `git.exe` at the top of a project checkout would run in place of the real git. A `program`
    with a folder, such as `C:\\Python\\python.exe`, is found by its own path."""
    if current_platform() != "windows" or Path(program).name != program:
        return shutil.which(program, path=path)
    folders = (os.environ.get("PATH", "") if path is None else path).split(os.pathsep)
    absolute_folders = (folder for folder in folders if Path(folder).is_absolute())
    return next((found for folder in absolute_folders if (found := shutil.which(str(Path(folder, program))))), None)


def project_shell() -> list[str]:
    """The program and its option that run a project step, with the step's command as the next
    argument: a login `bash`. On Windows, the `bash` of the PATH can be the launcher of WSL2, so the
    program is the bash of Git for Windows, `bin/bash.exe` below the folder of its install. Without
    Git for Windows, raise `YesMergeError`."""
    if current_platform() != "windows":
        return ["bash", _LOGIN_COMMAND]
    bash = _git_for_windows_file(_GIT_BASH)
    if bash is None:
        raise YesMergeError("the project steps run in Git Bash; install Git for Windows")
    return [str(bash), _LOGIN_COMMAND]


def openssl_program() -> str:
    """The path of the program `openssl`, which signs a request of a GitHub App. On Windows it is the
    openssl of Git for Windows, `usr/bin/openssl.exe` below the folder of its install. On every other
    platform it is the openssl of the PATH. Without it, raise `YesMergeError`, which names the install."""
    if current_platform() == "windows":
        found = _git_for_windows_file(_GIT_OPENSSL)
        if found is None:
            raise YesMergeError("YesMerge signs with the openssl of Git for Windows; install Git for Windows")
        return str(found)
    on_path = program_on_path("openssl")
    if on_path is None:
        raise YesMergeError("YesMerge signs with the program openssl; install the package openssl")
    return on_path


def _git_for_windows_file(relative: Path) -> Path | None:
    """The file at `relative` below the nearest folder above the `git` of the PATH that holds it, such
    as `C:\\Program Files\\Git\\bin\\bash.exe` above `C:\\Program Files\\Git\\cmd\\git.exe`, or None."""
    git = program_on_path("git")
    folders = () if git is None else Path(git).parents
    return next((folder / relative for folder in folders if (folder / relative).is_file()), None)


def temporary_root() -> Path:
    """The folder that holds the temporary folders of a headless run, such as a reviewer's findings
    folder, and that the settings files of a reviewer and a challenger let the run read. On POSIX it
    is `/tmp`. On Windows it is the default temporary folder of the profile, such as
    `C:\\Users\\alice\\AppData\\Local\\Temp`, which the rule `~/AppData/Local/Temp/**` of the settings
    files names. It does not follow `TEMP`, which can name another folder or the short form of the
    same folder."""
    return Path.home() / _WINDOWS_TEMPORARY_ROOT if current_platform() == "windows" else _POSIX_TEMPORARY_ROOT


def long_path(path: Path) -> Path:
    """On Windows, `path` in the long-path form, such as `\\\\?\\C:\\Users\\alice\\.claude\\projects`.
    A folder of a Claude Code project can be long, because its name holds the whole path of the
    project's folder. A path in this form is absolute, has no `..`, and passes 260 characters. Every
    other platform gets `path` as it is."""
    if current_platform() != "windows":
        return path
    absolute = ntpath.abspath(path)
    if absolute.startswith(WINDOWS_LONG_PATH_PREFIX):
        return Path(absolute)
    if absolute.startswith(_WINDOWS_NETWORK_PREFIX):
        return Path(_WINDOWS_LONG_NETWORK_PREFIX + absolute.removeprefix(_WINDOWS_NETWORK_PREFIX))
    return Path(WINDOWS_LONG_PATH_PREFIX + absolute)


def uv_tool_folder(platform: Platform) -> Path:
    """The folder where uv installs the tool: below `~/.local/share` on POSIX, and below the folder that
    `APPDATA` names on Windows, where `uv tool dir` prints `%APPDATA%\\uv\\tools`."""
    if platform == "windows":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "uv/tools" / TOOL_NAME
    return Path.home() / ".local/share/uv/tools" / TOOL_NAME


def tool_command(platform: Platform) -> Path:
    """The installed tool's command, in `~/.local/bin` on every platform, as the program `yesmerge.exe`
    on Windows."""
    return Path.home() / ".local/bin" / (f"{TOOL_NAME}.exe" if platform == "windows" else TOOL_NAME)


#: The database folder and the tool's install, each path of which is a tool state path.
