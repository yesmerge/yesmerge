"""The replacement of a stuck issue, an open backlog issue whose PR merged, by a runner pass."""

import pytest
from conftest import change_settings
from runner_error_lines import runner_errors
from runner_pass_scene import SCENE_FIXTURES, Scene, passed
from sample_rows import insert

from yesmerge.domain.backlog import HUMAN_WORDS_HEADING, ItemText, item_body, parse_body, with_replaces
from yesmerge.models.github import BACKLOG_LABEL, IssueReference
from yesmerge.origins import github
from yesmerge.store.approvals import newest_issue_row

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)

REPLACED = "backlog/40: replaced acme/widget#40: #91 takes the steps that #90 left"


@pytest.fixture
def stuck(scene: Scene) -> Scene:
    """Issue #40, a sub-issue of #30 with the label `cleanup`, is open although its PR #90 merged, and
    #41 waits for #40. The daily cap of 0 keeps each pass from a launch."""
    change_settings("acme/widget", {"daily_cap": 0})
    scene.github.issues[30] = ("The goal", "")
    scene.github.labels[30] = []
    scene.file_issue(40, "cleanup")
    text = ItemText(why="because", where="a.py", source="a test", quote="Build both steps.")
    scene.github.issues[40] = ("Build two steps", item_body(text))
    scene.github.parents[40] = 30
    scene.file_issue(41, after=(40,))
    scene.github.add(90, "backlog/40", "MERGED")
    return scene


def decide(scene: Scene, decision: str, said_at: str = "2026-12-01T08:00:00.000000+00:00") -> None:
    """The human's yes or hold on issue #40."""
    items = "1,8" if decision == "yes" else ""
    row = {"project_id": 1, "issue_number": 40, "decision": decision, "items": items, "said_at": said_at}
    said = {"words": "Yes, build it.", "said_in_session": "session-1", "source": "command", "recorded_at": said_at}
    insert(scene.database, "issue_approvals", row | said)


def after_of(scene: Scene, number: int) -> tuple[int, ...]:
    return parse_body(scene.github.issues[number][1]).after


