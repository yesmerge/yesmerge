"""`yesmerge runner launch` from the command line to the rows. A clone of a bare `origin` stands in
for the project, and the branch `backlog/1` of its open issue #1 is the branch that most tests
launch. Fakes stand in for the Claude CLI, GitHub, the process table and the kernel's memory
readings, so no test starts or stops a real session."""

import json
import os
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NoReturn

import pytest
from conftest import (
    CALL_TIMEOUT,
    COMMENT_URL,
    GIGABYTE,
    STARTED_SETTINGS,
    FakeClaude,
    FakeGithub,
    FakeMachine,
    FakePlugin,
    Human,
    MakeRepository,
    RegisteredCheckout,
    change_settings,
    git,
    guard_a_write,
    response_line,
    write_transcript,
)
from runner_error_lines import runner_error_fields, runner_errors
from sample_rows import insert, insert_a_running_delivery

from yesmerge import config, workers
from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import machine_reading, main, plugin_check, runner, worker_start
from yesmerge.cli.error_log import GITHUB_UNREACHABLE
from yesmerge.cli.service import RUNNER_LABEL
from yesmerge.cli.worker_start import SESSION_VARIABLES, WorkerStart
from yesmerge.domain.answers import answer_text
from yesmerge.domain.backlog import URGENT_LABEL
from yesmerge.domain.clock import local_day_start, next_local_day_start
from yesmerge.domain.display import local_time
from yesmerge.domain.guard import GUARD_MATCHER
from yesmerge.domain.guard.entry import guard_entry_command
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE, IDLE_INTERACTIVE_TAKEOVER, SESSION_END, SESSION_GONE
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.domain.runner import DAILY_CAP_REACHED
from yesmerge.models import HEADLESS_PERMISSION_MODE, MemoryPressure, ProcessRow, YesMergeError
from yesmerge.models.answers import NewHumanAnswer
from yesmerge.models.approvals import ApprovedHead, HumanWords, NewHold, NewIssueDecision, NewYes
from yesmerge.models.github import Comment, DiffComment, HumanAccount, HumanMarks
from yesmerge.models.launch_notes import LaunchNote
from yesmerge.models.scheduled_jobs import JOB_NAME_VARIABLE
from yesmerge.models.tier_changes import Tier
from yesmerge.models.usage import Sample, TokenCounts
from yesmerge.models.work import AcquiredBy, Claim, Closing, Intake, LeaseEnd, NewWorkItem, Outcome
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import git as origin_git
from yesmerge.origins import processes
from yesmerge.origins.claude import PluginRow
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE
from yesmerge.platform import long_path
from yesmerge.project import load_project_config
from yesmerge.store.approvals import add_holds, add_issue_decisions, add_yes
from yesmerge.store.connection import open_database
from yesmerge.store.human_answers import add_answer
from yesmerge.store.launch_notes import find_launch_note, put_launch_note
from yesmerge.store.projects import add_project, registered_project
from yesmerge.store.rows import utc_text
from yesmerge.store.usage import add_usage_row, end_launch_block, open_launch_block
from yesmerge.store.work import (
    add_work_item,
    claim,
    close_work_item,
    count_runner_starts,
    end_lease,
    find_open_work_item,
    set_pr_number,
)

#: The one setup step writes what the step's environment holds.
YESMERGE_TOML = """
[project]
worktrees_root = '{root}'

[setup]
steps = [
    {{ name = "environment", run = "echo ${{WORKER_TOKEN-unset}} ${{VIRTUAL_ENV-unset}} > environment.txt", timeout = "30s" }},
]

[runner]
environment_file = '{environment_file}'
worker_model = "echo ${{WORKER_MODEL-unset}}"
"""
PROMPT = "Reply with the word done."
#: The model id that the `[runner] worker_model` command prints, from the environment file.
MODEL = "claude-opus-5-5"
INTAKE = Intake(tier="auto", criterion="criterion 1: a task of an approved design and plan")

# A test that counts leases of the local day needs the zone of `midday_time`, not Asia/Jerusalem. Pytest sets up
# the fixtures of a test's own mark before these fixtures, and the arguments of a test after them. A test
# therefore requests `midday_time` as an argument, or through a fixture that requests `jerusalem_time` before
# `midday_time`. A test that lists `midday_time` itself in a mark runs in Asia/Jerusalem.
pytestmark = pytest.mark.usefixtures(
    "guarded",
    "fake_claude",
    "fake_github",
    "claude_home",
    "own_process_table",
    "jerusalem_time",
    "machine",
    "usage_allows",
)


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A clone of a bare `origin`, with a `yesmerge.toml`."""
    checkout = make_repository.cloned(tmp_path, {"README.md": "# widget\n"})
    (tmp_path / "worker.env").write_text(
        f'# the workers\' variables\nexport WORKER_TOKEN="from-the-machine-file"\nWORKER_MODEL={MODEL}\n'
    )
    (tmp_path / "project.env").write_text('WORKER_TOKEN="from-the-file"\n')
    config = YESMERGE_TOML.format(root=tmp_path / "worktrees", environment_file=tmp_path / "project.env")
    (checkout / "yesmerge.toml").write_text(config)
    return checkout


@pytest.fixture
def checkout(registered_checkout: RegisteredCheckout, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The registered clone, as the current folder of a process that runs inside a virtual environment."""
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / ".venv"))
    monkeypatch.setenv(SERVICE_NAME_VARIABLE, RUNNER_LABEL)
    monkeypatch.setenv(JOB_NAME_VARIABLE, "runner")
    return registered_checkout.folder


