import os
import sys
from collections.abc import Generator
from pathlib import Path

import pytest

from yesmerge import platform
from yesmerge.models import YesMergeError
from yesmerge.platform import current_platform

#: The text of `/proc/version` under WSL2 and under a Linux of its own, as each kernel writes it.
WSL_KERNEL = "Linux version 6.6.87.2-microsoft-standard-WSL2 (root@439a258ad544) (gcc (GCC) 11.2.0) #1 SMP\n"
LINUX_KERNEL = "Linux version 6.8.0-51-generic (buildd@lcy02-amd64-091) (x86_64-linux-gnu-gcc-13) #52-Ubuntu SMP\n"


@pytest.fixture(autouse=True)
def fresh_answer() -> Generator[None]:
    """Clear the cached answer before and after each test, so that no test sees the platform of another."""
    current_platform.cache_clear()
    yield
    current_platform.cache_clear()


@pytest.fixture
def kernel_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The file that a Linux process reads as its kernel text, still to be written by the test."""
    path = tmp_path / "version"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(platform, "KERNEL_VERSION_FILE", path)
    return path


@pytest.mark.parametrize(("system", "expected"), [("darwin", "macos"), ("win32", "windows")])
def test_macos_and_windows_come_from_the_system_name(
    monkeypatch: pytest.MonkeyPatch, system: str, expected: str
) -> None:
    monkeypatch.setattr(sys, "platform", system)
    assert current_platform() == expected


@pytest.mark.parametrize(("kernel", "expected"), [(LINUX_KERNEL, "linux"), (WSL_KERNEL, "wsl")], ids=["linux", "wsl"])
def test_wsl_comes_from_the_kernel_text_of_linux(kernel_file: Path, kernel: str, expected: str) -> None:
    kernel_file.write_text(kernel, encoding="utf-8")
    assert current_platform() == expected


def test_a_platform_that_the_tool_does_not_run_on_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "freebsd14")
    with pytest.raises(YesMergeError, match="not on the platform freebsd14"):
        current_platform()


#: The file name of the fake git. Its extension is one of `PATHEXT`, so that `shutil.which` of a
#: Windows host finds the file too.
GIT = "git.exe"


@pytest.fixture
def git_in_checkout_and_on_the_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    """A git at the top of the current folder, a project checkout, and the real git in a folder
    `bin`. The pair holds the checkout's file and the real file."""
    checkout_git = tmp_path / "checkout" / GIT
    real_git = tmp_path / "bin" / GIT
    for program in (checkout_git, real_git):
        program.parent.mkdir()
        program.touch(mode=0o755)
    monkeypatch.chdir(checkout_git.parent)
    return checkout_git, real_git


@pytest.mark.parametrize(
    "folders_before", [[], ["."], [""]], ids=["the-real-folder", "the-current-folder-first", "an-empty-folder-first"]
)
def test_on_windows_a_program_on_the_path_is_found_without_the_current_folder(
    monkeypatch: pytest.MonkeyPatch, git_in_checkout_and_on_the_path: tuple[Path, Path], folders_before: list[str]
) -> None:
    _, real_git = git_in_checkout_and_on_the_path
    monkeypatch.setattr(platform, "current_platform", lambda: "windows")
    path = os.pathsep.join([*folders_before, str(real_git.parent)])
    assert platform.program_on_path(GIT, path) == str(real_git)


@pytest.mark.usefixtures("git_in_checkout_and_on_the_path")
@pytest.mark.parametrize(
    ("system", "found"), [("windows", None), ("linux", f".{os.sep}{GIT}")], ids=["windows", "posix"]
)
def test_a_path_of_only_the_current_folder_finds_the_program_only_on_posix(
    monkeypatch: pytest.MonkeyPatch, system: str, found: str | None
) -> None:
    monkeypatch.setattr(platform, "current_platform", lambda: system)
    assert platform.program_on_path(GIT, ".") == found


def test_on_windows_a_program_with_a_folder_is_found_by_its_own_path(
    monkeypatch: pytest.MonkeyPatch, git_in_checkout_and_on_the_path: tuple[Path, Path]
) -> None:
    checkout_git, _ = git_in_checkout_and_on_the_path
    monkeypatch.setattr(platform, "current_platform", lambda: "windows")
    assert platform.program_on_path(str(checkout_git), "") == str(checkout_git)


