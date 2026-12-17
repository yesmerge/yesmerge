"""The platform that the tool runs on: macOS, Linux, Linux inside WSL2, or Windows, the lookup of a
program on the PATH there, and the shell that runs a project's steps there."""

import os
import shutil
import sys
from functools import cache
from pathlib import Path
from typing import Literal

from yesmerge.models import YesMergeError

#: The platforms that the tool runs on. `wsl` is Linux inside WSL2.
Platform = Literal["macos", "linux", "wsl", "windows"]
#: The file whose text names the kernel on Linux. Under WSL2 the text holds the word `microsoft`.
KERNEL_VERSION_FILE = Path("/proc/version")
_WSL_KERNEL_WORD = "microsoft"
#: The option of bash that runs its next argument as the command of a login shell.
_LOGIN_COMMAND = "-lc"
#: The bash of Git for Windows, under the folder of its install.
_GIT_BASH = Path("bin", "bash.exe")
#: The folder of the temporary folders of a headless run on POSIX, and below the home folder on Windows.
_POSIX_TEMPORARY_ROOT = Path("/tmp")
_WINDOWS_TEMPORARY_ROOT = Path("AppData", "Local", "Temp")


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
    program is the bash of Git for Windows: `bin/bash.exe` of the nearest folder above the `git` of
    the PATH, such as `C:\\Program Files\\Git` above `C:\\Program Files\\Git\\cmd\\git.exe`. Without Git
    for Windows, raise `YesMergeError`."""
    if current_platform() != "windows":
        return ["bash", _LOGIN_COMMAND]
    git = program_on_path("git")
    folders = () if git is None else Path(git).parents
    bash = next((folder / _GIT_BASH for folder in folders if (folder / _GIT_BASH).is_file()), None)
    if bash is None:
        raise YesMergeError("the project steps run in Git Bash; install Git for Windows")
    return [str(bash), _LOGIN_COMMAND]


def temporary_root() -> Path:
    """The folder that holds the temporary folders of a headless run, such as a reviewer's findings
    folder, and that the settings files of a reviewer and a challenger let the run read. On POSIX it
    is `/tmp`. On Windows it is the default temporary folder of the profile, such as
    `C:\\Users\\alice\\AppData\\Local\\Temp`, which the rule `~/AppData/Local/Temp/**` of the settings
    files names. It does not follow `TEMP`, which can name another folder or the short form of the
    same folder."""
    return Path.home() / _WINDOWS_TEMPORARY_ROOT if current_platform() == "windows" else _POSIX_TEMPORARY_ROOT
