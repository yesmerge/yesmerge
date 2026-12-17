"""Print the notes of one release from `CHANGELOG.md`.

The release workflow `.github/workflows/release.yml` runs `python3 scripts/changelog.py <tag>` on a
pushed tag `vX.Y.Z`. The command prints the lines under the heading `## [X.Y.Z]` up to the next
heading of the same level. The command exits with an error when the file holds no such heading, two
such headings or an empty section, so a tag without its section publishes nothing. The script needs
only the standard library, because the workflow runs it before any install."""

import sys
from collections.abc import Sequence
from pathlib import Path

CHANGELOG = Path(__file__).parents[1] / "CHANGELOG.md"
#: The start of the heading of a release's section, and of the heading that ends the section.
SECTION_PREFIX = "## "


def release_notes(changelog: str, version: str) -> str:
    """The text of the section of `version` in `changelog`, without its heading."""
    heading = f"{SECTION_PREFIX}[{version}]"
    lines = changelog.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith(heading)]
    if len(starts) != 1:
        raise SystemExit(f"CHANGELOG.md holds {len(starts)} sections {heading}; write exactly one before the tag")
    section: list[str] = []
    for line in lines[starts[0] + 1 :]:
        if line.startswith(SECTION_PREFIX):
            break
        section.append(line)
    notes = "\n".join(section).strip()
    if not notes:
        raise SystemExit(f"the section {heading} of CHANGELOG.md is empty; write its changes before the tag")
    return notes


def main(arguments: Sequence[str]) -> int:
    match arguments:
        case [tag]:
            print(release_notes(CHANGELOG.read_text(encoding="utf-8"), tag.removeprefix("v")))
            return 0
        case _:
            raise SystemExit("usage: changelog.py <tag vX.Y.Z>")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