def test_on_windows_the_path_of_this_process_is_the_default(
    monkeypatch: pytest.MonkeyPatch, git_in_checkout_and_on_the_path: tuple[Path, Path]
) -> None:
    _, real_git = git_in_checkout_and_on_the_path
    monkeypatch.setattr(platform, "current_platform", lambda: "windows")
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(real_git.parent)]))
    assert platform.program_on_path(GIT) == str(real_git)


def test_the_project_shell_on_posix_is_a_login_bash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert platform.project_shell() == ["bash", "-lc"]


@pytest.mark.parametrize("git_folder", [Path("cmd"), Path("mingw64", "bin")], ids=["git-of-cmd", "git-of-git-bash"])
def test_the_project_shell_on_windows_is_the_bash_of_git_for_windows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, git_folder: Path
) -> None:
    install = tmp_path / "Git"
    git = install / git_folder / "git.exe"
    bash = install / "bin" / "bash.exe"
    for program in (git, bash):
        program.parent.mkdir(parents=True, exist_ok=True)
        program.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(platform, "program_on_path", lambda _name: str(git))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    assert platform.project_shell() == [str(bash), "-lc"]


@pytest.mark.parametrize("git_found", [False, True], ids=["no-git", "git-without-bash"])
def test_the_project_shell_on_windows_without_git_for_windows_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, git_found: bool
) -> None:
    git = tmp_path / "cmd" / "git.exe"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(platform, "program_on_path", lambda _name: str(git) if git_found else None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(YesMergeError, match="the project steps run in Git Bash; install Git for Windows"):
        platform.project_shell()


def test_openssl_on_windows_is_the_openssl_of_git_for_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    git = tmp_path / "Git" / "cmd" / "git.exe"
    openssl = tmp_path / "Git" / "usr" / "bin" / "openssl.exe"
    for program in (git, openssl):
        program.parent.mkdir(parents=True, exist_ok=True)
        program.touch()
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(platform, "program_on_path", lambda _name: str(git))  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    assert platform.openssl_program() == str(openssl)


@pytest.mark.parametrize(
    ("system", "error"),
    [
        ("win32", "YesMerge signs with the openssl of Git for Windows; install Git for Windows"),
        ("linux", "YesMerge signs with the program openssl; install the package openssl"),
    ],
    ids=["windows", "linux"],
)
def test_a_machine_without_openssl_names_its_install(  # noqa: PLR0913 -- the fixtures and the values of the cases
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system: str, error: str
) -> None:
    kernel_version = tmp_path / "version"
    kernel_version.write_text(LINUX_KERNEL, encoding="utf-8")
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(platform, "KERNEL_VERSION_FILE", kernel_version)
    monkeypatch.setattr(platform, "program_on_path", lambda _name: None)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    with pytest.raises(YesMergeError, match=error):
        platform.openssl_program()


@pytest.mark.parametrize(("system", "windows"), [("darwin", False), ("win32", True)], ids=["posix", "windows"])
def test_the_temporary_root_is_tmp_on_posix_and_the_profile_s_temporary_folder_on_windows(  # noqa: PLR0913 -- the values of the cases
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, system: str, windows: bool
) -> None:
    monkeypatch.setattr(sys, "platform", system)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("TEMP", "C:\\Users\\RUNNER~1\\AppData\\Local\\Temp")
    assert platform.temporary_root() == (tmp_path / "AppData" / "Local" / "Temp" if windows else Path("/tmp"))


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("C:\\Users\\alice\\.claude", "\\\\?\\C:\\Users\\alice\\.claude"),
        ("C:\\Users\\alice\\..\\bob", "\\\\?\\C:\\Users\\bob"),
        ("\\\\server\\share\\alice", "\\\\?\\UNC\\server\\share\\alice"),
        ("\\\\?\\C:\\Users\\alice", "\\\\?\\C:\\Users\\alice"),
    ],
    ids=["drive", "parent step", "network", "already long"],
)
def test_on_windows_a_long_path_is_absolute_with_the_long_path_start(
    monkeypatch: pytest.MonkeyPatch, path: str, expected: str
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert str(platform.long_path(Path(path))) == expected


def test_on_posix_a_long_path_is_the_path_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert platform.long_path(Path("relative/../path")) == Path("relative/../path")
