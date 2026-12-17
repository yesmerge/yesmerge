"""`places` finds each place of the package's documents that a name names, `markdown_link` writes the
link that a message to the human carries, and `yesmerge standards link` prints it."""

from pathlib import Path

import pytest
from conftest import MakeRepository, git

from yesmerge.cli import main
from yesmerge.domain.glossary import DOCUMENT_FOLDERS
from yesmerge.domain.places import (
    PACKAGE_BELOW_CHECKOUT,
    Checkout,
    Place,
    RemoteDocuments,
    checkout_package,
    markdown_link,
    places,
    process_documents,
)

_STANDARD = """# Rules

## C. Implementation

1. First step.
2. Second step.
   1. A sub-step.

### Later

1. Not a step of stage C.

**Approval.** The human approves.

- **The approval stop**, at the finished PR.

| Row | The problem |
|---|---|
| Ambiguity | a rule that two agents read apart. |
| `protected-change` | a signal. |

## Terms

- the gate: the merge gate.
"""

_SKILL = """# Skill

## B. The steps of stage B

1. Write.
2. Review.

## Terms

- gate: another gate.
"""
_CHECKOUT = Path(__file__).parent.parent
_REMOTE = RemoteDocuments(repository="acme/widget", ref="v1.2.3")


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """A package folder with one standard and one skill."""
    (tmp_path / "standards").mkdir()
    (tmp_path / "standards" / "a.md").write_text(_STANDARD)
    (tmp_path / "skills" / "x").mkdir(parents=True)
    (tmp_path / "skills" / "x" / "SKILL.md").write_text(_SKILL)
    return tmp_path


def _standard(text: str, line: int) -> Place:
    return Place(text=text, document="src/yesmerge/standards/a.md", line=line)


def _skill(text: str, line: int) -> Place:
    return Place(text=text, document="plugin/skills/x/SKILL.md", line=line)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("C. Implementation", (_standard("*C. Implementation*", 3),)),
        ("implementation", (_standard("*C. Implementation*", 3),)),
        ("stage C step 1", (_standard("stage C step 1", 5),)),
        ("stage c step 2", (_standard("stage C step 2", 6),)),
        ("stage C step 3", ()),
        ("stage B step 2", (_skill("stage B step 2", 6),)),
        ("stage C", (_standard("stage C", 3),)),
        ("stage b", (_skill("stage B", 3),)),
        ("stage A", ()),
        ("Approval.", (_standard("**Approval.**", 13),)),
        ("**Approval.**", (_standard("**Approval.**", 13),)),
        ("The approval stop", (_standard("**The approval stop**", 15),)),
        ("Row", (_standard("Row", 17),)),
        ("---", ()),
        ("Ambiguity", (_standard("Ambiguity", 19),)),
        ("protected-change", (_standard("`protected-change`", 20),)),
        ("the gate", (_standard("gate", 24), _skill("gate", 10))),
        ("a.md", (_standard("`a.md`", 1),)),
        ("x", (_skill("the `x` skill", 1),)),
        ("SKILL.md", (_skill("`SKILL.md`", 1),)),
        ("Terms", (_standard("*Terms*", 22), _skill("*Terms*", 8))),
        ("nothing", ()),
    ],
)
def test_places_finds_each_file_heading_stage_step_lead_row_and_term_that_a_name_names(
    package: Path, name: str, expected: tuple[Place, ...]
) -> None:
    assert places(name, package) == expected


def test_the_package_of_a_checkout_is_the_folder_that_holds_the_documents(tmp_path: Path) -> None:
    for folder in DOCUMENT_FOLDERS:
        (tmp_path / PACKAGE_BELOW_CHECKOUT / folder).mkdir(parents=True)
    assert checkout_package(tmp_path) == tmp_path / PACKAGE_BELOW_CHECKOUT


def test_no_checkout_and_a_checkout_without_the_documents_give_no_package(tmp_path: Path) -> None:
    (tmp_path / PACKAGE_BELOW_CHECKOUT / "standards").mkdir(parents=True)
    assert checkout_package(None) is None
    assert checkout_package(tmp_path) is None