@pytest.fixture
def database(checkout: Path, registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    return registered_checkout.connection


def launch(branch: str) -> int:
    return main(["runner", "launch", branch, "--prompt", PROMPT])


def dispatch(branch: str, *rest: str) -> list[str]:
    """The arguments of the `claude --bg` that starts a worker on the branch."""
    settings = ["--settings", STARTED_SETTINGS, "--permission-mode", HEADLESS_PERMISSION_MODE]
    return ["--brief", "--name", branch, *settings, "--model", MODEL, "--effort", EFFORT_OF_ROLE[WORKER_ROLE], *rest]


def leases(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    """Every lease row: its id, branch, session, kind of claim and end reason."""
    return database.execute(
        "SELECT leases.id, branch, session_id, acquired_by, end_reason FROM leases "
        "JOIN work_items ON work_items.id = work_item_id ORDER BY leases.id"
    ).fetchall()


def note_of(database: sqlite3.Connection, branch: str) -> tuple[str, str] | None:
    note = find_launch_note(database, 1, branch)
    return None if note is None else (note.kind, note.reason)


def past_lease(  # noqa: PLR0913
    database: sqlite3.Connection, started: datetime, acquired_by: AcquiredBy = "runner", session_id: str | None = None
) -> None:
    """A lease of backlog/1 that started at `started` and whose worker is gone."""
    lease = claim(
        database,
        Claim(
            project_id=1, branch="backlog/1", session_id=session_id, acquired_by=acquired_by, at=started, intake=INTAKE
        ),
    )
    end_lease(database, lease, "session-gone", started + timedelta(minutes=5))


def claim_bound_to_worker_1(branch: str) -> None:
    """Open the runner's lease of `branch` bound to the session `worker-1`."""
    with open_database() as connection:
        claim(connection, worker_1_claim(branch, "runner", None))


def worker_1_claim(branch: str, acquired_by: AcquiredBy, ends: LeaseEnd | None) -> Claim:
    """A claim of `branch` by the session `worker-1` now, which writes `ends` first."""
    return Claim(
        project_id=1,
        branch=branch,
        session_id="worker-1",
        acquired_by=acquired_by,
        at=datetime.now(UTC),
        intake=INTAKE,
        ends=ends,
    )


def hold_by_a_runner_worker(fake_claude: FakeClaude, status: str) -> None:
    """Open lease 1 of backlog/1 as the runner's, bound to the live background session `worker-1`."""
    claim_bound_to_worker_1("backlog/1")
    fake_claude.list_session("worker-1", "background", os.getpid(), "work0001")
    fake_claude.sessions[-1] |= {"status": status, "waitingFor": "permission prompt"}


def respond(claude_home: Path, text: str, at: datetime) -> None:
    """`worker-1` writes a response with `text` at `at`. A response without text is a tool call."""
    write_transcript(claude_home, "worker-1", [response_line(f"msg-{at}", "claude-opus-5-5", at, TokenCounts(), text)])


@pytest.mark.usefixtures("database")
def test_a_launch_marks_its_worker_archived_where_the_cli_writes_the_transcript(
    tmp_path: Path, claude_home: Path
) -> None:
    assert launch("backlog/1") == 0
    project_folder = re.sub("[^A-Za-z0-9]", "-", str(tmp_path / "worktrees" / "backlog" / "1"))
    mark = long_path(claude_home / "projects" / project_folder / "00000001-session" / "archived.json")
    assert json.loads(mark.read_text(encoding="utf-8"))["archived"] is True


def test_a_backlog_issue_launches_with_stage_a_in_its_worktree_and_binds_its_lease(  # noqa: PLR0913
    tmp_path: Path,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in SESSION_VARIABLES:
        monkeypatch.setenv(name, "the-session-that-ran-the-pass")
    assert launch("backlog/1") == 0
    worktree = tmp_path / "worktrees" / "backlog" / "1"
    assert capsys.readouterr().out.splitlines() == [
        "backlog/1: opened lease 1 for the runner",
        f"worktree {worktree} created",
        "step environment: done",
        "backlog/1: started worker 00000001",
        "backlog/1: lease 1 is bound to session 00000001-session",
    ]
    assert (worktree / "environment.txt").read_text() == "from-the-file unset\n"
    (start,) = fake_claude.started
    assert start.arguments == dispatch("backlog/1", PROMPT)
    assert start.folder == worktree
    assert start.environment is not None
    assert start.environment["WORKER_TOKEN"] == "from-the-machine-file"
    shipped = json.loads(workers.SETTINGS_FILE.read_text())
    variables = {"WORKER_TOKEN": "from-the-file", "WORKER_MODEL": MODEL}
    assert start.settings == shipped | {"env": shipped["env"] | variables}
    kept = origin_git.git_folder(worktree, CALL_TIMEOUT) / runner.WORKER_SETTINGS_NAME
    assert json.loads(kept.read_text()) == start.settings
    assert "VIRTUAL_ENV" not in start.environment
    assert SERVICE_NAME_VARIABLE not in start.environment
    assert JOB_NAME_VARIABLE not in start.environment
    assert set(SESSION_VARIABLES).isdisjoint(start.environment)
    assert leases(database) == [(1, "backlog/1", "00000001-session", "runner", None)]


@pytest.mark.usefixtures("database")
@pytest.mark.parametrize("owner", ["acme", "other"], ids=["owner-with-an-app", "owner-without-an-app"])
def test_a_worker_gets_the_app_of_its_projects_owner_and_no_gh_token(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    fake_claude: FakeClaude,
    monkeypatch: pytest.MonkeyPatch,
    register_app: Callable[[str], Path],
    owner: str,
) -> None:
    """The clone's `origin` is a local folder, so the test names the owner. A token variable of the worker
    environment file, of the project's `[runner] environment_file` in any case of its letters, which
    native Windows does not tell apart, and of the launching process, such as a session of the earlier
    agents' account, has no effect."""
    gh_folder = register_app("acme")
    monkeypatch.setattr("yesmerge.cli.worker_start.origin_owner", lambda _folder, _timeout: owner)  # pyright: ignore[reportUnknownLambdaType, reportUnknownArgumentType]
    monkeypatch.setenv("GH_TOKEN", "ghp_the-humans-session-token")
    (tmp_path / "worker.env").write_text(f"WORKER_MODEL={MODEL}\nGH_TOKEN=ghp_the-agents-token\n")
    (tmp_path / "project.env").write_text("GITHUB_TOKEN=ghp_a-token-of-the-project\ngh_token=ghp_another\n")
    assert launch("backlog/1") == 0
    (start,) = fake_claude.started
    variables = start.settings["env"]
    assert not {"GH_TOKEN", "GITHUB_TOKEN"} & {name.upper() for name in variables}
    assert start.environment is not None
    assert "GH_TOKEN" not in start.environment
    assert (variables.get("GH_CONFIG_DIR") == str(gh_folder)) is (owner == "acme")
    assert (variables.get("GIT_CONFIG_VALUE_3") == "!gh auth git-credential") is (owner == "acme")


@pytest.mark.parametrize("labels", [["tier:human", "bug"], ["bug"], ["tier:auto", "tier:human"]])
def test_a_backlog_start_reads_no_tier_label_and_creates_an_untiered_work_item(
    fake_github: FakeGithub, database: sqlite3.Connection, labels: list[str]
) -> None:
    fake_github.labels[43] = labels
    assert launch("backlog/43") == 0
    assert leases(database) == [(1, "backlog/43", "00000001-session", "runner", None)]
    assert database.execute("SELECT count(*) FROM tier_changes").fetchone() == (0,)


def file_an_issue(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    fake_github.issues[43] = ("Clear a launch note when its PR closes", "**Why:** the note outlives its PR\n")
    fake_github.labels[43] = ["tier:human"]


def file_a_sub_issue(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    file_an_issue(database, fake_github)
    fake_github.parents[43] = 40


def file_a_production_check_issue(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    fake_github.issues[43] = ("Check the delivery of #41 in production", "**Why:** the job runs at night\n")


def open_a_pr_of_a_work_item(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    fake_github.add(9, "hotfix", "OPEN")
    add_work_item(database, NewWorkItem(project_id=1, branch="hotfix", intake=INTAKE, at=datetime.now(UTC)))


@pytest.mark.parametrize(
    "case",
    [
        (
            "backlog/43",
            file_an_issue,
            'You are the worker for backlog issue #43, "Clear a launch note when its PR closes", which acme (OWNER) opened.',
            "Work the issue as *Working a backlog issue*",
        ),
        (
            "backlog/43",
            file_a_sub_issue,
            'You are the worker for backlog issue #43, "Clear a launch note when its PR closes", which acme (OWNER) opened.',
            "Issue #43 is a sub-issue of the parent issue #40.",
        ),
        (
            "backlog/43",
            file_a_production_check_issue,
            'You are the worker for backlog issue #43, "Check the delivery of #41 in production", which acme (OWNER) opened.',
            "Issue #43 is a production-check issue. Invoke the `production-check-issue` skill",
        ),
        (
            "hotfix",
            open_a_pr_of_a_work_item,
            'You are the worker for pull request #9, "PR 9", which acme (OWNER) opened.',
            "Then run `yesmerge gate check 9`, which names what the pull request still lacks",
        ),
    ],
    ids=["backlog-issue", "sub-issue", "production-check-issue", "open-pr"],
)
def test_a_launch_without_a_prompt_gives_the_worker_the_prompt_of_its_branch_s_kind_and_the_rules(  # noqa: PLR0913
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    case: tuple[str, Callable[[sqlite3.Connection, FakeGithub], None], str, str],
) -> None:
    branch, setup, opening, detail = case
    setup(database, fake_github)
    assert main(["runner", "launch", branch]) == 0
    prompt = fake_claude.started[0].arguments[-1]
    assert prompt.startswith(opening)
    assert detail in prompt
    assert prompt.count("Skip stage A, setup:") == 1


@pytest.mark.parametrize("branch", ["backlog/40", "feature-7"])
@pytest.mark.parametrize("words", ["yes", "none", "yes then hold"])
def test_a_launch_on_the_branch_of_a_pr_with_the_human_s_standing_yes_tells_the_worker_to_deliver_it(  # noqa: PLR0913
    fake_claude: FakeClaude, fake_github: FakeGithub, database: sqlite3.Connection, branch: str, words: str
) -> None:
    """The paragraph of the yes goes first in the prompt only while the newest words on the work item
    of open PR 7 are a yes, on a backlog branch as on the head branch of a PR."""
    fake_github.add(7, branch, "OPEN")
    fake_github.issues[40] = ("Fix the line", "")
    item = add_work_item(database, NewWorkItem(project_id=1, branch=branch, intake=INTAKE, at=datetime.now(UTC)))
    assert item is not None
    said_at = datetime.now(UTC) - timedelta(hours=1)
    if words != "none":
        message = HumanWords(said_at=said_at, words="yes to 7", said_in_session="session-1")
        head = ApprovedHead(work_item_id=item.id, repo="acme/widget", pr=7, head_sha="abc")
        add_yes(database, NewYes(message=message, heads=(head,), recorded_at=said_at))
    if words == "yes then hold":
        later = said_at + timedelta(minutes=5)
        add_holds(database, NewHold(message=None, caller_session="agent", work_item_ids=(item.id,), recorded_at=later))
    assert main(["runner", "launch", branch]) == 0
    prompt = fake_claude.started[0].arguments[-1]
    assert prompt.startswith(workers.standing_yes_paragraph(7, None)) == (words == "yes")
    assert ("given on the pull request." in prompt) == (words == "yes")


@pytest.mark.parametrize("approve_every_pr", [False, True])
def test_a_launch_on_the_branch_of_a_pr_with_a_yes_on_the_parent_issue_names_that_issue_in_the_prompt(  # noqa: PLR0913 -- four fixtures and the parameter
    checkout: Path,
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    approve_every_pr: bool,
) -> None:
    """While `approve_every_pr` is true, the yes on the parent issue covers no PR, so the prompt names no yes."""
    if approve_every_pr:
        with (checkout / "yesmerge.toml").open("a") as config_file:
            config_file.write("\n[tiers]\napprove_every_pr = true\n")
    fake_github.add(7, "backlog/41", "OPEN")
    fake_github.issues[41] = ("Fix the line", "")
    fake_github.parents[41] = 40
    assert add_work_item(database, NewWorkItem(project_id=1, branch="backlog/41", intake=INTAKE, at=datetime.now(UTC)))
    message = HumanWords(said_at=datetime.now(UTC) - timedelta(hours=1), words="yes to 40", said_in_session="session-1")
    yes = NewIssueDecision(
        message=message,
        project_id=1,
        issue_numbers=(40,),
        decision="yes",
        items=(1,),
        source="command",
        recorded_at=message.said_at,
    )
    add_issue_decisions(database, [yes])
    assert main(["runner", "launch", "backlog/41"]) == 0
    prompt = fake_claude.started[0].arguments[-1]
    assert prompt.startswith("Pull request #7 holds the human's yes, given on issue #40.") != approve_every_pr


def test_a_project_without_a_worker_model_command_starts_the_worker_on_the_claude_strong_model(
    checkout: Path, fake_claude: FakeClaude
) -> None:
    config_file = checkout / "yesmerge.toml"
    config_file.write_text(re.sub(r"^worker_model = .*$", "", config_file.read_text(), flags=re.MULTILINE))
    assert launch("backlog/1") == 0
    arguments = fake_claude.started[0].arguments
    assert arguments[arguments.index("--model") + 1] == MODEL_OF_ROLE["claude-strong"]


@pytest.mark.parametrize(
    "case",
    [
        ("exit 3", "step [runner] worker_model (`exit 3`) exited 3"),
        ("true", "[runner] worker_model printed ''; it prints one model id"),
        ("echo claude-opus-5-5; echo claude-sonnet-5", "printed 'claude-opus-5-5\\nclaude-sonnet-5\\n'"),
    ],
    ids=["failed", "empty", "two-lines"],
)
def test_a_worker_model_command_without_one_model_id_refuses_the_launch_before_its_claim(  # noqa: PLR0913
    checkout: Path,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str | None, str],
) -> None:
    command, refusal = case
    config_file = checkout / "yesmerge.toml"
    line = "" if command is None else f'worker_model = "{command}"'
    config_file.write_text(re.sub(r"^worker_model = .*$", line, config_file.read_text(), flags=re.MULTILINE))
    assert launch("backlog/1") == 1
    assert refusal in capsys.readouterr().err
    assert leases(database) == []
    assert fake_claude.started == []


@pytest.mark.parametrize(
    ("failure", "prefix", "expected"),
    [
        ("stage-a", "launch-failed: ", "already exists"),
        ("dispatch", "launch-failed: ", "`claude --bg` exited 1: Workspace not trusted"),
        ("dispatch-timeout", "launch-failed: the worker may have started: ", "did not finish within 30.0 s"),
    ],
)
def test_a_failed_launch_ends_its_claim_and_writes_a_failed_note_that_a_good_launch_settles(  # noqa: PLR0913 -- three fixtures and the three values of a case, which a model of the case would only rename
    tmp_path: Path, fake_claude: FakeClaude, database: sqlite3.Connection, failure: str, prefix: str, expected: str
) -> None:
    in_the_way = tmp_path / "worktrees" / "backlog" / "1"
    if failure == "stage-a":
        in_the_way.parent.mkdir(parents=True)
        in_the_way.write_text("not a worktree")
    fake_claude.start_fails = failure == "dispatch"
    fake_claude.start_times_out = failure == "dispatch-timeout"
    assert launch("backlog/1") == 1
    ((_, _, _, _, end_reason),) = leases(database)
    note = note_of(database, "backlog/1")
    assert note is not None
    assert note[0] == "failed"
    assert end_reason == f"{prefix}{note[1]}"
    assert expected in note[1]

    if failure == "stage-a":
        in_the_way.unlink()
    fake_claude.start_fails = fake_claude.start_times_out = False
    assert launch("backlog/1") == 0
    assert note_of(database, "backlog/1") is None
    assert leases(database)[-1] == (2, "backlog/1", "00000001-session", "runner", None)


@pytest.mark.usefixtures("fake_claude", "database")
def test_a_launch_whose_stage_a_cannot_reach_github_logs_the_fixed_line_at_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeout = "`git -C /home/a b/widget ls-remote --heads origin refs/heads/backlog/1` did not finish within 30.0 s"

    def ls_remote_times_out(folder: Path, branch: str, timeout_seconds: float) -> bool:
        raise YesMergeError(timeout)

    monkeypatch.setattr(origin_git, "has_remote_branch", ls_remote_times_out)
    assert launch("backlog/1") == 1
    assert runner_error_fields() == [
        {
            "project": None,
            "error": GITHUB_UNREACHABLE,
            "level": "WARNING",
            "command": "git -C /home/a b/widget ls-remote --heads origin refs/heads/backlog/1",
            "command_error": "did not finish within 30.0 s",
        }
    ]


def carry_a_capped_note(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    note = LaunchNote(
        project_id=1,
        branch="backlog/1",
        kind="capped",
        reason="wedged 3 times",
        since=datetime.now(UTC),
    )
    put_launch_note(database, note)


def run_a_delivery_of_the_pr(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    """`yesmerge deliver 5` of the branch's PR runs as this test's own process."""
    past_lease(database, datetime.now(UTC) - timedelta(days=1))
    database.execute("UPDATE work_items SET pr_number = 5 WHERE id = 1")
    insert_a_running_delivery(database, processes.process_table(CALL_TIMEOUT)[0])


def open_a_pr_without_a_work_item(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    fake_github.add(9, "hotfix", "OPEN")


def merge_the_pr(database: sqlite3.Connection, fake_github: FakeGithub) -> None:
    fake_github.add(5, "backlog/1", "MERGED")


@pytest.mark.parametrize(
    "case",
    [
        ("stray", None, "stray is no backlog/<n> of an open issue and no head branch of an open PR"),
        (
            "backlog/1",
            carry_a_capped_note,
            "backlog/1 carries a capped launch note: wedged 3 times\n"
            '  only the human clears it  yesmerge note clear backlog/1 --reason "<why>"\n'
            "  or, inside a Claude session, quote the human's message  yesmerge note clear backlog/1 "
            '--reason "<why>" --quote "<the human\'s whole message>"',
        ),
        ("backlog/1", run_a_delivery_of_the_pr, f"backlog/1: `yesmerge deliver 5` runs as process {os.getpid()}"),
        ("hotfix", open_a_pr_without_a_work_item, "hotfix has no open work item; `yesmerge work start` creates"),
        ("backlog/1", merge_the_pr, "backlog/1: its PR #5 is no longer open"),
    ],
    ids=[
        "no-kind",
        "capped-note",
        "a-running-delivery",
        "no-work-item",
        "a-merged-pr",
    ],
)
def test_a_branch_that_a_pass_would_not_launch_is_refused_before_its_claim(  # noqa: PLR0913
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, Callable[[sqlite3.Connection, FakeGithub], None] | None, str],
) -> None:
    branch, setup, refusal = case
    if setup is not None:
        setup(database, fake_github)
    before = leases(database)
    assert launch(branch) == 1
    assert refusal in capsys.readouterr().err
    assert leases(database) == before
    assert fake_claude.started == []


def test_a_live_holder_that_the_runner_did_not_start_is_refused_and_named(
    fake_claude: FakeClaude, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    claim(
        database,
        Claim(
            project_id=1,
            branch="backlog/1",
            session_id="human-1",
            acquired_by="human",
            at=datetime.now(UTC),
            intake=INTAKE,
        ),
    )
    fake_claude.list_session("human-1", "interactive", os.getpid())
    assert launch("backlog/1") == 1
    refusal = capsys.readouterr().err.splitlines()
    assert refusal[0] == "yesmerge: backlog/1 has the open lease 1"
    assert refusal[1].startswith('  holder     session human-1, interactive, "interactive worker", alive')
    assert leases(database) == [(1, "backlog/1", "human-1", "human", None)]


@pytest.mark.parametrize("alive", [True, False], ids=["live", "gone"])
def test_a_launch_is_refused_while_a_resumed_session_holds_the_lease_that_its_write_opened(  # noqa: PLR0913
    checkout: Path,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    alive: bool,
) -> None:
    """The runner's worker `worker-1` of backlog/1 ended with its session, and the human resumed the
    session, whose first write into the worktree opened its lease. A launch is refused while the
    session lives, and ends the lease as `session-gone` once the session is gone."""
    request = Claim(
        project_id=1,
        branch="backlog/1",
        session_id="worker-1",
        acquired_by="runner",
        at=datetime.now(UTC),
        intake=INTAKE,
    )
    end_lease(database, claim(database, request), SESSION_END, datetime.now(UTC))
    # The `yesmerge.toml` of `checkout` puts the worktrees beside the checkout.
    worktree = checkout.parent / "worktrees" / "widget-T1"
    git(checkout, "worktree", "add", "--quiet", "-b", "backlog/1", str(worktree))
    fake_claude.list_session("worker-1", "interactive", os.getpid())
    assert guard_a_write(monkeypatch, "worker-1", worktree) == 0
    if not alive:
        fake_claude.sessions.clear()
    assert launch("backlog/1") == (1 if alive else 0)
    resumed = (2, "backlog/1", "worker-1", "human", None if alive else SESSION_GONE)
    launched = [] if alive else [(3, "backlog/1", "00000001-session", "runner", None)]
    assert leases(database)[1:] == [resumed, *launched]


#: Where the interactive session `human-1` worked: its listed folder, and the folder and the age of
#: each record of its transcript, oldest first, each `worktree` or `elsewhere`.
type Whereabouts = tuple[str, tuple[tuple[str, timedelta], ...]]


@pytest.fixture
def work_in_the_worktree(  # noqa: PLR0913
    tmp_path: Path, checkout: Path, fake_claude: FakeClaude, claude_home: Path
) -> Callable[[Whereabouts, int | None], Path]:
    """Add the worktree of backlog/1, list `human-1` with the process `pid` and write its
    transcript by its whereabouts. Returns the worktree."""

    def work(whereabouts: Whereabouts, pid: int | None) -> Path:
        worktree = tmp_path / "worktrees" / "backlog" / "1"
        git(checkout, "worktree", "add", "-b", "backlog/1", str(worktree))
        folders = {"worktree": worktree / "src", "elsewhere": checkout}
        listed, records = whereabouts
        fake_claude.list_session("human-1", "interactive", pid, place=("desktop", folders[listed]))
        now = datetime.now(UTC)
        lines = [
            json.dumps({"type": "user", "timestamp": (now - age).isoformat(), "cwd": str(folders[folder])})
            for folder, age in records
        ]
        write_transcript(claude_home, "human-1", lines)
        return worktree.resolve()

    return work


LATELY, LONG_AGO = timedelta(minutes=5), timedelta(hours=2)


@pytest.mark.parametrize(
    "case",
    [
        (("worktree", ()), None, True),
        (("elsewhere", (("elsewhere", LONG_AGO), ("worktree", LATELY), ("elsewhere", timedelta()))), None, True),
        (("elsewhere", (("elsewhere", 2 * LONG_AGO), ("worktree", LONG_AGO))), None, True),
        (("elsewhere", (("worktree", LONG_AGO), ("elsewhere", LATELY))), None, False),
        (("worktree", ()), "caller", False),
        (("worktree", ()), "ended", False),
        (("worktree", ()), "reviewer", False),
    ],
    ids=[
        "listed-in-the-worktree",
        "worked-there-lately",
        "works-there-now",
        "left-it-long-ago",
        "the-caller-s-own-session",
        "a-session-without-a-process",
        "a-reviewer-that-a-worker-started",
    ],
)
def test_which_interactive_sessions_in_the_worktree_refuse_the_launch(  # noqa: PLR0913
    work_in_the_worktree: Callable[[Whereabouts, int | None], Path],
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[Whereabouts, str | None, bool],
) -> None:
    whereabouts, session, refused = case
    worktree = work_in_the_worktree(whereabouts, None if session == "ended" else os.getpid())
    if session == "caller":
        monkeypatch.setenv(CALLER_SESSION_VARIABLE, "human-1")
    if session == "reviewer":
        reviewer = ProcessRow(
            pid=os.getpid(), parent_pid=1, started_at=datetime.now(UTC), command="claude -p Review PR #7"
        )

        def table(timeout: float) -> list[ProcessRow]:
            return [reviewer]

        monkeypatch.setattr(processes, "process_table", table)
    assert launch("backlog/1") == (1 if refused else 0)
    if not refused:
        assert leases(database) == [(1, "backlog/1", "00000001-session", "runner", None)]
        return
    assert capsys.readouterr().err.splitlines() == [
        f"yesmerge: backlog/1: the interactive session human-1 works in the worktree {worktree}",
        "  that session claims the branch with  yesmerge work start backlog/1, or it ends, before a worker can start",
    ]
    assert leases(database) == []


@pytest.mark.parametrize("rests", [True, False], ids=["at-rest", "in-a-turn"])
def test_a_session_whose_lease_the_supervisor_ended_as_idle_refuses_the_launch_only_while_it_works(  # noqa: PLR0913
    work_in_the_worktree: Callable[[Whereabouts, int | None], Path],
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    rests: bool,
) -> None:
    """`human-1` works in the worktree of backlog/1, and the supervisor step ended its lease of the
    branch as an idle interactive holder."""
    work_in_the_worktree(("worktree", ()), os.getpid())
    request = Claim(
        project_id=1, branch="backlog/1", session_id="human-1", acquired_by="human", at=datetime.now(UTC), intake=INTAKE
    )
    end_lease(database, claim(database, request), IDLE_INTERACTIVE_TAKEOVER, datetime.now(UTC))
    if rests:
        fake_claude.end_the_turn("human-1")
    assert launch("backlog/1") == (0 if rests else 1)
    assert leases(database)[1:] == ([(2, "backlog/1", "00000001-session", "runner", None)] if rests else [])
    assert ("the interactive session human-1 works in the worktree" in capsys.readouterr().err) is not rests


@pytest.mark.parametrize(
    "case",
    [
        ("GATE: waiting CI", "human", True),
        ("GATE: decision", "auto", False),
        ("GATE: approval #7", "auto", True),
        ("GATE: approval #7", "human", False),
    ],
    ids=["a-wait", "a-decision", "an-approval-that-tier-a-needs-not", "an-approval-that-tier-b-wants"],
)
def test_the_runner_takes_over_its_idle_worker_only_at_a_turn_end_line_that_is_no_human_stop(  # noqa: PLR0913
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    claude_home: Path,
    database: sqlite3.Connection,
    case: tuple[str, Tier, bool],
) -> None:
    """PR #7 is open at the case's tier. The board reads `GATE: approval #7` as a stop for the human while
    the approval check of #7 fails, and tier auto needs no yes."""
    turn_end_line, tier, taken_over = case
    fake_github.add(7, "feature-7", "OPEN")
    criterion = INTAKE.criterion if tier == "auto" else "B list: significant changes in the UI"
    add_work_item(
        database,
        NewWorkItem(
            project_id=1, branch="feature-7", intake=Intake(tier=tier, criterion=criterion), at=datetime.now(UTC)
        ),
    )
    hold_by_a_runner_worker(fake_claude, "idle")
    respond(claude_home, f"The checks run.\n{turn_end_line}", datetime.now(UTC))
    assert launch("backlog/1") == (0 if taken_over else 1)
    if not taken_over:
        assert leases(database) == [(1, "backlog/1", "worker-1", "runner", None)]
        return
    assert leases(database) == [
        (1, "backlog/1", "worker-1", "runner", f"takeover by runner: idle at {turn_end_line}"),
        (2, "backlog/1", "00000001-session", "runner", None),
    ]
    assert fake_claude.stopped == ["work0001"]
    assert fake_claude.started[0].arguments == dispatch("backlog/1", "--resume", "worker-1", PROMPT)


@pytest.mark.parametrize(
    ("turn_end_line", "answered_after", "answered_on", "taken_over"),
    [
        ("GATE: decision", timedelta(minutes=1), 1, True),
        ("GATE: decision", timedelta(minutes=1), 8, True),
        ("GATE: approval #7", timedelta(minutes=1), 1, True),
        ("GATE: decision", -timedelta(minutes=1), 1, False),
        ("GATE: hold", timedelta(minutes=1), 1, False),
    ],
    ids=[
        "an-answered-decision",
        "an-answer-on-the-open-pr-that-no-work-item-records",
        "an-answered-approval",
        "an-answer-to-an-earlier-stop",
        "a-hold",
    ],
)
def test_the_runner_takes_over_its_idle_worker_at_a_stop_that_a_recorded_answer_answers(  # noqa: PLR0913 -- the fixtures and the case
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    claude_home: Path,
    database: sqlite3.Connection,
    turn_end_line: str,
    answered_after: timedelta,
    answered_on: int,
    taken_over: bool,
) -> None:
    """PR #7 of `feature-7` wants a yes at tier human. PR #8 of backlog/1 is open, and the work item of
    backlog/1 records no PR. The worker of backlog/1 stopped five minutes ago, and `yesmerge answer`
    recorded the human's answer on #`answered_on` `answered_after` the stop."""
    fake_github.add(7, "feature-7", "OPEN")
    fake_github.add(8, "backlog/1", "OPEN")
    intake = Intake(tier="human", criterion="B list: significant changes in the UI")
    add_work_item(database, NewWorkItem(project_id=1, branch="feature-7", intake=intake, at=datetime.now(UTC)))
    hold_by_a_runner_worker(fake_claude, "idle")
    stopped_at = datetime.now(UTC) - timedelta(minutes=5)
    respond(claude_home, f"The brief.\n{turn_end_line}", stopped_at)
    said_at = stopped_at + answered_after
    answer = NewHumanAnswer(
        project_id=1,
        number=answered_on,
        comment_id=11,
        said_at=said_at,
        words="Keep the flag.",
        said_in_session="s-human",
        body=answer_text(said_at, "Keep the flag."),
        recorded_at=said_at,
    )
    add_answer(database, answer)
    assert launch("backlog/1") == (0 if taken_over else 1)
    ended = f"takeover by runner: idle at {turn_end_line}" if taken_over else None
    assert leases(database)[0] == (1, "backlog/1", "worker-1", "runner", ended)
    assert fake_claude.stopped == (["work0001"] if taken_over else [])


@pytest.mark.parametrize("branch_kind", ["open PR", "backlog issue"])
def test_a_resume_puts_the_comments_since_the_last_prompt_before_the_prompt(  # noqa: PLR0913 -- the fixtures and the case
    fake_claude: FakeClaude,
    fake_github: FakeGithub,
    claude_home: Path,
    tmp_path: Path,
    database: sqlite3.Connection,
    branch_kind: str,
) -> None:
    """The resumed worker's last turn began at the prompt of `last_turn`, and its transcript ends
    three minutes later, after the newer comments. Of the comments on the branch's issue, in the
    conversation of its open PR and on the PR's diff, only those dated at or after `last_turn` go before the
    prompt, the PR's oldest first. The worker may never have read them during the turn. The answer that
    `yesmerge answer` recorded carries the mark of the human's words."""
    branch, issue = ("feature-7", None) if branch_kind == "open PR" else ("backlog/40", 40)
    fake_github.add(7, branch, "OPEN")
    last_turn = Human(claude_home, Path("/src/widget")).says("The task.", minutes_ago=30, session="worker-1", kind="bg")

    def comment(number: int, body: str, minutes: int) -> Comment:
        at = last_turn + timedelta(minutes=minutes)
        return Comment(
            id=number * 100 + minutes, url=COMMENT_URL, body=body, author="msoikis", author_role="OWNER", created_at=at
        )

    def on_diff(body: str, minutes: int) -> DiffComment:
        at = last_turn + timedelta(minutes=minutes)
        return DiffComment(
            id=900 + minutes,
            url=COMMENT_URL,
            in_reply_to_id=None,
            path="a.py",
            line=3,
            original_line=3,
            body=body,
            author="msoikis",
            created_at=at,
            author_role="OWNER",
        )

    newer: dict[int, list[Comment | DiffComment]] = {}
    if issue is not None:
        fake_github.issues[issue] = ("Fix the line", "")
        second = comment(issue, "A second answer.", 1)
        newer[issue] = [second]
        fake_github.conversation[issue] = [comment(issue, "the issue's first comment", -9), second]
    inline = on_diff("Rename this.", 1)
    words = "Put the line at the right end.\nKeep the colour."
    answer = comment(7, answer_text(last_turn, words), 2).model_copy(update={"author": "msoikis-agents"})
    add_answer(
        database,
        NewHumanAnswer(
            project_id=1,
            number=7,
            comment_id=answer.id,
            said_at=last_turn,
            words=words,
            said_in_session="s-human",
            body=answer.body,
            recorded_at=last_turn,
        ),
    )
    newer[7] = [inline, answer]
    fake_github.conversation[7] = [comment(7, "an answer read before", -2), answer]
    fake_github.on_diff[7] = [on_diff("a finding read before", -1), inline]
    claim_bound_to_worker_1(branch)
    fake_claude.list_session("worker-1", "background", os.getpid(), "work0001")
    fake_claude.sessions[-1] |= {"status": "idle", "waitingFor": "permission prompt"}
    respond(claude_home, "GATE: waiting CI", last_turn + timedelta(minutes=3))
    (tmp_path / "config.toml").write_text('human_github_login = "msoikis"\n', encoding="utf-8")
    assert launch(branch) == 0
    prompt = workers.after_the_new_comments(
        newer, PROMPT, HumanMarks(human=HumanAccount(login="msoikis"), answers={answer.id: answer.body})
    )
    assert fake_claude.started[0].arguments == dispatch(branch, "--resume", "worker-1", prompt)
    assert "> > Put the line at the right end.\n> > Keep the colour." in prompt
    assert "Comment on #7 at a.py:3 by msoikis (OWNER, the human)" in prompt
    assert "Comment on #7 by msoikis-agents (OWNER, the human, checked by yesmerge answer)" in prompt
    assert "read before" not in prompt
    assert "first comment" not in prompt


def test_a_stop_that_fails_ends_the_new_lease_writes_a_failed_note_and_starts_no_worker(  # noqa: PLR0913
    fake_claude: FakeClaude, claude_home: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    hold_by_a_runner_worker(fake_claude, "idle")
    respond(claude_home, "GATE: waiting CI", datetime.now(UTC))
    fake_claude.stop_fails = True
    assert launch("backlog/1") == 1
    note = note_of(database, "backlog/1")
    assert note is not None
    assert note[0] == "failed"
    assert note[1].startswith("the holder could not be stopped: `claude stop` exited 1")
    assert note[1] in capsys.readouterr().err
    assert leases(database)[-1] == (2, "backlog/1", None, "runner", f"launch-failed: {note[1]}")
    assert runner_errors() == [("acme/widget", f"backlog/1: launch-failed: {note[1]}", "ERROR")]
    assert fake_claude.started == []


@pytest.mark.parametrize("status", ["busy", "waiting"])
def test_a_launch_takes_over_no_worker_in_a_turn(  # noqa: PLR0913
    fake_claude: FakeClaude, claude_home: Path, database: sqlite3.Connection, status: str
) -> None:
    """The worker is in a turn after a tool call, two hours after its last turn ended at `GATE: done`.
    A pass stops a stalled worker before its launches, so a launch leaves every worker in a turn alone."""
    hold_by_a_runner_worker(fake_claude, status)
    respond(claude_home, "The work.\nGATE: done", datetime.now(UTC) - timedelta(hours=2))
    assert launch("backlog/1") == 1
    assert leases(database) == [(1, "backlog/1", "worker-1", "runner", None)]
    assert (fake_claude.stopped, fake_claude.started) == ([], [])


def test_the_fourth_relaunch_of_the_local_day_writes_a_throttled_note_until_midnight_and_logs_once(
    midday_time: None, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    for minutes in (10, 3, 2, 1):
        past_lease(database, now - timedelta(minutes=minutes))
    assert launch("backlog/1") == 1
    midnight = next_local_day_start(now)
    reason = f"relaunched 3 of 3 times today, next after {local_time(midnight)}"
    assert capsys.readouterr().err == f"yesmerge: backlog/1: {reason}\n"
    assert note_of(database, "backlog/1") == ("throttled", reason)
    assert runner_errors() == [("acme/widget", f"backlog/1: {reason}", "ERROR")]
    assert launch("backlog/1") == 1
    assert runner_errors() == [("acme/widget", f"backlog/1: {reason}", "ERROR")]


def test_launches_by_hand_that_start_no_worker_leave_the_relaunches_of_the_day(
    midday_time: None, fake_claude: FakeClaude, database: sqlite3.Connection
) -> None:
    """Claude Code refuses to start a worker in the worktree four times. The human then removes the cause."""
    fake_claude.start_fails = True
    for _ in range(4):
        assert launch("backlog/1") == 1
    fake_claude.start_fails = False
    assert launch("backlog/1") == 0
    assert note_of(database, "backlog/1") is None
    assert leases(database)[-1] == (5, "backlog/1", "00000001-session", "runner", None)


def test_the_first_refusal_of_the_day_logs_over_another_note_until_the_same_midnight(
    midday_time: None, database: sqlite3.Connection
) -> None:
    """The daily cap's throttled note names the same midnight, and the relaunch cap still logs its
    first refusal."""
    now = datetime.now(UTC)
    for minutes in (10, 3, 2, 1):
        past_lease(database, now - timedelta(minutes=minutes))
    midnight = next_local_day_start(now)
    put_launch_note(
        database,
        LaunchNote(
            project_id=1,
            branch="backlog/1",
            kind="throttled",
            reason=DAILY_CAP_REACHED,
            since=now,
        ),
    )
    assert launch("backlog/1") == 1
    reason = f"relaunched 3 of 3 times today, next after {local_time(midnight)}"
    assert runner_errors() == [("acme/widget", f"backlog/1: {reason}", "ERROR")]


def test_a_launch_by_hand_10_minutes_after_a_relaunch_starts_where_a_pass_is_refused(
    database: sqlite3.Connection,
) -> None:
    """A dry run of the pass's launch refuses backlog/1 within the hour without a note. The command
    starts a worker, whose lease counts as a relaunch in the windows of the next pass."""
    now = datetime.now(UTC)
    past_lease(database, now - timedelta(hours=3))
    past_lease(database, now - timedelta(minutes=10))
    checkout = Path.cwd()
    by_the_pass = runner.Launch(
        database,
        registered_project(database, checkout),
        load_project_config(checkout),
        config.load_machine_config(),
        "backlog/1",
        now,
        worker=None,
        model=MODEL,
    )
    with pytest.raises(YesMergeError, match=f"next after {local_time(now + timedelta(minutes=50))}"):
        runner.start(by_the_pass, None)
    assert launch("backlog/1") == 0
    assert note_of(database, "backlog/1") is None
    assert leases(database)[-1] == (3, "backlog/1", "00000001-session", "runner", None)
    assert runner_errors() == []


@pytest.fixture
def tier_auto_capped_at_two_at_noon(checkout: Path, jerusalem_time: None, midday_time: None) -> None:
    """The project caps tier-auto starts at two a day. The local clock reads noon, so a start minutes ago is
    today's. The fixture requests `jerusalem_time` before `midday_time`, so the noon zone holds also for a
    test that requests this fixture by a mark, which pytest sets up before the module's fixtures."""
    change_settings("acme/widget", {"daily_cap": 2})


@pytest.mark.usefixtures("tier_auto_capped_at_two_at_noon")
def test_the_local_clock_reads_noon_for_a_test_that_requests_the_daily_cap_by_a_mark() -> None:
    assert datetime.now().astimezone().hour == 12


def start_of(  # noqa: PLR0913
    database: sqlite3.Connection, branch: str, tier: Tier | None, acquired_by: AcquiredBy, at: datetime
) -> None:
    """A work item of `branch` at intake tier `tier`, or untiered, whose one lease opened at `at` and
    ended."""
    request = Claim(
        project_id=1,
        branch=branch,
        session_id=f"{branch}-session",
        acquired_by=acquired_by,
        at=at,
        intake=None if tier is None else Intake(tier=tier, criterion="the intake"),
        untiered=tier is None,
    )
    end_lease(database, claim(database, request), "session-gone", at + timedelta(minutes=5))


@pytest.mark.parametrize(
    ("earlier", "refused"),
    [
        ([("auto", "runner", 0), ("auto", "runner", 0)], True),
        ([("auto", "runner", 0), ("auto", "runner", 1)], False),
        ([("auto", "runner", 0), ("auto", "human", 0)], False),
        ([("auto", "runner", 0), ("human", "runner", 0)], False),
    ],
    ids=["two-today", "one-yesterday", "one-by-the-human", "one-at-tier-human"],
)  # fmt: skip
def test_a_new_backlog_work_item_is_refused_once_the_runner_started_the_daily_cap_of_tier_auto_starts_today(  # noqa: PLR0913
    tier_auto_capped_at_two_at_noon: None,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    earlier: list[tuple[Tier, AcquiredBy, int]],
    refused: bool,
) -> None:
    """A start counts by its first lease's day and its intake tier, so a later demotion moves no count."""
    now = datetime.now(UTC)
    for index, (tier, acquired_by, days_ago) in enumerate(earlier):
        start_of(database, f"other/{index}", tier, acquired_by, now - timedelta(days=days_ago))
    insert(
        database,
        "tier_changes",
        {"work_item_id": 1, "tier": "human", "cause": "escalation", "reason": "", "at": utc_text(now)},
    )
    capsys.readouterr()
    if not refused:
        assert launch("backlog/1") == 0
        assert note_of(database, "backlog/1") is None
        return
    assert launch("backlog/1") == 1
    midnight = next_local_day_start(now)
    reason = f"{DAILY_CAP_REACHED}: 2 of 2 starts today opened a PR or still run, next after {local_time(midnight)}"
    assert capsys.readouterr().err == f"yesmerge: backlog/1: {reason}\n"
    assert note_of(database, "backlog/1") == ("throttled", reason)
    assert [branch for _, branch, *_ in leases(database)] == ["other/0", "other/1"]


@pytest.mark.parametrize(
    ("earlier", "refused"),
    [
        ([("backlog/7", None, "runner"), ("backlog/8", "human", "runner")], True),
        ([("backlog/7", None, "runner"), ("other/1", "auto", "runner")], True),
        ([("backlog/7", None, "runner"), ("other/1", "human", "runner")], False),
        ([("backlog/7", None, "runner"), ("backlog/8-notes", "human", "runner")], False),
        ([("backlog/7", None, "runner"), ("backlog/8", None, "human")], False),
    ],
    ids=["two-backlog-starts", "one-backlog-one-auto", "one-tier-human-task", "no-backlog-branch", "one-by-the-human"],
)
@pytest.mark.usefixtures("tier_auto_capped_at_two_at_noon")
def test_the_daily_cap_counts_a_backlog_start_whatever_its_tier_and_refuses_a_new_backlog_work_item(  # noqa: PLR0913
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    earlier: list[tuple[str, Tier | None, AcquiredBy]],
    refused: bool,
) -> None:
    """A backlog start counts whatever its tier, also once its PR gave the work item tier human."""
    now = datetime.now(UTC)
    for branch, tier, acquired_by in earlier:
        start_of(database, branch, tier, acquired_by, now - timedelta(minutes=1))
    insert(
        database,
        "tier_changes",
        {"work_item_id": 1, "tier": "human", "cause": "list", "reason": "", "at": utc_text(now)},
    )
    fake_github.labels[43] = ["tier:human"]
    capsys.readouterr()
    assert launch("backlog/43") == int(refused)
    reason = f"{DAILY_CAP_REACHED}: 2 of 2 starts today opened a PR or still run, next after {local_time(next_local_day_start(now))}"
    assert capsys.readouterr().err == (f"yesmerge: backlog/43: {reason}\n" if refused else "")


@pytest.mark.parametrize(
    ("closed_as", "pr_number", "refused"),
    [("resolved", None, False), ("completed", 51, True), (None, None, True)],
    ids=["closed-without-a-pr", "closed-with-a-pr", "still-running"],
)
@pytest.mark.usefixtures("tier_auto_capped_at_two_at_noon")
def test_a_backlog_start_that_closed_without_a_pr_gives_its_place_in_the_daily_cap_back(  # noqa: PLR0913
    fake_github: FakeGithub,
    database: sqlite3.Connection,
    closed_as: Outcome | None,
    pr_number: int | None,
    refused: bool,
) -> None:
    """The cap counts a start that opened a PR or still runs, so a worker that built nothing frees its place."""
    now = datetime.now(UTC)
    for branch in ("backlog/7", "backlog/8"):
        start_of(database, branch, None, "runner", now - timedelta(minutes=20))
    item = find_open_work_item(database, 1, "backlog/8")
    assert item is not None
    if pr_number is not None:
        set_pr_number(database, item, pr_number)
    if closed_as is not None:
        close_work_item(database, Closing(work_item=item, outcome=closed_as, usage={}, at=now - timedelta(minutes=5)))
    fake_github.labels[43] = ["backlog"]
    assert launch("backlog/43") == int(refused)


@pytest.mark.usefixtures("tier_auto_capped_at_two_at_noon")
def test_at_the_daily_cap_an_urgent_backlog_issue_still_starts_and_counts_toward_the_cap(
    fake_github: FakeGithub, database: sqlite3.Connection
) -> None:
    now = datetime.now(UTC)
    for branch in ("backlog/7", "backlog/8"):
        start_of(database, branch, None, "runner", now - timedelta(minutes=1))
    fake_github.labels[43] = ["backlog", URGENT_LABEL]
    assert launch("backlog/43") == 0
    assert count_runner_starts(database, 1, local_day_start(now)) == 3


def test_at_the_daily_cap_a_relaunch_of_a_tier_auto_work_item_still_starts(
    tier_auto_capped_at_two_at_noon: None, database: sqlite3.Connection
) -> None:
    now = datetime.now(UTC)
    past_lease(database, now - timedelta(hours=2))
    start_of(database, "other/1", "auto", "runner", now - timedelta(minutes=1))
    start_of(database, "other/2", "auto", "runner", now - timedelta(minutes=1))
    assert launch("backlog/1") == 0


def fill_the_worker_cap(fake_claude: FakeClaude, machine: FakeMachine) -> None:
    """Another project's worker runs, and the machine config allows one worker."""
    hold_the_one_worker_slot(fake_claude, os.getpid())


def fill_the_worker_cap_with_a_starting_worker(fake_claude: FakeClaude, machine: FakeMachine) -> None:
    """Another project's worker is bound to its lease and has no process yet, and the machine
    config allows one worker."""
    hold_the_one_worker_slot(fake_claude, None)


def hold_the_one_worker_slot(fake_claude: FakeClaude, pid: int | None) -> None:
    """The project `acme/gadget`, whose `make e2e` is a job, holds the one worker slot of the machine."""
    config.MACHINE_CONFIG_PATH.write_text("worker_cap = 1\n")
    gadget = config.MACHINE_CONFIG_PATH.parent / "gadget"
    (gadget / ".git").mkdir(parents=True)
    (gadget / "yesmerge.toml").write_text('[runner]\njob_command_markers = ["make e2e"]\n')
    with open_database() as connection:
        project, _ = add_project(connection, "acme/gadget", gadget)
        claim(
            connection,
            Claim(
                project_id=project.id,
                branch="gadget/T1",
                session_id="busy-1",
                acquired_by="runner",
                at=datetime.now(UTC),
                intake=INTAKE,
            ),
        )
    fake_claude.list_session("busy-1", "background", pid, "busy0001")


@pytest.mark.parametrize("case", [("make e2e", True), ("make lint", False)], ids=["job", "no-job"])
def test_a_worker_silent_past_the_stall_holds_its_slot_while_its_project_s_job_runs(  # noqa: PLR0913
    fake_claude: FakeClaude,
    claude_home: Path,
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    case: tuple[str, bool],
) -> None:
    """The gadget worker's timeline has been silent for two hours, and the case's job runs under its
    process. Only `make e2e` is a job of the gadget project."""
    job, throttled = case
    hold_the_one_worker_slot(fake_claude, os.getpid())
    timeline = claude_home / "jobs" / "busy0001" / "timeline.jsonl"
    timeline.parent.mkdir(parents=True)
    timeline.write_text(f'{{"at": "{utc_text(datetime.now(UTC) - timedelta(hours=2))}"}}\n')
    table = [
        *processes.process_table(CALL_TIMEOUT),
        ProcessRow(pid=os.getpid() + 1, parent_pid=os.getpid(), started_at=datetime.now(UTC), command=job),
    ]

    def with_the_job(timeout: float) -> list[ProcessRow]:
        return table

    monkeypatch.setattr(processes, "process_table", with_the_job)
    assert launch("backlog/1") == (1 if throttled else 0)
    reason = "the worker cap of 1 is reached: 1 run or are starting"
    assert note_of(database, "backlog/1") == (("throttled", reason) if throttled else None)


@pytest.mark.usefixtures("database")
def test_without_a_worker_cap_a_launch_reads_no_wedge_verdict(
    fake_claude: FakeClaude, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gadget worker runs, and the machine config sets no worker cap. Only the cap check reads
    the count of the workers that run."""
    hold_the_one_worker_slot(fake_claude, os.getpid())
    config.MACHINE_CONFIG_PATH.unlink()

    def unread(*_: object, **__: object) -> NoReturn:
        raise AssertionError("a launch without a worker cap reads no wedge verdict")

    monkeypatch.setattr(machine_reading, "wedge_verdict", unread)
    assert launch("backlog/1") == 0


def raise_the_pressure(fake_claude: FakeClaude, machine: FakeMachine) -> None:
    machine.pressure = MemoryPressure.CRITICAL


def use_the_memory(fake_claude: FakeClaude, machine: FakeMachine) -> None:
    machine.free_bytes = GIGABYTE


@pytest.mark.parametrize(
    "case",
    [
        (fill_the_worker_cap, "worker_cap", "the worker cap of 1 is reached: 1 run or are starting"),
        (
            fill_the_worker_cap_with_a_starting_worker,
            "worker_cap",
            "the worker cap of 1 is reached: 1 run or are starting",
        ),
        (raise_the_pressure, "memory", "the kernel reports memory pressure level 4, critical"),
        (use_the_memory, "memory", "1.0 GB free, needs 3.0 GB"),
    ],
    ids=["worker-cap", "worker-cap-starting-worker", "memory-pressure", "free-memory"],
)
def test_a_busy_machine_throttles_the_launch_and_a_fine_one_settles_the_note(  # noqa: PLR0913
    fake_claude: FakeClaude,
    machine: FakeMachine,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    case: tuple[Callable[[FakeClaude, FakeMachine], None], str, str],
) -> None:
    setup, cause, reason = case
    setup(fake_claude, machine)
    assert launch("backlog/1") == 1
    assert capsys.readouterr().err == f"yesmerge: backlog/1 is throttled: {reason}\n"
    assert note_of(database, "backlog/1") == ("throttled", reason)
    assert blocks(database) == [(cause, None, None, reason)]
    assert leases(database) in ([], [(1, "gadget/T1", "busy-1", "runner", None)])

    config.MACHINE_CONFIG_PATH.unlink(missing_ok=True)
    machine.pressure, machine.free_bytes = MemoryPressure.NORMAL, 64 * GIGABYTE
    assert launch("backlog/1") == 0
    assert note_of(database, "backlog/1") is None


def test_an_open_sign_in_block_refuses_every_launch_until_the_pass_ends_it(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    reason = "the worker of hotfix failed on its sign-in token: Failed to authenticate."
    open_launch_block(database, runner.SIGN_IN_BLOCK, reason, datetime.now(UTC))
    with pytest.raises(runner.MachineRefusalError, match="backlog/1 waits for a sign-in: the worker of hotfix"):
        runner.launch("backlog/1", PROMPT)
    assert leases(database) == []
    assert note_of(database, "backlog/1") is None

    end_launch_block(database, runner.SIGN_IN_BLOCK, datetime.now(UTC))
    assert launch("backlog/1") == 0
    capsys.readouterr()


def blocks(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    return database.execute(
        "SELECT cause, project_id, branch, reason FROM launch_blocks WHERE ended_at IS NULL"
    ).fetchall()


def take_a_sample(five_hour: float | None = None, fable: float | None = None) -> None:
    """A Claude sample taken now, newer than the sample of the fixture, of 10% of the week."""
    now = datetime.now(UTC)
    sample = Sample(
        at=now,
        seven_day_percent=10,
        seven_day_resets_at=now + timedelta(days=3),
        window_started_at=now - timedelta(days=4),
        five_hour_percent=five_hour,
        five_hour_resets_at=None if five_hour is None else now + timedelta(hours=2),
        fable_percent=fable,
    )
    with open_database() as connection:
        add_usage_row(connection, "claude", sample)


def test_a_pacing_refusal_keeps_the_throttled_note_until_the_next_pass_and_a_passing_rule_settles_it(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    earlier = datetime.now(UTC) - timedelta(hours=1)
    note = LaunchNote(project_id=1, branch="backlog/1", kind="throttled", reason="memory", since=earlier)
    put_launch_note(database, note)
    take_a_sample(five_hour=85.0)
    assert launch("backlog/1") == 1
    reason = "five_hour: five-hour usage 85%, ceiling 80%"
    assert capsys.readouterr().err == f"yesmerge: backlog/1 is throttled: {reason}\n"
    kept = find_launch_note(database, 1, "backlog/1")
    assert kept is not None
    assert (kept.kind, kept.reason, kept.since) == ("throttled", reason, earlier)
    assert blocks(database) == [("five_hour", None, None, reason)]
    assert leases(database) == []

    take_a_sample()
    assert launch("backlog/1") == 0
    assert note_of(database, "backlog/1") is None


def test_the_fable_ceiling_refuses_only_the_branch_of_a_launch_on_a_fable_model(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "worker.env").write_text("WORKER_MODEL=claude-fable-5-1\n")
    take_a_sample(fable=95.0)
    with pytest.raises(runner.LaunchRefusedError) as refused:
        runner.launch("backlog/1", PROMPT)
    assert not isinstance(refused.value, runner.MachineRefusalError)
    assert blocks(database) == [("fable", 1, "backlog/1", "fable: Fable usage 95%, ceiling 90%")]


def list_nothing(*arguments: object) -> None:
    """A session list that never shows a worker the fake Claude CLI starts."""


def test_a_worker_that_the_session_list_never_shows_leaves_its_lease_unbound(  # noqa: PLR0913
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "_BIND_READ_INTERVAL_SECONDS", 0.0)
    monkeypatch.setattr(fake_claude, "list_session", list_nothing)
    assert launch("backlog/1") == 1
    assert "the session list does not show worker 00000001;" in capsys.readouterr().err
    assert leases(database) == [(1, "backlog/1", None, "runner", None)]


def test_a_worker_listed_after_its_launch_stopped_waiting_keeps_its_lease_and_refuses_a_second_worker(  # noqa: PLR0913
    tmp_path: Path,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "_BIND_READ_INTERVAL_SECONDS", 0.0)
    list_session = fake_claude.list_session
    monkeypatch.setattr(fake_claude, "list_session", list_nothing)
    assert launch("backlog/1") == 1
    worktree = tmp_path / "worktrees" / "backlog" / "1"
    list_session("late-session", "background", os.getpid(), "00000001", ("backlog/1", worktree))
    database.execute("UPDATE leases SET started_at = ?", (utc_text(datetime.now(UTC) - timedelta(hours=1)),))
    database.commit()
    capsys.readouterr()
    assert launch("backlog/1") == 1
    assert "yesmerge: backlog/1 has the open lease 1" in capsys.readouterr().err
    assert len(fake_claude.started) == 1
    assert leases(database) == [(1, "backlog/1", "late-session", "runner", None)]


def test_a_worker_listed_before_its_process_binds_its_lease(
    fake_claude: FakeClaude, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def list_without_a_process(  # noqa: PLR0913
        session_id: str, kind: str, pid: int | None, short_id: str | None, place: tuple[str, Path] | None
    ) -> None:
        FakeClaude.list_session(fake_claude, session_id, kind, None, short_id, place)

    monkeypatch.setattr(fake_claude, "list_session", list_without_a_process)
    assert launch("backlog/1") == 0
    assert leases(database) == [(1, "backlog/1", "00000001-session", "runner", None)]


@pytest.mark.parametrize(
    "case",
    [
        (
            {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "/opt/yesmerge hook guard"}]}]}},
            "{path} runs a guard that is not the installed",
        ),
        (
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": guard_entry_command()}],
                        }
                    ]
                }
            },
            f"{{path}} runs the guard on a matcher other than {GUARD_MATCHER}; `yesmerge standards install` sets it",
        ),
    ],
    ids=["another-tool", "narrow-matcher"],
)
def test_a_user_settings_file_without_the_installed_guard_refuses_the_launch_before_its_claim(  # noqa: PLR0913
    user_settings: Path,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    case: tuple[dict[str, object], str],
) -> None:
    settings, refusal = case
    user_settings.write_text(json.dumps(settings), encoding="utf-8")
    assert launch("backlog/1") == 1
    assert f"a worker would run without the guard, so none starts: {refusal.format(path=user_settings)}" in (
        capsys.readouterr().err
    )
    assert leases(database) == []
    assert fake_claude.started == []


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (None, "the plugin is not in the plugin cache"),
        (PluginRow(id=PLUGIN_ID, enabled=False, scope="project"), "the settings of {worktree} do not enable it"),
    ],
    ids=["not-in-the-cache", "not-enabled"],
)
def test_without_the_guard_entry_a_worktree_that_does_not_load_the_plugin_refuses_the_start(  # noqa: PLR0913 -- the fixtures and the case
    user_settings: Path,
    tmp_path: Path,
    fake_claude: FakeClaude,
    fake_plugin: FakePlugin,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    row: PluginRow | None,
    reason: str,
) -> None:
    user_settings.write_text("{}", encoding="utf-8")
    fake_plugin.row = row
    worktree = tmp_path / "worktrees" / "backlog" / "1"
    assert launch("backlog/1") == 1
    refusal = f"a worker would run without the guard, so none starts: {reason.format(worktree=worktree)}"
    assert refusal in capsys.readouterr().err
    assert fake_plugin.reads == [worktree]
    assert fake_claude.started == []
    assert str(leases(database)[-1][-1]).startswith(f"launch-failed: {refusal}")


@pytest.mark.usefixtures("database")
def test_without_the_guard_entry_a_worktree_that_loads_the_plugin_starts_its_worker(  # noqa: PLR0913 -- the fixtures and the case
    user_settings: Path, tmp_path: Path, fake_claude: FakeClaude, fake_plugin: FakePlugin
) -> None:
    user_settings.write_text("{}", encoding="utf-8")
    assert launch("backlog/1") == 0
    assert fake_plugin.reads == [tmp_path / "worktrees" / "backlog" / "1"]
    assert len(fake_claude.started) == 1


@pytest.mark.usefixtures("database")
def test_with_the_guard_entry_the_launch_reads_no_plugin_list(fake_plugin: FakePlugin) -> None:
    assert launch("backlog/1") == 0
    assert fake_plugin.reads == []


def push_enabling_settings_to_main(checkout: Path) -> None:
    """Push to `main` of `origin` a commit whose project settings file enables the plugin."""
    (checkout / ".claude").mkdir()
    (checkout / plugin_check.PROJECT_SETTINGS).write_text(json.dumps({"enabledPlugins": {PLUGIN_ID: True}}))
    git(checkout, "add", str(plugin_check.PROJECT_SETTINGS))
    git(checkout, "commit", "--quiet", "--message", "enable the plugin")
    git(checkout, "push", "--quiet", "origin", "main")


def ignore_local_settings(checkout: Path, *, ignored: bool) -> None:
    """Make git of `checkout` ignore the local settings file only when `ignored`, whatever the
    human's own `core.excludesFile` holds."""
    no_excludes = checkout.parent / "no-excludes"
    no_excludes.write_text("")
    git(checkout, "config", "core.excludesFile", str(no_excludes))
    if ignored:
        (checkout / ".git" / "info").mkdir(exist_ok=True)
        (checkout / ".git" / "info" / "exclude").write_text(f"{plugin_check.LOCAL_SETTINGS}\n")


def test_a_branch_older_than_the_enabling_commit_gets_the_plugin_in_its_ignored_local_settings(  # noqa: PLR0913 -- the fixtures of the case
    checkout: Path, tmp_path: Path, fake_claude: FakeClaude, capsys: pytest.CaptureFixture[str]
) -> None:
    git(checkout, "branch", "backlog/1")
    push_enabling_settings_to_main(checkout)
    ignore_local_settings(checkout, ignored=True)
    assert launch("backlog/1") == 0
    worktree = tmp_path / "worktrees" / "backlog" / "1"
    local_settings = worktree / plugin_check.LOCAL_SETTINGS
    assert json.loads(local_settings.read_text()) == {"enabledPlugins": {PLUGIN_ID: True}}
    assert f"enabled {PLUGIN_ID} in {local_settings}, because the branch predates origin/main" in (
        capsys.readouterr().out
    )
    assert ".claude" not in git(worktree, "status", "--porcelain")
    assert len(fake_claude.started) == 1


def test_a_branch_older_than_the_enabling_commit_without_an_ignored_local_settings_file_fails_its_launch(  # noqa: PLR0913 -- the fixtures of the case
    checkout: Path,
    tmp_path: Path,
    fake_claude: FakeClaude,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    git(checkout, "branch", "backlog/1")
    push_enabling_settings_to_main(checkout)
    ignore_local_settings(checkout, ignored=False)
    assert launch("backlog/1") == 1
    worktree = tmp_path / "worktrees" / "backlog" / "1"
    assert f"git does not ignore {plugin_check.LOCAL_SETTINGS}" in capsys.readouterr().err
    assert not (worktree / plugin_check.LOCAL_SETTINGS).exists()
    assert fake_claude.started == []
    assert str(leases(database)[-1][-1]).startswith("launch-failed: the branch of")


def test_the_plugin_key_joins_the_other_local_settings_once(
    checkout: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(checkout, "branch", "backlog/1")
    push_enabling_settings_to_main(checkout)
    ignore_local_settings(checkout, ignored=True)
    worktree = tmp_path / "old-branch"
    git(checkout, "worktree", "add", "--quiet", str(worktree), "backlog/1")
    local_settings = worktree / plugin_check.LOCAL_SETTINGS
    local_settings.parent.mkdir()
    local_settings.write_text(json.dumps({"enabledPlugins": {"other@market": False}, "model": "opus"}))
    plugin_check.enable_on_an_old_branch(worktree, "main", CALL_TIMEOUT)
    capsys.readouterr()
    plugin_check.enable_on_an_old_branch(worktree, "main", CALL_TIMEOUT)
    assert json.loads(local_settings.read_text()) == {
        "enabledPlugins": {"other@market": False, PLUGIN_ID: True},
        "model": "opus",
    }
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("enabled_on_main", [True, False], ids=["branch-after-the-enabling-commit", "no-plugin"])
@pytest.mark.usefixtures("database")
def test_a_branch_whose_settings_match_main_gets_no_local_settings(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path, tmp_path: Path, fake_claude: FakeClaude, enabled_on_main: bool
) -> None:
    if enabled_on_main:
        push_enabling_settings_to_main(checkout)
    ignore_local_settings(checkout, ignored=True)
    assert launch("backlog/1") == 0
    assert not (tmp_path / "worktrees" / "backlog" / "1" / plugin_check.LOCAL_SETTINGS).exists()
    assert len(fake_claude.started) == 1


@pytest.mark.usefixtures("database")
def test_a_config_folder_without_the_guard_entry_checks_the_plugin_though_the_home_file_holds_it(  # noqa: PLR0913 -- the fixtures of the case
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fake_claude: FakeClaude, fake_plugin: FakePlugin
) -> None:
    config_folder = tmp_path / "claude-config"
    config_folder.mkdir()
    (config_folder / "settings.json").write_text("{}")
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(config_folder))
    fake_plugin.row = None
    assert launch("backlog/1") == 1
    assert fake_plugin.reads == [tmp_path / "worktrees" / "backlog" / "1"]
    assert fake_claude.started == []


WRONG_GUARD = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "/opt/yesmerge hook guard"}]}]}}


@pytest.mark.parametrize(
    ("platform", "variable"), [("linux", CLAUDE_CONFIG_VARIABLE), ("windows", "Claude_Config_Dir")]
)
@pytest.mark.parametrize("environment_file", ["worker.env", "project.env"])
def test_a_wrong_guard_entry_in_the_config_folder_of_an_environment_file_refuses_the_launch_before_its_claim(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    database: sqlite3.Connection,
    fake_claude: FakeClaude,
    fake_plugin: FakePlugin,
    capsys: pytest.CaptureFixture[str],
    environment_file: str,
    platform: str,
    variable: str,
) -> None:
    monkeypatch.setattr(worker_start, "current_platform", lambda: platform)
    config_folder = tmp_path / "claude-config"
    config_folder.mkdir()
    (config_folder / "settings.json").write_text(json.dumps(WRONG_GUARD))
    (tmp_path / environment_file).write_text(f"{variable}={config_folder}\n")
    assert launch("backlog/1") == 1
    assert "a worker would run without the guard, so none starts:" in capsys.readouterr().err
    assert leases(database) == []
    assert fake_plugin.reads == []
    assert fake_claude.started == []


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("windows", {CLAUDE_CONFIG_VARIABLE: "/third", "Worker_Name": "one"}),
        ("linux", {CLAUDE_CONFIG_VARIABLE: "/third", "Claude_Config_Dir": "/second", "Worker_Name": "one"}),
    ],
)
def test_only_windows_takes_another_spelling_of_the_config_folder_variable_as_the_variable(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, platform: str, expected: dict[str, str]
) -> None:
    monkeypatch.setattr(worker_start, "current_platform", lambda: platform)
    (tmp_path / "worker.env").write_text(
        f"{CLAUDE_CONFIG_VARIABLE}=/first\nClaude_Config_Dir=/second\n{CLAUDE_CONFIG_VARIABLE}=/third\nWorker_Name=one\n"
    )
    environment = worker_start.machine_worker_environment()
    names = {CLAUDE_CONFIG_VARIABLE, "Claude_Config_Dir", "Worker_Name"}
    assert {name: value for name, value in environment.items() if name in names} == expected


@pytest.mark.usefixtures("database")
def test_the_plugin_check_reads_the_config_folder_of_the_project_file_without_its_other_variables(  # noqa: PLR0913 -- the fixtures of the case
    tmp_path: Path, fake_claude: FakeClaude, fake_plugin: FakePlugin
) -> None:
    config_folder = tmp_path / "claude-config"
    config_folder.mkdir()
    (config_folder / "settings.json").write_text("{}")
    (tmp_path / "project.env").write_text(f'{CLAUDE_CONFIG_VARIABLE}={config_folder}\nWORKER_TOKEN="from-the-file"\n')
    fake_plugin.row = None
    assert launch("backlog/1") == 1
    [environment] = fake_plugin.environments
    assert environment is not None
    assert environment[CLAUDE_CONFIG_VARIABLE] == str(config_folder)
    assert environment["WORKER_TOKEN"] == "from-the-machine-file"
    assert fake_claude.started == []


@pytest.mark.parametrize(
    ("host_folder", "variables_folder", "expected_folder"),
    [
        (None, None, None),
        (None, "/project", "/project"),
        ("/machine", "/project", "/project"),
        ("/machine", None, "/machine"),
    ],
    ids=["no-folder", "project-folder", "project-over-machine", "machine-folder"],
)
def test_the_plugin_check_environment_takes_only_the_config_folder_of_the_variables(
    host_folder: str | None, variables_folder: str | None, expected_folder: str | None
) -> None:
    host_environment = {"PATH": "/bin"} | ({} if host_folder is None else {CLAUDE_CONFIG_VARIABLE: host_folder})
    variables = {"WORKER_TOKEN": "secret"} | (
        {} if variables_folder is None else {CLAUDE_CONFIG_VARIABLE: variables_folder}
    )
    environment = WorkerStart(host_environment, variables, MODEL).plugin_check_environment
    assert environment == {"PATH": "/bin"} | (
        {} if expected_folder is None else {CLAUDE_CONFIG_VARIABLE: expected_folder}
    )


@pytest.mark.usefixtures("database")
def test_a_wrong_guard_entry_in_the_home_file_lets_a_worker_of_another_config_folder_start(  # noqa: PLR0913 -- the fixtures of the case
    user_settings: Path, tmp_path: Path, fake_claude: FakeClaude, fake_plugin: FakePlugin
) -> None:
    user_settings.write_text(json.dumps(WRONG_GUARD), encoding="utf-8")
    config_folder = tmp_path / "claude-config"
    config_folder.mkdir()
    (config_folder / "settings.json").write_text("{}")
    (tmp_path / "worker.env").write_text(f"{CLAUDE_CONFIG_VARIABLE}={config_folder}\n")
    assert launch("backlog/1") == 0
    assert fake_plugin.reads == [tmp_path / "worktrees" / "backlog" / "1"]
    assert len(fake_claude.started) == 1


@pytest.mark.usefixtures("database")
def test_an_unreadable_user_settings_file_refuses_the_launch_and_reads_no_plugin_list(
    user_settings: Path, fake_plugin: FakePlugin, capsys: pytest.CaptureFixture[str]
) -> None:
    user_settings.write_text("{", encoding="utf-8")
    assert launch("backlog/1") == 1
    assert "a worker would run without the guard, so none starts:" in capsys.readouterr().err
    assert fake_plugin.reads == []


@pytest.mark.parametrize(
    ("file_name", "setting"),
    [("worker.env", "[usage] worker_environment_file"), ("project.env", "[runner] environment_file")],
    ids=["machine-file", "project-file"],
)
def test_an_unreadable_environment_file_refuses_the_launch_before_its_claim(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], file_name: str, setting: str
) -> None:
    (tmp_path / file_name).unlink()
    assert launch("backlog/1") == 1
    assert f"{setting} {tmp_path / file_name} cannot be read" in capsys.readouterr().err
    assert leases(database) == []
