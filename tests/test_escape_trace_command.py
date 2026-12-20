"""`yesmerge escapes trace`: the rounds of stage E of the causing PR, its findings on the files of the
repair PR and in its conversation, and the commit that wrote each line that the repair removes or
changes, in a real git repository."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import COMMENT_URL, FakeGithub, git

from yesmerge.cli import main
from yesmerge.models.github import DiffComment
from yesmerge.models.reviews import NewReviewFinding, NewReviewRun, Vendor
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import git as git_origin
from yesmerge.origins import github
from yesmerge.store.reviews import add_review_run
from yesmerge.store.work import add_work_item, set_pr_number

NOW = datetime.now(UTC)
CAUSING, REPAIR = 366, 402
URL = f"https://github.com/acme/widget/pull/{CAUSING}"


def commit_file(folder: Path, lines_of_file: tuple[str, list[str]], message: str) -> str:
    """Write the lines into the file at the path of `lines_of_file`, commit it, and return the commit's id."""
    path, lines = lines_of_file
    (folder / path).write_text("".join(f"{line}\n" for line in lines))
    git(folder, "add", path)
    git(folder, "commit", "--quiet", "--message", message)
    return git(folder, "rev-parse", "HEAD")


def merge(folder: Path, branch: str) -> str:
    """Merge `branch` into `main` with a merge commit, and return the merge commit's id."""
    git(folder, "checkout", "--quiet", "main")
    git(folder, "merge", "--quiet", "--no-ff", "--message", f"merge {branch}", branch)
    return git(folder, "rev-parse", "HEAD")


class History:
    """The commits of the repository: round 1 of the causing PR read line 2 of `a.py`, a later commit
    of the PR wrote line 3, another PR wrote line 4, and the repair changes lines 2 to 4, adds `b.py`,
    and renames `e.py` to `f.py` with a change to its line 5."""

    def __init__(self, folder: Path) -> None:
        self.start = commit_file(folder, ("e.py", ["1", "2", "3", "4", "5"]), "e.py")
        commit_file(folder, ("a.py", ["one", "two", "three", "four"]), "a.py")
        git(folder, "checkout", "--quiet", "-b", "causing")
        self.round_1 = commit_file(folder, ("a.py", ["one", "two by round 1", "three", "four"]), "round 1")
        self.after_round_1 = commit_file(
            folder, ("a.py", ["one", "two by round 1", "three after round 1", "four"]), "a fix of round 1"
        )
        self.causing_merge = merge(folder, "causing")
        self.other = commit_file(
            folder, ("a.py", ["one", "two by round 1", "three after round 1", "four by another PR"]), "another PR"
        )
        git(folder, "checkout", "--quiet", "-b", "repair")
        commit_file(folder, ("a.py", ["one", "2", "3", "4"]), "the repair")
        commit_file(folder, ("b.py", ["new"]), "a new file")
        git(folder, "mv", "e.py", "f.py")
        self.repair_head = commit_file(folder, ("f.py", ["1", "2", "3", "4", "five"]), "a renamed file")
        self.repair_merge = merge(folder, "repair")


def review_run(work_item_id: int, round_and_head: tuple[int, str], vendor: Vendor) -> NewReviewRun:
    """A finished run of the vendor in the round of `round_and_head`, the round's number and its head."""
    review_number, head = round_and_head
    return NewReviewRun(
        work_item_id=work_item_id,
        head_sha=head,
        review_number=review_number,
        vendor=vendor,
        model="gpt-5.6-sol" if vendor == "codex" else "claude-opus-5-5",
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status="ok",
        independence="clean",
        independence_note=None,
        started_at=NOW.replace(hour=review_number, minute=0 if vendor == "codex" else 1),
        duration_s=None,
        recorded_at=NOW,
        reviewer_session_id=None,
    )


def finding(number: int, comment: str, gate: str) -> NewReviewFinding:
    return NewReviewFinding.model_validate(
        {
            "artifact": "code",
            "dedup_key": f"{CAUSING}-code-{number:02d}",
            "comment_url": f"{URL}#{comment}",
            "severity_claimed": "must-fix",
            "gate_failed": gate,
            "score": 6,
            "fix_disposition": "as-proposed" if gate == "none" else "none",
            "note": None,
        }
    )


def diff_comment(comment_id: int, path: str, line: int) -> DiffComment:
    return DiffComment(
        id=comment_id,
        url=COMMENT_URL,
        path=path,
        line=None,
        original_line=line,
        body="a finding",
        author="msoikis",
        created_at=NOW,
        author_role="OWNER",
    )