def test_a_pass_replaces_an_open_issue_whose_pr_merged_and_the_next_pass_starts_the_new_issue(
    stuck: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    decide(stuck, "yes")
    assert REPLACED in passed(capsys)
    title, body = stuck.github.issues[91]
    assert (title, stuck.github.labels[91], stuck.github.parents[91]) == (
        "Build two steps",
        [BACKLOG_LABEL, "cleanup"],
        30,
    )
    assert body.startswith(f"{HUMAN_WORDS_HEADING}\n\n> Build both steps.")
    assert parse_body(body).replaces == 40
    assert after_of(stuck, 41) == (91,)
    assert stuck.github.closed == {40: "completed"}
    copied = newest_issue_row(stuck.database, 1, 91)
    original = newest_issue_row(stuck.database, 1, 40)
    assert copied is not None
    assert original is not None
    changed = {"id", "issue_number", "recorded_at"}
    assert copied.model_dump(exclude=changed) == original.model_dump(exclude=changed)

    change_settings("acme/widget", {"daily_cap": 1})
    assert passed(capsys) == ["backlog/91: launched worker 00000001 in lease 1"]


def test_the_newest_decision_alone_goes_to_the_new_issue_so_a_hold_stays_a_hold(
    stuck: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    decide(stuck, "yes")
    decide(stuck, "hold", "2026-12-02T08:00:00.000000+00:00")
    assert REPLACED in passed(capsys)
    copied = newest_issue_row(stuck.database, 1, 91)
    assert copied is not None
    assert (copied.decision, copied.items) == ("hold", ())


@pytest.mark.parametrize("step", ["make_sub_issue", "edit_issue_body", "close_issue"])
def test_the_next_pass_finishes_a_replacement_that_failed_halfway_and_files_no_second_issue(  # noqa: PLR0913 -- three fixtures and the value of a case, which a model of the case would only rename
    stuck: Scene, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], step: str
) -> None:
    def failing(*_arguments: object) -> None:
        raise github.IssueGoneError("GitHub refused")

    decide(stuck, "yes")
    with monkeypatch.context() as patched:
        patched.setattr(github, step, failing)
        failure = "backlog/40: could not replace #40, whose PR #90 merged: GitHub refused"
        assert failure in passed(capsys)
    assert runner_errors() == [("acme/widget", failure, "ERROR")]
    assert 40 not in stuck.github.closed
    assert REPLACED in passed(capsys)
    assert set(stuck.github.issues) == {30, 40, 41, 91}
    assert (stuck.github.parents[91], after_of(stuck, 41), stuck.github.closed) == (30, (91,), {40: "completed"})
    copies = "SELECT count(*) FROM issue_approvals WHERE issue_number = 91"
    assert stuck.database.execute(copies).fetchone() == (1,)


def test_a_hold_that_the_human_says_after_a_failed_replacement_goes_to_the_new_issue_too(
    stuck: Scene, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_arguments: object) -> None:
        raise github.IssueGoneError("GitHub refused")

    decide(stuck, "yes")
    with monkeypatch.context() as patched:
        patched.setattr(github, "make_sub_issue", failing)
        passed(capsys)
    decide(stuck, "hold", "2026-12-02T08:00:00.000000+00:00")
    assert REPLACED in passed(capsys)
    copied = newest_issue_row(stuck.database, 1, 91)
    assert copied is not None
    assert copied.decision == "hold"


def test_no_worker_starts_on_the_new_issue_while_its_replacement_keeps_failing(
    stuck: Scene, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_arguments: object) -> None:
        raise github.IssueGoneError("GitHub refused")

    decide(stuck, "hold")
    change_settings("acme/widget", {"daily_cap": 1})
    with monkeypatch.context() as patched:
        patched.setattr(github, "make_sub_issue", failing)
        for _ in range(2):
            assert "the pass: no branch waits" in passed(capsys)
    copied = newest_issue_row(stuck.database, 1, 91)
    assert copied is not None
    assert copied.decision == "hold"
    assert REPLACED in passed(capsys)
    assert passed(capsys) == ["backlog/91: launched worker 00000001 in lease 1"]


def test_the_label_hold_on_a_half_replaced_issue_keeps_the_new_issue_from_a_worker(
    stuck: Scene, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_arguments: object) -> None:
        raise github.IssueGoneError("GitHub refused")

    with monkeypatch.context() as patched:
        patched.setattr(github, "make_sub_issue", failing)
        passed(capsys)
    stuck.github.labels[40].append("hold")
    change_settings("acme/widget", {"daily_cap": 1})
    assert passed(capsys) == ["the pass: no branch waits"]


def test_another_ready_issue_starts_while_an_urgent_replacement_keeps_failing(
    stuck: Scene, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failing(*_arguments: object) -> None:
        raise github.IssueGoneError("GitHub refused")

    stuck.github.labels[40].append("urgent")
    stuck.file_issue(39)
    monkeypatch.setattr(github, "make_sub_issue", failing)
    passed(capsys)
    change_settings("acme/widget", {"daily_cap": 1})
    assert "backlog/39: launched worker 00000001 in lease 1" in passed(capsys)


def test_an_issue_that_waits_for_two_stuck_issues_waits_for_both_new_issues(
    stuck: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    stuck.file_issue(39)
    stuck.github.add(89, "backlog/39", "MERGED")
    stuck.file_issue(41, after=(39, 40))
    passed(capsys)
    assert set(stuck.github.closed) == {39, 40}
    replaced = [parse_body(stuck.github.issues[number][1]).replaces for number in after_of(stuck, 41)]
    assert replaced == [39, 40]


def test_a_dry_run_names_the_stuck_issue_and_writes_nothing(stuck: Scene, capsys: pytest.CaptureFixture[str]) -> None:
    line = "backlog/40: would replace #40 by a new issue, because its PR #90 merged"
    assert line in passed(capsys, "--dry-run")
    assert (set(stuck.github.issues), stuck.github.closed) == ({30, 40, 41}, {})


def test_a_pass_replaces_neither_a_held_issue_nor_an_issue_with_an_open_work_item(
    stuck: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The label `hold` holds #40, and the delivery of PR #89 of issue #39 is still open. Nothing holds
    #38, so the same pass replaces #38."""
    stuck.github.labels[40].append("hold")
    stuck.file_issue(39)
    stuck.github.add(89, "backlog/39", "MERGED")
    stuck.work_item("backlog/39")
    stuck.file_issue(38)
    stuck.github.add(88, "backlog/38", "MERGED")
    passed(capsys)
    assert (set(stuck.github.issues), stuck.github.closed) == ({30, 38, 39, 40, 41, 91}, {38: "completed"})


def test_a_sub_issue_of_another_repository_stays_open_and_the_line_names_the_way_out(
    stuck: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    del stuck.github.parents[40]
    stuck.github.outside_parents[40] = IssueReference(repo="acme/other", number=7)
    [line] = [line for line in passed(capsys) if line.startswith("backlog/40: ")]
    assert line.startswith("backlog/40: not replaced, a sub-issue of acme/other#7: ")
    assert '`yesmerge backlog drop 40 --reason "<why>" --replaced-by <the new issue>`' in line
    assert runner_errors() == []
    assert (set(stuck.github.issues), stuck.github.closed) == ({30, 40, 41}, {})


def test_the_body_of_a_second_replacement_names_only_the_issue_that_it_replaces() -> None:
    body = item_body(ItemText(why="because", where="a.py", source="a test", after=(3,)))
    second = with_replaces(with_replaces(body, 40, 90), 91, 95)
    assert (parse_body(second).replaces, second.count("**Replaces:**"), parse_body(second).after) == (
        91,
        1,
        (3, 40, 91),
    )
