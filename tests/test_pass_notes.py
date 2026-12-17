"""The launch notes of `yesmerge runner pass`: the notes that keep a branch from a launch, and the
notes that the pass and the supervisor step settle or clear. `runner_pass_scene` holds the scene."""

import pytest
from conftest import FakeDesktop, git
from runner_pass_scene import ENDED, SCENE_FIXTURES, Scene, fill_the_board, hold_hotfix, passed

from yesmerge.domain.backlog import HOLD_LABEL
from yesmerge.models.work import Outcome
from yesmerge.store.launch_notes import find_launch_note

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)


def test_a_pass_never_tries_a_branch_whose_capped_note_refuses_every_launch(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    fill_the_board(scene)
    for branch in ("feature/5", "hotfix", "backlog/43"):
        scene.note(branch, "capped")
    tried = [line.split(":")[0] for line in passed(capsys, "--dry-run")]
    assert tried == ["fix/old", "backlog/44"]


def test_a_pass_settles_the_notes_of_branches_that_no_longer_wait_and_returns_a_backlog_worker_without_a_pr(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """#1 on feature/1 has the human's hold and carries a failed note, and feature/3 carries
    a capped note. The workers of backlog/47 and backlog/48 ended without a PR and left their
    worktrees, the second at a stop for the human. backlog/47 carries the failed note that an earlier pass
    wrote."""
    scene.open_pull_requests("feature/1")
    hold_hotfix(scene)
    scene.note("feature/1", "failed")
    scene.note("feature/3", "capped")
    scene.note("backlog/47", "failed")
    for issue, turn_end_line in ((47, "GATE: done"), (48, "GATE: decision")):
        git(scene.checkout, "worktree", "add", "--quiet", "-b", f"backlog/{issue}", f"../backlog-{issue}")
        scene.lease(f"backlog/{issue}", f"worker-{issue}", "runner", ended=True)
        scene.respond(f"worker-{issue}", f"The work.\n{turn_end_line}")
    assert passed(capsys) == [
        "the pass: no branch waits",
        "feature/1: settled its failed note, because it no longer waits",
        f'supervisor: backlog/47 is "ended without a PR": closed its work item as dropped, because {ENDED}',
    ]
    kinds = dict(scene.database.execute("SELECT branch, kind FROM launch_notes").fetchall())
    assert kinds == {"feature/3": "capped"}
    outcomes = dict(scene.database.execute("SELECT branch, outcome FROM work_items").fetchall())
    assert outcomes == {"feature/1": None, "backlog/47": "dropped", "backlog/48": None}
    assert len(fake_desktop.banners) == 1
    assert passed(capsys) == ["the pass: no branch waits"]


def test_a_backlog_item_whose_branch_carries_a_capped_note_stays_open_until_the_human_clears_the_note(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first worker of backlog/47 ended without a PR. The second worker ended without a PR too,
    after the wedge cap wrote a capped note on the branch."""
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "backlog/47", "../backlog-47")
    scene.ended_without_a_pr("backlog/47")
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.respond("worker-47", "The work.\nGATE: done")
    scene.note("backlog/47", "capped")
    assert passed(capsys) == ["the pass: no branch waits"]
    note = find_launch_note(scene.database, 1, "backlog/47")
    assert note is not None and note.reason == "the cap"
    assert scene.database.execute("SELECT outcome FROM work_items ORDER BY id").fetchall() == [
        ("dropped",),
        (None,),
    ]


#: The line of the supervisor step that settles the failed note of backlog/50, whose work ended.
SETTLED_AS_ENDED = (
    'supervisor: backlog/50 is "failed note, work ended": settled its failed note, because its work ended'
)


@pytest.mark.parametrize(
    ("outcome", "closed_after_the_note", "settled"),
    [
        ("completed", True, "backlog/50: settled its failed note, because its work finished"),
        ("resolved", True, "backlog/50: settled its failed note, because its work finished"),
        ("abandoned", True, SETTLED_AS_ENDED),
        ("completed", False, SETTLED_AS_ENDED),
    ],
    ids=["completed-after-the-note", "resolved-after-the-note", "abandoned", "completed-before-the-note"],
)
def test_a_pass_settles_the_failed_note_of_a_branch_off_the_board_whose_work_ended(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], outcome: Outcome, closed_after_the_note: bool, settled: str
) -> None:
    """backlog/50 carries a failed note, and its work item closed as
    `outcome` a minute after or before the note."""
    scene.note("backlog/50", "failed")
    scene.add_closed_work_item("backlog/50", outcome, closed_after_the_note=closed_after_the_note)
    assert passed(capsys) == ["the pass: no branch waits", settled]
    assert find_launch_note(scene.database, 1, "backlog/50") is None


@pytest.mark.parametrize("closed_after_the_note", [True, False], ids=["after-the-note", "before-the-note"])
def test_a_pass_clears_the_capped_note_of_a_branch_whose_work_finished_after_the_note(
    scene: Scene, capsys: pytest.CaptureFixture[str], closed_after_the_note: bool
) -> None:
    """backlog/50 carries a capped note, and its work item completed a
    minute after or before the note."""
    scene.note("backlog/50", "capped")
    scene.add_closed_work_item("backlog/50", "completed", closed_after_the_note=closed_after_the_note)
    cleared = 'supervisor: backlog/50 is "capped, work finished": cleared its capped note, because its work finished'
    cleared_lines = [cleared] if closed_after_the_note else []
    assert passed(capsys) == ["the pass: no branch waits", *cleared_lines]
    assert (find_launch_note(scene.database, 1, "backlog/50") is None) == closed_after_the_note


@pytest.mark.parametrize(
    ("labels", "auto_start", "closed_pr"),
    [((HOLD_LABEL,), True, False), ((), False, False), ((), True, True)],
    ids=["held", "auto-start-off", "its-pr-closed"],
)
def test_a_pass_settles_the_throttled_note_of_a_backlog_issue_that_no_pass_tries(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], labels: tuple[str, ...], auto_start: bool, closed_pr: bool
) -> None:
    """backlog/50 of issue #50 carries a throttled note from a Start now that
    the machine refused, and no pass tries the branch."""
    if not auto_start:
        toml = scene.checkout / "yesmerge.toml"
        toml.write_text(toml.read_text().replace("backlog_auto_start = true", "backlog_auto_start = false"))
    scene.file_issue(50, *labels)
    if closed_pr:
        scene.github.add(90, "backlog/50", "CLOSED")
    scene.note("backlog/50", "throttled")
    assert passed(capsys) == [
        "the pass: no branch waits",
        "backlog/50: settled its throttled note, because no pass tries it",
    ]
    assert find_launch_note(scene.database, 1, "backlog/50") is None


def test_a_pass_keeps_the_throttled_note_of_a_backlog_issue_in_the_line_and_settles_a_failed_note_without_work(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The pass starts issue #49, and issue #50 waits behind
    it with a throttled note. Issue #51 carries a failed note."""
    for number in (49, 50, 51):
        scene.file_issue(number)
    scene.note("backlog/50", "throttled")
    scene.note("backlog/51", "failed")
    assert passed(capsys) == [
        "backlog/49: launched worker 00000001 in lease 1",
        'supervisor: backlog/51 is "failed note, work ended": settled its failed note, because its work ended',
    ]
    kinds = dict(scene.database.execute("SELECT branch, kind FROM launch_notes").fetchall())
    assert kinds == {"backlog/50": "throttled"}
