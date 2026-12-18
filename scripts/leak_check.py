"""Refuse a file, a path or a commit message that holds a private name or the home folder.

The script takes the files to check as arguments, as a pre-commit hook passes the staged files. With
`--commit-message`, it reads each file as a commit message, as a hook of the stage `commit-msg`
passes it:

    uv run python scripts/leak_check.py [--names <the names file>] [--commit-message] <file> ...

The check reads the whole message file, also each line that starts with `#`, because
`git commit -m` keeps such a line. So the check can refuse a commit made in the editor when a
comment line of git names a private path, such as a deleted file. `git commit -F <the message file>`
then commits without that comment line.

The check looks for the private names of the names file, by default
`~/.config/yesmerge/private-names.txt`, and for the home folder. The module docstring of
`yesmerge.config.private_text` says what the names file holds.

The report names each place and the label of each term, never the term itself, so that the report
leaks nothing. A private name in a path stands as `<private>` in the report."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

#: The package source of this checkout. pre-commit runs the check in parallel on parts of the files,
#: and each `uv run` reinstalls the package yesmerge, so a run can start while another run removes the
#: installed package. The import from the source folder does not depend on the install.
PACKAGE_SOURCE = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(PACKAGE_SOURCE))

from yesmerge.config.private_text import (  # noqa: E402 -- the import needs PACKAGE_SOURCE on the path
    NAMES_FILE,
    LeakTerm,
    found_terms,
    home_terms,
    masked,
    private_names,
)

#: The place of a commit message in a report.
MESSAGE_PLACE = "the commit message"
#: The last line of a report of the check.
REFUSAL_HINT = "remove each private name and the home folder from these places, then commit again"


def file_text(path: Path) -> str:
    """The text of a file, also of a binary file, whose readable parts can hold a name too. The text of
    a symbolic link is its target."""
    if path.is_symlink():
        return path.readlink().as_posix()
    return path.read_bytes().decode(errors="ignore")


def line_report(place: str, text: str, terms: Sequence[LeakTerm]) -> list[str]:
    """One line per line of `text` and term that the line holds."""
    lines = enumerate(text.splitlines(), start=1)
    return [f"{place}:{number} holds {term.label}" for number, line in lines for term in found_terms(line, terms)]


def file_report(relative: str, path: Path, terms: Sequence[LeakTerm]) -> list[str]:
    """One line per term in the repository path `relative` of the file `path`, and per line of the
    file and term that the line holds."""
    place = masked(relative, terms)
    report = [f"the path {place} holds {term.label}" for term in found_terms(relative, terms)]
    return report + line_report(place, file_text(path), terms)


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="leak_check.py", description="Refuse a private name or the home folder.")
    parser.add_argument("files", nargs="*", type=Path, help="the files to check, by their paths in the repository")
    parser.add_argument("--names", type=Path, default=NAMES_FILE, help="the file of the private names")
    parser.add_argument(
        "--commit-message", action="store_true", help="read each file as a commit message, without its path"
    )
    options = parser.parse_args(arguments)
    terms = [*private_names(options.names), *home_terms(Path.home())]
    report: list[str] = []
    for path in options.files:
        if options.commit_message:
            report += line_report(MESSAGE_PLACE, file_text(path), terms)
        else:
            report += file_report(path.as_posix(), path, terms)
    if report:
        print("\n".join(["the leak check found private text:", *report, REFUSAL_HINT]))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
