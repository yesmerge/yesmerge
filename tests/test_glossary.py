"""The glossary reads each entry of the *Terms* sections of the package's documents, and `yesmerge terms`
prints it."""

from pathlib import Path

import pytest
from conftest import MakeRepository, git

from yesmerge.cli import main
from yesmerge.domain.glossary import (
    PROJECT_ARCHITECTURE,
    GlossaryEntry,
    TermEntry,
    glossary,
    is_terms_heading,
    term_entries,
)

_DOCUMENT = """# Rules

- outside: an item of a list, outside every Terms section.

## Terms

- the runner: a job
  that starts workers.
- **lease**: the record of a session.
- `gate`: the merge gate.
Not an entry.

## Later

- later: no term.
"""


def test_the_entries_hold_each_term_of_the_section_with_its_continuation() -> None:
    assert term_entries(_DOCUMENT.splitlines()) == (
        TermEntry(term="runner", meaning="a job that starts workers.", line=7),
        TermEntry(term="lease", meaning="the record of a session.", line=9),
        TermEntry(term="gate", meaning="the merge gate.", line=10),
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("## Terms", True),
        ("### *Terms*", True),
        ("## terms ", True),
        ("## Terms:", True),
        ("## Terms and names", False),
        ("Terms", False),
    ],
)
def test_a_terms_heading_is_a_heading_whose_title_is_terms(line: str, expected: bool) -> None:
    assert is_terms_heading(line) is expected


def test_the_glossary_orders_the_entries_by_term_then_by_document(tmp_path: Path) -> None:
    (tmp_path / "standards").mkdir()
    (tmp_path / "standards" / "b.md").write_text("## Terms\n\n- Zeta: last.\n- alpha: first of b.\n")
    (tmp_path / "skills" / "one").mkdir(parents=True)
    (tmp_path / "skills" / "one" / "SKILL.md").write_text("## Terms\n\n- alpha: first of one.\n")
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "plain.md").write_text("# Plain\n\n- beta: no Terms section.\n")
    widget = tmp_path / "widget"
    (widget / PROJECT_ARCHITECTURE).parent.mkdir(parents=True)
    (widget / PROJECT_ARCHITECTURE).write_text("## Terms\n\n- lease: a record.\n")
    projects = [("acme/widget", widget), ("acme/bare", tmp_path / "bare")]
    assert glossary(projects, package=tmp_path) == (
        GlossaryEntry(term="alpha", meaning="first of one.", document="skills/one/SKILL.md"),
        GlossaryEntry(term="alpha", meaning="first of b.", document="standards/b.md"),
        GlossaryEntry(term="lease", meaning="a record.", document="acme/widget: docs/architecture.md"),
        GlossaryEntry(term="Zeta", meaning="last.", document="standards/b.md"),
    )


def test_outside_a_checkout_the_terms_command_prints_one_row_per_entry_of_the_package(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["terms"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["| term | definition | document |", "|---|---|---|"]
    assert len(lines) == 2 + len(glossary())
    assert any(line.startswith("| tier | the label of a PR ") for line in lines)


@pytest.fixture
def widget_checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A checkout named `widget` whose `docs/architecture.md` defines one term."""
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / PROJECT_ARCHITECTURE).parent.mkdir()
    (checkout / PROJECT_ARCHITECTURE).write_text("## Terms\n\n- lease: a record.\n")
    return checkout


def test_in_a_checkout_the_terms_command_adds_the_entries_of_its_architecture(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, widget_checkout: Path
) -> None:
    git(widget_checkout, "add", "docs")
    git(widget_checkout, "commit", "-q", "-m", "architecture")
    linked = widget_checkout.parent / "linked"
    git(widget_checkout, "worktree", "add", "-q", str(linked))
    for folder in (widget_checkout / "docs", linked / "docs"):
        monkeypatch.chdir(folder)
        assert main(["terms"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert "| lease | a record. | widget: docs/architecture.md |" in lines
        assert len(lines) == 2 + len(glossary()) + 1
