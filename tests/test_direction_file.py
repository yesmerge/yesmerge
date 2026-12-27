"""The signals on a file, from `yesmerge backlog file` to the direction issue, the challenger of one
file, from `yesmerge challenge file` to the row, the comment and the printed fates, and the
inventors and the judge. A fake
stands in for GitHub and for each run."""

import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import get_args

import pytest
from conftest import FakeGithub, RegisteredCheckout, git
from test_challenge import FakeRuns, no_comments
from test_codex import FIRST_COUNT, FIRST_TOTAL, META, SOL_TURN, write_rollout

from yesmerge.cli import challenge_file, direction, headless_runs, main
from yesmerge.cli.challenge_designs import SHADOW_CASES
from yesmerge.cli.sql import HIDDEN_TABLES_VARIABLE
from yesmerge.cli.standards import PACKAGE_SKILLS
from yesmerge.config import MachineConfig
from yesmerge.domain.backlog import ItemText, item_body, parse_body, where_paths
from yesmerge.domain.direction import (
    FileCase,
    FileFiring,
    ReportRefusedError,
    file_counts,
    names_path,
    pull_requests_of_subjects,
    read_file_answer,
)
from yesmerge.domain.model_roles import MODEL_OF_ROLE
from yesmerge.models.challenges import (
    Cause,
    ClaimCounts,
    EntryReport,
    NewChallenge,
    NewShadowRanking,
    RankedEntry,
    RankedList,
)
from yesmerge.models.usage import Sample, TokenCounts
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import agent_clis, antigravity, command, github
from yesmerge.store.challenges import add_challenge, add_judge, add_shadow_ranking
from yesmerge.store.connection import open_database
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.usage import add_usage_row
from yesmerge.store.work import add_work_item, set_pr_number

pytestmark = pytest.mark.usefixtures("claude_home", "codex_home")

FILE = "src/widget/shell.py"
NOW = datetime.now(UTC)
#: The Why line of a direction issue that the signal `sequence` filed.
SIGNAL_LINE = f"PR #10 filed #20; PR #11 worked on #20, changed {FILE} and filed #21"
#: The `[direction]` table of a project that seats a Claude inventor and a Codex inventor.
TWO_INVENTOR_SEATS = '[direction]\ninventors = ["claude", "codex"]\n'


