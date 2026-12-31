"""The quarantine flag of macOS, `com.apple.quarantine`, on the program files of an agent CLI, and the
signature check of such a file. macOS gives the flag to a file that a program such as Homebrew
downloads. A program whose flag lacks the bit "approved by the user" waits behind a Gatekeeper
prompt before its first instruction. It waits so when a process without a window starts it, such as
a worker. The module calls `xattr` and `codesign`, the tools of macOS."""

import os
import stat
from pathlib import Path

from yesmerge.models import YesMergeError
from yesmerge.origins.child_processes import shown_command
from yesmerge.origins.command import run, run_to_its_end, unreadable

QUARANTINE_FLAG = "com.apple.quarantine"
#: The words by which `xattr -p` reports a file without the flag. `xattr` exits 1 for that and for a
#: failure, such as a file that it may not read.
_NO_FLAG = "No such xattr"
#: The bit of the flag's first field that marks a file that the human approved. The field is
#: hexadecimal: `03c1` holds the bit and `0381` lacks it, as measured on 2026-11-16.
APPROVED_BIT = 0x40
#: The first bytes of a Mach-O file, the format of a macOS program and of a library: 64-bit and
#: 32-bit, in both byte orders, and a universal file that holds several.
_MACH_O_MAGICS = frozenset(
    bytes.fromhex(magic) for magic in ("cffaedfe", "feedfacf", "cefaedfe", "feedface", "cafebabe", "bebafeca")
)
_MAGIC_BYTES = 4
#: How long one call of `xattr` may take.
_FLAG_CALL_SECONDS = 5.0
#: How long one signature check may take. The check of the 350 MB file of Claude Code took 1 second
#: on 2026-11-16.
_SIGNATURE_CHECK_SECONDS = 30.0


def program_files(folder: Path) -> list[Path]:
    """Each Mach-O file with the executable bit in `folder` and its subfolders, such as a program or a
    library, sorted. The function leaves out a link, because its target is a file of its own. A file of another
    format with the executable bit, such as a JSON file of Codex, is no program, and would fail the
    signature check."""
    files = (Path(root) / name for root, _folders, names in os.walk(folder, onerror=_raise) for name in names)
    return sorted(file for file in files if _is_a_program(file))


def _raise(error: OSError) -> None:
    """Raise the error of a folder that `os.walk` cannot read, which `os.walk` would skip by itself."""
    raise error


def _is_a_program(file: Path) -> bool:
    """Whether `file` is a Mach-O file with the executable bit, and no link."""
    mode = file.lstat().st_mode
    if not stat.S_ISREG(mode) or not mode & stat.S_IXUSR:
        return False
    with file.open("rb") as content:
        return content.read(_MAGIC_BYTES) in _MACH_O_MAGICS


def unapproved(file: Path) -> bool:
    """Whether `file` carries the quarantine flag without `APPROVED_BIT`. A file without the flag is
    approved, because Gatekeeper judges only a flagged file."""
    command = ("xattr", "-p", QUARANTINE_FLAG, str(file))
    read = run_to_its_end(command, _FLAG_CALL_SECONDS, file.parent)
    if read.returncode != 0 and _NO_FLAG in read.stderr:
        return False
    if read.returncode != 0:
        raise YesMergeError(f"`{shown_command(command)}` exited {read.returncode}: {read.stderr.strip()}")
    flag = read.stdout.strip()
    try:
        flags = int(flag.split(";")[0], 16)
    except ValueError as error:
        raise unreadable(command, flag) from error
    return not flags & APPROVED_BIT


def signed_by(file: Path, team_id: str) -> bool:
    """Whether `file` carries a valid signature by a Developer ID certificate of Apple for the team
    `team_id`, as `codesign --verify --strict` judges it. An unsigned file, an ad-hoc signature and a
    certificate of another team each fail."""
    requirement = f'anchor apple generic and certificate leaf[subject.OU] = "{team_id}"'
    command = ("codesign", "--verify", "--strict", f"-R={requirement}", str(file))
    return run_to_its_end(command, _SIGNATURE_CHECK_SECONDS, file.parent).returncode == 0


def remove_flag(file: Path) -> None:
    """Remove the quarantine flag from `file`. A failed removal raises `YesMergeError`."""
    run(("xattr", "-d", QUARANTINE_FLAG, str(file)), _FLAG_CALL_SECONDS)
