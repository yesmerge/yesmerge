"""The notes of a release from `CHANGELOG.md`, in `scripts/changelog.py`."""

import re
import runpy
import sys
from pathlib import Path

import changelog
import pytest

CHANGELOG_TEXT = """# Changelog

Text above the sections.

## [Unreleased]

- A change after 0.2.0.

## [0.2.0] - 2027-02-01

### Changed

- `yesmerge deliver` reads the new key.

## [0.1.0] - 2027-01-01

- The first release.
"""


@pytest.mark.parametrize(
    ("version", "notes"),
    [
        ("0.2.0", "### Changed\n\n- `yesmerge deliver` reads the new key."),
        ("0.1.0", "- The first release."),
    ],
)
def test_release_notes_are_the_section_of_the_version(version: str, notes: str) -> None:
    assert changelog.release_notes(CHANGELOG_TEXT, version) == notes


@pytest.mark.parametrize(
    ("text", "version", "message"),
    [
        (CHANGELOG_TEXT, "0.3.0", "holds 0 sections ## [0.3.0]"),
        (CHANGELOG_TEXT, "0.1", "holds 0 sections ## [0.1]"),
        (CHANGELOG_TEXT + "## [0.1.0] - 2027-01-02\n\n- Again.\n", "0.1.0", "holds 2 sections ## [0.1.0]"),
        ("## [0.4.0] - 2027-03-01\n\n## [0.3.0]\n\n- A change.\n", "0.4.0", "is empty"),
    ],
)
def test_release_notes_refuse_a_missing_a_doubled_or_an_empty_section(text: str, version: str, message: str) -> None:
    with pytest.raises(SystemExit, match=re.escape(message)):
        changelog.release_notes(text, version)


def test_the_command_prints_the_notes_of_the_tag_from_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(changelog, "CHANGELOG", tmp_path / "CHANGELOG.md")
    changelog.CHANGELOG.write_text(CHANGELOG_TEXT)

    assert changelog.main(["v0.1.0"]) == 0
    assert capsys.readouterr().out == "- The first release.\n"
    with pytest.raises(SystemExit, match=re.escape("holds 0 sections ## [9.0.0]")):
        changelog.main(["v9.0.0"])


def test_the_script_without_a_tag_prints_its_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["changelog.py"])

    with pytest.raises(SystemExit, match="usage: changelog.py <tag vX.Y.Z>"):
        runpy.run_path(changelog.__file__, run_name="__main__")