@pytest.fixture
def database(  # noqa: PLR0913
    fake_github: FakeGithub, registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> sqlite3.Connection:
    """The registered repository `acme/widget` as the current folder, on the branch `feature`, with the
    inventor seats of Claude and Codex."""
    (registered_checkout.folder / "yesmerge.toml").write_text(TWO_INVENTOR_SEATS, encoding="utf-8")
    git(registered_checkout.folder, "switch", "--quiet", "--create", "feature")
    monkeypatch.setattr(headless_runs, "MATERIAL_ROOT", tmp_path)
    return registered_checkout.connection


def file_issue(fake_github: FakeGithub, *options: str, where: str = FILE, source: str = "a review") -> list[str]:
    """File an issue with `yesmerge backlog file` and return the lines that the measure printed."""
    arguments = ["backlog", "file", "--title", "A finding", "--why", "slow", "--where", where]
    assert main([*arguments, "--source", source, *options]) == 0
    return direction_issues(fake_github)


def direction_issues(fake_github: FakeGithub) -> list[str]:
    """The body of each direction issue that is open."""
    return [
        body
        for number, (_, body) in fake_github.issues.items()
        if "direction" in fake_github.labels[number] and number not in fake_github.closed
    ]


def an_issue(  # noqa: PLR0913
    fake_github: FakeGithub, number: int, where: str = FILE, from_pr: int | None = None, source: str | None = None
) -> None:
    """Backlog issue `number`, created now, whose Where line is `where`. Without `source`, the issue
    has a Source line of its own, which no other issue shares."""
    text = ItemText(why="slow", where=where, source=source or f"the review of issue {number}", from_pr=from_pr)
    fake_github.issues[number] = (f"Issue {number}", item_body(text))
    fake_github.labels[number] = ["backlog"]
    fake_github.created[number] = NOW


@pytest.mark.parametrize(
    ("options", "open_pr", "from_line"),
    [((), True, "**From:** #9"), (("--from-pr", "5"), True, "**From:** #5"), ((), False, None)],
    ids=["the-branch-s-open-pr", "the-named-pr", "no-pr"],
)
@pytest.mark.usefixtures("database")
def test_file_writes_the_from_line_of_the_named_pr_or_of_the_branch_s_open_pr(  # noqa: PLR0913
    fake_github: FakeGithub, options: tuple[str, ...], open_pr: bool, from_line: str | None
) -> None:
    fake_github.add(5, "feature-5", "MERGED")
    if open_pr:
        fake_github.add(9, "feature", "OPEN")
    file_issue(fake_github, *options)
    body = next(body for _, body in fake_github.issues.values())
    assert parse_body(body).from_pr == (None if from_line is None else int(from_line.removeprefix("**From:** #")))
    assert (from_line is not None and f"**Source:** a review\n\n{from_line}\n" in body) or from_line is None


@pytest.mark.usefixtures("database")
def test_an_issue_that_names_no_file_measures_nothing(fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github, "issues_changed_since", None)
    assert file_issue(fake_github, where="none") == []


def sequence(fake_github: FakeGithub, *, agent_filed: bool = True, changed: str = FILE) -> None:
    """Agent-filed issue #20 came from PR #10, and PR #11 on its branch changed `changed`."""
    an_issue(fake_github, 20, from_pr=10 if agent_filed else None)
    fake_github.add(10, "feature-10", "MERGED")
    fake_github.add(11, "backlog/20", "OPEN")
    fake_github.changed_files[11] = [changed, "uv.lock"]


@pytest.mark.usefixtures("database")
def test_an_issue_from_a_pull_request_on_an_agent_filed_issue_fires_the_sequence(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    sequence(fake_github)
    (body,) = file_issue(fake_github, "--from-pr", "11")
    assert parse_body(body).why == f"PR #10 filed #20; PR #11 worked on #20, changed {FILE} and filed #21"
    assert parse_body(body).source == "sequence"
    assert f"signal sequence fired on {FILE}" in capsys.readouterr().out


@pytest.mark.usefixtures("database")
def test_an_issue_on_two_files_where_the_sequence_fires_files_one_direction_issue_on_the_first(
    fake_github: FakeGithub,
) -> None:
    """PR #11 changed both files that issues #20 and #21 name, so the sequence holds on each file."""
    other = "src/widget/other.py"
    sequence(fake_github)
    an_issue(fake_github, 20, where=f"{FILE}, {other}", from_pr=10)
    fake_github.changed_files[11] = [FILE, other]
    (body,) = file_issue(fake_github, "--from-pr", "11", where=f"{FILE}, {other}")
    assert parse_body(body).paths == (FILE,)


@pytest.mark.usefixtures("database")
def test_a_signal_on_a_file_files_one_direction_issue_and_the_next_firing_finds_it(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """The sequence fires at issue #21 and files direction issue #22. Issue #23 fires it again and
    finds the open check."""
    sequence(fake_github)
    capsys.readouterr()
    (body,) = file_issue(fake_github, "--from-pr", "11")
    assert "filed direction issue acme/widget#22" in capsys.readouterr().out
    assert fake_github.issues[22][0] == f"Check the direction of {FILE}"
    assert fake_github.labels[22] == ["direction", "backlog"]
    assert parse_body(body).paths == (FILE,)
    file_issue(fake_github, "--from-pr", "11")
    assert "direction issue #22 checks it already" in capsys.readouterr().out
    assert len(direction_issues(fake_github)) == 1


@pytest.mark.usefixtures("database")
def test_the_counts_of_a_file_start_again_at_the_close_of_its_direction_issue(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """Agent-filed issue #20 was created before direction issue #4 of the file closed, so the next
    issue of its sequence files nothing."""
    sequence(fake_github)
    fake_github.created[20] = NOW - timedelta(hours=2)
    fake_github.issues[4] = (
        f"Check the direction of {FILE}",
        item_body(ItemText(why=SIGNAL_LINE, where=FILE, source="sequence")),
    )
    fake_github.labels[4] = ["direction", "backlog"]
    fake_github.closed[4] = "completed"
    fake_github.closed_at[4] = NOW - timedelta(hours=1)
    file_issue(fake_github, "--from-pr", "11")
    assert "fired" not in capsys.readouterr().out
    assert direction_issues(fake_github) == []


@pytest.mark.parametrize(
    ("agent_filed", "changed", "where"),
    [(False, FILE, FILE), (True, "src/widget/other.py", FILE), (True, "uv.lock", "uv.lock")],
    ids=["the-first-issue-came-from-no-pr", "the-pr-left-the-file-alone", "an-ignored-file"],
)
@pytest.mark.usefixtures("database")
def test_the_sequence_holds_only_an_agent_filed_issue_and_a_file_the_pull_request_changed(  # noqa: PLR0913
    fake_github: FakeGithub, agent_filed: bool, changed: str, where: str
) -> None:
    sequence(fake_github, agent_filed=agent_filed, changed=changed)
    assert file_issue(fake_github, "--from-pr", "11", where=where) == []


@pytest.mark.usefixtures("database")
def test_a_direction_issue_filed_beside_one_with_a_lower_number_drops_itself(fake_github: FakeGithub) -> None:
    """Direction issue #30 names the file, and every list of the first read of the open checks missed
    it, as the read of a command that filed at the same moment does."""
    fake_github.issues[30] = (
        f"Check the direction of {FILE}",
        item_body(ItemText(why=SIGNAL_LINE, where=FILE, source="sequence")),
    )
    fake_github.labels[30] = ["direction", "backlog"]
    fake_github.empty_label_lists["direction"] = github.LABEL_LIST_TRIES
    said = direction.open_check("acme/widget", FileFiring(path=FILE, signal="sequence", line=SIGNAL_LINE), 10)
    assert said == f"dropped acme/widget#31: direction issue #30 checks {FILE} already"
    assert fake_github.closed[31] == "not_planned"


def file_report(answer: str, cause: str, *fates: str) -> tuple[int, str]:
    return 0, "\n".join(
        ("## Verdict", "The issues are ordinary work, likely.", f"ANSWER: {answer}", f"CAUSE: {cause}", *fates)
    )


@pytest.fixture
def direction_issue(database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch) -> int:
    """Open direction issue #40 on the file. Open issues #41 and #42 name the file and wait, closed
    issue #43 names it, and #44 names another file. Issue #45 names the file and waits, and opened 40
    days ago. Issue #46 names the file and carries no label `backlog`, so it is no backlog issue and does
    not wait. Issue #47 names the file, and its worker runs, so the pause never held it. A commit of
    40 days ago added the file with 3 lines, and a merge of PR #7 cut the file to 2 lines."""
    fake_github.issues[40] = (
        f"Check the direction of {FILE}",
        item_body(ItemText(why=SIGNAL_LINE, where=FILE, source="sequence")),
    )
    fake_github.labels[40] = ["direction", "backlog"]
    for number in (41, 42, 43):
        an_issue(fake_github, number, from_pr=7)
    fake_github.closed[43] = "completed"
    an_issue(fake_github, 44, where="src/widget/other.py")
    an_issue(fake_github, 45)
    fake_github.created[45] = NOW - timedelta(days=40)
    an_issue(fake_github, 46)
    fake_github.labels[46] = []
    an_issue(fake_github, 47)
    intake = Intake(tier="auto", criterion="criterion 1: a bug with a confirmed cause")
    add_work_item(database, NewWorkItem(project_id=1, branch="backlog/47", intake=intake, at=NOW))
    fake_github.add(7, "feature-7", "MERGED")
    checkout = Path.cwd()
    (checkout / FILE).parent.mkdir(parents=True)
    (checkout / FILE).write_text("one\ntwo\nthree\n", encoding="utf-8")
    git(checkout, "add", FILE)
    with monkeypatch.context() as dated:
        dated.setenv("GIT_COMMITTER_DATE", f"{NOW - timedelta(days=40):%Y-%m-%dT%H:%M:%S%z}")
        git(checkout, "commit", "--quiet", "--message", "Add the shell")
    (checkout / FILE).write_text("one\ntwo\n", encoding="utf-8")
    git(checkout, "commit", "--quiet", "--all", "--message", "Merge pull request #7 from acme/feature-7")
    return 40


def test_the_challenger_of_a_file_stores_its_answer_posts_it_and_prints_each_fate(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    direction_issue: int,
) -> None:
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = FakeRuns(file_report("change", "code", "ISSUE #41: close", "ISSUE #42: wait", "ISSUE #45: close"))
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "file", str(direction_issue)]) == 0
    prompt = runs.commands[0][-1]
    assert f"- The file `{FILE}` has 2 lines." in prompt
    assert f"- On {NOW - timedelta(days=30):%Y-%m-%d}, before the pull requests below, the file had 3 lines." in prompt
    assert f"- The signal `sequence` fired: {SIGNAL_LINE}" in prompt
    assert "- 5 issues created since " in prompt and ", and 1 of them are closed:" in prompt
    assert "that changed the file: #7" in prompt
    assert "PR #7 filed #41; PR #7 filed #42; PR #7 filed #43" in prompt
    assert "- The open backlog issues that wait for this check of the file: #41, #42, #45" in prompt
    assert f"The path is `{FILE}`.\n" in prompt
    row = database.execute("SELECT kind, signal, path, issue, answer, cause FROM challenges").fetchone()
    assert row == ("file", "sequence", FILE, 40, "change", "code")
    ((number, comment),) = fake_github.comments
    assert (number, comment.splitlines()[0]) == (
        40,
        f"**Challenger {MODEL_OF_ROLE['claude-strong']}** · file `src/widget/shell.py` · answer `change` · cause code",
    )
    out = capsys.readouterr().out
    assert "#41: close\n#42: wait\n#45: close\n" in out
    assert out.splitlines()[-1] == (
        "Invoke the `direction-check` skill, and act on the row `change`, cause `code` of *Act on the answer of the file*."
    )
    assert "| `change`, cause `code` |" in file_answer_table()
    assert list(headless_runs.MATERIAL_ROOT.glob("yesmerge-challenge-*")) == []


def test_a_failed_post_of_the_report_of_a_file_prints_the_fates_and_exits_1_with_the_stored_answer(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    direction_issue: int,
) -> None:
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = FakeRuns(file_report("change", "code", "ISSUE #41: close", "ISSUE #42: wait", "ISSUE #45: close"))
    monkeypatch.setattr(command, "run_to_log", runs)
    fake_github.writes_fail = True
    assert main(["challenge", "file", str(direction_issue)]) == 1
    (answer,) = database.execute("SELECT id FROM challenges").fetchone()
    printed = capsys.readouterr()
    assert "#41: close\n#42: wait\n#45: close\n" in printed.out
    assert f"the comment on #{direction_issue} was not posted" in printed.err
    assert f"error: the challenger's report did not reach #{direction_issue} in full" in printed.err
    assert f"WHERE id = {answer}" in printed.err


def test_two_failed_runs_of_the_challenger_of_a_file_post_both_logs_and_store_no_row(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    direction_issue: int,
) -> None:
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = FakeRuns(
        file_report("change", "code", "ISSUE #41: go"), file_report("keep", "code", "ISSUE #41: go", "ISSUE #42: go")
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "file", str(direction_issue)]) == 1
    last_line = capsys.readouterr().out.splitlines()[-1]
    assert last_line == (
        "Invoke the `direction-check` skill, and act on the row `two runs of the challenger failed:` of "
        "*Act on the answer of the file*."
    )
    assert f"| {challenge_file.FAILED_RUNS_ROW} |" in file_answer_table()
    assert database.execute("SELECT COUNT(*) FROM challenges").fetchone() == (0,)
    failed = database.execute("SELECT kind, signal, path, issue, failure FROM failed_challenge_runs ORDER BY id")
    assert failed.fetchall() == [
        ("file", "sequence", FILE, 40, "the report has no ISSUE line for #42, #45"),
        ("file", "sequence", FILE, 40, "the answer keep names the cause code"),
    ]
    ((number, comment),) = fake_github.comments
    assert number == 40
    logs = Path.cwd() / ".git" / "challenges" / "file-40"
    assert comment.splitlines()[2:] == [
        f"- the report has no ISSUE line for #42, #45, logs `{logs / 'run-1.log'}` and `{logs / 'run-1.log.err'}`",
        f"- the answer keep names the cause code, logs `{logs / 'run-2.log'}` and `{logs / 'run-2.log.err'}`",
    ]


def test_the_material_holds_the_pull_requests_the_earlier_reports_and_the_evidence(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    direction_issue: int,
) -> None:
    """An earlier challenger of the file answered "keep", and the project names one evidence file."""
    checkout = Path.cwd()
    (checkout / "yesmerge.toml").write_text('[direction]\nevidence = ["logs/run.log"]\n', encoding="utf-8")
    (checkout / "logs").mkdir()
    (checkout / "logs" / "run.log").write_text("a failure in real use\n", encoding="utf-8")
    add_challenge(database, earlier_file_answer())
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = FakeRuns(file_report("keep", "none"))
    seen: dict[str, str] = {}

    def reading_the_material(  # noqa: PLR0913 -- the signature of `run_to_log`
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
        error_log: Path | None = None,
    ) -> int:
        found = re.search(r"The folder `([^`]+)`", started[-1])
        assert found is not None
        material = Path(found[1])
        for name in ("earlier_reports.md", "evidence/run.log", "pull_requests/7.md", "issues.md"):
            seen[name] = (material / name).read_text(encoding="utf-8")
        return runs(started, folder, environment, log, purpose=purpose, error_log=error_log)

    monkeypatch.setattr(command, "run_to_log", reading_the_material)
    assert main(["challenge", "file", str(direction_issue)]) == 0
    last_line = capsys.readouterr().out.splitlines()[-1]
    assert last_line == f"keep: {challenge_file.KEEP_STEP.format(issue=direction_issue)}."
    assert seen["earlier_reports.md"].startswith(
        f"## Report 1: file on file `{FILE}`, direction issue #39, signal `sequence`"
    )
    assert seen["evidence/run.log"] == "a failure in real use\n"
    assert seen["pull_requests/7.md"].startswith("# Pull request #7 by acme (OWNER): PR 7")
    assert [line for line in seen["issues.md"].splitlines() if line.startswith("# #")] == [
        "# #41 by acme (OWNER): Issue 41",
        "# #42 by acme (OWNER): Issue 42",
        "# #43 by acme (OWNER): Issue 43",
        "# #45 by acme (OWNER): Issue 45",
        "# #46 by acme (OWNER): Issue 46",
        "# #47 by acme (OWNER): Issue 47",
    ]


def file_answer_table() -> str:
    """The section of the skill whose table says what the session does on each answer of a file."""
    skill = (PACKAGE_SKILLS / "direction-check" / "SKILL.md").read_text(encoding="utf-8")
    return skill.split(f"\n## {challenge_file.FILE_SECTION}\n", 1)[1].split("\n## ", 1)[0]


def test_the_printed_step_of_keep_is_the_step_of_the_row_keep_of_the_skill_on_a_file() -> None:
    table = file_answer_table()
    step = challenge_file.KEEP_STEP.format(issue="<issue>")
    assert f"\n{step[0].upper()}{step[1:]}.\n" in table
    assert "| `keep` | Close the direction issue. |" in table
    assert step.startswith("close the direction issue")


@pytest.mark.parametrize("cause", get_args(Cause))
def test_the_printed_row_of_each_cause_of_a_change_is_a_row_of_the_skill(cause: Cause) -> None:
    assert f"| {challenge_file.CHANGE_ROW_OF_CAUSE[cause]} |" in file_answer_table()


def earlier_file_answer() -> NewChallenge:
    return NewChallenge(
        project_id=1,
        kind="file",
        work_item_id=None,
        signal="sequence",
        path=FILE,
        issue=39,
        model=OPUS,
        session_id=None,
        answer="keep",
        cause=None,
        outside_path=None,
        report="The issues were ordinary work.",
        started_at=NOW - timedelta(days=3),
        ended_at=NOW - timedelta(days=3),
    )


def test_a_missing_evidence_file_stops_the_check_before_any_run(  # noqa: PLR0913
    fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], direction_issue: int
) -> None:
    (Path.cwd() / "yesmerge.toml").write_text('[direction]\nevidence = ["logs/run.log"]\n', encoding="utf-8")
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = FakeRuns()
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "file", str(direction_issue)]) == 1
    # The refusal names the file by its path in the checkout, in the form of this platform.
    assert f"{Path('logs/run.log')} of [direction] evidence does not exist" in capsys.readouterr().err
    assert runs.commands == []
    assert list(headless_runs.MATERIAL_ROOT.glob("yesmerge-challenge-*")) == []


