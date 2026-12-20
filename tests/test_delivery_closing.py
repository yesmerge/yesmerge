"""`yesmerge complete`, `resolve` and `awaiting`, from the command line to the rows they
write and the worktrees they remove, in the local time zone Asia/Jerusalem. The registered
repository `acme/widget` holds the work items of PR #701, #702 and #703, each on the branch
`feature-<pr>` with its own worktree. A session holds the lease of #701. The `[deliver]` steps take
7 minutes, and the `[teardown]` step writes the folder it runs in to `teardown.log` beside the
checkout, and fails while `fail-teardown` exists there."""

import os
import shutil
import sqlite3
import sys
from collections.abc import Callable, Collection, Generator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path

import pytest
from conftest import (
    FakeGithub,
    MakeRepository,
    RegisteredCheckout,
    add_a_plan_of_two_tasks,
    change_settings,
    exited_pid,
    git,
)
from programs import PYTHON_PROGRAM, SLEEPER, detached_process
from sample_rows import insert

from yesmerge.cli import blocking, delivery_closing, main
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL
from yesmerge.domain.display import LOCAL_TIME_FORMAT
from yesmerge.models import ProcessRow
from yesmerge.models.github import BACKLOG_LABEL
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import processes
from yesmerge.store.rows import utc_text
from yesmerge.store.work import add_work_item, set_pr_number

pytestmark = pytest.mark.usefixtures("claude_home", "jerusalem_time", "clock_at_now", "merged_pull_requests")

NOW = datetime.now(UTC)
PRS = (701, 702, 703)
GREEN = '{"measured_at": null, "probes": [{"name": "site", "passed": true, "detail": "200"}]}'
RED = (
    '{"measured_at": null, "probes": [{"name": "site", "passed": true, "detail": "200"}, '
    '{"name": "services", "passed": false, "detail": "web did not restart"}]}'
)
MIGRATION = "db/migrations/0002_widget.py"
LIVE_OWNER = ProcessRow(pid=4242, parent_pid=1, started_at=NOW, command="yesmerge deliver 701")
#: The teardown step. It writes its folder with Python, because the `pwd` of Git Bash on Windows
#: names `C:\Users` as `/c/Users`.
TEARDOWN = (
    f"{Path(sys.executable).as_posix()} -c 'import os; print(os.getcwd())' >> ROOT/teardown.log"
    " && test ! -f ROOT/fail-teardown"
)
YESMERGE_TOML = f"""
[deliver]
deploy = {{ run = "true", timeout = "2m" }}
verify = {{ run = "true", timeout = "5m" }}

[teardown]
steps = [{{ name = "database", run = "{TEARDOWN}", timeout = "1m" }}]
"""


#: A delivery row as a test case gives it: its stage and the columns it sets.
Row = tuple[int, dict[str, object]]


@dataclass(frozen=True)
class Site:
    """The folder beside the checkout, where the teardown writes, and the primary checkout."""

    root: Path
    checkout: Path

    def worktree(self, pr: int) -> Path:
        return self.root / "worktrees" / f"feature-{pr}"

    def teardowns(self) -> list[str]:
        log = self.root / "teardown.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def branches(self) -> list[str]:
        return git(self.checkout, "branch", "--format=%(refname:short)").splitlines()


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A repository without `origin`, with a worktree of the branch of each PR."""
    root = tmp_path.resolve()
    checkout = make_repository(root / "widget", None)
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML.replace("ROOT", root.as_posix()))
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "the widget")
    for pr in PRS:
        git(checkout, "worktree", "add", "--quiet", "-b", f"feature-{pr}", str(root / "worktrees" / f"feature-{pr}"))
    return checkout


@pytest.fixture
def site(registered_checkout: RegisteredCheckout) -> Site:
    return Site(registered_checkout.folder.parent, registered_checkout.folder)


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    connection = registered_checkout.connection
    for pr in PRS:
        new = NewWorkItem(project_id=1, branch=f"feature-{pr}", intake=Intake(tier="auto", criterion="c"), at=NOW)
        item = add_work_item(connection, new)
        assert item is not None
        set_pr_number(connection, item, pr)
    lease = {"work_item_id": 1, "session_id": "session-1", "acquired_by": "human", "started_at": utc_text(NOW)}
    insert(connection, "leases", lease)
    return connection


@pytest.fixture
def merged_pull_requests(fake_github: FakeGithub) -> None:
    """GitHub holds #701 to #704 as merged, with a body without a section "After the merge"."""
    for pr in (*PRS, 704):
        fake_github.add(pr, f"feature-{pr}", "MERGED")


