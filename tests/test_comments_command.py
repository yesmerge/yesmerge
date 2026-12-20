"""`yesmerge comments <number>`: an issue or a PR with the comments that the GitHub origin keeps."""

import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from io import BytesIO, TextIOWrapper
from pathlib import Path

import pytest
from conftest import FakeGithub, RegisteredCheckout

from yesmerge import entry
from yesmerge.cli import main
from yesmerge.config import private_text
from yesmerge.config.private_text import public_text
from yesmerge.models.github import Comment, DiffComment, PullRequestReview
from yesmerge.origins import github

POSTED_AT = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)


@pytest.fixture
def repository(registered_checkout: RegisteredCheckout) -> None:
    """The registered repository `acme/widget` as the current folder."""
    (registered_checkout.folder / "yesmerge.toml").write_text("")


def comment(body: str, minutes: int) -> Comment:
    return Comment(
        id=100 + minutes,
        url=f"https://github.com/acme/widget/issues/41#issuecomment-{100 + minutes}",
        body=body,
        author="acme-owner",
        author_role="OWNER",
        created_at=POSTED_AT + timedelta(minutes=minutes),
    )


@pytest.mark.usefixtures("repository")
def test_an_issue_prints_its_body_and_then_its_comments(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[41] = ("Add a --dry-run flag", "**Why:** a run writes at once.")
    fake_github.labels[41] = ["backlog"]
    fake_github.conversation[41] = [comment("Print each file.", 1)]
    assert main(["comments", "41"]) == 0
    assert capsys.readouterr().out == (
        "acme/widget#41, issue, open, by acme (OWNER): Add a --dry-run flag\n"
        "labels: backlog\n"
        "comments: only those of the repository's owner, members and collaborators\n"
        "the human's words: only the answers marked 'the human, checked by yesmerge answer', because the machine "
        "config names no human_github_login\n\n"
        "**Why:** a run writes at once.\n\n"
        "Comment on #41 by acme-owner (OWNER) at 2026-12-11 09:01 UTC, "
        "https://github.com/acme/widget/issues/41#issuecomment-101\n\n"
        "> Print each file.\n"
    )


def code_page_pipe(errors: str) -> TextIOWrapper[BytesIO]:
    """A standard stream as Python opens it on Windows on a pipe, whose code page lacks an emoji."""
    return TextIOWrapper(BytesIO(), encoding="cp1252", errors=errors, newline="\n")


def written(pipe: TextIOWrapper[BytesIO]) -> str:
    pipe.flush()
    return pipe.buffer.getvalue().decode("utf-8")


@pytest.mark.usefixtures("repository")
def test_the_program_prints_an_emoji_into_a_pipe_of_a_windows_code_page(
    fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_github.issues[41] = ("Add a --dry-run flag", "🤖 Generated with Claude Code")
    output = code_page_pipe("strict")
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "argv", ["yesmerge", "comments", "41"])
    assert entry.main() == 0
    assert written(output).endswith("\n\n🤖 Generated with Claude Code\n")


def test_the_program_prints_an_error_in_utf_8_and_still_escapes_what_utf_8_lacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    errors = code_page_pipe("backslashreplace")
    monkeypatch.setattr(sys, "stderr", errors)
    monkeypatch.setattr(sys, "argv", ["yesmerge", "comments", "41", "🤖\udc80"])
    with pytest.raises(SystemExit):
        entry.main()
    assert "🤖\\udc80" in written(errors)


@pytest.mark.usefixtures("repository")
def test_the_comments_of_the_human_s_login_carry_the_mark_of_the_human(
    fake_github: FakeGithub, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "config.toml").write_text('human_github_login = "acme-owner"\n', encoding="utf-8")
    fake_github.issues[41] = ("Add a --dry-run flag", "")
    agents = comment("[Claude] Printed each file.", 2).model_copy(update={"author": "acme-agents"})
    fake_github.conversation[41] = [comment("Print each file.", 1), agents]
    assert main(["comments", "41"]) == 0
    output = capsys.readouterr().out
    assert (
        "the human's words: only the comments of acme-owner, marked 'the human', and the answers marked "
        "'the human, checked by yesmerge answer'\n"
    ) in output
    assert "Comment on #41 by acme-owner (OWNER, the human) at 2026-12-11 09:01 UTC, " in output
    assert "Comment on #41 by acme-agents (OWNER) at 2026-12-11 09:02 UTC, " in output


@pytest.mark.usefixtures("repository")
def test_an_issue_and_a_comment_from_before_the_start_of_the_human_s_login_carry_no_mark(
    fake_github: FakeGithub, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The issue of the fake is older than the start, and its author is `acme`."""
    start = POSTED_AT + timedelta(minutes=2)
    (tmp_path / "config.toml").write_text(
        f'human_github_login = "acme"\nhuman_github_login_since = {start.isoformat()}\n', encoding="utf-8"
    )
    fake_github.issues[41] = ("Add a --dry-run flag", "")
    fake_github.conversation[41] = [
        comment(body, minutes).model_copy(update={"author": "acme"})
        for body, minutes in (("[Claude] Printed each file.", 1), ("Print each file.", 2))
    ]
    assert main(["comments", "41"]) == 0
    output = capsys.readouterr().out
    assert "acme/widget#41, issue, open, by acme (OWNER): Add a --dry-run flag\n" in output
    assert "the human's words: only the comments of acme since 2026-12-11 09:02:00 UTC, marked 'the human'" in output
    assert "Comment on #41 by acme (OWNER) at 2026-12-11 09:01 UTC, " in output
    assert "Comment on #41 by acme (OWNER, the human) at 2026-12-11 09:02 UTC, " in output


@pytest.mark.usefixtures("repository")
def test_each_alias_prints_the_private_name_that_a_public_write_replaced(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    private_text.NAMES_FILE.write_text("hushproject\n", encoding="utf-8")
    fake_github.issues[41] = (public_text("hushproject failed"), public_text("**Why:** hushproject stops."))
    fake_github.conversation[41] = [comment(public_text("Read ~/dev/hushproject."), 1)]
    assert "hushproject" not in str((fake_github.issues[41], fake_github.conversation[41]))

    assert main(["comments", "41"]) == 0

    output = capsys.readouterr().out
    assert "by acme (OWNER): hushproject failed\n" in output
    assert "**Why:** hushproject stops." in output
    assert "> Read ~/dev/hushproject." in output


@pytest.mark.usefixtures("repository")
def test_a_pull_request_of_another_repository_prints_its_comments_and_its_reviews_oldest_first(
    fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    read_from: list[str] = []

    def noting_the_repository(faked: Callable[..., object]) -> Callable[..., object]:
        def read(repo: str, *rest: object) -> object:
            read_from.append(repo)
            return faked(repo, *rest)

        return read

    for name in ("issue", "pull_request_comments", "pull_request_reviews"):
        monkeypatch.setattr(github, name, noting_the_repository(getattr(github, name)))
    fake_github.add(7, "backlog/41", "MERGED")
    fake_github.conversation[7] = [comment("The second.", 2)]
    fake_github.on_diff[7] = [
        DiffComment(
            id=900,
            url="https://github.com/acme/other/pull/7#discussion_r900",
            path="a.py",
            line=3,
            body="The first.",
            author="acme-owner",
            created_at=POSTED_AT + timedelta(minutes=1),
            author_role="OWNER",
        )
    ]
    fake_github.reviews[7] = [
        PullRequestReview(
            id=800,
            url="https://github.com/acme/other/pull/7#pullrequestreview-800",
            body="The third.",
            author="acme-owner",
            author_role="OWNER",
            created_at=POSTED_AT + timedelta(minutes=3),
        )
    ]
    assert main(["comments", "7", "--repo", "acme/other"]) == 0
    assert read_from == ["acme/other", "acme/other", "acme/other"]
    printed = capsys.readouterr().out
    assert printed.startswith("acme/other#7, PR, merged, by acme (OWNER): Issue 7\nlabels: none\n")
    on_diff = (
        "Comment on #7 at a.py:3 by acme-owner (OWNER) at 2026-12-11 09:01 UTC, "
        "https://github.com/acme/other/pull/7#discussion_r900\n\n> The first.\n"
    )
    assert printed.index(on_diff) < printed.index("> The second.")
    assert printed.endswith(
        "Review on #7 by acme-owner (OWNER) at 2026-12-11 09:03 UTC, "
        "https://github.com/acme/other/pull/7#pullrequestreview-800\n\n> The third.\n"
    )
