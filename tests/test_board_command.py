"""`yesmerge board` and `yesmerge inbox`, from the command line to the printed text, over the
project of `widget_board`, whose fakes stand in for GitHub, the Claude CLI and the process table."""

import os
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from itertools import takewhile
from pathlib import Path

import pytest
from board_samples import sub_issue
from conftest import FakeClaude, FakeGithub, MakeRepository, RegisteredCheckout, git, guard_a_write
from sample_rows import insert
from widget_board import (
    add_open_delivery,
    add_other_issue,
    add_widget_pull_requests,
    add_widget_work,
    backlog_issue,
    hold_by_a_live_worker,
    open_lease,
    respond,
    widget_checkout,
    widget_opened,
)

from yesmerge.cli import main, remote_default_branch
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.deliveries import OBSERVATION_SOURCE, production_check_title
from yesmerge.domain.display import local_clock
from yesmerge.domain.leases import NEVER_BOUND, RELEASED, SESSION_END
from yesmerge.domain.tiers import CHALLENGE_REASON_PREFIX, answer_reason_words
from yesmerge.models import YesMergeError
from yesmerge.models.answers import NewHumanAnswer
from yesmerge.models.challenges import NewChallenge, PullRequestSignal
from yesmerge.models.github import CheckRun, DiffComment
from yesmerge.models.reviews import NewReviewFinding, NewReviewRun
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.origins import github
from yesmerge.store.challenges import add_challenge
from yesmerge.store.human_answers import add_answer
from yesmerge.store.reviews import add_review_run
from yesmerge.store.rows import utc_text
from yesmerge.store.tier_changes import add_tier_change
from yesmerge.store.work import end_lease, leases_of, set_pr_number, work_items_of_branch

pytestmark = pytest.mark.usefixtures("claude_home", "own_process_table", "midday_time")


@pytest.fixture
def fake(fake_github: FakeGithub) -> FakeGithub:
    add_widget_pull_requests(fake_github)
    return fake_github


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    return widget_checkout(tmp_path, make_repository)


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout) -> Path:
    return registered_checkout.folder


@pytest.fixture
def database(  # noqa: PLR0913
    registered_checkout: RegisteredCheckout,
    fake: FakeGithub,
    fake_claude: FakeClaude,
    claude_home: Path,
    midday_time: None,
) -> sqlite3.Connection:
    """The widget's work, added after the local zone is set. Its runner's lease of T2 opens at local
    midnight, so the lease is today's and past its bind timeout."""
    add_widget_work(registered_checkout.connection, fake.now, claude_home)
    return registered_checkout.connection


