"""The supervisor step of `yesmerge runner pass`: the state of each subject, the work items that the
step closes, the observation issues that the step files, the workers and leases that the step ends,
and the notices. `runner_pass_scene` holds the scene."""

import os
import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeDesktop, FakeNtfy, git, response_line, write_transcript
from runner_error_lines import runner_errors
from runner_pass_scene import (
    ENDED,
    PASS_LINE,
    SCENE_FIXTURES,
    TIER_AUTO,
    Scene,
    fill_the_board,
    hold_hotfix,
    passed,
    printed,
)
from sample_rows import insert

from yesmerge.cli import main, supervisor
from yesmerge.cli.error_log import GITHUB_UNREACHABLE
from yesmerge.cli.gate import new_run
from yesmerge.cli.supervisor import SUPERVISOR_LOG, SupervisorLogLine
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL, ItemText, item_body, parse_body
from yesmerge.domain.leases import IDLE_INTERACTIVE_TAKEOVER
from yesmerge.domain.supervision import State, SubjectFacts
from yesmerge.models import ProcessRow, YesMergeError
from yesmerge.models.approvals import HumanWords, NewIssueDecision
from yesmerge.models.github import BACKLOG_LABEL, IssueCloseReason, NamedItemState, PullRequestState
from yesmerge.models.usage import TokenCounts
from yesmerge.models.work import (
    Claim,
    Closing,
    Lease,
    LeaseChangedError,
    Outcome,
    WorkItem,
    WorkItemChangedError,
)
from yesmerge.origins import github, processes
from yesmerge.store.approvals import add_issue_decisions
from yesmerge.store.launch_notes import find_launch_note
from yesmerge.store.logs import LogLevel, logged_between
from yesmerge.store.notice_clocks import notice_clocks_of_project
from yesmerge.store.projects import project_of_id
from yesmerge.store.rows import utc_text
from yesmerge.store.work import claim, end_lease, open_lease_of_branch, work_items_of_branch

pytestmark = pytest.mark.usefixtures(*SCENE_FIXTURES)


class LoggedSupervision(SupervisorLogLine):
    level: str


def supervisor_log() -> list[tuple[str, str, str, str]]:
    """The branch, the state, the result and the level of each line of the supervisor log of the last
    hour."""
    now = datetime.now(UTC)
    lines = logged_between(SUPERVISOR_LOG, LoggedSupervision, now - timedelta(hours=1), now)
    return [(line.branch, line.state, line.result, line.level) for line in lines]


def test_a_dry_run_prints_the_state_of_every_subject_and_logs_nothing(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The board of `fill_the_board`, and the worker of backlog/47 ended without a PR."""
    fill_the_board(scene)
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "backlog/47", "../backlog-47")
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.respond("worker-47", "The work.\nGATE: done")
    lines = [match[1] for line in printed(capsys, "--dry-run") if (match := PASS_LINE.match(line))]
    assert [line for line in lines if line.startswith("supervisor: ")] == [
        'supervisor: backlog/43 is "moving": nothing to do',
        'supervisor: backlog/47 is "ended without a PR": would close its work item as dropped, or cap its issue',
        'supervisor: #5 is "tried by the pass": nothing to do',
        'supervisor: #6 is "moving": nothing to do',
        'supervisor: #8 is "tried by the pass": nothing to do',
        'supervisor: #9 is "tried by the pass": nothing to do',
    ]
    assert scene.database.execute("SELECT outcome FROM work_items WHERE branch = 'backlog/47'").fetchone() == (None,)
    assert supervisor_log() == []


def test_a_dry_run_reads_the_pr_of_a_work_item_and_the_delivery_of_a_merged_pr(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #91 of fix/a merged and its delivery waits for its probes, past the
    steps' time limit. PR #92 of fix/b merged and its delivery owes an observation. PR #93 of fix/c
    merged without a delivery, and PR #94 of fix/d closed. Each branch keeps its open work item."""
    merged_at = utc_text(datetime.now(UTC) - timedelta(hours=2))
    pulls: tuple[tuple[int, str, PullRequestState], ...] = (
        (91, "fix/a", "MERGED"),
        (92, "fix/b", "MERGED"),
        (93, "fix/c", "MERGED"),
        (94, "fix/d", "CLOSED"),
    )
    for item_id, (number, branch, state) in enumerate(pulls, start=1):
        scene.github.add(number, branch, state)
        scene.work_item(branch)
        scene.database.execute("UPDATE work_items SET pr_number = ? WHERE id = ?", (number, item_id))
    for item_id, stage in ((1, 1), (2, 4)):
        row = {"work_item_id": item_id, "evaluated_head": "abc", "stage": stage, "merged_at": merged_at}
        insert(scene.database, "deliveries", row | {"merge_sha": "fed"})
    lines = [match[1] for line in printed(capsys, "--dry-run") if (match := PASS_LINE.match(line))]
    assert [line for line in lines if line.startswith("supervisor: ")] == [
        'supervisor: fix/a is "stuck delivery": would send its notice',
        'supervisor: fix/b is "delivery in progress": nothing to do',
        'supervisor: fix/c is "merged, item open": would file the commands that no session ran, then close its backlog '
        "issue and its work item as completed",
        'supervisor: fix/d is "PR closed, item open": would close its work item as abandoned',
    ]


@pytest.mark.parametrize("faulty_answers", ["empty_label_lists", "missing_first_pages"])
def test_a_pass_files_one_observation_issue_per_delivery_owed_a_day_after_its_merge(
    scene: Scene, capsys: pytest.CaptureFixture[str], faulty_answers: str
) -> None:
    """PR #91 of fix/a and PR #92 of fix/b merged 25 hours ago, and PR #93 of fix/c merged 2 hours
    ago. Each delivery passed its probes and owes an observation, and each work item closed. Open
    issue #95 already carries the production-check title of #92, and the older issue #60 carries the label
    `backlog` too. GitHub answers the first two lists of the label `backlog` of the pass that files
    with an empty array, or with an empty first page, which leaves #60 alone. GitHub has answered
    both ways."""
    for number, branch, hours in ((91, "fix/a", 25), (92, "fix/b", 25), (93, "fix/c", 2)):
        scene.github.add(number, branch, "MERGED")
        scene.add_closed_work_item(branch, "completed", closed_after_the_note=False)
        merged_at = utc_text(datetime.now(UTC) - timedelta(hours=hours))
        item_id = scene.database.execute("SELECT id FROM work_items WHERE branch = ?", (branch,)).fetchone()[0]
        scene.database.execute("UPDATE work_items SET pr_number = ? WHERE id = ?", (number, item_id))
        row = {"work_item_id": item_id, "evaluated_head": "abc", "stage": 4, "merged_at": merged_at}
        insert(scene.database, "deliveries", row | {"merge_sha": "fed"})
    command = "## After the merge\n\n(human)\n\n```\nset-it widget\n```"
    scene.github.bodies[91] = f"Tier: auto\n\nThe nightly job writes one row per day.\n\n{command}"
    scene.github.issues[95] = ("Check the delivery of #92 in production", "")
    scene.github.labels[95] = [BACKLOG_LABEL]
    scene.github.issues[60] = ("An older task", "")
    scene.github.labels[60] = [BACKLOG_LABEL]
    assert supervised(capsys, "--dry-run") == [
        'supervisor: fix/a is "observation overdue": would file its production-check issue, unless one exists',
        'supervisor: fix/b is "observation overdue": would file its production-check issue, unless one exists',
        'supervisor: fix/c is "delivery in progress": nothing to do',
    ]
    assert 96 not in scene.github.issues
    getattr(scene.github, faulty_answers)[BACKLOG_LABEL] = github.LABEL_LIST_TRIES - 1
    assert supervised(capsys) == [
        'supervisor: fix/a is "observation overdue": filed #96: Check the delivery of #91 in production',
    ]
    title, body = scene.github.issues[96]
    assert title == "Check the delivery of #91 in production"
    assert parse_body(body).from_pr == 91
    assert "> Tier: auto\n>\n> The nightly job writes one row per day." in body
    assert 'finish the commands below of the section "After the merge" of #91, in their order.' in body
    assert "run no command, and stop with a decision brief and `GATE: decision`.\n\n```\nset-it widget\n```" in body
    assert "**Source:** the supervisor step" in body
    assert scene.github.labels[96] == [BACKLOG_LABEL]
    assert supervisor_log() == [("fix/a", "observation overdue", "done", "INFO")]


@pytest.mark.parametrize("closing", ["completed", "not_planned"])
def test_a_pass_sends_one_notice_for_an_overdue_delivery_whose_observation_issue_closed(  # noqa: PLR0913
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str], closing: IssueCloseReason
) -> None:
    """PR #91 of fix/a merged 25 hours ago, passed its probes and owes a production check. Its
    production-check issue #95 closed without `yesmerge complete`, and the delivery stays open."""
    scene.github.add(91, "fix/a", "MERGED")
    scene.add_closed_work_item("fix/a", "completed", closed_after_the_note=False)
    scene.database.execute("UPDATE work_items SET pr_number = 91 WHERE branch = 'fix/a'")
    merged_at = utc_text(datetime.now(UTC) - timedelta(hours=25))
    row = {"work_item_id": 1, "evaluated_head": "abc", "stage": 4, "merged_at": merged_at}
    insert(scene.database, "deliveries", row | {"merge_sha": "fed"})
    scene.github.issues[95] = ("Check the delivery of #91 in production", "")
    scene.github.labels[95] = [BACKLOG_LABEL]
    scene.github.closed[95] = closing
    state = "observation issue closed, delivery open"
    assert supervised(capsys, "--dry-run") == [f'supervisor: fix/a is "{state}": would send its notice']
    assert supervised(capsys) == [f'supervisor: fix/a is "{state}": sent its notice']
    assert supervised(capsys) == []
    assert fake_desktop.banners == [
        f'acme/widget: fix/a is "{state}". Close its delivery with yesmerge complete 91 --observed "<what you saw>", '
        'or with yesmerge resolve 91 --reason "<why>".'
    ]
    assert 96 not in scene.github.issues
    assert supervisor_log() == [("fix/a", state, "notice sent", "INFO")]