@pytest.mark.usefixtures("database")
def test_the_challenger_and_the_close_refuse_an_issue_that_is_no_direction_issue(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    an_issue(fake_github, 50)
    fake_github.issues[51] = (
        "Check two files",
        item_body(ItemText(why=SIGNAL_LINE, where="a.py, b.py", source="sequence")),
    )
    fake_github.labels[51] = ["direction", "backlog"]
    assert main(["challenge", "file", "50"]) == 1
    assert main(["challenge", "close", "50", "--note", "keep"]) == 1
    assert capsys.readouterr().err.count("acme/widget#50 is no") == 2
    assert main(["challenge", "file", "51"]) == 1
    assert "acme/widget#51 names no one file in its Where line" in capsys.readouterr().err
    assert fake_github.closed == {}


@pytest.mark.usefixtures("database")
def test_the_close_posts_the_note_and_closes_the_direction_issue_as_completed(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[40] = (
        f"Check the direction of {FILE}",
        item_body(ItemText(why=SIGNAL_LINE, where=FILE, source="sequence")),
    )
    fake_github.labels[40] = ["direction", "backlog"]
    assert main(["challenge", "close", "40", "--note", "keep: ordinary work"]) == 0
    assert capsys.readouterr().out == "closed acme/widget#40: keep: ordinary work\n"
    assert (fake_github.comments, fake_github.closed) == ([(40, "keep: ordinary work")], {40: "completed"})


def direction_issue_40(fake_github: FakeGithub) -> None:
    fake_github.issues[40] = (
        f"Check the direction of {FILE}",
        item_body(ItemText(why=SIGNAL_LINE, where=FILE, source="sequence")),
    )
    fake_github.labels[40] = ["direction", "backlog"]


def ranked_judge(database: sqlite3.Connection, issue: int | None) -> int:
    """Store an inventor's report and a judge's list of two entries on direction issue `issue`, or on
    a run with `--path` when `issue` is None, and return the judge's id."""
    inventor = add_challenge(
        database, earlier_file_answer().model_copy(update={"kind": "inventor", "answer": None, "issue": issue})
    )
    judge = earlier_judge().model_copy(update={"issue": issue})
    entries = [
        RankedEntry(rank=rank, title=title, kind="symptom", untested=False, reports=[EntryReport(letter="A", place=1)])
        for rank, title in [(1, "Keep the design"), (2, "Move the rule")]
    ]
    ranked = RankedList(entries=entries, claims=[ClaimCounts(letter="A", confirmed=1, wrong=0, not_checkable=0)])
    return add_judge(database, judge, ranked, {"A": inventor.id}).id


def chosen_ranks(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    return database.execute("SELECT judge_id, rank FROM ranked_choices ORDER BY judge_id").fetchall()


@pytest.mark.parametrize(("entry", "rank"), [("2", 2), ("none", None)], ids=["an-entry", "no-entry"])
def test_the_close_records_the_human_s_choice_of_the_newest_ranked_judge(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    entry: str,
    rank: int | None,
) -> None:
    direction_issue_40(fake_github)
    ranked_judge(database, 40)
    newest = ranked_judge(database, 40)
    add_challenge(database, earlier_judge().model_copy(update={"issue": 40}))
    assert main(["challenge", "close", "40", "--note", "move the rule", "--entry", entry]) == 0
    words = "no entry" if rank is None else f"the entry of rank {rank}"
    assert capsys.readouterr().out == (
        f"recorded the human's choice of the judge's answer {newest}: {words}\nclosed acme/widget#40: move the rule\n"
    )
    assert chosen_ranks(database) == [(newest, rank)]
    assert fake_github.closed == {40: "completed"}


@pytest.mark.parametrize(
    ("options", "judged", "refusal"),
    [
        ((), True, "the judge's answer 2 ranked the designs of acme/widget#40, and the human's choice is not recorded"),
        (("--entry", "3"), True, "the ranked list of the judge's answer 2 holds no entry of rank 3"),
        (("--entry", "1"), False, "no judge ranked the designs of acme/widget#40; leave out --entry"),
    ],
    ids=["no-choice", "a-rank-the-list-lacks", "no-ranked-judge"],
)
def test_the_close_refuses_a_missing_or_a_wrong_choice_and_leaves_the_issue_open(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    options: tuple[str, ...],
    judged: bool,
    refusal: str,
) -> None:
    direction_issue_40(fake_github)
    if judged:
        ranked_judge(database, 40)
    assert main(["challenge", "close", "40", "--note", "move the rule", *options]) == 1
    assert refusal in capsys.readouterr().err
    assert (chosen_ranks(database), fake_github.comments, fake_github.closed) == ([], [], {})


def test_a_recorded_choice_lets_a_close_with_the_same_entry_pass_and_refuses_another_choice(
    database: sqlite3.Connection, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    path_judge = ranked_judge(database, None)
    assert main(["challenge", "choice", str(path_judge), "--entry", "1"]) == 0
    assert (
        capsys.readouterr().out
        == f"recorded the human's choice of the judge's answer {path_judge}: the entry of rank 1\n"
    )
    assert main(["challenge", "choice", str(path_judge), "--entry", "2"]) == 1
    assert f"the judge's answer {path_judge} holds the human's choice already" in capsys.readouterr().err
    unranked = add_challenge(database, earlier_judge()).id
    for answer in (1, unranked):
        assert main(["challenge", "choice", str(answer), "--entry", "none"]) == 1
        assert f"answer {answer} is no answer of a judge that stored its ranked list" in capsys.readouterr().err
    direction_issue_40(fake_github)
    issue_judge = ranked_judge(database, 40)
    assert main(["challenge", "choice", str(issue_judge), "--entry", "none"]) == 0
    assert main(["challenge", "close", "40", "--note", "keep", "--entry", "1"]) == 1
    assert f"the judge's answer {issue_judge} holds the human's choice already: no entry" in capsys.readouterr().err
    assert fake_github.closed == {}
    assert main(["challenge", "close", "40", "--note", "keep", "--entry", "none"]) == 0
    assert chosen_ranks(database) == [(path_judge, 1), (issue_judge, None)]
    assert fake_github.closed == {40: "completed"}


@pytest.mark.parametrize(
    ("lines", "refusal"),
    [
        (("ANSWER: keep", "CAUSE: design", "ISSUE #41: go"), "the answer keep names the cause design"),
        (("ANSWER: change", "CAUSE: none", "ISSUE #41: go"), "the answer change names the cause none"),
        (("ANSWER: change", "CAUSE: luck", "ISSUE #41: go"), "the cause 'luck', which is no cause"),
        (("ANSWER: keep", "CAUSE: none", "ISSUE #41: go", "ISSUE #9: go"), "the fate of #9, which does not wait"),
        (("ANSWER: keep", "CAUSE: none", "ISSUE #41: later"), "the fate 'later'"),
        (("ANSWER: keep", "CAUSE: none", "ISSUE #41: wait"), "the answer keep gives #41 a fate other than go"),
        (("ANSWER: change", "CAUSE: code"), "the report has no ISSUE line for #41"),
        (("ANSWER: keep, apply the fix", "CAUSE: none", "ISSUE #41: go"), "does not fit a file"),
        (("CAUSE: none", "ISSUE #41: go"), "the report has no ANSWER: line"),
    ],
)
def test_the_reader_refuses_answer_lines_that_do_not_fit_a_file(lines: tuple[str, ...], refusal: str) -> None:
    with pytest.raises(ReportRefusedError, match=refusal):
        read_file_answer("\n".join(lines), [41])


def test_the_reader_reads_the_answer_the_cause_and_each_fate() -> None:
    answer = read_file_answer(
        "- `ANSWER: change`\n- `CAUSE: Requirement`\n- `ISSUE #42: Close`\nISSUE #41: wait", [41, 42]
    )
    assert (answer.answer, answer.cause, answer.fates) == ("change", "requirement", {41: "wait", 42: "close"})


@pytest.mark.parametrize("fates", [(), ("ISSUE #41: go",)], ids=["no ISSUE line", "one ISSUE line"])
def test_a_keep_gives_every_waiting_issue_the_fate_go(fates: tuple[str, ...]) -> None:
    answer = read_file_answer("\n".join(("ANSWER: keep", "CAUSE: none", *fates)), [41, 42])
    assert (answer.answer, answer.cause, answer.fates) == ("keep", None, {41: "go", 42: "go"})


def test_the_pull_requests_of_a_file_come_from_merge_and_squash_subjects() -> None:
    subjects = [
        "Merge pull request #12 from acme/x",
        "Raise the gap (#11)",
        "a commit",
        "Merge pull request #12 from y",
    ]
    assert pull_requests_of_subjects(subjects) == [12, 11]


def test_the_counts_say_when_the_checkout_holds_no_such_file() -> None:
    case = FileCase(
        path=FILE,
        lines=None,
        lines_before=None,
        signal="sequence",
        signal_line=SIGNAL_LINE,
        since=NOW,
        issues=(),
        pull_requests=(),
        waiting=(),
    )
    counts = file_counts(case)
    assert counts.splitlines()[:2] == [
        f"- The file `{FILE}` does not exist in the checkout.",
        f"- On {NOW:%Y-%m-%d}, before the pull requests below, the file did not exist.",
    ]
    assert counts.splitlines()[-1] == "- The open backlog issues that wait for this check of the file: none"


@pytest.mark.parametrize(
    ("where", "paths"),
    [
        ("`yesmerge.cli.direction.open_check`", ()),
        ("src/a.py:42 and uv.lock", ("src/a.py", "uv.lock")),
        ("yesmerge review launch, which writes <vendor>_launch.json", ()),
        ("src/yesmerge/cli complete", ()),
        (".pre-commit-config.yaml, value .5 here, e.g. this", (".pre-commit-config.yaml",)),
        ("docs/*.md and src/**/*.py", ()),
    ],
)
def test_a_where_line_reads_file_paths_and_no_module_name(where: str, paths: tuple[str, ...]) -> None:
    assert where_paths(where) == paths


FABLE, SOL, OPUS, GEMINI = (
    MODEL_OF_ROLE[role] for role in ("claude-strongest", "codex-strong", "claude-strong", "gemini-strong")
)
CHALLENGER_REPORT = "The design of the file cannot reach its goal."
#: The key of `RunsByModel` for the judge's runs, which share their model with the Claude inventor's runs.
JUDGE = "judge"
#: The purpose of the judge's runs, by which `RunsByModel` tells them from the Claude inventor's runs.
JUDGE_PURPOSE = "the design run judge"
#: The key of `RunsByModel` for the shadow run, whose model is the Claude inventor's model too.
SHADOW = "shadow"
#: The purpose of the shadow run, by which `RunsByModel` tells it from the Claude inventor's runs.
SHADOW_PURPOSE = "the design run shadow"
#: The report of the shadow run, whose first entry is "Move the rule".
SHADOW_REPORT = (
    "Shadow ranked\n\n## Data\n\n```json\n"
    '{"entries": [{"rank": 1, "title": "Move the rule", "kind": "cause"}, '
    '{"rank": 2, "title": "Keep the design", "kind": "symptom"}]}\n```\n'
)


class RunsByModel:
    """The runs as `run_to_log` would start them, for runs that start at the same time. The class picks
    each run by the model of the command line, a judge's run by its purpose, under the key `JUDGE`, and
    the shadow run by its purpose, under the key `SHADOW`. The shadow run answers `SHADOW_REPORT` unless
    `runs` gives its runs. Each run records its prompt, its time limit and the material files it could read. A run given as an
    error raises the error, such as a run killed at its time limit."""

    def __init__(
        self,
        runs: dict[str, list[tuple[int, str] | command.RunTimedOutError]],
        *,
        usage: bool = False,
        codex_sessions: Path | None = None,
    ) -> None:
        """With `usage`, each Claude session gets one usage record of 1,234 tokens. With
        `codex_sessions`, each Codex run names a session id in its log, and gets a rollout of
        16,218 tokens in that folder."""
        self.usage = usage
        self.codex_sessions = codex_sessions
        self.runs: dict[str, list[tuple[int, str] | command.RunTimedOutError]] = {SHADOW: [(0, SHADOW_REPORT)]}
        self.runs |= {model: list(each) for model, each in runs.items()}
        self.prompts: dict[str, list[str]] = {}
        self.time_limits: dict[str, list[float | None]] = {}
        self.seen: dict[str, dict[str, str]] = {}
        self.hidden_tables: dict[str, str | None] = {}
        self.lock = threading.Lock()

    def __call__(  # noqa: PLR0913 -- the signature of `run_to_log`
        self,
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
        error_log: Path | None = None,
    ) -> int:
        model = started[started.index("-m" if started[0] == "codex" else "--model") + 1]
        # An `agy` run takes its prompt after `--print`, and every other run as its last argument.
        prompt = started[2] if started[0] == "agy" else started[-1]
        found = re.search(r"The folder `([^`]+)`", prompt)
        assert found is not None
        key = {JUDGE_PURPOSE: JUDGE, SHADOW_PURPOSE: SHADOW}.get(purpose.name, model)
        with self.lock:
            self.prompts.setdefault(key, []).append(prompt)
            self.time_limits.setdefault(key, []).append(time_limit)
            self.seen[key] = {path.name: path.read_text(encoding="utf-8") for path in Path(found[1]).glob("*.md")}
            self.hidden_tables[key] = environment.get(HIDDEN_TABLES_VARIABLE)
            run = self.runs[key].pop(0)
        if isinstance(run, command.RunTimedOutError):
            # `run_to_log` opens both logs before it starts the program.
            log.write_text("", encoding="utf-8")
            if error_log is not None:
                error_log.write_text("", encoding="utf-8")
            raise run
        exit_status, report = run
        if self.usage and started[0] == "claude":
            session = started[started.index("--session-id") + 1]
            with open_database() as connection:
                connection.execute(
                    "INSERT INTO usage_attributions VALUES (?, ?, ?, ?, ?, '', 1000, 234, 0, 0, NULL, NULL, NULL, NULL)",
                    (session, session, NOW.isoformat(), datetime.now(UTC).isoformat(), model),
                )
        if "-o" in started:
            Path(started[started.index("-o") + 1]).write_text(report, encoding="utf-8")
            log.write_text("", encoding="utf-8")
            assert error_log is not None, "an inventor's run writes its standard error beside its log"
            error_log.write_text("", encoding="utf-8")
            if self.codex_sessions is not None:
                session = str(uuid.uuid4())
                error_log.write_text(f"session id: {session}\n", encoding="utf-8")
                write_rollout(self.codex_sessions, session, META, SOL_TURN.replace("gpt-5.6-sol", model), FIRST_COUNT)
        elif started[0] == "agy" and report == AGY_QUOTA:
            log.write_text(f"{AGY_QUOTA_ANSWER}\n", encoding="utf-8")
            assert error_log is not None, "an inventor's run writes its standard error beside its log"
            error_log.write_text("error: Individual quota reached.\n", encoding="utf-8")
        elif started[0] == "agy" and report:
            log.write_text(f"{gemini_answer(model, report)}\n", encoding="utf-8")
            assert error_log is not None, "an inventor's run writes its standard error beside its log"
            error_log.write_text("", encoding="utf-8")
        elif started[0] == "claude":
            # A Claude run prints a stream of JSON lines. The text format printed the result and a line end.
            log.write_text(json.dumps({"type": "result", "result": report.removesuffix("\n")}) + "\n", encoding="utf-8")
        else:
            log.write_text(report, encoding="utf-8")
        return exit_status


#: The report of a run of `RunsByModel` that stops at the usage limit, with the answer that `agy` 1.5.9 printed
#: on the empty Argon week on 2026-11-16.
AGY_QUOTA = "<quota>"
AGY_QUOTA_ANSWER = json.dumps(
    {
        "conversation_id": "conversation-quota",
        "status": "ERROR",
        "error": "Individual quota reached. Please upgrade your subscription to increase your limits.",
        "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0},
    }
)
#: The tokens of the answer of each `agy` run of `RunsByModel`.
GEMINI_TOKENS = TokenCounts(input=100, output=20, cache_read=5)


def gemini_answer(model: str, report: str) -> str:
    """The answer that an `agy` run prints, with `report` by the report schema and `GEMINI_TOKENS`."""
    answer = {
        "conversation_id": f"conversation-{model}",
        "status": "SUCCESS",
        "structured_output": {"report": report},
        "usage": {"input_tokens": 100, "output_tokens": 20, "cache_read_tokens": 5},
    }
    return json.dumps(answer)


def judge_with_data(text: str, letters: str) -> str:
    """A judge's report: `text`, then the part Data. Every report of `letters` proposed the entry of
    rank 1, and report A put it first. Report A alone proposed the entry of rank 2, as its second."""
    first = [{"letter": letter, "place": 1 if letter == "A" else None} for letter in letters]
    entries = [
        {"rank": 1, "title": "Keep the design", "kind": "symptom", "untested": False, "reports": first},
        {
            "rank": 2,
            "title": "Move the rule",
            "kind": "cause",
            "untested": True,
            "reports": [{"letter": "A", "place": 2}],
        },
    ]
    claims = [
        {"letter": letter, "confirmed": index + 3, "wrong": index, "not_checkable": 1}
        for index, letter in enumerate(letters)
    ]
    return f"{text}\n\n## Data\n\n```json\n{json.dumps({'entries': entries, 'claims': claims})}\n```\n"


def ranked_rows(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    """The rows of the judge's ranked list: per entry, its rank, title, kind and mark, then per report
    that proposed it, the report's row, the place and the three claim counts."""
    return database.execute(
        "SELECT ranked_entries.rank, title, kind, untested, report_id, place, claims_confirmed, claims_wrong, "
        "claims_not_checkable FROM ranked_entries JOIN ranked_entry_reports USING (judge_id, rank) "
        "JOIN judged_reports USING (judge_id, letter) ORDER BY ranked_entries.rank, report_id"
    ).fetchall()


def earlier_judge() -> NewChallenge:
    """An earlier judge's row on the file, whose report ends with the key of its reports."""
    report = f"Ranked before.\n\n## The reports\n\n- Report A: inventor {FABLE}, answer 9\n"
    return earlier_file_answer().model_copy(update={"kind": "judge", "answer": None, "report": report})


def challenger_answer(database: sqlite3.Connection, **changes: object) -> int:
    """Store a "change" of the challenger of the file on direction issue #40, and return its id."""
    answer = earlier_file_answer().model_copy(
        update={"issue": 40, "answer": "change", "cause": "design", "report": CHALLENGER_REPORT, **changes}
    )
    return add_challenge(database, answer).id


def codex_is_out(database: sqlite3.Connection) -> None:
    add_usage_row(
        database,
        "codex",
        Sample(
            at=NOW,
            seven_day_percent=90,
            seven_day_resets_at=NOW + timedelta(days=6),
            window_started_at=NOW - timedelta(days=1),
            five_hour_percent=None,
            five_hour_resets_at=None,
            fable_percent=None,
        ),
    )


def test_the_inventors_and_the_judge_of_a_file_store_three_rows_and_post_the_ranked_list(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    direction_issue: int,
    codex_home: Path,
) -> None:
    add_challenge(database, earlier_judge())
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    judge = judge_with_data("Ranked", "ABC")
    runs = RunsByModel(
        {FABLE: [(0, "Fable designs\n")], SOL: [(0, "Sol designs")], JUDGE: [(0, judge)]},
        usage=True,
        codex_sessions=codex_home,
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    hidden = ",".join(headless_runs.DESIGNS_HIDDEN_TABLES)
    assert runs.hidden_tables == {FABLE: hidden, SOL: hidden, JUDGE: hidden, SHADOW: hidden}
    for inventor in (FABLE, SOL):
        (prompt,) = runs.prompts[inventor]
        assert f"The path is `{FILE}`." in prompt and f"- The file `{FILE}` has 2 lines." in prompt
        assert runs.seen[inventor]["earlier_reports.md"] == "", "neither the challenger nor the earlier judge shows"
    judged = {name: text for name, text in runs.seen[JUDGE].items() if name.startswith("report_")}
    assert sorted(judged.values()) == sorted(["Fable designs\n", "Sol designs", CHALLENGER_REPORT])
    assert "The reports are `report_A.md`, `report_B.md` and `report_C.md`" in runs.prompts[JUDGE][0]
    assert "One report comes from a challenger" in runs.prompts[JUDGE][0]
    rows = database.execute(
        "SELECT kind, model, path, issue, signal, usage FROM challenges WHERE id > ?", (challenger,)
    )
    assert rows.fetchall() == [
        ("inventor", FABLE, FILE, 40, "sequence", None),
        ("inventor", SOL, FILE, 40, "sequence", json.dumps({SOL: FIRST_TOTAL.model_dump()}, separators=(",", ":"))),
        ("judge", FABLE, FILE, 40, "sequence", None),
    ]
    assert database.execute("SELECT count(*) FROM failed_challenge_runs").fetchone() == (0,)
    judge_report = database.execute("SELECT report FROM challenges WHERE kind = 'judge' ORDER BY id DESC").fetchone()[0]
    authors = {f"inventor {FABLE}, answer 3": "Fable designs\n", f"inventor {SOL}, answer 4": "Sol designs"}
    authors[f"challenger {OPUS}, answer 2"] = CHALLENGER_REPORT
    letters: dict[str, str] = {}
    for letter, author in re.findall(r"^- Report (\w): (.+)$", judge_report, re.MULTILINE):
        assert judged[f"report_{letter}.md"] == authors[author]
        letters[author] = letter
    ids = {letter: int(author.rsplit(" ", 1)[1]) for author, letter in letters.items()}
    a, b, c = (ids[letter] for letter in "ABC")
    assert ranked_rows(database) == sorted(
        [(1, "Keep the design", "symptom", 0, a, 1, 3, 0, 1), (2, "Move the rule", "cause", 1, a, 2, 3, 0, 1)]
        + [
            (1, "Keep the design", "symptom", 0, b, None, 4, 1, 1),
            (1, "Keep the design", "symptom", 0, c, None, 5, 2, 1),
        ],
        key=lambda row: (row[0], row[4]),
    )
    assert database.execute("SELECT DISTINCT judge_id FROM judged_reports").fetchall() == [(5,)]
    assert [number for number, _ in fake_github.comments] == [40, 40, 40]
    (judge, *inventors) = [comment for _, comment in fake_github.comments]
    assert judge.startswith(f"**Judge {FABLE}** · path `{FILE}` · 2 inventors\n\nRanked\n\n## The reports\n")
    assert sorted(inventors) == sorted(
        f"**Inventor {model}** · report {letters[f'inventor {model}, answer {answer}']} · path `{FILE}`\n\n{report}"
        for model, answer, report in [(FABLE, 3, "Fable designs\n"), (SOL, 4, "Sol designs")]
    )
    out = capsys.readouterr().out
    assert f"tokens: {FABLE} 1,234; {SOL} {FIRST_TOTAL.total:,}; {FABLE} 1,234\n" in out
    assert "the judge's report is answer 5" in out
    assert list(headless_runs.MATERIAL_ROOT.glob("yesmerge-challenge-*")) == []


def shadow_rows(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    """The judge, the model, the report and the first entry of each stored shadow run."""
    return database.execute(
        "SELECT judge_id, model, report, first_title, first_kind FROM shadow_rankings ORDER BY id"
    ).fetchall()


@pytest.mark.usefixtures("direction_issue")
def test_the_shadow_run_reads_the_challenger_s_report_and_its_list_waits_unread_beside_the_judge_s(  # noqa: PLR0913 -- the fixtures of the case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel(
        {FABLE: [(0, "Fable designs")], SOL: [(0, "Sol designs")], JUDGE: [(0, judge_with_data("R", "ABC"))]}
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    (prompt,) = runs.prompts[SHADOW]
    assert f"The path is `{FILE}`." in prompt and "`challenger_report.md`" in prompt
    assert sorted(runs.seen[SHADOW]) == ["challenger_report.md", "commits.md", "earlier_reports.md", "issues.md"]
    assert runs.seen[SHADOW]["challenger_report.md"] == CHALLENGER_REPORT
    assert "challenger_report.md" not in runs.seen[JUDGE] and "challenger_report.md" not in runs.seen[FABLE]
    (judge,) = database.execute("SELECT id FROM challenges WHERE kind = 'judge'").fetchone()
    assert shadow_rows(database) == [(judge, FABLE, SHADOW_REPORT, "Move the rule", "cause")]
    assert all("Shadow ranked" not in comment for _, comment in fake_github.comments)
    out = capsys.readouterr().out
    assert f"the shadow run's ranked list waits, unread, beside the judge's answer {judge}\n" in out
    assert "Shadow ranked" not in out
    assert list(headless_runs.MATERIAL_ROOT.glob("yesmerge-challenge-*")) == []


@pytest.mark.usefixtures("direction_issue", "fake_github")
def test_no_shadow_run_starts_once_six_shadow_runs_answered(
    database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    for _ in range(SHADOW_CASES):
        judge = add_challenge(database, earlier_judge())
        shadow = NewShadowRanking(
            judge_id=judge.id,
            model=FABLE,
            session_id=None,
            report=SHADOW_REPORT,
            first_title="Move the rule",
            first_kind="cause",
            usage=None,
            started_at=NOW,
            ended_at=NOW,
        )
        add_shadow_ranking(database, shadow)
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel(
        {FABLE: [(0, "Fable designs")], SOL: [(0, "Sol designs")], JUDGE: [(0, judge_with_data("R", "ABC"))]}
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    assert SHADOW not in runs.prompts
    assert len(shadow_rows(database)) == SHADOW_CASES


@pytest.mark.usefixtures("direction_issue")
def test_a_failed_shadow_run_runs_once_more_and_blocks_nothing(  # noqa: PLR0913 -- the fixtures of the case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel(
        {
            FABLE: [(0, "Fable designs")],
            SOL: [(0, "Sol designs")],
            JUDGE: [(0, judge_with_data("R", "ABC"))],
            SHADOW: [(0, "Shadow ranked"), (1, "")],
        }
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    assert len(runs.prompts[SHADOW]) == 2
    assert shadow_rows(database) == []
    assert len(fake_github.comments) == 3
    out = capsys.readouterr().out
    assert (
        "the shadow run failed, and the command stores no shadow ranking:\n- the report holds no part `## Data`" in out
    )


def test_the_designs_of_a_part_the_human_named_run_one_inventor_while_codex_is_out(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    direction_issue: int,
) -> None:
    codex_is_out(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel(
        {FABLE: [(1, ""), (0, "Fable designs\ntokens used\n99\n")], JUDGE: [(0, judge_with_data("Ranked", "A"))]}
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--path", "src/widget"]) == 0
    assert "The path is `src/widget`." in runs.prompts[FABLE][1]
    assert "- 6 issues created since " in runs.prompts[FABLE][1]
    assert (
        "The reports are `report_A.md` in the material folder. Every report comes from an inventor"
        in (runs.prompts[JUDGE][0])
    )
    rows = database.execute("SELECT kind, model, path, issue FROM challenges").fetchall()
    assert rows == [("inventor", FABLE, "src/widget", None), ("judge", FABLE, "src/widget", None)]
    failed = database.execute(
        "SELECT kind, model, path, issue, failure, usage, started_at <= ended_at FROM failed_challenge_runs"
    ).fetchall()
    assert failed == [("inventor", FABLE, "src/widget", None, "the run exited 1", None, 1)]
    out = capsys.readouterr().out
    assert out.startswith("the Codex inventor is left out, because the Codex week is at 90%")
    assert f"tokens: {FABLE} not counted; {FABLE} not counted; {FABLE} not counted\n" in out
    assert f"Ranked\n\n## The reports\n\n- Report A: inventor {FABLE}, answer 1\n" in out
    assert fake_github.comments == []
    (folder,) = re.findall(r"^the reports are in (.+)$", out, re.MULTILINE)
    assert sorted(file.name for file in Path(folder).iterdir()) == ["answer_1.md", "answer_2.md"]
    written = (Path(folder) / "answer_1.md").read_text(encoding="utf-8")
    assert written == f"**Inventor {FABLE}** · report A · path `src/widget`\n\nFable designs\ntokens used\n99\n"
    judge = (Path(folder) / "answer_2.md").read_text(encoding="utf-8")
    assert judge.startswith(f"**Judge {FABLE}** · path `src/widget` · 1 inventor\n\nRanked\n\n## The reports\n")


def test_a_codex_seat_alone_while_codex_is_out_starts_no_inventor_also_from_a_worktree(  # noqa: PLR0913
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The seats come from the primary checkout, because YesMerge reads `yesmerge.toml` only there."""
    (Path.cwd() / "yesmerge.toml").write_text('[direction]\ninventors = ["codex"]\n', encoding="utf-8")
    git(Path.cwd(), "worktree", "add", "--quiet", "--detach", str(tmp_path / "worktree"))
    monkeypatch.chdir(tmp_path / "worktree")
    codex_is_out(database)
    assert main(["challenge", "designs", "--path", "src/widget"]) == 1
    printed = capsys.readouterr()
    assert printed.out.startswith("the Codex inventor is left out, because the Codex week is at 90%")
    assert "no inventor seat of `[direction] inventors` can run" in printed.err


@pytest.mark.usefixtures("direction_issue")
def test_a_machine_without_codex_starts_no_codex_inventor_while_no_codex_sample_exists(
    database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without a Codex sample, the later reviewer is Codex, so only the PATH leaves out the Codex seat.
    The Claude seat, whose CLI the PATH finds, still runs."""
    checked: list[str] = []

    def only_claude_on_the_path(program: str, _environment: Mapping[str, str]) -> bool:
        checked.append(program)
        return program == "claude"

    monkeypatch.setattr(agent_clis, "on_the_path", only_claude_on_the_path)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel({FABLE: [(0, "Fable designs\n")], JUDGE: [(0, judge_with_data("Ranked", "A"))]})
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--path", "src/widget"]) == 0
    assert checked == ["claude", "codex"]
    assert set(runs.prompts) == {FABLE, JUDGE}
    assert database.execute("SELECT COUNT(*) FROM failed_challenge_runs").fetchone() == (0,)
    out = capsys.readouterr().out
    assert out.startswith(
        "the command leaves out the codex inventor, because its agent CLI `codex` is not on the PATH\n"
    )
    assert "inventor failed" not in out


@pytest.mark.usefixtures("direction_issue")
def test_a_project_without_inventor_seats_starts_only_the_claude_inventor(
    database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default of `[direction] inventors` is the Claude seat alone, so no Codex inventor runs."""
    (Path.cwd() / "yesmerge.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel({FABLE: [(0, "Fable designs\n")], JUDGE: [(0, judge_with_data("Ranked", "A"))]})
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--path", "src/widget"]) == 0
    assert set(runs.prompts) == {FABLE, JUDGE}
    assert database.execute("SELECT kind, model FROM challenges").fetchall() == [("inventor", FABLE), ("judge", FABLE)]


@pytest.mark.usefixtures("direction_issue")
def test_the_gemini_seat_adds_a_third_inventor_whose_printed_report_the_judge_reads_as_a_fourth(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    (Path.cwd() / "yesmerge.toml").write_text(
        '[direction]\ninventors = ["claude", "codex", "gemini"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", tmp_path / "answers")
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    reports = {
        FABLE: "Fable designs\n",
        SOL: "Sol designs",
        GEMINI: "Gemini designs",
        JUDGE: judge_with_data("R", "ABCD"),
    }
    runs = RunsByModel({model: [(0, report)] for model, report in reports.items()})
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    assert "The reports are `report_A.md`, `report_B.md`, `report_C.md` and `report_D.md`" in runs.prompts[JUDGE][0]
    judged = [text for name, text in runs.seen[JUDGE].items() if name.startswith("report_")]
    assert sorted(judged) == sorted([reports[FABLE], reports[SOL], reports[GEMINI], CHALLENGER_REPORT])
    assert f"## {git(Path.cwd(), 'rev-parse', '--short', 'HEAD')} " in runs.seen[GEMINI]["commits.md"]
    (usage,) = database.execute("SELECT usage FROM challenges WHERE model = ?", (GEMINI,)).fetchone()
    assert json.loads(usage) == {GEMINI: GEMINI_TOKENS.model_dump()}
    assert f"; {GEMINI} {GEMINI_TOKENS.total:,};" in capsys.readouterr().out
    assert sum(f"**Inventor {GEMINI}**" in comment for _, comment in fake_github.comments) == 1


GEMINI_FAST = MODEL_OF_ROLE["gemini-fast"]


def full_gemini_models_week(database: sqlite3.Connection) -> None:
    """Store a fresh Gemini reading whose week of "Gemini Models" is used up."""
    now = datetime.now(UTC)
    week = Sample(
        at=now,
        seven_day_percent=100,
        seven_day_resets_at=now + timedelta(days=3),
        window_started_at=now - timedelta(days=4),
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
        model_group="Gemini Models",
    )
    add_usage_row(database, "gemini", week)


@pytest.mark.parametrize(
    ("week_full", "neon_runs", "failed"),
    [(False, [(3, AGY_QUOTA)], [(GEMINI,)]), (True, [], [])],
    ids=["neon-run-at-the-usage-limit", "week-full"],
)
@pytest.mark.usefixtures("direction_issue", "fake_github")
def test_the_gemini_inventor_runs_on_the_fast_role_when_the_week_cannot_hold_it(  # noqa: PLR0913 -- the fixtures and the parametrized case
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    week_full: bool,
    neon_runs: list[tuple[int, str]],
    failed: list[tuple[str]],
) -> None:
    (Path.cwd() / "yesmerge.toml").write_text('[direction]\ninventors = ["claude", "gemini"]\n', encoding="utf-8")
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", tmp_path / "answers")
    if week_full:
        full_gemini_models_week(database)
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel(
        {
            FABLE: [(0, "Fable designs\n")],
            GEMINI: list(neon_runs),
            GEMINI_FAST: [(0, "Fast Gemini designs")],
            JUDGE: [(0, judge_with_data("R", "ABC"))],
        }
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    assert len(runs.prompts.get(GEMINI, [])) == len(neon_runs)
    inventors = database.execute("SELECT model FROM challenges WHERE kind = 'inventor' ORDER BY model").fetchall()
    assert inventors == [(FABLE,), (GEMINI_FAST,)]
    assert database.execute("SELECT model FROM failed_challenge_runs").fetchall() == failed


@pytest.mark.usefixtures("direction_issue")
def test_a_failed_post_of_each_report_exits_1_and_names_each_stored_answer(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    monkeypatch.setattr(
        command,
        "run_to_log",
        RunsByModel({FABLE: [(0, "Fable")], SOL: [(0, "Sol")], JUDGE: [(0, judge_with_data("R", "ABC"))]}),
    )
    fake_github.writes_fail = True
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 1
    judge = database.execute("SELECT id FROM challenges WHERE kind = 'judge'").fetchone()[0]
    printed = capsys.readouterr()
    assert f"the judge's report is answer {judge}\n" in printed.out
    assert "the comment on #40 was not posted" in printed.err
    assert "error: the judge's report did not reach #40 in full; read it with `yesmerge sql" in printed.err
    assert f"WHERE id = {judge}" in printed.err
    inventors = database.execute("SELECT id FROM challenges WHERE kind = 'inventor'").fetchall()
    assert printed.err.count("error: the inventor's report did not reach #40 in full") == len(inventors) == 2
    for (inventor,) in inventors:
        assert f'WHERE id = {inventor}"' in printed.err


def pull_request_answer(database: sqlite3.Connection) -> int:
    """Store a "change" of the challenger of PR #9, whose work item is open on the branch `feature`."""
    intake = Intake(tier="human", criterion='list: "LLM prompts and model choices"')
    item = add_work_item(database, NewWorkItem(project_id=1, branch="feature", intake=intake, at=NOW))
    assert item is not None
    set_pr_number(database, item, 9)
    changes = {"kind": "pr", "work_item_id": item.id, "signal": "escalation", "path": None, "issue": None}
    return challenger_answer(database, **changes, cause=None)


@pytest.mark.usefixtures("direction_issue")
def test_a_failed_judge_keeps_the_inventors_rows_and_posts_nothing(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel({FABLE: [(0, "Fable designs")], SOL: [(1, ""), (1, "")], JUDGE: [(0, " "), (1, "")]})
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 1
    expected = ["commits.md", "earlier_reports.md", "issues.md", "report_A.md", "report_B.md"]
    assert sorted(runs.seen[JUDGE]) == expected
    rows = database.execute("SELECT kind, model, work_item_id FROM challenges WHERE id > ?", (challenger,))
    assert rows.fetchall() == [("inventor", FABLE, None)]
    failed = database.execute("SELECT kind, model, issue, failure, usage FROM failed_challenge_runs ORDER BY id")
    assert failed.fetchall() == [
        ("inventor", SOL, 40, "the run exited 1", "{}"),
        ("inventor", SOL, 40, "the run exited 1", "{}"),
        ("judge", FABLE, 40, "the report is empty", None),
        ("judge", FABLE, 40, "the run exited 1", None),
    ]
    out = capsys.readouterr().out
    assert "one inventor failed, and the judge reads the other:\n- the run exited 1" in out
    assert "the judge failed:\n- the report is empty, log" in out
    assert fake_github.comments == []


@pytest.mark.usefixtures("direction_issue")
def test_a_judge_without_readable_data_runs_once_more_and_then_fails(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A judge whose report holds no part Data runs once more. A second report whose data name a
    report that the judge never read fails the judge, and the command stores no judge's row."""
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    runs = RunsByModel(
        {
            FABLE: [(0, "Fable designs")],
            SOL: [(0, "Sol designs")],
            JUDGE: [(0, "Ranked"), (0, judge_with_data("Ranked", "ABCD"))],
        }
    )
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 1
    out = capsys.readouterr().out
    assert "the judge failed:\n- the report holds no part `## Data`, log" in out
    assert "- entry 1 names the reports ['A', 'B', 'C', 'D'], not distinct letters of ['A', 'B', 'C'], log" in out
    assert database.execute("SELECT count(*) FROM challenges WHERE kind = 'judge'").fetchone() == (0,)
    assert database.execute("SELECT count(*) FROM judged_reports").fetchone() == (0,)
    assert fake_github.comments == []


@pytest.mark.usefixtures("direction_issue")
def test_an_inventor_killed_at_its_time_limit_leaves_the_judge_the_other_report(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The Codex inventor hung, the command exited 1 after one hour, and the report of
    the Claude inventor reached no row and no judge."""
    challenger = challenger_answer(database)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    hung = command.RunTimedOutError("`codex` did not finish within 1200.0 s", -9)
    runs = RunsByModel({FABLE: [(0, "Fable designs\n")], SOL: [hung], JUDGE: [(0, judge_with_data("Ranked", "AB"))]})
    monkeypatch.setattr(command, "run_to_log", runs)
    assert main(["challenge", "designs", "--challenge", str(challenger)]) == 0
    design_limit = MachineConfig().design_run_timeout_seconds()
    assert runs.time_limits == {key: [design_limit] for key in (FABLE, SOL, JUDGE, SHADOW)}
    judged = sorted(text for name, text in runs.seen[JUDGE].items() if name.startswith("report_"))
    assert judged == sorted(["Fable designs\n", CHALLENGER_REPORT])
    rows = database.execute("SELECT kind, model FROM challenges WHERE id > ?", (challenger,))
    assert rows.fetchall() == [("inventor", FABLE), ("judge", FABLE)]
    out = capsys.readouterr().out
    assert "one inventor failed, and the judge reads the other:\n- the run did not finish within its time limit" in out
    assert len(fake_github.comments) == 2


@pytest.mark.usefixtures("direction_issue")
def test_every_inventor_failing_twice_stores_no_row(
    database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    monkeypatch.setattr(command, "run_to_log", RunsByModel({FABLE: [(0, ""), (0, "")], SOL: [(1, ""), (1, "")]}))
    assert main(["challenge", "designs", "--path", FILE]) == 1
    assert "every inventor failed:\n- the report is empty" in capsys.readouterr().out
    assert database.execute("SELECT COUNT(*) FROM challenges").fetchone() == (0,)


class FrozenClock(datetime):
    """A `datetime` whose `now` is always the second of `NOW`."""

    @classmethod
    def now(cls, tz: tzinfo | None = None) -> FrozenClock:
        return cls.fromtimestamp(int(NOW.timestamp()), tz)


@pytest.mark.usefixtures("direction_issue")
def test_two_runs_of_the_designs_in_one_second_write_their_logs_to_two_folders(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("yesmerge.cli.challenge_designs.datetime", FrozenClock)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    for _ in range(2):
        monkeypatch.setattr(command, "run_to_log", RunsByModel({FABLE: [(0, ""), (0, "")], SOL: [(1, ""), (1, "")]}))
        assert main(["challenge", "designs", "--path", FILE]) == 1
    capsys.readouterr()
    folders = list((Path.cwd() / ".git" / headless_runs.LOGS_FOLDER_NAME).glob(f"designs-{NOW:%Y%m%dT%H%M%S}-*"))
    assert len(folders) == 2


@pytest.mark.parametrize(
    ("named", "refusal"),
    [
        ("a-pull-request-answer", "is no answer of a challenger of a file"),
        ("a-missing-path", "the path src/gone.py is no file or folder of the checkout"),
        ("an-inventor", "is no answer of a challenger of a file"),
        ("99", "answer 99 is no answer of this project"),
    ],
)
@pytest.mark.usefixtures("direction_issue")
def test_a_wrong_answer_or_a_missing_path_starts_no_run(  # noqa: PLR0913
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    named: str,
    refusal: str,
) -> None:
    runs = RunsByModel({})
    monkeypatch.setattr(command, "run_to_log", runs)
    arguments = {
        "a-pull-request-answer": lambda: ["--challenge", str(pull_request_answer(database))],
        "a-missing-path": lambda: ["--path", "src/gone.py"],
        "an-inventor": lambda: [
            "--challenge",
            str(challenger_answer(database, kind="inventor", answer=None, cause=None)),
        ],
    }
    named_arguments = arguments[named]() if named in arguments else ["--challenge", named]
    assert main(["challenge", "designs", *named_arguments]) == 1
    assert refusal in capsys.readouterr().err
    assert runs.prompts == {}


@pytest.mark.parametrize(
    ("paths", "target", "named"),
    [
        ((FILE,), FILE, True),
        ((FILE,), "src/widget", True),
        ((FILE,), "src/widget/", True),
        ((f"{FILE}.bak",), FILE, False),
        (("src/widgets/a.py",), "src/widget", False),
    ],
)
def test_a_where_line_names_a_path_that_is_one_of_its_paths_or_holds_one(
    paths: tuple[str, ...], target: str, named: bool
) -> None:
    assert names_path(paths, target) is named