def printed(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[str]:
    capsys.readouterr()
    assert main(list(arguments)) == 0
    return capsys.readouterr().out.splitlines()


def asks(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The lines of the items that `yesmerge inbox` prints first, without their indent."""
    first, *rest = printed(capsys, "inbox")
    if not first.endswith(" wait for you"):
        return []
    return [line.removeprefix("  ") for line in takewhile(lambda line: line.startswith("  "), rest)]


def board_row(capsys: pytest.CaptureFixture[str], label: str) -> str:
    """The line of the printed board whose first word is `label`, `#<n>` of a sub-issue or of a PR."""
    return next(line for line in printed(capsys, "board") if line.split() and line.split()[0] == label)


#: The board's line of PR #2, which waits for PR #9, and the line under it.
PR_2_WAITS = [
    "  #2   PR 2                                               human waiting              #2      since 2 h    blocks=0",
    "       its worker waits for #9 to merge, resumed 1 of 3 times today",
]
#: The board's line of PR #9, which has no tier and no session.
PR_9 = (
    "  #9   PR 9                                               human orphaned             #9      since 1 d    blocks=0"
)


@pytest.mark.usefixtures("database")
def test_without_a_parent_issue_the_board_prints_the_rows_on_no_plan(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert printed(capsys, "board") == ["no plan has an unfinished task", "On no plan:", *PR_2_WAITS, PR_9]


@pytest.mark.usefixtures("database")
def test_a_live_worker_in_a_turn_keeps_its_pr_in_review_since_its_lease_began_and_out_of_the_asks(  # noqa: PLR0913
    fake: FakeGithub, fake_claude: FakeClaude, claude_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The worker answered after its last turn-end line, so it works on a new turn."""
    hold_by_a_live_worker(fake_claude, "session-new", "busy")
    respond(claude_home, "session-new", "The tests run.", fake.now - timedelta(minutes=1))
    assert board_row(capsys, "#2") == (
        "  #2   PR 2                                               human in review            #2      since 12 h   blocks=0"
    )
    assert [line.split("  ")[0] for line in asks(capsys)] == ["#9"]


@pytest.mark.usefixtures("database")
def test_a_live_worker_whose_turn_ended_at_a_turn_end_line_does_not_run_and_its_pr_waits_for_the_yes(  # noqa: PLR0913
    fake: FakeGithub, fake_claude: FakeClaude, claude_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The CLI reads the worker as busy while a background shell that the worker left
    still lives, and the worker answered nothing after its turn-end line."""
    hold_by_a_live_worker(fake_claude, "session-new", "busy")
    asked = fake.now - timedelta(minutes=5)
    respond(claude_home, "session-new", "The brief.\n\nGATE: approval #2", asked)
    assert board_row(capsys, "#2") == (
        "  #2   PR 2                                               human in review            #2      since 5 min  blocks=0"
    )
    lines = asks(capsys)
    assert [line.split("  ")[0] for line in lines] == ["#9", "#2"]
    assert lines[1] == (
        f"#2  tier human  waits for your yes since {local_clock(asked, fake.now)}  Approve the implementation"
    )


def test_the_asks_show_a_decision_with_its_time(  # noqa: PLR0913
    fake: FakeGithub,
    database: sqlite3.Connection,
    claude_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    open_lease(database, "widget/T4", "worker-4", "runner", fake.now - timedelta(hours=1))
    decided = fake.now - timedelta(minutes=5)
    respond(claude_home, "worker-4", "Pick A or B.\n\nGATE: decision", decided)
    assert asks(capsys) == [
        f"#2  tier human  waits for your yes since {local_clock(widget_opened(fake), fake.now)}  Approve the implementation",
        f"#9  tier -  has no tier since {local_clock(widget_opened(fake), fake.now)}  Approve the implementation",
        f"widget/T4  waits for your decision since {local_clock(decided, fake.now)}  Decide",
    ]


def test_the_asks_send_the_human_to_the_session_where_the_human_answered(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The runner's worker of T2 ended its last turn two hours ago. The human answered on PR #2 an
    hour ago in another session."""
    set_pr_number(database, work_items_of_branch(database, 1, "widget/T2")[-1], 2)
    answered = fake.now - timedelta(hours=1)
    words = "Leave the switches out."
    body = f"The human answered with this message:\n\n> {words}"
    add_answer(
        database,
        NewHumanAnswer(
            project_id=1,
            number=2,
            comment_id=1,
            said_at=answered,
            words=words,
            said_in_session="session-answer",
            body=body,
            recorded_at=answered,
        ),
    )
    assert asks(capsys) == [
        f"#9  tier -  has no tier since {local_clock(widget_opened(fake), fake.now)}  Approve the implementation",
        f"#2  tier human  waits in the session where you answered since {local_clock(answered, fake.now)}  "
        "Look — you answered it in another session",
    ]


def test_a_worker_gone_at_a_decision_before_a_pull_request_is_on_the_board_and_in_the_asks(  # noqa: PLR0913
    fake: FakeGithub,
    database: sqlite3.Connection,
    claude_home: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked = fake.now - timedelta(minutes=5)
    for branch, text in (("backlog/40", "Edit it?\n\nGATE: decision"), ("backlog/41", "Blocked.\n\nGATE: done")):
        session = f"worker-{branch.replace('/', '-')}"
        lease = open_lease(database, branch, session, "runner", fake.now - timedelta(hours=1))
        respond(claude_home, session, text, asked)
        end_lease(database, lease, "session-gone", fake.now)
    assert printed(capsys, "board")[-2:] == [
        "  #9   PR 9                                               human orphaned             #9      since 1 d    blocks=0",
        "  —    backlog/40                                         human working              —       since 5 min  blocks=0",
    ]
    assert asks(capsys)[-1] == (f"backlog/40  waits for your decision since {local_clock(asked, fake.now)}  Decide")


def test_the_inbox_prints_the_items_that_ask_the_human_then_what_awaiting_prints(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    hold = {"work_item_id": 1, "decision": "hold", "said_at": utc_text(fake.now), "words": "", "said_in_session": ""}
    insert(database, "approvals", hold | {"recorded_at": utc_text(fake.now)})
    opened = local_clock(widget_opened(fake), fake.now)
    assert printed(capsys, "inbox") == [
        "acme/widget: 2 item(s) wait for you",
        f"  #2  tier human  waits for your yes since {opened}  (on hold)  Approve the implementation",
        f"  #9  tier -  has no tier since {opened}  Approve the implementation",
        "nothing blocks the next merge",
        "no delivery is owed a production check",
    ]
    assert board_row(capsys, "#2") == (
        "  #2   PR 2                                               human held                 #2      since 0 min  blocks=0"
    )


def test_the_inbox_prints_an_approved_pr_not_yet_delivered_after_the_items(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    said = utc_text(fake.now - timedelta(hours=2))
    yes = {"work_item_id": 1, "decision": "yes", "said_at": said, "words": "yes", "said_in_session": "human"}
    insert(database, "approvals", yes | {"recorded_at": said})
    assert printed(capsys, "inbox")[:4] == [
        "acme/widget: 1 item(s) wait for you",
        f"  #9  tier -  has no tier since {local_clock(widget_opened(fake), fake.now)}  Approve the implementation",
        "acme/widget: 1 PR(s) approved and not yet delivered — the agent's, not yours",
        "  #2     human    2 h  PR 2",
    ]


def test_the_inbox_says_when_nothing_waits_for_the_human(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.pull_requests.clear()
    assert printed(capsys, "inbox")[0] == "acme/widget: nothing waits for you"


def test_the_inbox_ends_with_the_guard_confirmations_and_the_list_of_keeps_of_24_hours(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    row = {"code": "ACDE", "project_id": 1, "session_id": "worker-4", "rules": "merge-route", "fingerprint": "f"}
    row |= {"excerpt": "gh pr merge 2", "warned_at": utc_text(fake.now), "reason": "the human said so"}
    insert(database, "guard_confirmations", row | {"confirmed_at": utc_text(fake.now)})
    keep = {"project_id": 1, "kind": "file", "signal": "issue-count", "path": "src/a.py", "model": "claude-opus-5-5"}
    keep |= {"answer": "keep", "report": "keep it", "started_at": utc_text(fake.now), "ended_at": utc_text(fake.now)}
    keep |= {"recorded_at": utc_text(fake.now)}
    insert(database, "challenges", keep)
    assert printed(capsys, "inbox")[-2:] == [
        "1 guard confirmation in the last 24 hours: `yesmerge confirmations` lists them",
        "1 new answer on the list of keeps in the last 24 hours: `yesmerge challenge list` lists them",
    ]


@pytest.mark.usefixtures("database")
def test_a_second_board_within_the_maximum_age_reads_nothing_from_github(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    first = printed(capsys, "board")
    reads = len(fake.calls)
    assert printed(capsys, "board") == first
    assert fake.calls[reads:] == []


def recorded_reads(monkeypatch: pytest.MonkeyPatch, *names: str) -> list[tuple[str, object, str]]:
    """The name, the second argument and the thread of each later call of the functions `names` of
    `github`."""
    reads: list[tuple[str, object, str]] = []
    for name in names:
        read = getattr(github, name)

        def recorded(*arguments: object, name: str = name, read: Callable[..., object] = read) -> object:
            reads.append((name, arguments[1], threading.current_thread().name))
            return read(*arguments)

        monkeypatch.setattr(github, name, recorded)
    return reads


@pytest.mark.usefixtures("database")
def test_the_board_reads_the_facts_of_each_open_pr_once_from_the_threads_of_the_refresh(
    fake: FakeGithub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The gate of each PR then finds the copies young. PR #40 on `backlog/40` also has its
    issue read ahead. `compare` reads the default branch against each PR's own head."""
    fake.add(40, "backlog/40", "OPEN", widget_opened(fake))
    fake.heads = {2: "2" * 40, 9: "9" * 40, 40: "4" * 40}
    reads = recorded_reads(monkeypatch, "mergeability", "files", "diff", "review_threads", "issue", "compare")
    printed(capsys, "board")
    pull_request_reads = [(name, number) for name, number, _ in reads if name not in {"issue", "compare"}]
    kinds = ("diff", "files", "mergeability", "review_threads")
    assert sorted(pull_request_reads) == sorted((name, number) for name in kinds for number in (2, 9, 40))
    assert len([name for name, _, _ in reads if name == "compare"]) == len(fake.heads)
    assert [name for name, number, _ in reads if name == "issue" and number == 40] == ["issue"]
    assert all(thread.startswith("github") for name, number, thread in reads if name != "issue" or number == 40)


def second_review_of_pr_9(connection: sqlite3.Connection, score: int) -> None:
    """A work item of PR #9 whose stage E ran round 1 and round 2, with one accepted finding of `score`
    in round 2. A score of 8 is serious, a score of 1 is not."""
    started = utc_text(datetime.now(UTC) - timedelta(hours=3))
    insert(connection, "work_items", {"project_id": 1, "branch": "fix/typo", "pr_number": 9, "started_at": started})
    [item] = work_items_of_branch(connection, 1, "fix/typo")
    for review_number in (1, 2):
        run = NewReviewRun(
            work_item_id=item.id,
            head_sha=str(review_number) * 40,
            review_number=review_number,
            vendor="codex",
            model="gpt-5.6-sol",
            implementer_model="claude-opus-5-5",
            role="scheduled",
            status="ok",
            independence="clean",
            independence_note=None,
            started_at=datetime.now(UTC) - timedelta(hours=3 - review_number),
            duration_s=None,
            recorded_at=datetime.now(UTC),
            reviewer_session_id=None,
        )
        finding = NewReviewFinding(
            artifact="code",
            dedup_key=f"9-code-{review_number:02d}",
            comment_url=f"https://github.com/acme/widget/pull/9#discussion_r{review_number}",
            severity_claimed="must-fix",
            gate_failed="none",
            score=score,
            fix_disposition="as-proposed",
            note=None,
        )
        add_review_run(connection, run, [finding])


@pytest.mark.parametrize(("score", "read_ahead"), [(8, [9]), (1, [])])
def test_the_board_reads_the_diff_comments_ahead_only_for_a_pr_with_a_serious_finding_of_round_2(  # noqa: PLR0913 -- three fixtures and the two values of a case
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    score: int,
    read_ahead: list[int],
) -> None:
    """The comments on the diff of PR #9 are none, so the direction check refuses the finding's place,
    and the board still prints."""
    second_review_of_pr_9(database, score)

    def no_comments(_repo: str, _number: int, _timeout: float) -> list[DiffComment]:
        return []

    monkeypatch.setattr(github, "diff_comments", no_comments)
    reads = recorded_reads(monkeypatch, "diff_comments")
    printed(capsys, "board")
    assert [number for _, number, thread in reads if thread.startswith("github")] == read_ahead


@pytest.mark.usefixtures("database")
def test_a_default_branch_that_git_cannot_name_asks_no_comparison_ahead_and_the_board_still_prints(
    fake: FakeGithub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refused(*_arguments: object) -> str:
        raise YesMergeError("git cannot name the default branch of origin")

    monkeypatch.setattr(remote_default_branch, "default_branch", refused)
    reads = recorded_reads(monkeypatch, "compare")
    printed(capsys, "board")
    assert reads == []
    assert fake.compared == []


def test_the_board_reads_the_delivered_pr_and_the_branches_of_the_backlog_line_from_the_threads_of_the_refresh(
    fake: FakeGithub, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #5 on `backlog/51` merged, and its delivery waits after the merge. Issue #43 is the one issue of
    the backlog line."""
    fake.put_issue(backlog_issue(43, ("tier:auto",), 1))
    fake.add(5, "backlog/51", "MERGED", widget_opened(fake))
    add_open_delivery(database, "backlog/51", 5, fake.now - timedelta(minutes=12))
    reads = recorded_reads(monkeypatch, "pull_request", "branches")
    assert main(["board"]) == 0
    assert ("pull_request", 5) in [(name, number) for name, number, _ in reads]
    line_reads = [thread for name, names, thread in reads if name == "branches" and names == ["backlog/43"]]
    assert line_reads != []
    assert all(thread.startswith("github") for thread in line_reads)
    assert all(thread.startswith("github") for name, number, thread in reads if (name, number) == ("pull_request", 5))


@pytest.mark.usefixtures("database")
def test_the_board_reads_the_issues_above_a_plan_and_their_sub_issues_from_the_threads_of_the_refresh(
    fake: FakeGithub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue 60 holds issue 50, the parent of the plan of `add_parent_plan`, and issue 70 holds issue 60.
    The board reads each level of the issues above the backlog in parallel, so no read of an issue above
    the backlog and no read of a list of sub-issues comes from the main thread."""
    add_parent_plan(fake)
    fake.parents[50] = 60
    fake.parents[60] = 70
    add_other_issue(fake, 60, "The goal")
    add_other_issue(fake, 70, "The mission")
    reads = recorded_reads(monkeypatch, "issue", "sub_issues")
    assert printed(capsys, "board", "70")[0] == "#70 The mission:"
    assert {(name, number) for name, number, _ in reads} >= {("issue", 60), ("issue", 70), ("sub_issues", 70)}
    assert all(thread.startswith("github") for _, number, thread in reads if number in {60, 70})


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize(("ci_jobs", "heads_read"), [('["tests"]', ["2" * 40, "9" * 40]), ("[]", [])])
def test_the_board_reads_the_check_runs_of_each_open_pr_ahead_only_when_the_project_names_a_ci_job(  # noqa: PLR0913 -- three fixtures and the two values of a case
    fake: FakeGithub, checkout: Path, monkeypatch: pytest.MonkeyPatch, ci_jobs: str, heads_read: list[str]
) -> None:
    """The gate of each PR then finds the copy young, so no read comes from the main thread."""
    checks = f'[checks]\nprecommit = "true"\ntests = "true"\ncoverage = "true"\nci_jobs = {ci_jobs}\n'
    config = checkout / "yesmerge.toml"
    config.write_text(f"{config.read_text()}\n{checks}")
    fake.heads = {2: "2" * 40, 9: "9" * 40}
    reads: list[tuple[str, str]] = []

    def check_runs(_repo: str, commit: str, _timeout: float) -> list[CheckRun]:
        reads.append((commit, threading.current_thread().name))
        return []

    monkeypatch.setattr(github, "check_runs", check_runs)
    assert main(["board"]) == 0
    assert sorted(commit for commit, _ in reads) == heads_read
    assert all(thread.startswith("github") for _, thread in reads)


@pytest.mark.usefixtures("database")
def test_a_plan_name_that_is_no_issue_number_and_the_dropped_needs_you_are_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["board", "widget"]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: widget is no issue number; name a plan by its parent issue, such as #740\n"
    )
    with pytest.raises(SystemExit):
        main(["board", "--needs-you"])


@pytest.mark.usefixtures("database")
def test_a_pr_that_github_cannot_give_still_reads_by_its_other_facts(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.failing_pull_requests.add(2)
    assert (board_row(capsys, "#2"), board_row(capsys, "#9")) == (PR_2_WAITS[0], PR_9)


def test_the_board_reads_a_resumed_session_whose_write_opened_a_lease_as_the_holder_of_its_pr(  # noqa: PLR0913
    checkout: Path,
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The runner's worker of T2 ended with its session, and the human resumed the session, which is
    in a turn. Before its first write the tier-human PR #2 waits for the human's yes. The write opens
    the session's lease, and the board then reads the session as the PR's holder."""
    worker = next(lease for lease in leases_of(database, 1) if lease.session_id == "session-new")
    end_lease(database, worker, SESSION_END, datetime.now(UTC))
    worktree = checkout.parent / "widget-worktrees" / "T2"
    git(checkout, "worktree", "add", "--quiet", "-b", "widget/T2", str(worktree))
    fake_claude.list_session("session-new", "interactive", os.getpid())
    assert [line.split("  ")[0] for line in asks(capsys)] == ["#2", "#9"]
    assert guard_a_write(monkeypatch, "session-new", worktree) == 0
    assert " human in review " in board_row(capsys, "#2")
    assert [line.split("  ")[0] for line in asks(capsys)] == ["#9"]


@pytest.mark.parametrize(("lives", "asked"), [(True, ["#9"]), (False, ["#2", "#9"])])
def test_a_session_that_gave_its_lease_back_keeps_its_pr_out_of_the_asks_while_it_lives(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    capsys: pytest.CaptureFixture[str],
    lives: bool,
    asked: list[str],
) -> None:
    """The session of T2 last ended at `GATE: waiting`, and gave its lease back to work on another branch.
    The runner can still resume the branch, so the row reads as waiting in both cases."""
    lease = next(lease for lease in leases_of(database, 1) if lease.session_id == "session-new")
    end_lease(database, lease, RELEASED, datetime.now(UTC))
    fake_claude.list_session("session-new", "interactive", os.getpid() if lives else None)
    assert [line.split("  ")[0] for line in asks(capsys)] == asked
    assert " human waiting " in board_row(capsys, "#2")


@pytest.mark.parametrize(
    ("jobs", "asked"),
    [
        (["the tests of #7", "the tests of #22"], ["#2", "#9"]),
        (["review round 2 of #2"], ["#9"]),
        (["review round 2 of #2", "the tests of #7"], ["#9"]),
    ],
)
def test_a_yes_that_the_session_asked_for_stays_asked_until_the_session_works_on_the_pr_again(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    fake: FakeGithub,
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    claude_home: Path,
    capsys: pytest.CaptureFixture[str],
    jobs: list[str],
    asked: list[str],
) -> None:
    """The session of T2 asked for the yes on PR #2 and gave its lease back. It then waited on a job of its
    other PR, or first on a job of PR #2 after the human asked for changes."""
    lines = ["GATE: approval #2", *(f"GATE: waiting for {job}" for job in jobs)]
    for minutes, line in enumerate(lines):
        respond(claude_home, "session-new", line, fake.now - timedelta(minutes=30 - minutes))
    end_lease(database, leases_of(database, 1)[-1], RELEASED, datetime.now(UTC))
    fake_claude.list_session("session-new", "interactive", os.getpid())
    assert [line.split("  ")[0] for line in asks(capsys)] == asked


def test_a_failed_launch_after_a_lease_was_given_back_leaves_its_pr_among_the_asks(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    fake: FakeGithub,
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The live session of T2 gave its lease back for the runner, whose launch then failed before the
    worker had a transcript. So the session no longer works on PR #2."""
    end_lease(database, leases_of(database, 1)[-1], RELEASED, datetime.now(UTC))
    launch = open_lease(database, "widget/T2", "session-failed", "runner", fake.now)
    end_lease(database, launch, NEVER_BOUND, datetime.now(UTC))
    fake_claude.list_session("session-new", "interactive", os.getpid())
    assert [line.split("  ")[0] for line in asks(capsys)] == ["#2", "#9"]


def add_parent_plan(fake: FakeGithub) -> None:
    """Parent #50 with three sub-issues: #51 closed as completed after its PR #5 merged, #52 after #51 with
    its PR #6 open, and #53 after #52."""

    three_days_ago = fake.now - timedelta(days=3)
    for issue in (
        sub_issue(51, closing="closed as completed", opened=widget_opened(fake), closed=three_days_ago),
        sub_issue(52, 51, opened=widget_opened(fake)),
        sub_issue(53, 52, opened=widget_opened(fake)),
    ):
        fake.put_issue(issue)
    add_other_issue(fake, 50, "The parent plan")
    fake.add(5, "backlog/51", "MERGED", widget_opened(fake))
    fake.closed_at[5] = three_days_ago
    fake.add(6, "backlog/52", "OPEN", widget_opened(fake))


@pytest.mark.usefixtures("database")
def test_the_board_prints_a_parent_issues_plan_and_takes_its_number(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    add_parent_plan(fake)
    section = [
        "#50 The parent plan:",
        "  #51  Issue 51                                           human done                 #5      since 3 d    blocks=0",
        "  #52  Issue 52                                           human orphaned             #6      since 1 d    blocks=1",
        "  #53  Issue 53                                           human blocked              —       since 1 d    blocks=0",
        "critical path: #52 -> #53",
        "bottleneck: #52 blocks the most (1) and no task is ready to merge except for the human's yes",
    ]
    whole = printed(capsys, "board")
    assert whole[whole.index("#50 The parent plan:") :] == [*section, "On no plan:", *PR_2_WAITS, PR_9]
    assert printed(capsys, "board", "50") == section
    assert printed(capsys, "board", "#50") == section
    assert main(["board", "#51"]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: issue #51 is no open issue with a sub-issue, and holds no open backlog issue at any level\n"
    )
    opened = local_clock(widget_opened(fake), fake.now)
    assert asks(capsys)[:2] == [
        f"#6  tier -  has no tier since {opened}  blocks=1  Approve the implementation",
        f"#2  tier human  waits for your yes since {opened}  Approve the implementation",
    ]


def test_the_board_prints_what_each_open_delivery_waits_for(
    fake: FakeGithub, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    """The merge closed issue #51, and the supervisor step filed the production check of its PR #5 while
    the command still waits. Stage G filed the production check of PR #7 after the command of #7 ran, and
    stands before the issues #94 and #97 of the supervisor step. PR #8 is gone from GitHub."""
    add_parent_plan(fake)
    merged_at = fake.now - timedelta(minutes=12)
    for pr, branch in ((5, "backlog/51"), (7, "fix/label"), (8, "fix/gone")):
        fake.add(pr, branch, "MERGED", widget_opened(fake))
        fake.bodies[pr] = "## After the merge\n\nSet the repository for the reports:\n\n```bash\nset-it\n```\n"
        add_open_delivery(database, branch, pr, merged_at)
    fake.gone_pull_requests.add(8)
    not_before = datetime(2027, 1, 3, 7, 50).astimezone()
    for number, pr, source in (
        (94, 7, OBSERVATION_SOURCE),
        (95, 5, OBSERVATION_SOURCE),
        (96, 7, "stage G of #7"),
        (97, 7, OBSERVATION_SOURCE),
    ):
        fake.put_issue(
            sub_issue(number).model_copy(
                update={
                    "title": production_check_title(pr),
                    "body": item_body(ItemText(why="why", where="where", source=source, not_before=not_before)),
                    "parent": None,
                }
            )
        )
    whole = printed(capsys, "board")
    start = whole.index("#50 The parent plan:") + 1
    assert whole[start : start + 2] == [
        "  #51  Issue 51                                           human merged · your step   #5      since 12 min blocks=0",
        "       #5 is merged, run 1 command to finish: set the repository for the reports",
    ]
    assert whole[whole.index(PR_9) + 1 :] == [
        "  #7   PR 7                                               human merged · checking    #7      since 12 min blocks=0",
        "       #7 is live, only the production check #96 is left, not before 2027-01-03 07:50",
        "  #8   fix/gone                                           human merged · checking    #8      since 12 min blocks=0",
        "       #8 is live, only the production check is left",
    ]


@pytest.mark.usefixtures("database")
def test_the_board_prints_the_plan_of_the_parent_of_a_parent_issue(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue 60 holds issue 50, the parent of the plan of `add_parent_plan`."""
    add_parent_plan(fake)
    fake.parents[50] = 60
    add_other_issue(fake, 60, "The goal")
    assert printed(capsys, "board", "60") == [
        "#60 The goal:",
        "  #50  The parent plan                                    human blocked              —       since 1 d    blocks=0",
        "       1 of 3 sub-issues done",
        "critical path: #52 -> #53",
        "bottleneck: #50 blocks the most (0) and no task is ready to merge except for the human's yes",
    ]


@pytest.mark.usefixtures("database")
def test_the_board_shows_the_second_pr_of_a_sub_issue_branch_after_the_first_merged(
    fake: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    add_parent_plan(fake)
    fake.add(6, "backlog/52", "MERGED", widget_opened(fake))
    fake.add(7, "backlog/52", "OPEN", widget_opened(fake))
    assert printed(capsys, "board", "50")[2] == (
        "  #52  Issue 52                                           human orphaned             #7      since 1 d    blocks=1"
    )


@pytest.mark.parametrize(
    ("signal", "ask"),
    [("protected-change", "Approve the implementation"), ("complexity", "Decide a demoted PR")],
    ids=["protected-change", "complexity"],
)
def test_a_tier_that_a_challenger_raised_asks_by_the_signal_of_the_answer(  # noqa: PLR0913
    signal: PullRequestSignal,
    ask: str,
    fake: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """PR #2 took tier auto at intake, and a challenger's `change` moved it to tier human."""
    [work_item_id] = database.execute("SELECT id FROM work_items WHERE branch = 'widget/T2'").fetchone()
    database.execute("UPDATE tier_changes SET tier = 'auto' WHERE work_item_id = ?", (work_item_id,))
    answer = add_challenge(
        database,
        NewChallenge(
            project_id=1,
            kind="pr",
            work_item_id=work_item_id,
            signal=signal,
            path=None,
            issue=None,
            model="claude-opus-5-5",
            session_id=None,
            answer="change",
            cause=None,
            outside_path=None,
            report="ANSWER: change",
            started_at=fake.now - timedelta(minutes=10),
            ended_at=fake.now - timedelta(minutes=5),
        ),
    )
    reason = CHALLENGE_REASON_PREFIX + answer_reason_words(signal, "change", answer.id)
    cause = "list-item" if signal == "protected-change" else "challenge"
    add_tier_change(
        database, NewTierChange(work_item_id=work_item_id, tier="human", cause=cause, reason=reason, at=fake.now)
    )
    [line] = [line for line in asks(capsys) if line.startswith("#2 ")]
    assert line.endswith(f"  {ask}")