@pytest.fixture
def history(database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch) -> History:
    """The commits of `History` in the registered checkout. The causing PR has a work item with round 1
    by two vendors and round 2 by one, and three findings: on `a.py`, on `c.py`, and in the
    conversation. Both PRs merged."""
    commits = History(Path.cwd())
    intake = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")
    item = add_work_item(database, NewWorkItem(project_id=1, branch="causing", intake=intake, at=NOW))
    assert item is not None
    set_pr_number(database, item, CAUSING)
    add_review_run(database, review_run(item.id, (1, commits.round_1), "codex"), [finding(1, "discussion_r11", "none")])
    add_review_run(database, review_run(item.id, (1, commits.round_1), "claude"), [finding(2, "discussion_r12", "2")])
    add_review_run(
        database, review_run(item.id, (2, commits.after_round_1), "codex"), [finding(3, "issuecomment-13", "3")]
    )
    for number, branch, head, merge_sha in (
        (CAUSING, "causing", commits.after_round_1, commits.causing_merge),
        (REPAIR, "repair", commits.repair_head, commits.repair_merge),
    ):
        fake_github.add(number, branch, "MERGED")
        fake_github.heads[number] = head
        fake_github.merge_shas[number] = merge_sha

    def diff_comments(repo: str, number: int, timeout: float) -> list[DiffComment]:
        return [diff_comment(11, "a.py", 2), diff_comment(12, "c.py", 1)] if number == CAUSING else []

    monkeypatch.setattr(github, "diff_comments", diff_comments)
    return commits


def blame_lines(history: History, causing: int) -> list[str]:
    """The lines of the blame part of the trace of `causing`, whose commits are those of `CAUSING`."""
    base = git(Path.cwd(), "rev-parse", f"{history.repair_merge}^1")
    return [
        f"the lines that the repair removes or changes, by the commit that wrote each at {base[:8]}:",
        "  b.py: only added lines",
        f"  a.py:2: {'round 1 or before' if causing == CAUSING else 'after round 1'}, {history.round_1[:8]}",
        f"  a.py:3: after round 1, {history.after_round_1[:8]}",
        f"  a.py:4: not by #{causing}, {history.other[:8]}",
        f"  e.py:5: not by #{causing}, {history.start[:8]}",
    ]


@pytest.mark.parametrize("repair_state", ["MERGED", "OPEN"])
def test_the_trace_prints_the_rounds_the_findings_of_the_repaired_files_and_the_origin_of_each_line(  # noqa: PLR0913 -- pytest hands each fixture as a parameter
    history: History,
    fake_github: FakeGithub,
    repair_state: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An open repair diffs from its merge base with `origin/main` after a fetch of `main`. Here
    `origin/main` stands where `main` stood before the repair merged."""
    fetched: list[str] = []

    def fetch(folder: Path, branch: str, timeout: float) -> None:
        fetched.append(branch)

    monkeypatch.setattr(git_origin, "fetch", fetch)
    if repair_state == "OPEN":
        fake_github.add(REPAIR, "repair", "OPEN")
        git(Path.cwd(), "update-ref", "refs/remotes/origin/main", history.other)
    assert main(["escapes", "trace", str(CAUSING), "--repair", str(REPAIR)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"#{CAUSING}, the causing PR, and #{REPAIR}, the repair",
        f"the rounds of stage E of #{CAUSING}:",
        f"  round 1 at {history.round_1[:8]}: codex scheduled ok, claude scheduled ok",
        f"  round 2 at {history.after_round_1[:8]}: codex scheduled ok",
        "the findings on the files of the repair or in the conversation, 2 of 3:",
        f"  round 1, codex, a.py:2, score 6, accepted, fix as-proposed, {URL}#discussion_r11",
        f"  round 2, codex, conversation, score 6, failed gate 3, fix none, {URL}#issuecomment-13",
        *blame_lines(history, CAUSING),
    ]
    assert fetched == ([] if repair_state == "MERGED" else ["main"])


def test_a_causing_pr_without_a_work_item_counts_each_of_its_lines_as_written_after_round_1(
    history: History, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    unrecorded = CAUSING + 1
    fake_github.add(unrecorded, "causing", "MERGED")
    fake_github.heads[unrecorded] = history.after_round_1
    fake_github.merge_shas[unrecorded] = history.causing_merge
    assert main(["escapes", "trace", str(unrecorded), "--repair", str(REPAIR)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"#{unrecorded}, the causing PR, and #{REPAIR}, the repair",
        f"#{unrecorded} has no review run of stage E",
        "the findings on the files of the repair or in the conversation, 0 of 0:",
        *blame_lines(history, unrecorded),
    ]


def test_a_causing_pr_that_has_not_merged_is_refused(
    history: History, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(CAUSING, "causing", "OPEN")
    assert main(["escapes", "trace", str(CAUSING), "--repair", str(REPAIR)]) == 1
    output = capsys.readouterr()
    assert (output.out, output.err) == ("", f"yesmerge: #{CAUSING} has not merged, so it brought no escape to trace\n")
