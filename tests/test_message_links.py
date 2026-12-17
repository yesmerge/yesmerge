from pathlib import Path

import pytest
from conftest import MakeRepository, git

from yesmerge.cli import main
from yesmerge.domain.message_links import DeadLink, dead_links

#: The file that the session's folder of each unit test holds, with three lines.
_PLAN = "docs/plan.md"


@pytest.fixture
def session_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "primary"
    (folder / "docs").mkdir(parents=True)
    (folder / _PLAN).write_text("one\ntwo\nthree\n")
    (tmp_path / "outside.md").write_text("a file beside the session's folder\n")
    return folder


@pytest.mark.parametrize(
    "message",
    [
        f"See [the plan]({_PLAN}).",
        f"See [the plan]({_PLAN}:3).",
        "See [the docs](docs).",
        "See [the PR](https://github.com/acme/widget/pull/7).",
        "Mail [the human](mailto:human@example.com).",
        "See [the terms](#terms).",
        "See `[a sample](missing.md)` in code.",
        "```\n[a sample](missing.md)\n```",
        "See [the plan](<docs/plan.md>).",
        f'See [the plan]({_PLAN} "the title").',
    ],
)
def test_a_link_that_opens_in_the_app_or_no_link_is_not_named(session_folder: Path, message: str) -> None:
    assert dead_links(message, session_folder) == ()


@pytest.mark.parametrize(
    ("link", "reason_start"),
    [
        ("[the standard](~/.local/share/yesmerge/cycle-standards.md)", "the app does not expand ~"),
        ("[the mockup](docs/mockup.svg)", "no such file in "),
        ("[the plan](docs/plan.md:4)", "the file has no line 4, because it has 3 lines"),
        ("[the plan](docs/plan.md:0)", "the file has no line 0"),
        ("[the file](../outside.md)", "the file lies outside the session's folder "),
        ("![the image](docs/missing.png)", "no such file in "),
        ("[`yesmerge links check`](docs/missing.md:3)", "no such file in "),
    ],
)
def test_a_link_that_leads_nowhere_is_named_with_its_line_and_reason(
    session_folder: Path, link: str, reason_start: str
) -> None:
    found = dead_links(f"The opening line.\nSee {link} and [the plan]({_PLAN}).", session_folder)
    assert [(dead.line, dead.link) for dead in found] == [(2, link)]
    assert found[0].reason.startswith(reason_start)


def test_an_absolute_path_outside_the_session_folder_leads_nowhere_and_one_inside_opens(
    session_folder: Path,
) -> None:
    outside = session_folder.parent / "outside.md"
    message = f"[outside]({outside}) and [inside]({session_folder / _PLAN})"
    assert dead_links(message, session_folder) == (
        DeadLink(
            line=1,
            link=f"[outside]({outside})",
            reason=f"the file lies outside the session's folder {session_folder}",
        ),
    )


def test_a_file_without_a_final_newline_counts_its_last_line(session_folder: Path) -> None:
    (session_folder / "short.md").write_text("one\ntwo")
    assert dead_links("[two](short.md:2)", session_folder) == ()
    assert dead_links("[three](short.md:3)", session_folder)[0].reason == (
        "the file has no line 3, because it has 2 lines"
    )


@pytest.fixture
def worktree(tmp_path: Path, make_repository: MakeRepository, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The current folder: the worktree of the branch `feature`, which alone holds `mockup.svg`. The
    primary checkout `tmp_path/widget` holds `README.md`, with two lines."""
    primary = make_repository(tmp_path / "widget", None)
    (primary / "README.md").write_text("one\ntwo\n")
    git(primary, "add", "README.md")
    git(primary, "commit", "--quiet", "--message", "readme")
    folder = tmp_path / "worktrees" / "feature"
    git(primary, "worktree", "add", "--quiet", "-b", "feature", str(folder))
    (folder / "mockup.svg").write_text("<svg/>\n")
    monkeypatch.chdir(folder)
    return folder


@pytest.mark.usefixtures("worktree")
def test_the_check_names_each_link_of_a_worktree_message_that_leads_nowhere_from_the_primary_checkout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    primary = (tmp_path / "widget").resolve()
    outside = tmp_path / "notes.md"
    outside.write_text("a note\n")
    message = tmp_path / "message.md"
    message.write_text(
        "[the readme](README.md:2)\n"
        "[the mockup](mockup.svg)\n"
        "[the standard](~/.local/share/yesmerge/cycle-standards.md)\n"
        f"[the notes]({outside})\n"
        "[the readme](README.md:3)\n"
    )
    assert main(["links", "check", str(message)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"{message}:2: [the mockup](mockup.svg) leads nowhere in the Claude app: no such file in {primary}; "
        "a file only on a branch needs a GitHub link to the branch",
        f"{message}:3: [the standard](~/.local/share/yesmerge/cycle-standards.md) leads nowhere in the Claude app: "
        "the app does not expand ~; link the file on GitHub or by its path in the primary checkout",
        f"{message}:4: [the notes]({outside}) leads nowhere in the Claude app: "
        f"the file lies outside the session's folder {primary}",
        f"{message}:5: [the readme](README.md:3) leads nowhere in the Claude app: "
        "the file has no line 3, because it has 2 lines",
    ]


@pytest.mark.usefixtures("worktree")
def test_the_check_of_a_message_whose_every_link_opens_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    message = tmp_path / "message.md"
    message.write_text("See [the readme](README.md:2) and [the PR](https://github.com/acme/widget/pull/7).\n")
    assert main(["links", "check", str(message)]) == 0
    assert capsys.readouterr().out == f"every link of {message} opens in the Claude app\n"


def test_the_check_of_a_missing_message_file_refuses(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["links", "check", str(tmp_path / "message.md")]) == 1
    assert "is no file; write the message into a file first" in capsys.readouterr().err