@pytest.fixture
def live_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process table that holds `LIVE_OWNER`."""

    def table(timeout: float) -> list[ProcessRow]:
        return [LIVE_OWNER]

    monkeypatch.setattr(processes, "process_table", table)


class _ClockAtNow(datetime):
    """A `datetime` whose `now` returns `NOW`, however long the run has taken since the import."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> _ClockAtNow:
        return cls.fromtimestamp(NOW.timestamp(), tz)


@pytest.fixture
def clock_at_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """`yesmerge awaiting` reads `NOW` as the time, so a delivery the test merged minutes before `NOW`
    does not turn stuck on a long run of the suite."""
    monkeypatch.setattr(blocking, "datetime", _ClockAtNow)


def delivery(database: sqlite3.Connection, pr: int, stage: int, merged_ago: timedelta, **columns: object) -> None:  # noqa: PLR0913
    """An open delivery of the PR at the step, merged `merged_ago` before now unless it stands at
    step 0, whose owner has exited."""
    merged = {} if stage == 0 else {"merge_sha": "b" * 40, "merged_at": utc_text(NOW - merged_ago)}
    row = {
        "work_item_id": PRS.index(pr) + 1,
        "evaluated_head": "a" * 40,
        "stage": stage,
        "migration_files": "[]",
        "owner_pid": exited_pid(),
        "owner_started_at": utc_text(NOW),
    }
    insert(database, "deliveries", row | merged | columns)


def run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, list[str], str]:
    capsys.readouterr()
    code = main(list(arguments))
    printed = capsys.readouterr()
    return code, printed.out.splitlines(), printed.err


def closed(database: sqlite3.Connection, pr: int) -> tuple[str | None, str | None]:
    """The note of the PR's newest delivery when it closed, else None, and the outcome of its work item."""
    note, closed_at = database.execute(
        "SELECT note, closed_at FROM deliveries WHERE work_item_id = ? ORDER BY id DESC", (PRS.index(pr) + 1,)
    ).fetchone()
    (outcome,) = database.execute("SELECT outcome FROM work_items WHERE pr_number = ?", (pr,)).fetchone()
    return (note if closed_at else None), outcome


def local(ago: timedelta) -> str:
    """The local time of the moment `ago` before now, in the zone of `jerusalem_time`, which on Windows
    has no winter time."""
    return (NOW - ago).astimezone().strftime(LOCAL_TIME_FORMAT)


def removed(site: Site, pr: int) -> list[str]:
    """The lines of a cleanup that removes the PR's worktree and branch."""
    worktree = site.worktree(pr)
    return [
        f"cleanup: ran the teardown step database in {worktree}",
        f"cleanup: removed the worktree {worktree}",
        f"cleanup: deleted the branch feature-{pr}",
    ]


