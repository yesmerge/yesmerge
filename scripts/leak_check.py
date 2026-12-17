"""Refuse a file, a path or a commit message that holds a private name or the home folder.

The script takes the files to check as arguments, as a pre-commit hook passes the staged files. With
`--commit-message`, it reads each file as a commit message, as a hook of the stage `commit-msg`
passes it:

    uv run python scripts/leak_check.py [--names <the names file>] [--commit-message] <file> ...

The check reads the whole message file, also each line that starts with `#`, because
`git commit -m` keeps such a line. So the check can refuse a commit made in the editor when a
comment line of git names a private path, such as a deleted file. `git commit -F <the message file>`
then commits without that comment line.

The names file, by default `~/.config/yesmerge/private-names.txt`, holds the private names, such as
the names of private projects and the maintainer's mail address, one per line. A line that starts
with `#` is a comment. The file stays outside the repository, because the repository is public.
Without the file, the check looks only for the home folder, as on the machine of a contributor who
has no private names. The check finds the home folder also in the form of the folder names of
Claude Code, such as `-Users-alex`.

The report names each place and the label of each term, never the term itself, so that the report
leaks nothing. A private name in a path stands as `<private>` in the report."""

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

#: The file of the private names, one per line. A line that starts with `#` is a comment.
NAMES_FILE = Path.home() / ".config" / "yesmerge" / "private-names.txt"
#: The first character of a comment line, and the empty first character of a blank line.
COMMENT_OR_BLANK = ("#", "")
#: The text that stands in a report in place of a private name.
MASK = "<private>"
#: The place of a commit message in a report.
MESSAGE_PLACE = "the commit message"
#: The last line of a report of the check.
REFUSAL_HINT = "remove each private name and the home folder from these places, then commit again"


@dataclass(frozen=True)
class LeakTerm:
    """A text that the repository must not publish, and how a report names it."""

    label: str
    text: str


def private_names(names_file: Path) -> list[LeakTerm]:
    """The private names of `names_file`, or no name when the file does not exist."""
    if not names_file.is_file():
        return []
    lines = enumerate((line.strip() for line in names_file.read_text(encoding="utf-8").splitlines()), start=1)
    return [
        LeakTerm(f"name {number} of the names file", line) for number, line in lines if line[:1] not in COMMENT_OR_BLANK
    ]


def home_terms(home: Path) -> list[LeakTerm]:
    """The home folder, and the home folder in the form of the folder names of Claude Code."""
    home_text = home.as_posix()
    return [LeakTerm("the home folder", home_text), LeakTerm("the home folder", home_text.replace("/", "-"))]


def found_terms(text: str, terms: Sequence[LeakTerm]) -> list[LeakTerm]:
    """The terms that `text` holds, in any case."""
    folded = text.casefold()
    return [term for term in terms if term.text.casefold() in folded]


def masked(text: str, terms: Sequence[LeakTerm]) -> str:
    """`text` with `MASK` in place of each term, so that a report can name the place of a leak. A term
    that only case folding finds, such as `STRASSE` for `Straße`, masks the whole text."""
    for term in terms:
        text = re.sub(re.escape(term.text), MASK, text, flags=re.IGNORECASE)
    return MASK if found_terms(text, terms) else text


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