@pytest.mark.parametrize(
    ("error", "level"),
    [
        pytest.param(
            "`gh api --method GET --paginate --slurp -f per_page=100 repos/acme/widget/issues?state=all` exited 1: "
            'Get "https://api.github.com/repos/acme/widget/issues": net/http: TLS handshake timeout',
            "WARNING",
            id="github-unreachable",
        ),
        pytest.param(
            "`gh issue create --repo acme/widget` exited 1: HTTP 403: API rate limit exceeded for user ID 1.",
            "WARNING",
            id="github-rate-limited",
        ),
        pytest.param(
            "`gh issue create --repo acme/widget` exited 1: HTTP 401: Bad credentials", "WARNING", id="gh-signed-out"
        ),
        pytest.param("`gh issue create --repo acme/widget` exited 1: HTTP 422", "ERROR", id="github-refused"),
    ],
)
def test_a_failed_action_logs_a_failure_of_a_github_cause_at_warning_and_every_other_failure_at_error(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, error: str, level: LogLevel
) -> None:
    """PR #91 of fix/a merged 25 hours ago and owes an observation. The filing of its observation
    issue fails."""
    scene.github.add(91, "fix/a", "MERGED")
    scene.add_closed_work_item("fix/a", "completed", closed_after_the_note=False)
    scene.database.execute("UPDATE work_items SET pr_number = 91 WHERE branch = 'fix/a'")
    merged_at = utc_text(datetime.now(UTC) - timedelta(hours=25))
    row = {"work_item_id": 1, "evaluated_head": "abc", "stage": 4, "merged_at": merged_at}
    insert(scene.database, "deliveries", row | {"merge_sha": "fed"})

    def fails(*_arguments: object) -> None:
        raise YesMergeError(error)

    monkeypatch.setattr(supervisor, "file_issue", fails)
    assert supervised(capsys) == [
        f'supervisor: fix/a is "observation overdue": could not file its production-check issue, unless one exists: {error}'
    ]
    assert supervisor_log() == [("fix/a", "observation overdue", error, level)]