_BRANCH_LINK = "[*Terms*](https://github.com/acme/widget/blob/feature/src/yesmerge/standards/a.md#L22)"


@pytest.mark.parametrize(
    ("primary_text", "expected"),
    [
        (_STANDARD, "[*Terms*](src/yesmerge/standards/a.md:22)"),
        (_STANDARD + "- the human: the person.\n", _BRANCH_LINK),
        (None, _BRANCH_LINK),
    ],
)
def test_the_link_holds_the_path_below_the_checkout_unless_the_primary_checkout_holds_another_text(
    tmp_path: Path, primary_text: str | None, expected: str
) -> None:
    document = PACKAGE_BELOW_CHECKOUT / "standards" / "a.md"
    (tmp_path / "worktree" / document).parent.mkdir(parents=True)
    (tmp_path / "worktree" / document).write_text(_STANDARD)
    if primary_text is not None:
        (tmp_path / "primary" / document).parent.mkdir(parents=True)
        (tmp_path / "primary" / document).write_text(primary_text)
    checkout = Checkout(
        top_folder=tmp_path / "worktree",
        primary_checkout=tmp_path / "primary",
        on_github=RemoteDocuments(repository="acme/widget", ref="feature"),
    )
    place = Place(text="*Terms*", document=document.as_posix(), line=22)
    assert markdown_link(place, checkout, _REMOTE) == expected


def test_the_link_holds_the_github_url_at_the_ref_of_the_remote_without_a_checkout() -> None:
    place = Place(text="*Terms*", document="plugin/skills/demo/SKILL.md", line=22)
    assert markdown_link(place, None, _REMOTE) == (
        "[*Terms*](https://github.com/acme/widget/blob/v1.2.3/plugin/skills/demo/SKILL.md#L22)"
    )


_ADDON_PROMPT = Path("addons") / "demo" / "src" / "demo_addon" / "prompts" / "brief.md"


@pytest.fixture
def checkout_with_an_addon(tmp_path: Path) -> Path:
    """A checkout of YesMerge's repository with one standard and one add-on prompt, each with a section
    *Terms*."""
    for folder in DOCUMENT_FOLDERS:
        (tmp_path / PACKAGE_BELOW_CHECKOUT / folder).mkdir(parents=True)
    (tmp_path / PACKAGE_BELOW_CHECKOUT / "standards" / "a.md").write_text(_STANDARD)
    (tmp_path / _ADDON_PROMPT).parent.mkdir(parents=True)
    (tmp_path / _ADDON_PROMPT).write_text("# Brief\n\n## Terms\n")
    return tmp_path


def test_the_places_of_a_checkout_hold_each_addon_prompt(checkout_with_an_addon: Path) -> None:
    assert places("Terms", checkout_with_an_addon / PACKAGE_BELOW_CHECKOUT) == (
        Place(text="*Terms*", document="src/yesmerge/standards/a.md", line=22),
        Place(text="*Terms*", document=_ADDON_PROMPT.as_posix(), line=3),
    )


def test_a_package_outside_a_checkout_has_no_addon_prompt(tmp_path: Path) -> None:
    # The add-on prompt lies where a checkout two folders above the package would hold it.
    package = tmp_path / "lib" / "yesmerge"
    (package / "standards").mkdir(parents=True)
    (package / "standards" / "a.md").write_text(_STANDARD)
    (tmp_path / _ADDON_PROMPT).parent.mkdir(parents=True)
    (tmp_path / _ADDON_PROMPT).write_text("# Brief\n")
    assert process_documents(package) == [package / "standards" / "a.md"]


@pytest.fixture
def yesmerge_checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A checkout of YesMerge's repository whose one standard holds two blank lines above `_STANDARD`."""
    checkout = make_repository(tmp_path / "yesmerge", None)
    for folder in DOCUMENT_FOLDERS:
        (checkout / PACKAGE_BELOW_CHECKOUT / folder).mkdir(parents=True)
    (checkout / PACKAGE_BELOW_CHECKOUT / "standards" / "a.md").write_text("\n\n" + _STANDARD)
    return checkout