def test_complete_closes_a_green_delivery_and_its_work_item_then_removes_the_worktree_and_the_branch(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    delivery(database, 701, 4, timedelta(minutes=30), verification=GREEN)
    code, out, err = run(capsys, "complete", "701", "--observed", "the widget page shows the new count")
    assert (code, err) == (0, "")
    assert out == [
        "closed the delivery of #701: the widget page shows the new count",
        "ended lease 1 of feature-701: complete",
        "closed the work item of feature-701 as completed",
        *removed(site, 701),
    ]
    assert closed(database, 701) == ("the widget page shows the new count", "completed")
    assert site.teardowns() == [str(site.worktree(701))]
    assert not site.worktree(701).exists()
    assert "feature-701" not in site.branches()


@pytest.mark.parametrize(
    "command",
    [["complete", "701", "--observed", "the page answers"], ["resolve", "701", "--reason", "the verify step is gone"]],
    ids=["complete", "resolve"],
)
def test_complete_and_resolve_refuse_outside_the_primary_checkout_and_close_nothing(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
) -> None:
    delivery(database, 701, 4, timedelta(minutes=30), verification=GREEN)
    monkeypatch.chdir(site.worktree(701))
    code, _, err = run(capsys, *command)
    assert (code, err) == (1, f"yesmerge: yesmerge {command[0]} runs only in the primary checkout {site.checkout}\n")
    assert closed(database, 701) == (None, None)
    assert site.worktree(701).exists()


def deliver_the_last_sub_issue(site: Site, database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    """PR #704 on `backlog/5` delivered issue 5, the last open sub-issue of issue 4. Issue 6, the other
    sub-issue, was dropped."""
    git(site.checkout, "worktree", "add", "--quiet", "-b", "backlog/5", str(site.root / "worktrees" / "backlog-5"))
    new = NewWorkItem(project_id=1, branch="backlog/5", intake=Intake(tier="auto", criterion="c"), at=NOW)
    item = add_work_item(database, new)
    assert item is not None
    set_pr_number(database, item, 704)
    merged = {"merge_sha": "b" * 40, "merged_at": utc_text(NOW - timedelta(minutes=30)), "verification": GREEN}
    row = {"work_item_id": item.id, "evaluated_head": "a" * 40, "stage": 4, "migration_files": "[]"}
    insert(database, "deliveries", row | merged)
    add_a_plan_of_two_tasks(fake_github)
    fake_github.closed |= {5: "completed", 6: "not_planned"}


@pytest.mark.parametrize(
    "command",
    [
        ["complete", "704", "--observed", "the plan's last task works"],
        ["resolve", "704", "--reason", "the verify step is gone"],
    ],
    ids=["complete", "resolve"],
)
def test_the_close_of_the_delivery_of_the_last_open_sub_issue_closes_its_parent(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    fake_github: FakeGithub,
    command: list[str],
) -> None:
    deliver_the_last_sub_issue(site, database, fake_github)
    code, out, err = run(capsys, *command)
    assert (code, err) == (0, "")
    assert "closed acme/widget#4: every sub-issue closed" in out
    assert fake_github.comments == [(4, "Closed: every sub-issue of this issue closed.\n\nDone: #5.\n\nDropped: #6.")]
    assert fake_github.closed[4] == "completed"


def test_a_failed_read_of_the_parent_prints_a_note_and_the_delivery_still_closes(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    deliver_the_last_sub_issue(site, database, fake_github)
    fake_github.unknown.add(5)
    code, _, err = run(capsys, "complete", "704", "--observed", "the plan's last task works")
    assert code == 0
    assert err.startswith("could not close the finished parent of acme/widget#5: ")
    query = "SELECT note, outcome FROM deliveries JOIN work_items ON work_items.id = work_item_id WHERE pr_number = 704"
    assert database.execute(query).fetchone() == ("the plan's last task works", "completed")
    assert 4 not in fake_github.closed


def deliver_issue_5(site: Site, database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    """PR #704 on `backlog/5` merged, its probes passed, and issue 5 is open."""
    deliver_the_last_sub_issue(site, database, fake_github)
    del fake_github.closed[5]


def stand_below_step_4(database: sqlite3.Connection) -> None:
    """The delivery of #704 stands at step 3 with a red probe."""
    database.execute("UPDATE deliveries SET stage = 3, verification = ?", (RED,))


def delivery_of_704(database: sqlite3.Connection) -> tuple[str | None, str | None]:
    """The note of the delivery of #704 and the outcome of its work item, each None while it is open."""
    query = "SELECT note, outcome FROM deliveries JOIN work_items ON work_items.id = work_item_id WHERE pr_number = 704"
    return database.execute(query).fetchone()


@pytest.mark.parametrize(
    ("command", "comment", "outcome"),
    [
        (["complete", "704", "--observed", "the page works"], "Closed: #704 works in production: the page works", "completed"),
        (
            ["resolve", "704", "--reason", "the page is gone"],
            "Closed: the delivery of #704 ends without its production check: the page is gone",
            "resolved",
        ),
    ],
    ids=["complete", "resolve"],
)  # fmt: skip
def test_the_close_of_a_delivery_closes_the_open_issue_first_and_a_failed_close_leaves_both_open(  # noqa: PLR0913 -- pytest gives each fixture and each value of a case by its parameter name
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    fake_github: FakeGithub,
    command: list[str],
    comment: str,
    outcome: str,
) -> None:
    """Issue 5 is open, because a command waited. A resolve at step 4 files no command."""
    deliver_issue_5(site, database, fake_github)
    fake_github.bodies[704] = AFTER_THE_MERGE
    fake_github.failing.add("close_issue")
    code, _, _ = run(capsys, *command)
    assert (code, delivery_of_704(database), 5 in fake_github.closed) == (1, (None, None), False)
    fake_github.failing.clear()
    fake_github.comments.clear()
    code, out, err = run(capsys, *command)
    assert (code, err, out[0]) == (0, "", "closed acme/widget#5: #704 merged")
    assert delivery_of_704(database) == (command[-1], outcome)
    assert fake_github.comments[0] == (5, comment)
    assert fake_github.closed == {4: "completed", 5: "completed", 6: "not_planned"}
    assert "create_issue" not in fake_github.calls


def test_resolve_below_step_4_files_the_commands_under_the_issue_which_closes_at_the_last_one(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    """The first try files both commands, and one of them does not become a sub-issue of issue 5. The
    rerun makes it one."""
    deliver_issue_5(site, database, fake_github)
    stand_below_step_4(database)
    fake_github.bodies[704] = AFTER_THE_MERGE
    source = 'command {} of the section "After the merge" of #704'
    fake_github.issues[800] = ("Run it", f"**Why:** w\n\n**Where:** w\n\n**Source:** {source.format(1)}\n")
    fake_github.labels[800] = [BACKLOG_LABEL, HUMAN_ACTION_LABEL]
    code, out, err = run(capsys, "resolve", "704", "--reason", "web did not restart")
    assert (code, err) == (0, "")
    assert out[:3] == [
        f"acme/widget#800 holds {source.format(1)} already",
        f"filed acme/widget#801 for {source.format(2)}",
        "left acme/widget#5 open: it has 2 open sub-issues of 2",
    ]
    assert (fake_github.parents[800], fake_github.parents[801]) == (5, 5)
    assert "No session ran this command after the merge of #704" in fake_github.issues[801][1]
    assert delivery_of_704(database) == ("web did not restart", "resolved")
    assert run(capsys, "backlog", "done", "800")[0] == 0
    assert 5 not in fake_github.closed
    assert run(capsys, "backlog", "done", "801")[0] == 0
    assert (fake_github.closed[5], fake_github.closed[4]) == ("completed", "completed")


def test_resolve_below_step_4_without_a_command_closes_the_issue(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    deliver_issue_5(site, database, fake_github)
    stand_below_step_4(database)
    code, out, _ = run(capsys, "resolve", "704", "--reason", "a known flake")
    assert (code, out[0], fake_github.closed[5]) == (0, "closed acme/widget#5: #704 merged", "completed")


def test_resolve_of_a_delivery_that_never_merged_leaves_the_issue_open(  # noqa: PLR0913 -- pytest gives each fixture by its parameter name, so one object cannot carry them
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    deliver_issue_5(site, database, fake_github)
    database.execute("UPDATE deliveries SET stage = 0, merge_sha = NULL, merged_at = NULL, verification = NULL")
    code, _, _ = run(capsys, "resolve", "704", "--reason", "a conflict with main")
    assert (code, 5 in fake_github.closed, fake_github.comments) == (0, False, [])


def file_the_production_checks(fake_github: FakeGithub) -> None:
    """Issue 900 marks the production check of #701. Issue 902 marks the production check of #702. Issue 903 has the title of issue 900 and no label
    `backlog`."""
    titles = {
        900: "Check the delivery of #701 in production",
        902: "Check the delivery of #702 in production",
        903: "Check the delivery of #701 in production",
    }
    for number, title in titles.items():
        fake_github.issues[number] = (title, "**Why:** w\n\n**Where:** w\n\n**Source:** stage G of #701\n")
        fake_github.labels[number] = [BACKLOG_LABEL] if number != 903 else []


@pytest.mark.parametrize(
    ("command", "note"),
    [
        (["complete", "701", "--observed"], "the nightly job wrote the new count"),
        (["resolve", "701", "--reason"], "escape #950"),
    ],
    ids=["complete", "resolve"],
)
def test_the_close_of_a_merged_delivery_closes_each_open_production_check_issue_of_its_pr(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    fake_github: FakeGithub,
    command: list[str],
    note: str,
) -> None:
    delivery(database, 701, 4, timedelta(hours=3), verification=GREEN)
    file_the_production_checks(fake_github)
    code, out, err = run(capsys, *command, note)
    assert (code, err) == (0, "")
    assert out[3:4] == ["closed acme/widget#900: the delivery of #701 closed"]
    assert fake_github.comments == [(900, f"The delivery of #701 closed: {note}")]
    assert fake_github.closed == {900: "completed"}


def test_resolve_of_a_delivery_that_never_merged_leaves_its_production_check_issue_open(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    delivery(database, 701, 0, timedelta(0))
    file_the_production_checks(fake_github)
    code, _, _ = run(capsys, "resolve", "701", "--reason", "the merge conflicts")
    assert code == 0
    assert fake_github.closed == {}


def test_a_failed_list_of_the_backlog_prints_a_note_and_the_delivery_still_closes(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    delivery(database, 701, 4, timedelta(hours=3), verification=GREEN)
    file_the_production_checks(fake_github)
    fake_github.failing.add("open_backlog_issues")
    code, out, err = run(capsys, "complete", "701", "--observed", "the nightly job wrote the new count")
    assert code == 0
    assert err.startswith("could not close the production-check issues of #701: ")
    assert err.endswith(
        'close each open backlog issue titled "Check the delivery of #701 in production" '
        "with `gh issue close <the issue> --repo acme/widget --reason completed`\n"
    )
    assert out[-3:] == removed(site, 701)
    assert closed(database, 701) == ("the nightly job wrote the new count", "completed")
    assert fake_github.closed == {}


@pytest.fixture
def server_in_the_worktree(site: Site) -> Generator[int]:
    """A process left running in a folder inside the worktree of #701, as a stage-D server is."""
    folder = site.worktree(701) / "web"
    folder.mkdir()
    yield from detached_process(folder, SLEEPER)


@pytest.fixture
def server_in_the_checkout(site: Site) -> Generator[int]:
    yield from detached_process(site.checkout, SLEEPER)


def test_complete_ends_the_processes_that_run_in_the_removed_worktree_and_no_other(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    server_in_the_worktree: int,
    server_in_the_checkout: int,
) -> None:
    delivery(database, 701, 4, timedelta(minutes=30), verification=GREEN)
    code, out, _ = run(capsys, "complete", "701", "--observed", "the page answers")
    assert code == 0
    teardown, *rest = removed(site, 701)
    assert out[3:] == [
        teardown,
        f"cleanup: ending the process {server_in_the_worktree}, which runs in {site.worktree(701) / 'web'}: "
        f"{PYTHON_PROGRAM} -c {SLEEPER}",
        *rest,
    ]
    assert (processes.runs(server_in_the_worktree), processes.runs(server_in_the_checkout)) == (False, True)


def test_complete_spares_the_session_that_runs_it_from_the_worktree_and_every_process_under_that_session(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The session 500 runs in the worktree and started this process and the tool server 501. The
    # server 600, which `launchd` adopted, runs in the worktree, and 700 runs in the checkout.
    me = os.getpid()
    inside, outside = site.worktree(701), site.checkout
    parent_and_folder = {
        me: (500, outside),
        500: (1, inside),
        501: (500, inside),
        600: (1, inside / "web"),
        700: (1, outside),
    }
    table = [
        ProcessRow(pid=pid, parent_pid=parent, started_at=NOW, command=f"process {pid}")
        for pid, (parent, _) in parent_and_folder.items()
    ]
    ended: list[list[int]] = []

    def process_table(timeout: float) -> list[ProcessRow]:
        return table

    def working_folders(timeout: float) -> dict[int, Path]:
        return {pid: folder for pid, (_, folder) in parent_and_folder.items()}

    def end(pids: Collection[int], grace_seconds: float) -> None:
        ended.append(list(pids))

    monkeypatch.setattr(processes, "process_table", process_table)
    monkeypatch.setattr(processes, "working_folders", working_folders)
    monkeypatch.setattr(processes, "end", end)
    delivery(database, 701, 4, timedelta(minutes=30), verification=GREEN)
    code, out, _ = run(capsys, "complete", "701", "--observed", "the page answers")
    assert code == 0
    assert ended == [[600]]
    assert f"cleanup: ending the process 600, which runs in {inside / 'web'}: process 600" in out


@pytest.mark.parametrize("enabled", [True, False], ids=["the-runner-enabled", "the-runner-not-enabled"])
def test_complete_hands_off_to_the_runner_after_the_cleanup_only_while_the_runner_is_enabled(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
) -> None:
    change_settings("acme/widget", {"runner_enabled": enabled})

    def hand_off(pr: int, branch: str) -> None:
        print(f"hand-off after #{pr} of {branch}")

    monkeypatch.setattr(delivery_closing, "hand_off", hand_off)
    delivery(database, 701, 4, timedelta(minutes=30), verification=GREEN)
    code, out, _ = run(capsys, "complete", "701", "--observed", "the page answers")
    assert code == 0
    assert out[-1] == ("hand-off after #701 of feature-701" if enabled else removed(site, 701)[-1])


@pytest.mark.parametrize(
    ("row", "refusal"),
    [
        (None, "#701 has no open delivery"),
        (
            (2, {"verification": None}),
            "the delivery of #701 stands at step 2, and no probe has run; `yesmerge deliver 701` carries it on",
        ),
        (
            (3, {"verification": RED}),
            "the delivery of #701 stands at step 3, and its probes came back red: services: web did not restart; "
            "`yesmerge deliver 701` carries it on",
        ),
        (
            (3, {"verification": '{"measured_at": null, "probes": []}'}),
            "the delivery of #701 stands at step 3, and its verify step reported no probe; "
            "`yesmerge deliver 701` carries it on",
        ),
    ],
    ids=["no-open-delivery", "no-probe-ran", "a-probe-failed", "no-probe-reported"],
)
def test_complete_refuses_a_delivery_whose_probes_have_not_passed(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    row: Row | None,
    refusal: str,
) -> None:
    if row is not None:
        delivery(database, 701, row[0], timedelta(minutes=30), **row[1])
    code, out, err = run(capsys, "complete", "701", "--observed", "the page answers")
    assert (code, out, err) == (1, [], f"yesmerge: {refusal}\n")
    assert site.worktree(701).exists()


@pytest.mark.parametrize("command", [["complete", "701", "--observed", " "], ["resolve", "701", "--reason", ""]])
def test_a_blank_observation_or_reason_is_refused(command: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        main(command)
    assert refused.value.code == 2


def change_the_worktree(site: Site) -> list[str]:
    (site.worktree(701) / "draft.txt").write_text("unsaved work\n")
    worktree = site.worktree(701)
    return [
        f"cleanup: left the worktree {worktree} and the branch feature-701: the worktree has changed or untracked "
        "files, so it keeps what the teardown removes"
    ]


def fail_the_teardown(site: Site) -> list[str]:
    (site.root / "fail-teardown").touch()
    worktree = site.worktree(701)
    teardown = TEARDOWN.replace("ROOT", site.root.as_posix())
    return [f"cleanup: left the worktree {worktree} and the branch feature-701: step database (`{teardown}`"]


def delete_the_worktree_folder(site: Site) -> list[str]:
    worktree = site.worktree(701)
    shutil.rmtree(worktree)
    return [
        f"cleanup: ran no teardown step, because the folder {worktree} is gone",
        f"cleanup: removed the worktree {worktree}",
        "cleanup: deleted the branch feature-701",
    ]


def remove_the_worktree(site: Site) -> list[str]:
    git(site.checkout, "worktree", "remove", str(site.worktree(701)))
    return ["cleanup: git lists no worktree of feature-701", "cleanup: deleted the branch feature-701"]


def commit_unmerged_work(site: Site) -> list[str]:
    git(site.worktree(701), "commit", "--quiet", "--allow-empty", "--message", "work that main lacks")
    return [*removed(site, 701)[:2], "cleanup: left the branch feature-701: `git -C "]


def check_out_in_the_primary_checkout(site: Site) -> list[str]:
    git(site.checkout, "worktree", "remove", str(site.worktree(701)))
    git(site.checkout, "checkout", "--quiet", "feature-701")
    return [
        f"cleanup: left the worktree {site.checkout} and the branch feature-701: the branch is checked out in the "
        "primary checkout"
    ]


@pytest.mark.parametrize(
    "arrange",
    [
        change_the_worktree,
        fail_the_teardown,
        delete_the_worktree_folder,
        remove_the_worktree,
        commit_unmerged_work,
        check_out_in_the_primary_checkout,
    ],
)
def test_the_cleanup_leaves_what_it_cannot_remove_and_the_close_stands(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    arrange: Callable[[Site], list[str]],
) -> None:
    delivery(database, 701, 4, timedelta(minutes=30), verification=GREEN)
    expected = arrange(site)
    code, out, _ = run(capsys, "complete", "701", "--observed", "the page answers")
    assert code == 0
    cleanup = [line for line in out[3:] if line.startswith("cleanup: ")]
    for line, start in zip(cleanup, expected, strict=True):
        assert line.startswith(start)
    assert closed(database, 701) == ("the page answers", "completed")


@pytest.mark.parametrize("migration_files", ["[]", f'["{MIGRATION}"]'], ids=["no-migration", "a-migration"])
def test_resolve_of_a_delivery_that_never_merged_closes_only_the_row(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], migration_files: str
) -> None:
    delivery(database, 701, 0, timedelta(0), migration_files=migration_files)
    code, out, _ = run(capsys, "resolve", "701", "--reason", "a conflict with main")
    assert code == 0
    assert out == [
        "closed the delivery of #701: a conflict with main",
        "#701 never merged, so its work item stays open for a later delivery",
    ]
    assert closed(database, 701) == ("a conflict with main", None)
    assert database.execute("SELECT ended_at FROM leases").fetchone() == (None,)
    assert site.worktree(701).exists()


@pytest.mark.parametrize(
    ("row", "arguments"),
    [
        ((3, {"verification": RED}), []),
        ((2, {"migration_files": f'["{MIGRATION}"]'}), ["--migration-applied"]),
    ],
    ids=["red-probes", "migration-applied-by-hand"],
)
def test_resolve_of_a_merged_delivery_resolves_its_work_item_and_cleans_up(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    row: Row,
    arguments: list[str],
) -> None:
    delivery(database, 701, row[0], timedelta(hours=3), **row[1])
    code, out, _ = run(capsys, "resolve", "701", "--reason", "the web restart was a known flake", *arguments)
    assert code == 0
    assert out == [
        "closed the delivery of #701: the web restart was a known flake",
        "ended lease 1 of feature-701: complete",
        "closed the work item of feature-701 as resolved",
        *removed(site, 701),
    ]
    assert closed(database, 701) == ("the web restart was a known flake", "resolved")


AFTER_THE_MERGE = (
    "Tier: human — list item 6\n\n## After the merge\n\n```bash\nyesmerge sql 'one'\n```\n\n```\ntwo\n```\n"
)
SOURCE = 'command {} of the section "After the merge" of #701'


def test_resolve_of_a_merged_delivery_files_each_command_of_after_the_merge_once(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], fake_github: FakeGithub
) -> None:
    delivery(database, 701, 3, timedelta(hours=3), verification=RED)
    fake_github.bodies[701] = AFTER_THE_MERGE
    fake_github.failing.add("label_list")
    code, _, err = run(capsys, "resolve", "701", "--reason", "web did not restart")
    assert code == 1
    assert "label_list" in err
    assert closed(database, 701) == (None, None)
    fake_github.failing.clear()
    fake_github.writes_fail = True
    fake_github.issues[800] = ("Run it", f"**Why:** w\n\n**Where:** w\n\n**Source:** {SOURCE.format(1)}\n")
    fake_github.labels[800] = [BACKLOG_LABEL, HUMAN_ACTION_LABEL]
    code, _, _ = run(capsys, "resolve", "701", "--reason", "web did not restart")
    assert code == 1
    fake_github.writes_fail = False
    code, out, _ = run(capsys, "resolve", "701", "--reason", "web did not restart")
    assert code == 0
    assert out[:3] == [
        f"acme/widget#800 holds {SOURCE.format(1)} already",
        f"filed acme/widget#801 for {SOURCE.format(2)}",
        "closed the delivery of #701: web did not restart",
    ]
    title, body = fake_github.issues[801]
    assert title == 'Run command 2 of the section "After the merge" of #701'
    assert "```\ntwo\n```" in body
    assert "**From:** #701" in body
    assert fake_github.labels[801] == [BACKLOG_LABEL, HUMAN_ACTION_LABEL]
    assert closed(database, 701) == ("web did not restart", "resolved")


@pytest.mark.parametrize(
    ("row", "body", "first_line"),
    [
        (
            (3, {"verification": RED}),
            "## After the merge\n\nNo command.",
            'the section "After the merge" of #701 holds no command in a code block; file each command that the '
            "section names with `yesmerge backlog file --label human-action --from-pr 701`",
        ),
        ((4, {"verification": GREEN}), AFTER_THE_MERGE, "closed the delivery of #701: web did not restart"),
    ],
    ids=["red-without-a-code-block", "green"],
)
def test_resolve_files_no_command_for_a_section_without_a_code_block_or_a_green_delivery(  # noqa: PLR0913
    site: Site,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    fake_github: FakeGithub,
    row: Row,
    body: str,
    first_line: str,
) -> None:
    delivery(database, 701, row[0], timedelta(hours=3), **row[1])
    fake_github.bodies[701] = body
    code, out, _ = run(capsys, "resolve", "701", "--reason", "web did not restart")
    assert code == 0
    assert out[0] == first_line
    assert "create_issue" not in fake_github.calls
    assert closed(database, 701) == ("web did not restart", "resolved")


def test_a_close_leaves_a_work_item_that_closed_already_as_it_closed(
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    delivery(database, 702, 4, timedelta(minutes=30), verification=GREEN)
    database.execute("UPDATE work_items SET closed_at = ?, outcome = 'completed' WHERE id = 2", (utc_text(NOW),))
    code, out, _ = run(capsys, "resolve", "702", "--reason", "closed by hand")
    assert code == 0
    assert out[:2] == [
        "closed the delivery of #702: closed by hand",
        "the work item of feature-702 closed already as completed",
    ]
    assert closed(database, 702) == ("closed by hand", "completed")


@pytest.mark.parametrize(
    ("row", "refusal"),
    [
        (None, "#701 has no open delivery"),
        (
            (1, {"owner_pid": LIVE_OWNER.pid, "owner_started_at": utc_text(LIVE_OWNER.started_at)}),
            "the delivery of #701 runs in process 4242; resolve it once it ends",
        ),
        (
            (2, {"migration_files": f'["{MIGRATION}"]'}),
            f"the delivery of #701 owes production {MIGRATION}, and closing it does not undo the code that needs "
            "them; `yesmerge deliver 701` applies them within 2 hours of the merge. After that, apply them by hand "
            'under the human\'s approval, then run `yesmerge resolve 701 --reason "<how they were applied>" '
            "--migration-applied`",
        ),
    ],
    ids=["no-open-delivery", "live-owner", "owed-migration"],
)
@pytest.mark.usefixtures("live_owner")
def test_resolve_refuses(  # noqa: PLR0913
    site: Site, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], row: Row | None, refusal: str
) -> None:
    if row is not None:
        delivery(database, 701, row[0], timedelta(hours=3), **row[1])
    code, out, err = run(capsys, "resolve", "701", "--reason", "gave up")
    assert (code, out, err) == (1, [], f"yesmerge: {refusal}\n")
    assert site.worktree(701).exists()


def test_awaiting_prints_the_stuck_blocking_delivery_then_the_owed_ones_oldest_merge_first_and_exits_1(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    delivery(database, 701, 3, timedelta(hours=1), verification=RED)
    delivery(database, 702, 4, timedelta(hours=2), verification=GREEN, merge_sha="c" * 40)
    delivery(database, 703, 4, timedelta(hours=5), verification=GREEN, merge_sha="d" * 40)
    code, out, _ = run(capsys, "awaiting")
    assert code == 1
    assert out == [
        f"#701 blocks the next merge at step 3, merged {local(timedelta(hours=1))}, stuck, merged longer ago than "
        "the 7m its commands take",
        "  its probes came back red: services: web did not restart",
        '  finish it with `yesmerge deliver 701`, or resolve it with `yesmerge resolve 701 --reason "<why>"`',
        "deliveries owed a production check: 2, the oldest merge first",
        f"  #703 merged {local(timedelta(hours=5))} as dddddddd",
        f"  #702 merged {local(timedelta(hours=2))} as cccccccc",
        'close each with `yesmerge complete <pr> --observed "<what you saw>"`',
    ]


@pytest.mark.parametrize(
    ("stage", "first_line"),
    [
        (2, "#701 blocks the next merge at step 2, merged {merged}, not stuck"),
        (0, "nothing blocks the next merge"),
    ],
    ids=["in-flight", "before-the-merge"],
)
def test_awaiting_exits_0_while_no_delivery_is_stuck(  # noqa: PLR0913
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], stage: int, first_line: str
) -> None:
    """`first_line` names the local time of the merge as `{merged}`, which the test reads in its own zone."""
    delivery(database, 701, stage, timedelta(minutes=1))
    expected = [first_line.format(merged=local(timedelta(minutes=1))), "no delivery is owed a production check"]
    assert run(capsys, "awaiting")[:2] == (0, expected)