def test_a_backlog_issue_whose_worker_ended_without_a_pr_starts_again_until_the_second_ending_caps_it(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue #47 waits, and its worker ended without a PR and left its worktree. The second
    worker of the issue ends without a PR too. The human then clears the capped note."""
    scene.file_issue(47)
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "backlog/47", "../backlog-47")
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.respond("worker-47", "The work.\nGATE: done")
    assert passed(capsys) == [
        "the pass: no branch waits",
        f'supervisor: backlog/47 is "ended without a PR": closed its work item as dropped, because {ENDED}',
    ]
    assert passed(capsys) == ["backlog/47: launched worker 00000001 in lease 2"]
    second = open_lease_of_branch(scene.database, 1, "backlog/47")
    assert second is not None and second.session_id is not None
    end_lease(scene.database, second, "session-gone", datetime.now(UTC))
    scene.claude.sessions.clear()
    scene.respond(second.session_id, "The work.\nGATE: done")
    reason = "the worker ended without a PR 2 times; the runner stops starting its issue"
    assert passed(capsys) == [
        "the pass: no branch waits",
        f'supervisor: backlog/47 is "ended without a PR": capped: {reason}',
    ]
    assert len(fake_desktop.banners) == 1
    assert reason in fake_desktop.banners[0]
    assert passed(capsys) == ["the pass: no branch waits"]
    assert len(fake_desktop.banners) == 1
    assert main(["note", "clear", "backlog/47", "--reason", "the issue is clearer now"]) == 0
    assert passed(capsys) == ["backlog/47: launched worker 00000002 in lease 3"]


def test_launches_that_start_no_worker_keep_the_failed_note_and_count_toward_no_cap(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue #47 waits, and Claude Code refuses to start a worker in its worktree twice. The human
    then removes the cause, and the worker that starts ends without a PR."""
    scene.file_issue(47)
    scene.claude.start_fails = True
    kept = (
        'supervisor: backlog/47 is "no worker started": closed its work item as dropped and kept its note, '
        "because no launch started its worker"
    )
    for _ in range(2):
        launch = passed(capsys)
        assert len(launch) == 1 and launch[0].startswith("backlog/47: skipped: ")
        assert passed(capsys) == ["the pass: no branch waits", kept]
        note = find_launch_note(scene.database, 1, "backlog/47")
        assert note is not None and note.kind == "failed"
    scene.claude.start_fails = False
    assert passed(capsys) == ["backlog/47: launched worker 00000001 in lease 3"]
    assert find_launch_note(scene.database, 1, "backlog/47") is None
    lease = open_lease_of_branch(scene.database, 1, "backlog/47")
    assert lease is not None and lease.session_id is not None
    end_lease(scene.database, lease, "session-gone", datetime.now(UTC))
    scene.claude.sessions.clear()
    scene.respond(lease.session_id, "The work.\nGATE: done")
    assert passed(capsys) == [
        "the pass: no branch waits",
        f'supervisor: backlog/47 is "ended without a PR": closed its work item as dropped, because {ENDED}',
    ]
    assert find_launch_note(scene.database, 1, "backlog/47") is None
    assert scene.database.execute("SELECT outcome FROM work_items ORDER BY id").fetchall() == [("dropped",)] * 3
    # The one banner is the notice of the failed note of the first launch, and no capped note sent one.
    assert len(fake_desktop.banners) == 1
    assert "backlog/47 did not launch, failed since" in fake_desktop.banners[0]


def test_the_supervisor_closes_as_dropped_an_item_with_no_pr_no_lease_and_no_worktree(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """feature/7 has an open work item with no PR, no lease and no worktree."""
    scene.work_item("feature/7")
    state = 'supervisor: feature/7 is "no PR, no lease, no worktree"'
    dry_run = [line for line in passed(capsys, "--dry-run") if line.startswith("supervisor: ")]
    assert dry_run == [f"{state}: would close its work item as dropped"]
    assert passed(capsys) == [
        "the pass: no branch waits",
        f"{state}: closed its work item as dropped, because it has no PR, no lease and no worktree",
    ]
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [("dropped",)]
    assert supervisor_log() == [("feature/7", "no PR, no lease, no worktree", "done", "INFO")]


@pytest.mark.parametrize(
    ("not_before_offset", "line", "note_kinds"),
    [
        pytest.param(
            timedelta(hours=1),
            'supervisor: backlog/47 is "blocked issue": closed its work item as dropped, so its issue waits in its line',
            [],
            id="its-time-has-not-come",
        ),
        pytest.param(
            -timedelta(hours=1),
            f'supervisor: backlog/47 is "ended without a PR": capped: {ENDED} 2 times; the runner stops starting its '
            "issue",
            [("capped",)],
            id="its-time-has-come",
        ),
    ],
)
def test_a_second_ending_without_a_pr_caps_an_issue_only_once_its_not_before_time_has_come(  # noqa: PLR0913
    scene: Scene,
    capsys: pytest.CaptureFixture[str],
    not_before_offset: timedelta,
    line: str,
    note_kinds: list[tuple[str]],
) -> None:
    """The first worker of observation issue #47 ended without a PR. The second worker found no run to
    observe, moved the issue's not-before line and ended without a PR too."""
    scene.file_issue(47, not_before=datetime.now(UTC) + not_before_offset)
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "backlog/47", "../backlog-47")
    scene.ended_without_a_pr("backlog/47")
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.respond("worker-47", "The work.\nGATE: done")
    assert line in passed(capsys)
    assert scene.database.execute("SELECT kind FROM launch_notes").fetchall() == note_kinds
    assert scene.database.execute("SELECT outcome FROM work_items ORDER BY id").fetchall() == [
        ("dropped",),
        ("dropped",),
    ]


@pytest.mark.parametrize(
    ("not_before_offset", "after", "waits"),
    [
        pytest.param(timedelta(hours=1), (), True, id="its-time-has-not-come"),
        pytest.param(-timedelta(hours=1), (), False, id="its-time-has-come"),
        pytest.param(None, (), False, id="no-not-before-line"),
        pytest.param(-timedelta(hours=1), (91,), True, id="its-time-has-come-and-its-after-line-blocks"),
    ],
)
def test_an_issue_waits_before_its_not_before_time_or_while_its_after_line_blocks(  # noqa: PLR0913
    scene: Scene, not_before_offset: timedelta | None, after: tuple[int, ...], waits: bool
) -> None:
    """PR #91 is open, so an After line that names #91 holds the issue back."""
    scene.github.add(91, "feature", "OPEN")
    now = datetime.now(UTC)
    not_before = None if not_before_offset is None else now + not_before_offset
    body = parse_body(
        item_body(ItemText(why="because", where="a.py", source="a test", after=after, not_before=not_before))
    )
    run = new_run(scene.database, project_of_id(scene.database, 1), cached=False)
    assert supervisor._issue_waits(replace(run, now=now), body) is waits  # pyright: ignore[reportPrivateUsage]


def test_a_pass_leaves_a_backlog_item_whose_close_meets_a_new_lease_without_a_capped_note_and_logs_it(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first worker of backlog/47 ended without a PR, and so did the second. A human claims the
    branch between the pass's read of the work item and its close."""
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "backlog/47", "../backlog-47")
    scene.ended_without_a_pr("backlog/47")
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.respond("worker-47", "The work.\nGATE: done")

    def claimed(connection: object, closing: Closing) -> None:
        raise WorkItemChangedError(closing.work_item)

    monkeypatch.setattr(supervisor, "close_work_item", claimed)
    error = "the work item of backlog/47 changed since this command read it; run the command again"
    assert passed(capsys) == [
        "the pass: no branch waits",
        f'supervisor: backlog/47 is "ended without a PR": could not close its work item as dropped, or cap its '
        f"issue: {error}",
    ]
    assert find_launch_note(scene.database, 1, "backlog/47") is None
    assert supervisor_log() == [("backlog/47", "ended without a PR", error, "WARNING")]


def end_a_backlog_worker(scene: Scene, issue: int, turn_end_line: str = "GATE: done") -> None:
    """The runner's worker of the issue's branch ended at `turn_end_line` without a PR and left its worktree."""
    git(scene.checkout, "worktree", "add", "--quiet", "-b", f"backlog/{issue}", f"../backlog-{issue}")
    scene.lease(f"backlog/{issue}", f"worker-{issue}", "runner", ended=True)
    scene.respond(f"worker-{issue}", f"The work.\n{turn_end_line}")


@dataclass(frozen=True)
class StartingLease:
    """A runner's lease of backlog/47 that opened `ago`, bound to `session` or to none, whose worker
    the session list shows when `listed`, and whether the pass then closes the item."""

    session: str | None
    listed: bool
    ago: timedelta
    ended_without_a_pr: bool


@pytest.mark.parametrize(
    "case",
    [
        StartingLease(None, listed=True, ago=timedelta(minutes=4), ended_without_a_pr=False),
        StartingLease(None, listed=False, ago=timedelta(minutes=4), ended_without_a_pr=False),
        StartingLease("worker-47", listed=False, ago=timedelta(minutes=4), ended_without_a_pr=False),
        StartingLease(None, listed=False, ago=timedelta(minutes=20), ended_without_a_pr=True),
    ],
    ids=["late-worker-listed", "worker-starts", "bound-worker-not-listed-yet", "never-bound"],
)
def test_a_pass_leaves_the_open_item_of_a_runner_s_lease_while_the_lease_holds_for_its_starting_worker(
    scene: Scene, capsys: pytest.CaptureFixture[str], case: StartingLease
) -> None:
    """The runner's lease of backlog/47 holds for the bind timeout of 10 minutes, whether or not the
    launch bound the worker's session to it. A listed worker runs in the branch's worktree."""
    scene.file_issue(47)
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "backlog/47", "../backlog-47")
    opened = datetime.now(UTC) - case.ago
    claim(
        scene.database,
        Claim(
            project_id=1,
            branch="backlog/47",
            session_id=case.session,
            acquired_by="runner",
            at=opened,
            intake=TIER_AUTO,
        ),
    )
    if case.listed:
        worktree = (scene.checkout.parent / "backlog-47").resolve()
        scene.claude.list_session("worker-47", "background", os.getpid(), place=("backlog/47", worktree))
    closed = [f'supervisor: backlog/47 is "ended without a PR": closed its work item as dropped, because {ENDED}']
    assert passed(capsys) == ["the pass: no branch waits", *(closed if case.ended_without_a_pr else [])]
    outcomes = scene.database.execute("SELECT outcome FROM work_items").fetchall()
    assert outcomes == [("dropped",) if case.ended_without_a_pr else (None,)]