def test_inside_a_checkout_the_command_reads_the_places_from_the_checkout_documents(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, yesmerge_checkout: Path
) -> None:
    monkeypatch.chdir(yesmerge_checkout)
    assert main(["standards", "link", "Ambiguity"]) == 0
    assert capsys.readouterr().out.splitlines() == ["[Ambiguity](src/yesmerge/standards/a.md:21)"]


@pytest.fixture
def worktree(yesmerge_checkout: Path) -> Path:
    """A worktree of `yesmerge_checkout` on the branch `feature`, which adds a line above the text of the
    standard `a.md` and leaves the standard `b.md` as the primary checkout holds it."""
    (yesmerge_checkout / PACKAGE_BELOW_CHECKOUT / "standards" / "b.md").write_text("# B\n\n## Unchanged\n")
    git(yesmerge_checkout, "add", ".")
    git(yesmerge_checkout, "commit", "--quiet", "--message", "documents")
    worktree = yesmerge_checkout.parent / "worktree"
    git(yesmerge_checkout, "worktree", "add", "--quiet", "-b", "feature", str(worktree))
    for folder in DOCUMENT_FOLDERS:
        (worktree / PACKAGE_BELOW_CHECKOUT / folder).mkdir(parents=True, exist_ok=True)
    standard = worktree / PACKAGE_BELOW_CHECKOUT / "standards" / "a.md"
    standard.write_text("\n" + standard.read_text())
    return worktree.resolve()


def test_in_a_worktree_the_command_links_a_changed_document_on_github_at_the_branch(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, worktree: Path
) -> None:
    monkeypatch.chdir(worktree)
    assert main(["standards", "link", "Ambiguity", "Unchanged"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "[Ambiguity](https://github.com/yesmerge/yesmerge/blob/feature/src/yesmerge/standards/a.md#L22)",
        "[*Unchanged*](src/yesmerge/standards/b.md:3)",
    ]


def test_in_a_worktree_with_a_detached_head_the_link_holds_the_commit(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, worktree: Path
) -> None:
    git(worktree, "checkout", "--quiet", "--detach")
    commit = git(worktree, "rev-parse", "HEAD").strip()
    monkeypatch.chdir(worktree)
    assert main(["standards", "link", "Ambiguity"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"[Ambiguity](https://github.com/yesmerge/yesmerge/blob/{commit}/src/yesmerge/standards/a.md#L22)"
    ]


def _this_checkout(folder: Path, timeout: float) -> Path:
    """The checkout of this test file, as the primary checkout of every folder."""
    del folder, timeout
    return _CHECKOUT


def test_inside_the_checkout_the_command_prints_the_path_of_each_place(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A worktree of a branch that changes the two standards would link them on GitHub.
    monkeypatch.setattr("yesmerge.origins.git.primary_checkout", _this_checkout)
    monkeypatch.chdir(_CHECKOUT)
    (section,) = places("Terms and names")
    (step,) = places("stage C step 5")
    assert main(["standards", "link", "Terms and names", "stage C step 5"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"[*Terms and names*](src/yesmerge/standards/writing-standards.md:{section.line})",
        f"[stage C step 5](src/yesmerge/standards/cycle-standards.md:{step.line})",
    ]


def test_outside_a_checkout_the_command_prints_the_github_url(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("yesmerge.cli.standards.installed_revision", lambda: "v9.9.9")
    (paragraph,) = places("Promotion.")
    assert main(["standards", "link", "Promotion."]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "[**Promotion.**](https://github.com/yesmerge/yesmerge/blob/v9.9.9/src/yesmerge/standards/"
        f"cycle-standards.md#L{paragraph.line})"
    ]


def test_an_install_without_a_revision_links_the_default_branch(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("yesmerge.cli.standards.installed_revision", lambda: "")
    assert main(["standards", "link", "Promotion."]) == 0
    assert "/blob/HEAD/src/yesmerge/standards/cycle-standards.md#L" in capsys.readouterr().out


def test_a_name_of_no_place_fails_before_anything_is_printed(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["standards", "link", "Terms", "no such place"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "yesmerge: no heading, stage step, paragraph lead, table row or term named 'no such place' "
        "in the standards, the skills and the prompts\n"
    )