def test_a_pass_closes_as_resolved_the_open_item_of_a_dropped_issue_and_settles_its_note(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The worker of issue #47 dropped the issue, which closed as not planned, and stopped at a decision
    with no lease and left its worktree. backlog/47 carries a failed note. The next pass removes the
    worktree and the branch."""
    scene.file_issue(47)
    scene.github.closed[47] = "not_planned"
    end_a_backlog_worker(scene, 47, "GATE: decision")
    scene.note("backlog/47", "failed")
    assert passed(capsys) == [
        "the pass: no branch waits",
        'supervisor: backlog/47 is "issue dropped, item open": closed its work item as resolved and settled its '
        "note, because its issue closed",
    ]
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [("resolved",)]
    assert find_launch_note(scene.database, 1, "backlog/47") is None
    assert (scene.checkout.parent / "backlog-47").exists()
    passed(capsys)
    assert not (scene.checkout.parent / "backlog-47").exists()
    assert git(scene.checkout, "branch", "--list", "backlog/47") == ""
    assert supervisor_log() == [("backlog/47", "issue dropped, item open", "done", "INFO")]


def test_a_pass_closes_as_dropped_the_unheld_item_of_a_gone_issue_which_starts_again_once_it_is_back(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """The worker of issue #47 ended without a PR, and GitHub hides the issue and shows it again later.
    backlog/47 carries a failed note."""
    scene.github.unknown.add(47)
    end_a_backlog_worker(scene, 47)
    scene.note("backlog/47", "failed")
    assert passed(capsys) == [
        "the pass: no branch waits",
        'supervisor: backlog/47 is "issue gone, item open": closed its work item as dropped and settled its note, '
        "because GitHub holds no issue of the branch",
    ]
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [("dropped",)]
    assert find_launch_note(scene.database, 1, "backlog/47") is None
    assert supervisor_log() == [("backlog/47", "issue gone, item open", "done", "INFO")]
    assert supervised(capsys) == []
    assert runner_errors() == []
    scene.github.unknown.clear()
    scene.file_issue(47)
    assert passed(capsys) == ["backlog/47: launched worker 00000001 in lease 2"]


def test_a_pass_settles_the_failed_note_of_a_gone_issue_without_an_open_work_item(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub deleted issue #47 after a launch of its worker failed, and the work item closed."""
    scene.github.unknown.add(47)
    scene.add_closed_work_item("backlog/47", "dropped", closed_after_the_note=True)
    scene.note("backlog/47", "failed")
    assert supervised(capsys) == [
        'supervisor: backlog/47 is "failed note, work ended": settled its failed note, because its work ended'
    ]
    assert find_launch_note(scene.database, 1, "backlog/47") is None
    assert runner_errors() == []


def lose_the_pr(scene: Scene, age: timedelta) -> None:
    """GitHub no longer shows PR #90 of `feature/x`, and the only lease of its work item ended `age` ago."""
    idle_feature(scene, age)
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    scene.github.gone_pull_requests.add(90)


def test_a_pass_sends_one_notice_for_the_idle_item_of_a_gone_pr_and_leaves_the_item_open(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub then shows PR #90 again, so the next pass deletes the notice."""
    lose_the_pr(scene, PAST_THE_DEADLINE)
    state = "PR gone, item open"
    assert supervised(capsys) == [f'supervisor: feature/x is "{state}": sent its notice']
    assert supervised(capsys) == []
    assert fake_desktop.banners == [
        f'acme/widget: feature/x is "{state}". GitHub shows no PR #90. When the PR does not come back, close the work '
        "item with yesmerge work close feature/x --outcome resolved."
    ]
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [(None,)]
    assert supervisor_log() == [("feature/x", state, "notice sent", "INFO")]
    assert runner_errors() == []
    scene.github.gone_pull_requests.clear()
    scene.github.add(90, "feature/x", "OPEN", labels=["tier:auto"])
    supervised(capsys)
    assert notice_keys(scene) == []


def test_a_pass_files_the_observation_issue_of_an_overdue_delivery_whose_pr_is_gone(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #91 of fix/a merged 25 hours ago, its work item closed, and GitHub no longer shows the PR."""
    scene.add_closed_work_item("fix/a", "completed", closed_after_the_note=False)
    scene.database.execute("UPDATE work_items SET pr_number = 91 WHERE branch = 'fix/a'")
    scene.github.gone_pull_requests.add(91)
    merged_at = utc_text(datetime.now(UTC) - timedelta(hours=25))
    row = {"work_item_id": 1, "evaluated_head": "abc", "stage": 4, "merged_at": merged_at}
    insert(scene.database, "deliveries", row | {"merge_sha": "fed"})
    filed = supervised(capsys)
    assert len(filed) == 1
    assert filed[0].endswith(": Check the delivery of #91 in production")
    (_, body) = next(iter(scene.github.issues.values()))
    assert "GitHub shows no PR #91, so read in its merge commit what the change does." in body
    assert runner_errors() == []


def test_a_subject_whose_facts_cannot_be_read_is_printed_and_the_step_goes_on(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub answers the read of PR #90 of fix/x with HTTP 502, and the worker of issue #48 ended
    without a PR."""
    scene.lease("fix/x", "worker-x", "runner", ended=True)
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    scene.github.failing_pull_requests.add(90)
    end_a_backlog_worker(scene, 48)
    unread = "fix/x: could not read its facts: `gh pr view 90` exited 1: HTTP 502"
    assert passed(capsys) == [
        "the pass: no branch waits",
        f'supervisor: backlog/48 is "ended without a PR": closed its work item as dropped, because {ENDED}',
        f"supervisor: {unread}",
    ]
    assert runner_errors() == [("acme/widget", f"the supervisor: {unread}", "ERROR")]


def test_subjects_whose_facts_cannot_reach_github_log_one_fixed_line(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    end_a_backlog_worker(scene, 47)
    end_a_backlog_worker(scene, 48)

    def timing_out(repo: str, number: int, timeout: float) -> None:
        raise YesMergeError(f"`gh api repos/{repo}/issues/{number}` did not finish within {timeout} s")

    monkeypatch.setattr("yesmerge.origins.github.issue", timing_out)
    lines = passed(capsys)
    assert [line for line in lines if "could not read its facts" in line] == [
        "supervisor: backlog/47: could not read its facts: `gh api repos/acme/widget/issues/47` did not finish within "
        "30.0 s",
        "supervisor: backlog/48: could not read its facts: `gh api repos/acme/widget/issues/48` did not finish within "
        "30.0 s",
    ]
    assert runner_errors() == [(None, GITHUB_UNREACHABLE, "WARNING")]


def test_a_database_error_on_one_subject_leaves_the_next_subject_and_the_launch_notices(  # noqa: PLR0913
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The read of the work items of backlog/47 fails, the worker of issue #48 ended without a PR,
    and feature/3 carries a capped note."""
    end_a_backlog_worker(scene, 47)
    end_a_backlog_worker(scene, 48)
    scene.note("feature/3", "capped")

    def locked(connection: sqlite3.Connection, project_id: int, branch: str) -> list[WorkItem]:
        if branch == "backlog/47":
            raise sqlite3.OperationalError("database is locked")
        return work_items_of_branch(connection, project_id, branch)

    monkeypatch.setattr(supervisor, "work_items_of_branch", locked)
    assert passed(capsys) == [
        "the pass: no branch waits",
        "supervisor: backlog/47: could not read its facts: database is locked",
        f'supervisor: backlog/48 is "ended without a PR": closed its work item as dropped, because {ENDED}',
    ]
    assert len(fake_desktop.banners) == 1


@pytest.mark.parametrize(
    ("pull_state", "state", "outcome"),
    [("CLOSED", "PR closed, item open", "abandoned"), ("MERGED", "merged, item open", "completed")],
    ids=["closed", "merged"],
)
def test_a_pass_closes_the_unheld_item_of_a_pr_that_closed_or_merged_without_a_delivery(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], pull_state: PullRequestState, state: str, outcome: Outcome
) -> None:
    """PR #90 of fix/x closed without a merge, or merged outside the gate with no delivery. Its work
    item stays open with no lease until the supervisor step."""
    scene.github.add(90, "fix/x", pull_state)
    scene.lease("fix/x", "worker-x", "runner", ended=True)
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    said = f"closed its work item as {outcome}, because its PR {pull_state.lower()}"
    assert passed(capsys) == ["the pass: no branch waits", f'supervisor: fix/x is "{state}": {said}']
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [(outcome,)]
    assert supervisor_log() == [("fix/x", state, "done", "INFO")]


@pytest.mark.parametrize(
    ("body", "said", "closed"),
    [
        ("", "closed acme/widget#47: #90 merged", {47: "completed"}),
        (
            "## After the merge\n\n```\nset-it widget\n```",
            'filed acme/widget#91 for command 1 of the section "After the merge" of #90; '
            "left acme/widget#47 open: it has 1 open sub-issue of 1",
            {},
        ),
    ],
    ids=["no-command", "a-command"],
)
def test_a_pass_ends_the_task_of_a_backlog_pr_that_merged_without_a_delivery(  # noqa: PLR0913 -- pytest gives each fixture and each value of a case by its parameter name
    scene: Scene, capsys: pytest.CaptureFixture[str], body: str, said: str, closed: dict[int, IssueCloseReason]
) -> None:
    """PR #90 of issue #47 merged by the merge button of GitHub. The first pass cannot write to GitHub, so
    the work item stays open for the next pass."""
    scene.file_issue(47)
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.github.add(90, "backlog/47", "MERGED")
    scene.github.bodies[90] = body
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    scene.github.writes_fail = True
    supervised(capsys)
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [(None,)]
    scene.github.writes_fail = False
    assert supervised(capsys) == [
        f'supervisor: backlog/47 is "merged, item open": {said}; closed its work item as completed, '
        "because its PR merged"
    ]
    assert scene.github.closed == closed
    assert scene.github.parents == ({} if closed else {91: 47})
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [("completed",)]
    assert supervised(capsys) == []


@pytest.mark.parametrize(("closer", "parents"), [(90, {91: 47}), (None, {})], ids=["by-the-merge", "by-hand"])
def test_a_pass_opens_the_issue_again_for_a_command_only_when_the_merge_closed_it(  # noqa: PLR0913 -- pytest gives each fixture and each value of a case by its parameter name
    scene: Scene, capsys: pytest.CaptureFixture[str], closer: int | None, parents: dict[int, int]
) -> None:
    """PR #90 merged by the merge button of GitHub, with a command under "After the merge". Issue #47 closed
    at the merge by a line such as `Closes #47`, or the human closed it by hand."""
    scene.file_issue(47)
    scene.github.closed[47] = "completed"
    if closer is not None:
        scene.github.closers[47] = closer
    scene.lease("backlog/47", "worker-47", "runner", ended=True)
    scene.github.add(90, "backlog/47", "MERGED")
    scene.github.bodies[90] = "## After the merge\n\n```\nset-it widget\n```"
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    supervised(capsys)
    assert (47 in scene.github.closed, scene.github.parents) == (closer is None, parents)
    assert HUMAN_ACTION_LABEL in scene.github.labels[91]
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [("completed",)]


def test_a_pass_closes_as_abandoned_an_item_whose_pr_closed_before_any_sweep_recorded_the_pr(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #90 of fix/x opened and closed between two passes, so the work item records no PR. The
    sweep reads the PRs of the branch and records PR #90, so the supervisor step closes the item as
    abandoned, and not as dropped."""
    scene.lease("fix/x", "worker-x", "runner", ended=True)
    scene.github.add(90, "fix/x", "CLOSED")
    said = "closed its work item as abandoned, because its PR closed"
    assert passed(capsys) == ["the pass: no branch waits", f'supervisor: fix/x is "PR closed, item open": {said}']
    assert scene.database.execute("SELECT pr_number, outcome FROM work_items").fetchall() == [(90, "abandoned")]


def test_a_pass_reads_only_the_pr_of_the_open_item_of_a_branch_that_merged_before(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """PR #90 of fix/x merged and closed the branch's first work item. A second work item of fix/x
    opened since in the branch's worktree and has no PR yet, so the step leaves the second item open."""
    scene.github.add(90, "fix/x", "MERGED")
    scene.add_closed_work_item("fix/x", "completed", closed_after_the_note=False)
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "fix/x", "../fix-x")
    scene.work_item("fix/x")
    lines = [match[1] for line in printed(capsys, "--dry-run") if (match := PASS_LINE.match(line))]
    assert [line for line in lines if line.startswith("supervisor: ")] == [
        'supervisor: fix/x is "idle work": nothing to do'
    ]
    assert passed(capsys) == ["the pass: no branch waits"]
    assert scene.database.execute("SELECT outcome FROM work_items ORDER BY id").fetchall() == [("completed",), (None,)]
    assert supervisor_log() == []


#: The line of the pass for the open PR #91, which has no work item.
_SKIPPED_FEATURE = (
    "feature: skipped: has no open work item; `yesmerge work start` creates the work item of a branch, "
    "and the sweep, `yesmerge lease sweep`, creates the work item of each open PR that has none"
)


@pytest.mark.parametrize(
    ("state", "lines"),
    [
        (
            "OPEN",
            [
                _SKIPPED_FEATURE,
                'supervisor: backlog/47 is "blocked issue": closed its work item as dropped, so its issue waits in its line',
            ],
        ),
        (
            "CLOSED",
            [
                "the pass: no branch waits",
                'supervisor: backlog/47 is "ended without a PR": closed its work item as dropped, because the worker '
                "ended without a PR",
            ],
        ),
    ],
    ids=["open", "closed-without-a-merge"],
)
def test_a_pass_closes_the_item_of_an_ended_backlog_worker_as_blocked_only_while_its_after_item_is_open(  # noqa: PLR0913
    scene: Scene,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    state: PullRequestState,
    lines: list[str],
) -> None:
    """Issue #47 names PR #91, which is open or closed without a merge, and its worker ended without a
    PR. The pass reads #91 from the run's open items alone, for the backlog line and the supervisor
    alike. Only an open #91 holds the issue in its line. Once #91 merges, the pass starts the issue
    again."""
    scene.github.add(91, "feature", state)
    scene.file_issue(47, after=(91,))
    end_a_backlog_worker(scene, 47)
    reads: list[int] = []

    def counted(repo: str, number: int, timeout: float) -> NamedItemState:
        reads.append(number)
        return scene.github.named_item_state(repo, number, timeout)

    monkeypatch.setattr(github, "named_item_state", counted)
    assert passed(capsys) == lines
    assert reads == []
    assert scene.database.execute("SELECT outcome FROM work_items").fetchall() == [("dropped",)]
    scene.github.add(91, "feature", "MERGED")
    assert passed(capsys) == ["backlog/47: launched worker 00000001 in lease 2"]


#: How long ago a stalled PR last moved, how long ago idle work's lease ended, and how old a note is.
PAST_THE_DEADLINE = timedelta(hours=25)
BEFORE_THE_DEADLINE = timedelta(hours=23)


def stall_hotfix(scene: Scene, _age: timedelta) -> None:
    """#9 on `hotfix` holds the human's hold, so no pass tries it, and it last moved 4 hours ago."""
    scene.github.add(9, "hotfix", "OPEN", datetime.now(UTC) - timedelta(hours=4), labels=["tier:auto"])
    scene.work_item("hotfix")
    hold_hotfix(scene)


def idle_feature(scene: Scene, age: timedelta) -> None:
    """The work item of `feature/x` has no PR, and its only lease ended `age` ago."""
    git(scene.checkout, "worktree", "add", "--quiet", "-b", "feature/x", "../feature-x")
    scene.lease("feature/x", "worker-x", "runner", ended=True)
    scene.database.execute("UPDATE leases SET ended_at = ?", (utc_text(datetime.now(UTC) - age),))


def throttle_backlog_50(scene: Scene, age: timedelta) -> None:
    """The pass starts issue #49, and issue #50 waits behind it with a throttled note `age` old."""
    for number in (49, 50):
        scene.file_issue(number, "tier:auto")
    scene.note("backlog/50", "throttled")
    scene.database.execute("UPDATE launch_notes SET since = ?", (utc_text(datetime.now(UTC) - age),))


def stick_a_delivery(scene: Scene, _age: timedelta) -> None:
    """PR #91 of `fix/a` merged two hours ago, and its delivery still waits for its probes."""
    scene.github.add(91, "fix/a", "MERGED")
    scene.work_item("fix/a")
    scene.database.execute("UPDATE work_items SET pr_number = 91 WHERE branch = 'fix/a'")
    merged_at = utc_text(datetime.now(UTC) - timedelta(hours=2))
    row = {"work_item_id": 1, "evaluated_head": "abc", "stage": 1, "merged_at": merged_at, "merge_sha": "fed"}
    insert(scene.database, "deliveries", row)


def supervised(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[str]:
    """The lines of the supervisor step in a pass, without the local time."""
    lines = [match[1] for line in printed(capsys, *arguments) if (match := PASS_LINE.match(line))]
    return [line for line in lines if line.startswith("supervisor: ")]


@dataclass(frozen=True)
class Deadline:
    """A scene of a subject in a state with a deadline: the subject's name, its branch, its state, the
    command its notice names, and the level at which the supervisor log holds the notice."""

    make: Callable[[Scene, timedelta], None]
    name: str
    branch: str
    state: State
    command: str
    level: str


@pytest.mark.parametrize(
    "case",
    [
        Deadline(stall_hotfix, "#9", "hotfix", State.STALLED_PR, "yesmerge gate check 9", "WARNING"),
        Deadline(idle_feature, "feature/x", "feature/x", State.IDLE_WORK, "yesmerge board", "INFO"),
        Deadline(
            throttle_backlog_50, "backlog/50", "backlog/50", State.THROTTLED, "yesmerge note show backlog/50", "INFO"
        ),
        Deadline(stick_a_delivery, "fix/a", "fix/a", State.STUCK_DELIVERY, "yesmerge awaiting", "WARNING"),
    ],
    ids=["stalled-pr", "idle-work", "throttled", "stuck-delivery"],
)
def test_a_subject_past_its_state_s_deadline_gets_one_notice_that_names_the_command_that_shows_more(  # noqa: PLR0913
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str], case: Deadline
) -> None:
    case.make(scene, PAST_THE_DEADLINE)
    assert supervised(capsys) == [f'supervisor: {case.name} is "{case.state}": sent its notice']
    assert fake_desktop.banners == [f'acme/widget: {case.branch} is "{case.state}". {case.command} shows more.']
    assert supervised(capsys) == []
    assert len(fake_desktop.banners) == 1
    assert supervisor_log() == [(case.branch, case.state, "notice sent", case.level)]


@pytest.mark.parametrize(
    "make", [idle_feature, throttle_backlog_50, lose_the_pr], ids=["idle-work", "throttled", "gone-pr"]
)
def test_a_subject_before_its_state_s_deadline_gets_no_notice(  # noqa: PLR0913
    scene: Scene,
    fake_desktop: FakeDesktop,
    capsys: pytest.CaptureFixture[str],
    make: Callable[[Scene, timedelta], None],
) -> None:
    make(scene, BEFORE_THE_DEADLINE)
    assert supervised(capsys) == []
    assert (fake_desktop.banners, supervisor_log()) == ([], [])


@pytest.mark.parametrize(
    ("state", "level", "priority"),
    [(State.WEDGED_AT_A_HUMAN_STOP, "WARNING", "4"), (State.UNRECOGNISED, "INFO", "2")],
)
def test_a_wedged_worker_at_a_human_stop_and_an_unrecognised_subject_get_their_notice_at_once(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    scene: Scene,
    fake_desktop: FakeDesktop,
    fake_ntfy: FakeNtfy,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    state: State,
    level: str,
    priority: str,
) -> None:
    """The idle work of `feature/x`, an hour old, reads as `state`, and the notice logs at `level` and
    goes to ntfy at `priority`: a wedged worker needs the human, and an unrecognised state is to watch."""

    def the_state(facts: SubjectFacts) -> State:
        return state

    monkeypatch.setattr(supervisor, "state_of", the_state)
    idle_feature(scene, timedelta(hours=1))
    assert supervised(capsys) == [f'supervisor: feature/x is "{state}": sent its notice']
    assert fake_desktop.banners == [f'acme/widget: feature/x is "{state}". yesmerge board shows more.']
    assert supervisor_log() == [("feature/x", state, "notice sent", level)]
    assert [post.priority for post in fake_ntfy.posts] == [priority]


def notice_keys(scene: Scene) -> list[str]:
    return [row.item_key for row in notice_clocks_of_project(scene.database, 1) if row.notified_at is not None]


def test_a_subject_that_leaves_its_state_loses_the_notice_and_a_return_sends_a_new_one(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    """#9 stalls, moves, and stalls again."""
    stall_hotfix(scene, PAST_THE_DEADLINE)
    passed(capsys)
    assert notice_keys(scene) == ["supervisor:stalled PR:hotfix"]
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    assert supervised(capsys) == []
    assert notice_keys(scene) == []
    scene.github.add(9, "hotfix", "OPEN", datetime.now(UTC) - timedelta(hours=4), labels=["tier:auto"])
    assert supervised(capsys) == ['supervisor: #9 is "stalled PR": sent its notice']
    assert len(fake_desktop.banners) == 2


def test_the_notice_of_a_branch_whose_facts_cannot_be_read_stays(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub cannot give PR #90 of `feature/x`. The notices of `feature/x` and of `gone`, a branch that
    is no subject, went out earlier."""
    idle_feature(scene, PAST_THE_DEADLINE)
    scene.database.execute("UPDATE work_items SET pr_number = 90")
    scene.github.failing_pull_requests.add(90)
    for key in ("supervisor:idle work:feature/x", "supervisor:stalled PR:gone"):
        insert(
            scene.database,
            "notice_clocks",
            {"project_id": 1, "item_key": key, "notified_at": utc_text(datetime.now(UTC))},
        )
    passed(capsys)
    assert notice_keys(scene) == ["supervisor:idle work:feature/x"]


def test_a_deletion_of_the_notices_that_fails_is_printed(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The notice of `gone`, a branch that is no subject, went out earlier, and the database is locked."""

    def locked(*arguments: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(supervisor, "delete_notice_clocks", locked)
    insert(scene.database, "notice_clocks", {"project_id": 1, "item_key": "supervisor:stalled PR:gone"})
    failure = "could not delete the notices of the states that their subjects left: database is locked"
    assert supervised(capsys) == [f"supervisor: {failure}"]
    assert runner_errors() == [("acme/widget", f"the supervisor: {failure}", "ERROR")]


def test_a_supervisor_log_that_cannot_be_written_is_printed_and_logged(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker of issue #48 ended without a PR, and the supervisor log is read-only."""

    def unwritable(*arguments: object) -> None:
        raise PermissionError("logs is read-only")

    monkeypatch.setattr(supervisor, "append_log_line", unwritable)
    end_a_backlog_worker(scene, 48)
    failure = "backlog/48: could not write the supervisor log: logs is read-only"
    assert supervised(capsys)[-1] == f"supervisor: {failure}"
    assert runner_errors() == [("acme/widget", f"the supervisor: {failure}", "ERROR")]


@pytest.mark.parametrize(
    ("updated", "said", "line"),
    [
        (timedelta(hours=4), timedelta(hours=1), '"moving": nothing to do'),
        (timedelta(hours=4), timedelta(hours=4), '"stalled PR": would send its notice'),
        (timedelta(hours=1), timedelta(hours=4), '"moving": nothing to do'),
    ],
    ids=["yes-within-3-hours", "yes-older-than-3-hours", "update-after-an-old-yes"],
)
def test_the_human_s_yes_counts_as_movement_of_an_open_pr_for_3_hours(  # noqa: PLR0913
    scene: Scene, capsys: pytest.CaptureFixture[str], updated: timedelta, said: timedelta, line: str
) -> None:
    """#9 last moved on GitHub `updated` ago, a human's session in a turn holds its lease, and the
    human's yes was said `said` ago. #9 moved at the later of the two times."""
    scene.github.add(9, "hotfix", "OPEN", datetime.now(UTC) - updated, labels=["tier:auto"])
    scene.lease("hotfix", "human-1", "human", ended=False)
    scene.claude.list_session("human-1", "interactive", os.getpid())
    said_at = utc_text(datetime.now(UTC) - said)
    yes = {"work_item_id": 1, "decision": "yes", "said_at": said_at, "words": "yes", "said_in_session": "s"}
    insert(scene.database, "approvals", yes | {"recorded_at": said_at})
    assert supervised(capsys, "--dry-run") == [f"supervisor: #9 is {line}"]


@pytest.mark.parametrize(
    ("approve_every_pr", "line"), [(False, '"moving": nothing to do'), (True, '"stalled PR": would send its notice')]
)
def test_a_yes_on_the_parent_issue_counts_as_movement_only_while_approve_every_pr_is_false(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    scene: Scene, capsys: pytest.CaptureFixture[str], approve_every_pr: bool, line: str
) -> None:
    """#9 of backlog/41 last moved on GitHub 4 hours ago, and the human said yes on the parent issue #40
    an hour ago. While `approve_every_pr` is true, the yes on the issue covers no PR, so #9 stalls."""
    if approve_every_pr:
        with (scene.checkout / "yesmerge.toml").open("a") as config_file:
            config_file.write("\n[tiers]\napprove_every_pr = true\n")
    scene.github.add(9, "backlog/41", "OPEN", datetime.now(UTC) - timedelta(hours=4), labels=["tier:auto"])
    scene.file_issue(41)
    scene.file_issue(40)
    scene.github.parents[41] = 40
    scene.lease("backlog/41", "human-1", "human", ended=False)
    scene.claude.list_session("human-1", "interactive", os.getpid())
    message = HumanWords(said_at=datetime.now(UTC) - timedelta(hours=1), words="yes to 40", said_in_session="s")
    yes = NewIssueDecision(
        message=message,
        project_id=1,
        issue_numbers=(40,),
        decision="yes",
        items=(1,),
        source="command",
        recorded_at=message.said_at,
    )
    add_issue_decisions(scene.database, [yes])
    assert f"supervisor: #9 is {line}" in supervised(capsys, "--dry-run")


def test_a_dry_run_names_a_due_notice_and_sends_nothing(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    stall_hotfix(scene, PAST_THE_DEADLINE)
    assert supervised(capsys, "--dry-run") == ['supervisor: #9 is "stalled PR": would send its notice']
    assert (fake_desktop.banners, notice_keys(scene)) == ([], [])
    passed(capsys)
    assert supervised(capsys, "--dry-run") == ['supervisor: #9 is "stalled PR": nothing to do']


def test_a_notice_that_fails_is_logged_and_the_next_pass_sends_it(
    scene: Scene, fake_desktop: FakeDesktop, capsys: pytest.CaptureFixture[str]
) -> None:
    stall_hotfix(scene, PAST_THE_DEADLINE)
    fake_desktop.fails = True
    assert supervised(capsys) == [
        'supervisor: #9 is "stalled PR": a send of the notice failed, as the notices log says'
    ]
    fake_desktop.fails = False
    assert supervised(capsys) == ['supervisor: #9 is "stalled PR": sent its notice']
    assert supervisor_log() == [
        ("hotfix", "stalled PR", "a send of the notice failed, as the notices log says", "WARNING"),
        ("hotfix", "stalled PR", "notice sent", "WARNING"),
    ]


@pytest.mark.parametrize(
    "rested", [timedelta(hours=2), timedelta(minutes=10)], ids=["an-hour-or-more", "under-an-hour"]
)
def test_a_pass_ends_the_lease_of_an_interactive_session_that_rests_an_hour_on_a_tier_auto_pr(
    scene: Scene, capsys: pytest.CaptureFixture[str], rested: timedelta
) -> None:
    """The interactive session `human-1` holds fix/y of the tier-auto PR #95 and rests since its last
    response, `rested` ago. The session goes on either way."""
    scene.github.add(95, "fix/y", "OPEN", labels=["tier:auto"])
    scene.lease("fix/y", "human-1", "human", ended=False)
    scene.claude.list_session("human-1", "interactive", os.getpid())
    scene.claude.end_the_turn("human-1")
    scene.respond("human-1", "The tests pass.", ago=rested)
    idle = rested >= timedelta(hours=1)
    assert passed(capsys) == [
        "the pass: no branch waits",
        *(
            [
                'supervisor: #95 is "idle interactive holder": ended the lease of its interactive session, which rested '
                "an hour or more, so the next pass starts a worker on the PR"
            ]
            if idle
            else []
        ),
    ]
    end = IDLE_INTERACTIVE_TAKEOVER if idle else None
    assert scene.leases() == [("fix/y", "human-1", "human", end)]
    assert supervisor_log() == ([("fix/y", "idle interactive holder", "done", "INFO")] if idle else [])
    assert scene.claude.stopped == []


def test_the_git_process_of_the_claude_app_keeps_no_session_from_its_rest(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The interactive session `human-1` holds fix/y of the tier-auto PR #95 and waits since two hours at
    `GATE: waiting`. Under it runs only the git process of the Claude app, whose settings name git hooks."""
    scene.github.add(95, "fix/y", "OPEN", labels=["tier:auto"])
    scene.lease("fix/y", "human-1", "human", ended=False)
    scene.claude.list_session("human-1", "interactive", os.getpid())
    scene.claude.end_the_turn("human-1")
    scene.respond("human-1", WAITING_FOR_THE_SUITE, ago=timedelta(hours=2))
    command = "git -c hook.pre-commit.enabled=false fsmonitor--daemon run"
    watch = ProcessRow(pid=os.getpid() + 1, parent_pid=os.getpid(), started_at=datetime.now(UTC), command=command)
    table = [*processes.process_table(30), watch]

    def with_the_watch(timeout: float) -> list[ProcessRow]:
        return table

    monkeypatch.setattr(processes, "process_table", with_the_watch)
    passed(capsys)
    assert scene.leases() == [("fix/y", "human-1", "human", IDLE_INTERACTIVE_TAKEOVER)]
    assert supervisor_log() == [("fix/y", "idle interactive holder", "done", "INFO")]


def test_a_pass_logs_at_warning_the_end_of_an_idle_lease_that_changed_since_the_read(
    scene: Scene, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The interactive session `human-1` rests two hours on the tier-auto PR #95. Its lease ends
    between the pass's read and its write, so the next pass reads the lease again."""
    scene.github.add(95, "fix/y", "OPEN", labels=["tier:auto"])
    scene.lease("fix/y", "human-1", "human", ended=False)
    scene.claude.list_session("human-1", "interactive", os.getpid())
    scene.claude.end_the_turn("human-1")
    scene.respond("human-1", "The tests pass.", ago=timedelta(hours=2))

    def ended(connection: object, lease: Lease, reason: str, at: datetime) -> None:  # noqa: PLR0913
        raise LeaseChangedError(lease)

    monkeypatch.setattr(supervisor, "end_lease", ended)
    passed(capsys)
    [(branch, state, result, level)] = supervisor_log()
    assert (branch, state, level) == ("fix/y", "idle interactive holder", "WARNING")
    assert re.fullmatch(r"lease \d+ changed since this command read it; run the command again", result)


#: The turn-end line with which a session waits in the tests of the row "long wait".
WAITING_FOR_THE_SUITE = "GATE: waiting the full test suite"
#: The minutes that a slow test may add between its transcript and its pass, which reads the clock again.
SLOW_TEST_MINUTES = 1


def long_wait_minutes(branch: str, session: str, banner: str) -> int:
    """The minutes of the wait that the banner of the row "long wait" names."""
    start = f'acme/widget: {branch} is "long wait". Session {session} ended its last turn '
    end = " minutes ago to wait for the full test suite, and wrote nothing since."
    match = re.fullmatch(f"{re.escape(start)}([0-9]+){re.escape(end)}", banner)
    assert match is not None, banner
    return int(match[1])


def counts_the_wait(counted: Sequence[int], waited: timedelta) -> bool:
    """Whether `counted` holds one count of the minutes of `waited`, which a slow test may raise by
    up to `SLOW_TEST_MINUTES`."""
    meant = waited // timedelta(minutes=1)
    return len(counted) == 1 and meant <= counted[0] <= meant + SLOW_TEST_MINUTES


@pytest.mark.parametrize(
    ("waited", "answered", "notified"),
    [
        (timedelta(hours=2), False, True),
        (timedelta(minutes=30), False, False),
        (timedelta(hours=2), True, False),
    ],
    ids=["over-90-minutes", "under-90-minutes", "answered-since"],
)
def test_a_session_that_waits_90_minutes_at_gate_waiting_gets_one_notice(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    scene: Scene,
    fake_desktop: FakeDesktop,
    capsys: pytest.CaptureFixture[str],
    waited: timedelta,
    answered: bool,
    notified: bool,
) -> None:
    """The interactive session `human-1` holds `fix/w`, which has no PR, and ended its last turn
    `waited` ago at `GATE: waiting`. When `answered`, the session wrote a response 10 minutes ago."""
    scene.lease("fix/w", "human-1", "human", ended=False)
    scene.claude.list_session("human-1", "interactive", os.getpid())
    scene.claude.end_the_turn("human-1")
    scene.respond("human-1", f"The suite runs.\n\n{WAITING_FOR_THE_SUITE}", ago=waited)
    if answered:
        later = datetime.now(UTC) - timedelta(minutes=10)
        write_transcript(scene.claude_home, "human-1", [response_line("m-later", "m", later, TokenCounts(), "")])
    lines = ['supervisor: fix/w is "long wait": sent its notice'] if notified else []
    assert supervised(capsys) == lines
    counted = [long_wait_minutes("fix/w", "human-1", banner) for banner in fake_desktop.banners]
    assert counts_the_wait(counted, waited) if notified else counted == []
    assert supervised(capsys) == []
    assert supervisor_log() == ([("fix/w", "long wait", "notice sent", "INFO")] if notified else [])


@pytest.mark.parametrize("draft", [False, True], ids=["open-pr", "draft"])
def test_a_runner_worker_that_waits_90_minutes_on_its_running_job_gets_the_notice_and_no_launch(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    scene: Scene,
    fake_desktop: FakeDesktop,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    draft: bool,
) -> None:
    """The runner's worker `worker-1` holds `fix/z` of the tier-auto PR #96, a draft when `draft`,
    ended its last turn two hours ago at `GATE: waiting`, and a test run still runs under its process.
    The board reads the PR as waiting, and the draft as orphaned. The takeover refuses such a holder,
    so the pass tries no launch of the PR."""
    scene.github.add(96, "fix/z", "OPEN", labels=["tier:auto"])
    if draft:
        scene.github.drafts.add(96)
    scene.lease("fix/z", "worker-1", "runner", ended=False)
    scene.claude.list_session("worker-1", "background", os.getpid())
    scene.claude.end_the_turn("worker-1")
    scene.respond("worker-1", f"The suite runs.\n\n{WAITING_FOR_THE_SUITE}", ago=timedelta(hours=2))
    job = ProcessRow(pid=os.getpid() + 1, parent_pid=os.getpid(), started_at=datetime.now(UTC), command="pytest")
    table = [*processes.process_table(30), job]

    def with_the_job(timeout: float) -> list[ProcessRow]:
        return table

    monkeypatch.setattr(processes, "process_table", with_the_job)
    assert passed(capsys) == ["the pass: no branch waits", 'supervisor: #96 is "long wait": sent its notice']
    counted = [long_wait_minutes("fix/z", "worker-1", banner) for banner in fake_desktop.banners]
    assert counts_the_wait(counted, timedelta(hours=2))
    assert scene.claude.stopped == []
