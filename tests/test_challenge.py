"""`yesmerge challenge pr`: the challenger of one pull request at each signal on a pull request, the record of its
answer, the comment, the move to the human, the material folder, and the runs on the events
without an answer. A fake stands in for each run
and prints a fixed report."""

import dataclasses
import json
import re
import shlex
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, NamedTuple, Protocol, get_args

import pytest
from conftest import CALL_TIMEOUT, COMMENT_URL, FakeGithub, RegisteredCheckout, checkpoint_row, new_repository
from conftest import git as run_git
from programs import SLEEPER, python_command
from runner_error_lines import runner_errors
from test_codex import CODEX_SESSION, FIRST_COUNT, FIRST_TOTAL, META, SOL_TURN, write_rollout
from tool_run_lines import tool_runs

from yesmerge import config, workers
from yesmerge.cli import challenge, direction_events, headless_runs, main
from yesmerge.cli import tier as tier_module
from yesmerge.cli.complexity_comments import Refreshed
from yesmerge.cli.direction_events import (
    REVIEW_RECORD_SIGNALS,
    PullRequestRecords,
    events_of_signal,
    reads_diff_comments,
    unanswered_events,
)
from yesmerge.cli.standards import PACKAGE_SKILLS
from yesmerge.cli.vendor_origins import VENDOR_ORIGINS
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.domain.direction import (
    ANSWER_OF_TEXT,
    EXIT_CAUSE_WORDS,
    HUMAN_ANSWERS,
    MERGING_ANSWERS,
    ExitCause,
    SignalEvent,
    answer_words,
    read_answer,
)
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, ModelRole
from yesmerge.domain.protected_paths import FileTexts, ProtectedChanges
from yesmerge.domain.tiers import CHALLENGE_REASON_PREFIX, moving_answer
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import (
    SECOND_REVIEW_KEY,
    Answer,
    NewChallenge,
    PullRequestSignal,
    finding_key,
    second_review_key,
)
from yesmerge.models.complexity import CheckpointKind
from yesmerge.models.github import Comment, DiffComment, IssueReference, PullRequestComments, PullRequestState
from yesmerge.models.reviews import FixDisposition, NewReviewFinding, NewReviewRun
from yesmerge.models.tier_changes import Tier
from yesmerge.models.usage import TokenCounts
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import agent_clis, antigravity, command, git, github
from yesmerge.project import ProjectConfig
from yesmerge.prompts import PACKAGE_PROMPTS
from yesmerge.store.challenges import add_challenge
from yesmerge.store.complexity import add_checkpoint
from yesmerge.store.projects import add_project, registered_project
from yesmerge.store.reviews import add_review_run, stage_e_findings_of_work_item
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.work import add_work_item, find_work_item, set_pr_number

pytestmark = pytest.mark.usefixtures("claude_home", "codex_home")

PR = 7
BRANCH = "feature"
NOW = datetime(2026, 10, 6, 9, tzinfo=UTC)
NO_PATHS = ("OUTSIDE: none",)
#: The `CAUSE:` line that `answered` adds when its lines name no cause.
DEFAULT_CAUSE_LINE = "CAUSE: code"
#: The intake reason of each tier.
INTAKE_REASON: dict[Tier, str] = {"auto": "criterion 1: a bug with a confirmed cause", "human": "list: secrets"}
#: The manual's section *The direction check*, with each run of whitespace as one space.
DIRECTION_CHECK_SECTION = " ".join(
    (Path(__file__).parent.parent / "docs" / "manual.md")
    .read_text(encoding="utf-8")
    .split("## The direction check", 1)[1]
    .split("\n## ", 1)[0]
    .split()
)


class FakeRuns:
    """The runs as `run_to_log` would start them: each call writes the next report into its log and
    exits with the next status. A Codex run writes its report into the file of its `-o` option."""

    def __init__(self, *runs: tuple[int, str]) -> None:
        self.runs = list(runs)
        self.commands: list[Sequence[str]] = []
        self.environments: list[Mapping[str, str]] = []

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
        self.commands.append(started)
        self.environments.append(environment)
        exit_status, report = self.runs.pop(0)
        if "-o" in started:
            Path(started[started.index("-o") + 1]).write_text(report, encoding="utf-8")
            log.write_text("", encoding="utf-8")
            assert error_log is not None, "a challenger run writes its standard error beside its log"
            error_log.write_text("session id: 019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b\n", encoding="utf-8")
        else:
            log.write_text(report, encoding="utf-8")
            assert error_log is not None, "a challenger run writes its standard error beside its log"
            error_log.write_text("warning: a warning of the CLI\n", encoding="utf-8")
        return exit_status


class MaterialReadingRuns(FakeRuns):
    """The runs of `FakeRuns`, each of which first reads the files `names` of the material folder that
    its prompt names, and the names at the top of that folder."""

    def __init__(self, *runs: tuple[int, str], names: Sequence[str]) -> None:
        super().__init__(*runs)
        self.names = names
        self.seen: dict[str, str] = {}
        self.top_names: set[str] = set()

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
        found = re.search(r"The folder `([^`]+)`", started[-1])
        assert found is not None
        material = Path(found[1])
        self.seen.update({name: (material / name).read_text(encoding="utf-8") for name in self.names})
        self.top_names = {path.name for path in material.iterdir()}
        return super().__call__(
            started, folder, environment, log, purpose=purpose, time_limit=time_limit, error_log=error_log
        )


class StartedRuns(Protocol):
    """What stands in for `run_to_log`: the command, the folder, the environment, the log and the
    purpose of a run."""

    def __call__(  # noqa: PLR0913 -- the signature of `run_to_log`
        self, started: Sequence[str], folder: Path, environment: Mapping[str, str], log: Path, /, *, purpose: RunPurpose
    ) -> int: ...


def answered(answer: str, *lines: str) -> tuple[int, str]:
    """A run that exits 0 with a report that answers `answer`."""
    cause_lines = () if any("CAUSE:" in line for line in lines) else (DEFAULT_CAUSE_LINE,)
    return 0, "\n".join(
        ("## Verdict", "The work is sound, likely.", f"ANSWER: {answer}", *(lines or NO_PATHS), *cause_lines)
    )


def no_comments(repo: str, number: int, timeout: float) -> PullRequestComments:
    return PullRequestComments(on_diff=(), conversation=())


def refreshed(pr: int) -> Refreshed:
    return Refreshed(summary="", changes=f"refreshed the complexity summary of #{pr}")


@pytest.fixture
def database(  # noqa: PLR0913
    fake_github: FakeGithub, registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> sqlite3.Connection:
    """The registered repository `acme/widget` as the current folder, whose process documents sit
    under `docs/process/`, with the open PR #7 on the branch `feature`."""
    (registered_checkout.folder / "yesmerge.toml").write_text(
        '[project]\ndefault_branch = "main"\n[guard]\nprotected_paths = ["docs/process/"]\n', encoding="utf-8"
    )
    monkeypatch.setattr(headless_runs, "MATERIAL_ROOT", tmp_path)
    monkeypatch.setattr(github, "pull_request_comments", no_comments)
    monkeypatch.setattr(tier_module, "refresh_complexity_summary", refreshed)
    return registered_checkout.connection


def work_item(database: sqlite3.Connection, fake_github: FakeGithub, tier: Tier = "auto", branch: str = BRANCH) -> int:  # noqa: PLR0913
    item = add_work_item(
        database,
        NewWorkItem(project_id=1, branch=branch, intake=Intake(tier=tier, criterion=INTAKE_REASON[tier]), at=NOW),
    )
    assert item is not None
    set_pr_number(database, item, PR)
    fake_github.add(PR, branch, "OPEN", labels=[f"tier:{tier}"])
    return item.id


def findings(database: sqlite3.Connection, work_item_id: int, *rows: tuple[FixDisposition, int]) -> list[int]:
    """Record one review run of the work item with a finding of each disposition and score, and
    return the ids of its findings."""
    run = NewReviewRun(
        work_item_id=work_item_id,
        head_sha="a" * 40,
        review_number=1,
        vendor="codex",
        model="gpt-5.6-sol",
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status="ok",
        independence="clean",
        independence_note=None,
        started_at=NOW,
        duration_s=None,
        recorded_at=NOW,
        reviewer_session_id=None,
    )
    new = [
        NewReviewFinding(
            artifact="code",
            dedup_key=f"{PR}-code-{index:02d}",
            comment_url=f"https://github.com/acme/widget/pull/{PR}#discussion_r{index}",
            severity_claimed="must-fix",
            gate_failed="none",
            score=score,
            fix_disposition=disposition,
            note=None,
        )
        for index, (disposition, score) in enumerate(rows, start=1)
    ]
    add_review_run(database, run, new)
    return [finding.id for finding in stage_e_findings_of_work_item(database, work_item_id)][-len(rows) :]


def challenge_pr(monkeypatch: pytest.MonkeyPatch, runs: StartedRuns, signal: str, finding: int | None = None) -> int:  # noqa: PLR0913
    monkeypatch.setattr(command, "run_to_log", runs)
    named = [] if finding is None else ["--finding", str(finding)]
    reason = ["--reason", "the counts"] if signal == "failed-fixes" else []
    return main(["challenge", "pr", str(PR), "--signal", signal, *reason, *named])


def rows(database: sqlite3.Connection) -> list[tuple[str, str, str | None]]:
    return database.execute("SELECT signal, answer, event_key FROM challenges ORDER BY id").fetchall()


def failed_runs(database: sqlite3.Connection) -> list[tuple[str, str, str | None, str, str | None]]:
    """The kind, the model, the event key, the failure and the tokens of each stored failed run."""
    return database.execute(
        "SELECT kind, model, event_key, failure, usage FROM failed_challenge_runs ORDER BY id"
    ).fetchall()


def tier_causes(database: sqlite3.Connection) -> list[tuple[str, str]]:
    return database.execute("SELECT tier, cause FROM tier_changes ORDER BY at, id").fetchall()


def challenger_comments(fake_github: FakeGithub) -> list[str]:
    headings = ("**The challenger", "**The small-change check")
    return [body for number, body in fake_github.comments if number == PR and body.startswith(headings)]


@pytest.mark.parametrize(
    ("answer", "stored_as", "tier"),
    [("keep, apply the fix", "keep-fix", "auto"), ("keep, leave the fix out", "change", "human")],
)
def test_a_finding_that_scores_9_gets_a_run_and_only_leaving_its_fix_out_goes_to_the_human(  # noqa: PLR0913 -- four fixtures and the three values of a case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: str,
    stored_as: Answer,
    tier: Tier,
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 9))
    runs = FakeRuns(answered(answer))
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 0
    assert len(runs.commands) == 1
    assert rows(database) == [("escalation", stored_as, finding_key(finding))]
    assert fake_github.labels[PR] == [f"tier:{tier}"]
    assert challenger_comments(fake_github)[0].splitlines()[0].endswith(f"answer `{answer}`")
    assert capsys.readouterr().out.splitlines()[-1] == challenge.next_step("escalation", stored_as)


@pytest.mark.parametrize(
    ("signal", "earlier"),
    [("second-review", "change-rewrite"), ("complexity", "keep"), ("protected-change", "keep")],
)
def test_a_work_item_with_two_answers_still_gets_a_run_of_the_challenger(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    signal: PullRequestSignal,
    earlier: Answer,
) -> None:
    item = work_item(database, fake_github)
    for answer in ("keep", earlier):
        add_challenge(database, stored(item, answer, signal))
    runs = FakeRuns(answered("change"))
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 0
    assert len(runs.commands) == 1
    assert rows(database)[-1] == ("failed-fixes", "change", None)


def stored(work_item_id: int, answer: Answer, signal: PullRequestSignal = "second-review") -> NewChallenge:
    return NewChallenge(
        project_id=1,
        kind="pr",
        work_item_id=work_item_id,
        signal=signal,
        path=None,
        issue=None,
        model="claude-opus-5-5",
        session_id=None,
        answer=answer,
        cause=None,
        outside_path=None,
        report="an earlier report",
        started_at=NOW,
        ended_at=NOW,
    )


def test_each_escalated_finding_gets_one_answer(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first, second = findings(database, work_item(database, fake_github), ("escalated", 8), ("escalated", 7))
    assert challenge_pr(monkeypatch, FakeRuns(answered("keep, apply the fix")), "escalation", first) == 0
    runs = FakeRuns(answered("keep, apply the fix"))
    assert challenge_pr(monkeypatch, runs, "escalation", first) == 1
    assert f"finding {first} holds an answer already" in capsys.readouterr().err
    assert runs.commands == []
    assert challenge_pr(monkeypatch, runs, "escalation", second) == 0
    assert rows(database) == [
        ("escalation", "keep-fix", finding_key(first)),
        ("escalation", "keep-fix", finding_key(second)),
    ]


def test_a_finding_that_is_no_escalated_finding_of_the_work_item_is_refused(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (fixed,) = findings(database, work_item(database, fake_github), ("as-proposed", 8))
    for finding in (fixed, fixed + 1):
        assert challenge_pr(monkeypatch, FakeRuns(), "escalation", finding) == 1
        assert f"finding {finding} names no event of the signal escalation on PR #{PR}" in capsys.readouterr().err


def test_keep_apply_the_fix_stores_the_finding_posts_one_comment_and_keeps_the_tier(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    runs = FakeRuns(answered("keep, apply the fix"))
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 0
    started = runs.commands[0]
    assert started[started.index("--settings") + 1] == str(workers.CHALLENGER_SETTINGS_FILE)
    assert started[started.index("--model") + 1] == MODEL_OF_ROLE["claude-strong"]
    assert f"--finding {finding}" not in started[-1]
    assert f"finding {finding}, {PR}-code-01, scores 8 and is escalated" in started[-1]
    model, session, report = database.execute("SELECT model, session_id, report FROM challenges").fetchone()
    assert (model, session) == (MODEL_OF_ROLE["claude-strong"], started[started.index("--session-id") + 1])
    assert report.endswith(f"OUTSIDE: none\n{DEFAULT_CAUSE_LINE}\n")
    (comment,) = challenger_comments(fake_github)
    assert comment.splitlines()[0] == (
        f"**The challenger {MODEL_OF_ROLE['claude-strong']}** · signal `escalation` · finding {finding} · answer `keep, apply the fix`"
    )
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]
    assert challenge.next_step("escalation", "keep-fix") in capsys.readouterr().out
    assert list(Path(headless_runs.MATERIAL_ROOT).glob("yesmerge-challenge-*")) == []


def test_keep_leave_the_fix_out_keeps_the_tier_and_asks_for_a_backlog_issue(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    assert challenge_pr(monkeypatch, FakeRuns(answered("keep, leave the fix out")), "escalation", finding) == 0
    assert rows(database) == [("escalation", "keep-without-fix", finding_key(finding))]
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]
    assert fake_github.labels[PR] == ["tier:auto"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Invoke the `direction-check` skill, and act on the row `keep, leave the fix out` of *Act on the printed answer*."
    )


def name_evidence_files(checkout: Path, *names: str) -> None:
    """Name `names` in `[direction] evidence` of the project in `checkout`."""
    with (checkout / "yesmerge.toml").open("a", encoding="utf-8") as config:
        config.write(f"[direction]\nevidence = {json.dumps(names)}\n")


def write_evidence_file(checkout: Path, name: str) -> None:
    (checkout / name).parent.mkdir(parents=True, exist_ok=True)
    (checkout / name).write_text("a failure in real use\n", encoding="utf-8")


def test_the_material_holds_the_requirement_the_diff_the_review_and_the_evidence(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    name_evidence_files(Path.cwd(), "logs/run.log")
    write_evidence_file(Path.cwd(), "logs/run.log")
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    runs = MaterialReadingRuns(answered("keep, apply the fix"), names=("requirement.md", "evidence/run.log"))
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 0
    assert "\n- `evidence/`: a copy of each file that the setting `[direction] evidence`" in runs.commands[0][-1]
    assert runs.top_names == {"requirement.md", "diff.patch", "review.md", "evidence"}
    assert runs.seen["evidence/run.log"] == "a failure in real use\n"
    assert runs.seen["requirement.md"].startswith(f"# Pull request #{PR} by acme (OWNER): ")


def test_a_diff_that_github_refuses_as_too_large_comes_from_local_git(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = Path.cwd()
    fake_github.merge_base = git.head_commit(checkout, CALL_TIMEOUT)
    (checkout / "widget.py").write_text("print('a widget')\n", encoding="utf-8")
    run_git(checkout, "add", "widget.py")
    run_git(checkout, "commit", "--quiet", "--message", "a widget")
    fake_github.head_sha = git.head_commit(checkout, CALL_TIMEOUT)
    (checkout / "widget.py").write_text("print('a later widget')\n", encoding="utf-8")
    run_git(checkout, "commit", "--quiet", "--all", "--message", "a commit after the head of GitHub")
    fake_github.diff_too_large = True
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    runs = MaterialReadingRuns(answered("keep, apply the fix"), names=("diff.patch",))
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 0
    assert fake_github.compared == [("main", fake_github.head_sha)]
    assert runs.seen["diff.patch"] == git.diff(checkout, fake_github.merge_base, fake_github.head_sha, CALL_TIMEOUT)
    assert "+print('a widget')\n" in runs.seen["diff.patch"]


def named_local_diff(commits: direction_events.PullRequestCommits) -> str:
    """A stand-in for the local diff, which names the merge base and the head that it got."""
    return f"local diff {commits.base}..{commits.head}"


@pytest.mark.parametrize(
    ("state", "too_large", "diff", "compared"),
    [
        ("OPEN", False, "", []),
        ("OPEN", True, "local diff base1..head1", [("main", "head1")]),
        ("MERGED", True, "local diff merge1^1..merge1", []),
    ],
    ids=["served", "refused", "refused-merged"],
)
def test_the_diff_comes_from_github_or_from_local_git_when_github_refuses_it(  # noqa: PLR0913 -- the columns of the parametrize table; one case object would hide each value of a row
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    state: PullRequestState,
    too_large: bool,
    diff: str,
    compared: list[tuple[str, str]],
) -> None:
    """The base branch holds the head of a merged PR, so its merge base with the head is the head,
    and the diff from the first parent of the merge commit holds the PR's change."""
    monkeypatch.setattr(direction_events.PullRequestCommits, "diff", named_local_diff)
    fake_github.add(PR, BRANCH, state)
    fake_github.merge_shas[PR] = "merge1"
    fake_github.diff_too_large, fake_github.merge_base, fake_github.head_sha = too_large, "base1", "head1"
    case = dataclasses.replace(prompt_case(None, ProjectConfig()), timeout=CALL_TIMEOUT)
    assert (challenge.pull_request_diff(case, PR), fake_github.compared) == (diff, compared)


def test_the_requirement_of_a_backlog_branch_holds_the_parent_issue(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_github.issues[20] = ("The goal", "the frame that the goal names")
    fake_github.parents[41] = 20
    (finding,) = findings(database, work_item(database, fake_github, branch="backlog/41"), ("escalated", 8))
    runs = MaterialReadingRuns(answered("keep, apply the fix"), names=("requirement.md",))
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 0
    assert (
        "\n# Parent issue #20 by acme (OWNER): The goal\n\nthe frame that the goal names\n"
        in runs.seen["requirement.md"]
    )


class WrongEvidence(NamedTuple):
    """The evidence files that a case writes of the two that the project names, and the refusal."""

    written: tuple[str, ...]
    refusal: str


@pytest.mark.parametrize(
    "case",
    [
        # The refusal names the file by its path in the checkout, in the form of this platform.
        WrongEvidence((), f"{Path('logs/run.log')} of [direction] evidence does not exist"),
        WrongEvidence(("logs/run.log", "old/run.log"), "two files of [direction] evidence share the file name run.log"),
    ],
)
def test_a_wrong_evidence_file_stops_the_challenge_of_a_pull_request_before_any_run(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: WrongEvidence,
) -> None:
    name_evidence_files(Path.cwd(), "logs/run.log", "old/run.log")
    for name in case.written:
        write_evidence_file(Path.cwd(), name)
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    runs = FakeRuns()
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 1
    assert case.refusal in capsys.readouterr().err
    assert runs.commands == []
    assert list(Path(headless_runs.MATERIAL_ROOT).glob("yesmerge-challenge-*")) == []


def answer_table() -> str:
    """The section of the skill whose table says what the implementer does on each answer of a pull request."""
    skill = (PACKAGE_SKILLS / challenge.NEXT_STEP_SKILL / "SKILL.md").read_text(encoding="utf-8")
    return skill.split(f"\n## {challenge.NEXT_STEP_SECTION}\n", 1)[1].split("\n## ", 1)[0]


@pytest.mark.parametrize(
    "step",
    [challenge.next_step("second-review", answer) for answer in get_args(Answer) if answer != "keep"]
    + [challenge.next_step("contradiction", answer) for answer in ("keep", "change-rewrite", "change")]
    + [challenge.next_step_of_row(row) for row in (challenge.FAILED_RUNS, challenge.EXITED_RUNS)],
)
def test_the_next_step_invokes_the_skill_at_a_row_of_its_table_for_each_printed_line(step: str) -> None:
    assert step.startswith(f"Invoke the `{challenge.NEXT_STEP_SKILL}` skill, and act on the row `")
    assert step.endswith(f"` of *{challenge.NEXT_STEP_SECTION}*.")
    quoted_row = step.split("`")[3]
    assert f"| `{quoted_row}` |" in answer_table()


def test_the_printed_step_of_keep_is_the_step_of_the_row_keep_of_the_skill() -> None:
    step = challenge.KEEP_STEP
    assert challenge.next_step("second-review", "keep") == f"keep: {step}."
    assert f"| `keep` | {step[0].upper()}{step[1:]}. |" in answer_table()


@pytest.mark.parametrize(
    ("signal", "answer"),
    [("escalation", "change"), ("failed-fixes", "change")],
)
def test_an_answer_that_needs_the_human_is_stored_and_demotes_with_the_trigger_of_the_signal(  # noqa: PLR0913
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch, signal: str, answer: str
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    named = finding if signal == "escalation" else None
    assert challenge_pr(monkeypatch, FakeRuns(answered(answer)), signal, named) == 0
    assert [(row[0], row[2]) for row in rows(database)] == [(signal, None if named is None else finding_key(named))]
    assert tier_causes(database)[-1] == ("human", signal)
    assert fake_github.labels[PR] == ["tier:human"]


def _manual_answers(sentence: str) -> set[Answer]:
    """The answers that the manual's section *The direction check* names in one sentence. A `…`
    in the sentence stands for its list of answers."""
    pattern = re.escape(sentence).replace(re.escape("…"), "([^.]+)")
    match = re.search(pattern, DIRECTION_CHECK_SECTION)
    assert match is not None, f"the manual states no sentence {sentence!r}"
    return {ANSWER_OF_TEXT[text] for text in re.findall(r"`([^`]+)`", match[1])}


@pytest.mark.parametrize(
    ("sentence", "answers"),
    [
        ("The answer … moves a tier-auto PR to tier human.", HUMAN_ANSWERS),
        ("The stored answer … keeps the tier.", frozenset(ANSWER_OF_TEXT.values()) - HUMAN_ANSWERS),
        ("check `escalations_answered` fails while an escalated finding holds ….", MERGING_ANSWERS["escalation"]),
    ],
    ids=["moves-the-tier", "keeps-the-tier", "escalations-answered"],
)
def test_the_manual_names_the_answers_that_the_code_acts_on(sentence: str, answers: frozenset[Answer]) -> None:
    assert _manual_answers(sentence) == answers


def test_a_keep_at_failed_fixes_is_stored_as_change_and_goes_to_the_human(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_item(database, fake_github)
    runs = FakeRuns(answered("keep"))
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 0
    assert (
        "The session that wrote the change gave this reason, which names the failure: the counts"
        in runs.commands[0][-1]
    )
    assert rows(database) == [("failed-fixes", "change", None)]
    assert tier_causes(database)[-1] == ("human", "failed-fixes")
    assert "the signal failed-fixes stores the answer change" in capsys.readouterr().out
    assert challenger_comments(fake_github)[0].splitlines()[0].endswith("answer `keep`")


def test_a_tier_human_pull_request_keeps_its_tier_on_change(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_item(database, fake_github, "human")
    assert challenge_pr(monkeypatch, FakeRuns(answered("change")), "failed-fixes") == 0
    assert tier_causes(database) == [("human", INTAKE_REASON["human"])]
    printed = capsys.readouterr().out
    assert f"PR #{PR} is tier human already and keeps its tier\n" in printed
    assert "the gate's check approval wants a yes that the human says after this answer" in printed


def test_a_run_that_fails_once_and_then_answers_stores_one_row(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    runs = FakeRuns(answered("keep"), answered("keep, apply the fix"))
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == 0
    assert len(runs.commands) == 2
    assert rows(database) == [("escalation", "keep-fix", finding_key(finding))]
    model = MODEL_OF_ROLE[challenge.PULL_REQUEST_ROLE]
    assert failed_runs(database) == [
        ("pr", model, finding_key(finding), "the answer 'keep' does not fit the signal escalation", None)
    ]


def test_two_failed_runs_store_no_row_post_both_logs_and_go_to_the_human(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_item(database, fake_github)
    runs = FakeRuns((1, "Error: 401"), (0, "a report without its lines"))
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 1
    assert capsys.readouterr().out.splitlines()[-1] == challenge.next_step_of_row(challenge.FAILED_RUNS)
    assert rows(database) == []
    model = MODEL_OF_ROLE[challenge.PULL_REQUEST_ROLE]
    assert failed_runs(database) == [
        ("pr", model, None, "the run exited 1", None),
        ("pr", model, None, "the report has no ANSWER:, OUTSIDE:, CAUSE: line", None),
    ]
    (comment,) = challenger_comments(fake_github)
    logs = Path.cwd() / ".git" / headless_runs.LOGS_FOLDER_NAME / f"pr-{PR}-failed-fixes"
    assert comment.splitlines()[2:] == [
        f"- the run exited 1, logs `{logs / 'run-1.log'}` and `{logs / 'run-1.log.err'}`",
        f"- the report has no ANSWER:, OUTSIDE:, CAUSE: line, logs `{logs / 'run-2.log'}` and `{logs / 'run-2.log.err'}`",
    ]
    assert tier_causes(database)[-1] == ("human", "failed-fixes")


EXITED = (1, "Error: 401")
#: A run that Cloudflare blocked, as the challenger's runs printed it.
BLOCKED = (1, "Failed to authenticate. API Error: 403 Attention Required! | Cloudflare")
#: A run whose login expired, as the runs of 2026-11-01 printed it.
LOGGED_OUT = (1, "Failed to authenticate: OAuth session expired and could not be refreshed")
#: A run whose token was revoked, as the challenger's transcripts printed it.
REVOKED = (1, "Failed to authenticate. API Error: 401 OAuth access token is invalid.")


@pytest.mark.parametrize(
    ("runs", "cause"),
    [
        ((BLOCKED, BLOCKED), "blocked"),
        ((LOGGED_OUT, EXITED), "login"),
        ((REVOKED, EXITED), "login"),
        ((EXITED, BLOCKED), "blocked"),
        ((EXITED,) * 4, "error"),
    ],
    ids=["cloudflare", "login-first", "revoked-token", "cloudflare-second", "other-error"],
)
def test_only_an_error_that_a_further_run_can_cure_starts_the_second_pair(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    runs: tuple[tuple[int, str], ...],
    cause: ExitCause,
) -> None:
    """A Cloudflare block, an expired login and a revoked token repeat on each further run, as the
    challenger's runs show, so only another error starts the second pair."""
    work_item(database, fake_github)
    started = FakeRuns(*runs)
    assert challenge_pr(monkeypatch, started, "failed-fixes") == 1
    assert len(started.commands) == len(runs)
    printed = capsys.readouterr().out
    assert f"\ncause: {EXIT_CAUSE_WORDS[cause]}\n" in printed
    assert f"cause: {EXIT_CAUSE_WORDS[cause]}" in challenger_comments(fake_github)[0]


#: A run that found no connection to the API, as a challenger printed it on 2026-12-06.
NO_CONNECTION = (1, "API Error: Can't reach the API server — check your internet or DNS (ENOTFOUND)")


@pytest.mark.parametrize(
    ("runs", "level", "message"),
    [
        (
            (EXITED, EXITED, EXITED, NO_CONNECTION),
            "WARNING",
            "found no connection to the API of its vendor, and a run after the connection comes back can succeed",
        ),
        (
            (NO_CONNECTION, NO_CONNECTION, NO_CONNECTION, EXITED),
            "ERROR",
            "failed, and its retry rule allows no other run",
        ),
    ],
    ids=["newest-run-without-connection", "newest-run-with-another-error"],
)
def test_the_spent_retries_after_a_lost_connection_of_the_newest_run_are_a_warning(  # noqa: PLR0913 -- three fixtures and the three values of a case, which a model of the case would only rename
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    runs: tuple[tuple[int, str], ...],
    level: str,
    message: str,
) -> None:
    """The four runs of a challenger failed offline, and logged an ERROR that
    a run with a connection repairs."""
    work_item(database, fake_github)
    assert challenge_pr(monkeypatch, FakeRuns(*runs), "failed-fixes") == 1
    assert [(line["level"], line["message"]) for line in tool_runs()] == [
        (level, f"the challenger of PR #{PR} {message}; the runs ended: exit 1, exit 1, exit 1, exit 1")
    ]


#: A report that quotes the answer of no connection.
QUOTING_REPORT = f"The challenger printed `{NO_CONNECTION[1]}` and exited 1.\n\nANSWER: keep"


@pytest.mark.parametrize(
    ("end", "level"),
    [
        ((1, None, NO_CONNECTION[1]), "WARNING"),
        ((143, None, f"{NO_CONNECTION[1]}\n"), "WARNING"),
        ((1, None, "API Error: Cannot reach the API server"), "WARNING"),
        ((0, None, NO_CONNECTION[1]), "ERROR"),
        ((-9, "timeout", NO_CONNECTION[1]), "ERROR"),
        ((143, None, QUOTING_REPORT), "ERROR"),
        ((-15, None, QUOTING_REPORT), "ERROR"),
        ((143, None, f"{NO_CONNECTION[1]}, then the review found no answer line"), "ERROR"),
    ],
    ids=[
        "exited-without-connection",
        "sigterm-after-the-answer",
        "exited-with-the-answer-without-its-tail",
        "refused-report-that-is-the-answer",
        "timeout-after-the-answer",
        "sigterm-after-a-report-that-quotes-the-answer",
        "signal-death-after-a-report-that-quotes-the-answer",
        "sigterm-after-a-line-that-starts-with-the-answer",
    ],
)
def test_only_a_run_whose_whole_report_is_the_answer_of_no_connection_logs_a_warning(
    tmp_path: Path, end: tuple[int, command.StopLimit | None, str], level: str
) -> None:
    """A report that quotes the answer and a run that YesMerge killed keep the ERROR. The
    Claude CLI exits 143 on SIGTERM, so only the report tells the answer from a quote of it. `end` is
    the exit status of the run, the limit at which YesMerge killed it, and its report."""
    exit_status, stopped, report = end
    run = run_report("claude-opus-5-5", None, tmp_path / "run-1.log").model_copy(
        update={"exit_status": exit_status, "stopped": stopped, "report": report}
    )
    attempt = headless_runs.Attempt[str](run=run, answer=None, failure="the run failed")
    headless_runs.log_spent_tries(RunPurpose(name="the challenger", pr=PR), [attempt])
    assert [line["level"] for line in tool_runs()] == [level]


#: The answer of an `agy` run whose model's servers had no capacity, as a reviewer run printed its
#: error on 2026-12-08.
UNAVAILABLE_ANSWER = json.dumps(
    {
        "conversation_id": "conversation-unavailable",
        "status": "ERROR",
        "error": "Our servers are experiencing high traffic right now, please try again in a minute. "
        "(UNAVAILABLE (code 503): No capacity available for model gemini-4-hydrogen-high on the server)",
        "usage": {"input_tokens": 0, "output_tokens": 0},
    }
)


@pytest.mark.parametrize(
    ("end", "level"),
    [
        ((3, None, UNAVAILABLE_ANSWER), "WARNING"),
        ((3, None, UNAVAILABLE_ANSWER.replace("UNAVAILABLE (code 503)", "INTERNAL (code 500)")), "ERROR"),
        ((-9, "timeout", UNAVAILABLE_ANSWER), "ERROR"),
    ],
    ids=["exited-with-unavailable-servers", "exited-with-another-error", "timeout-after-unavailable-servers"],
)
def test_only_a_gemini_run_that_exited_on_unavailable_servers_logs_a_warning(
    tmp_path: Path, end: tuple[int, command.StopLimit | None, str], level: str
) -> None:
    """A later run repairs a run whose servers had no capacity. `end` is the exit status of
    the run, the limit at which YesMerge killed it, and the text of its log."""
    exit_status, stopped, log_text = end
    log = tmp_path / "run-1.log"
    log.write_text(f"{log_text}\n", encoding="utf-8")
    run = run_report(MODEL_OF_ROLE["gemini-strong"], None, log).model_copy(
        update={"exit_status": exit_status, "stopped": stopped}
    )
    attempt = headless_runs.Attempt[str](run=run, answer=None, failure="the run failed")
    headless_runs.log_spent_tries(RunPurpose(name="the design run inventor-gemini-strong"), [attempt])
    assert [line["level"] for line in tool_runs()] == [level]


def test_four_runs_that_exit_with_an_error_at_failed_fixes_name_the_same_command(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The command starts the second pair itself, in place of the implementer's call."""
    work_item(database, fake_github)
    runs = FakeRuns(*[EXITED] * 4)
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 1
    assert len(runs.commands) == 4
    printed = capsys.readouterr().out
    assert "each run exited with an error; the command starts the challenger again, pair 2\n" in printed
    assert (
        f"PR #{PR} keeps tier auto; after the human's ruling, the same command can run the challenger again" in printed
    )
    assert printed.splitlines()[-1] == challenge.next_step_of_row(challenge.EXITED_RUNS)
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]
    logs = Path.cwd() / ".git" / headless_runs.LOGS_FOLDER_NAME / f"pr-{PR}-failed-fixes"
    (comment,) = challenger_comments(fake_github)
    assert comment.startswith("**The challenger, 4 failed runs**")
    assert [line.split("logs `")[1].split("`")[0] for line in comment.splitlines() if line.startswith("- ")] == [
        str(logs / "run-1.log"),
        str(logs / "run-2.log"),
        str(logs / "pair-2" / "run-1.log"),
        str(logs / "pair-2" / "run-2.log"),
    ]
    assert [(line["level"], line["message"]) for line in tool_runs()] == [
        (
            "ERROR",
            f"the challenger of PR #{PR} failed, and its retry rule allows no other run; the runs ended: exit 1, exit 1, exit 1, exit 1",
        )
    ]


@pytest.mark.parametrize(
    ("second_pair", "status", "answers", "tier"),
    [
        ([answered("keep, apply the fix")], 0, ["keep-fix"], "auto"),
        ([EXITED, answered("change")], 0, ["change"], "human"),
        ([EXITED, (0, "a report without its lines")], 1, [], "human"),
    ],
    ids=["answers", "answers-at-the-second-run", "refused-report"],
)
def test_the_second_pair_after_two_exited_runs_decides_the_outcome(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    second_pair: list[tuple[int, str]],
    status: int,
    answers: list[str],
    tier: str,
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    runs = FakeRuns(EXITED, EXITED, *second_pair)
    assert challenge_pr(monkeypatch, runs, "escalation", finding) == status
    assert len(runs.commands) == 2 + len(second_pair)
    assert rows(database) == [("escalation", answer, finding_key(finding)) for answer in answers]
    assert tier_causes(database)[-1][0] == tier
    printed = capsys.readouterr().out.splitlines()
    assert (challenge.FAILED_RUNS in printed) == (not answers)
    assert challenge.EXITED_RUNS not in printed


class KilledRuns(FakeRuns):
    """Runs that YesMerge kills at their time limit, after `run_to_log` opened their logs."""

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
        self.commands.append(started)
        log.write_text("", encoding="utf-8")
        assert error_log is not None, "a challenger run writes its standard error beside its log"
        error_log.write_text("", encoding="utf-8")
        raise command.RunTimedOutError("`claude` did not finish within 3600.0 s", -9)


def test_a_challenger_killed_at_its_time_limit_gets_no_second_start_and_names_the_kill(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The killed run once read as a run that exited with an error of its own."""
    work_item(database, fake_github)
    runs = KilledRuns()
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 1
    assert len(runs.commands) == 1
    printed = capsys.readouterr().out
    assert printed.startswith(challenge.EXITED_RUNS)
    assert f"PR #{PR} keeps tier auto; after the human's ruling" in printed
    logs = Path.cwd() / ".git" / headless_runs.LOGS_FOLDER_NAME / f"pr-{PR}-failed-fixes"
    assert challenger_comments(fake_github)[0].splitlines()[2:] == [
        f"- the run did not finish within its time limit, logs `{logs / 'run-1.log'}` and `{logs / 'run-1.log.err'}`",
        f"cause: {EXIT_CAUSE_WORDS['killed']}",
    ]
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]


def test_a_challenger_whose_cli_fails_the_start_check_gets_no_second_start_and_keeps_the_tier(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The standard-error file of an earlier challenge of the same signal is emptied."""
    work_item(database, fake_github)
    logs = Path.cwd() / ".git" / headless_runs.LOGS_FOLDER_NAME / f"pr-{PR}-failed-fixes"
    logs.mkdir(parents=True)
    (logs / "run-1.log.err").write_text("warning: the standard error of an earlier run\n", encoding="utf-8")

    def failed_start(_program: str, _folder: Path, _environment: Mapping[str, str]) -> agent_clis.FailedStart:
        return agent_clis.FailedStart(exit_status=127, message="`claude --version` could not start", output="")

    monkeypatch.setattr(agent_clis, "failed_start", failed_start)
    runs = FakeRuns(answered("keep"))
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 1
    assert runs.commands == []
    assert (
        f"PR #{PR} keeps tier auto; after the human's ruling, the same command can run the challenger again"
        in capsys.readouterr().out
    )
    assert challenger_comments(fake_github)[0].splitlines()[2:] == [
        f"- the agent CLI failed its start check, logs `{logs / 'run-1.log'}` and `{logs / 'run-1.log.err'}`",
        f"cause: {EXIT_CAUSE_WORDS['error']}",
    ]
    assert (logs / "run-1.log").read_text(
        encoding="utf-8"
    ) == "the start check failed: `claude --version` could not start\n\n"
    assert (logs / "run-1.log.err").read_text(encoding="utf-8") == ""
    assert rows(database) == []
    assert tool_runs() == []


@pytest.mark.parametrize("outside", ["docs/process/cycle.md", "src/yesmerge/domain/guard/shell.py"])
def test_the_cause_outside_the_pull_request_is_stored_and_a_process_document_asks_for_an_issue(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outside: str,
) -> None:
    work_item(database, fake_github, "human")
    run = answered("change", f"OUTSIDE: {outside}")
    assert challenge_pr(monkeypatch, FakeRuns(run), "failed-fixes") == 0
    assert database.execute("SELECT outside_path, cause FROM challenges").fetchone() == (outside, "code")
    out = capsys.readouterr().out
    assert f"cause outside this pull request: {outside}" in out
    assert ("the cause is a process document" in out) == outside.startswith("docs/process/")


def test_the_second_answer_that_names_the_same_cause_files_a_direction_issue(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_item(database, fake_github, "human")
    run = answered("change", "OUTSIDE: src/yesmerge/domain/guard/shell.py")
    assert challenge_pr(monkeypatch, FakeRuns(run), "failed-fixes") == 0
    assert "fired" not in capsys.readouterr().out
    assert challenge_pr(monkeypatch, FakeRuns(run), "failed-fixes") == 0
    out = capsys.readouterr().out
    assert "signal same-cause fired on src/yesmerge/domain/guard/shell.py: 2 challengers named" in out
    (number,) = [number for number, labels in fake_github.labels.items() if "direction" in labels]
    assert f"filed direction issue acme/widget#{number}" in out
    assert fake_github.issues[number][0] == "Check the direction of src/yesmerge/domain/guard/shell.py"


@pytest.mark.parametrize(
    "outside_printed_filed",
    [
        ("docs/history/investigations/2026-11-14-review-improvement.md", "is a dated document", 0),
        ("docs/plans/2026-11-05-plan.md", "is a dated document", 0),
        ("docs/specs/2026-11-05-one-stage-b-design.md", "is a dated document", 0),
        ("docs/architecture.md", "signal same-cause fired on docs/architecture.md", 1),
    ],
)
def test_the_signal_same_cause_leaves_out_a_dated_document(  # noqa: PLR0913 -- a fixture that bundles the four would serve this test only
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outside_printed_filed: tuple[str, str, int],
) -> None:
    """The signal same-cause leaves out a dated document, and still measures another document."""
    outside, printed, filed_count = outside_printed_filed
    work_item(database, fake_github, "human")
    run = answered("change", f"OUTSIDE: {outside}")
    for _ in range(2):
        assert challenge_pr(monkeypatch, FakeRuns(run), "failed-fixes") == 0
    assert printed in capsys.readouterr().out
    filed = [number for number, labels in fake_github.labels.items() if "direction" in labels]
    assert len(filed) == filed_count


@pytest.mark.parametrize(
    "outside_stored_printed",
    [
        ("src/yesmerge/cli/x.py:42", "src/yesmerge/cli/x.py", "signal same-cause fired"),
        ("Makefile", "Makefile", "signal same-cause is not measured: no Where line reads Makefile as a file path"),
        (
            "~/.local/share/yesmerge/cycle-standards.md",
            "src/yesmerge/standards/cycle-standards.md",
            "signal same-cause fired on src/yesmerge/standards/cycle-standards.md",
        ),
    ],
)
def test_the_cause_outside_is_stored_as_the_repository_path_that_it_names(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outside_stored_printed: tuple[str, str, str],
) -> None:
    """An installed file counts as its source in the checkout, so that the signal
    same-cause measures it."""
    outside, stored, printed = outside_stored_printed
    config.MACHINE_CONFIG_PATH.write_text('[supervisor]\nhome_repository = "acme/widget"\n', encoding="utf-8")
    (Path.cwd() / stored).parent.mkdir(parents=True, exist_ok=True)
    (Path.cwd() / stored).write_text("text", encoding="utf-8")
    work_item(database, fake_github, "human")
    run = answered("change", f"OUTSIDE: {outside}")
    for _ in range(2):
        assert challenge_pr(monkeypatch, FakeRuns(run), "failed-fixes") == 0
    assert database.execute("SELECT DISTINCT outside_path FROM challenges").fetchall() == [(stored,)]
    assert printed in capsys.readouterr().out


#: YesMerge's own repository in the tests of an installed file that a challenger of another project names.
HOME_REPOSITORY = "acme/yesmerge"
STANDARD_SOURCE = "src/yesmerge/standards/cycle-standards.md"
STANDARD_INSTALLED = "~/.local/share/yesmerge/cycle-standards.md"


def installed_standard_in_another_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Make `HOME_REPOSITORY` the machine's home repository, and install the standard in the home folder,
    so that the challenger of `acme/widget` names the installed file, whose source `acme/widget` lacks."""
    config.MACHINE_CONFIG_PATH.write_text(f'[supervisor]\nhome_repository = "{HOME_REPOSITORY}"\n', encoding="utf-8")
    installed = tmp_path / "home" / STANDARD_INSTALLED.removeprefix("~/")
    installed.parent.mkdir(parents=True)
    installed.write_text("text", encoding="utf-8")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    # `Path.expanduser` reads `USERPROFILE` on Windows, not `HOME`.
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))


def registered_home(database: sqlite3.Connection, tmp_path: Path, holds_source: bool) -> int:
    """Register `HOME_REPOSITORY` with a checkout that holds the standard's source when `holds_source`
    says so, and return its project id."""
    checkout = new_repository(tmp_path / "yesmerge", f"https://github.com/{HOME_REPOSITORY}.git")
    (checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n', encoding="utf-8")
    if holds_source:
        (checkout / STANDARD_SOURCE).parent.mkdir(parents=True)
        (checkout / STANDARD_SOURCE).write_text("text", encoding="utf-8")
    project, _ = add_project(database, HOME_REPOSITORY, checkout)
    return project.id


def test_an_installed_standard_counts_the_answers_of_every_project_and_files_in_yesmerge(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    """An answer of YesMerge's own project on the standard's source and an answer of
    `acme/widget` on the installed standard count together, in YesMerge's repository."""
    installed_standard_in_another_project(tmp_path, monkeypatch)
    home = registered_home(database, tmp_path, holds_source=True)
    home_item = add_work_item(
        database, NewWorkItem(project_id=home, branch=BRANCH, intake=Intake(tier="auto", criterion="a bug"), at=NOW)
    )
    assert home_item is not None
    earlier = stored(home_item.id, "change").model_copy(
        update={"project_id": home, "outside_path": STANDARD_SOURCE, "ended_at": datetime.now(UTC)}
    )
    add_challenge(database, earlier)
    work_item(database, fake_github, "human")
    assert (
        challenge_pr(monkeypatch, FakeRuns(answered("change", f"OUTSIDE: {STANDARD_INSTALLED}")), "failed-fixes") == 0
    )
    out = capsys.readouterr().out
    assert f"signal same-cause fired on {STANDARD_SOURCE}: 2 challengers named" in out
    assert f"filed direction issue {HOME_REPOSITORY}#" in out
    newest = database.execute("SELECT outside_path FROM challenges ORDER BY id DESC").fetchone()
    assert newest == (STANDARD_INSTALLED,)


@pytest.mark.parametrize(
    "registered_printed",
    [
        (None, f"no project is registered for {HOME_REPOSITORY}"),
        (False, f"{HOME_REPOSITORY} holds no {STANDARD_SOURCE}"),
    ],
)
def test_an_installed_standard_without_its_source_in_yesmerge_is_not_measured(  # noqa: PLR0913 -- the fixtures and the case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    registered_printed: tuple[bool | None, str],
) -> None:
    registered, printed = registered_printed
    installed_standard_in_another_project(tmp_path, monkeypatch)
    if registered is not None:
        registered_home(database, tmp_path, holds_source=registered)
    work_item(database, fake_github, "human")
    assert (
        challenge_pr(monkeypatch, FakeRuns(answered("change", f"OUTSIDE: {STANDARD_INSTALLED}")), "failed-fixes") == 0
    )
    assert f"signal same-cause is not measured: {printed}" in capsys.readouterr().out


#: The refusal of each signal that cannot start a run on the PR: a signal on a file, and a signal
#: that has not fired.
REFUSAL_OF_SIGNAL = {
    "same-cause": "same-cause is a signal on a file",
    "forecast": f"the signal forecast has not fired on PR #{PR}",
}


@pytest.mark.parametrize("signal", REFUSAL_OF_SIGNAL)
def test_a_signal_that_cannot_start_a_run_on_the_pr_is_refused_and_starts_no_run(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    signal: str,
) -> None:
    work_item(database, fake_github)
    runs = FakeRuns()
    assert challenge_pr(monkeypatch, runs, signal) == 1
    assert REFUSAL_OF_SIGNAL[signal] in capsys.readouterr().err
    assert (runs.commands, fake_github.comments) == ([], [])


def test_the_settings_file_of_a_run_allows_no_filing_and_no_edit() -> None:
    permissions = json.loads(workers.CHALLENGER_SETTINGS_FILE.read_text(encoding="utf-8"))["permissions"]
    allowed = [rule for rule in permissions["allow"] if rule.startswith(("Edit", "Write", "Bash(yesmerge"))]
    assert allowed == ["Bash(yesmerge sql --readonly:*)"]
    assert {"Edit", "Write", "Bash(yesmerge backlog file:*)"} <= set(permissions["deny"])


def test_the_settings_file_of_a_run_lets_the_challenger_read_the_state_of_an_issue_and_of_a_pr() -> None:
    """The challenger of a file reads the present state of each pull request and issue that an option names."""
    permissions = json.loads(workers.CHALLENGER_SETTINGS_FILE.read_text(encoding="utf-8"))["permissions"]
    assert {"Bash(gh pr view:*)", "Bash(gh issue view:*)"} <= set(permissions["allow"])
    denied_issue_commands = [rule for rule in permissions["deny"] if rule.startswith("Bash(gh issue")]
    assert "Bash(gh issue:*)" not in denied_issue_commands
    assert {"Bash(gh issue create:*)", "Bash(gh issue close:*)", "Bash(gh issue comment:*)"} <= set(
        denied_issue_commands
    )


def prompt_case(
    event: SignalEvent | None, config: ProjectConfig, signal: PullRequestSignal = "failed-fixes"
) -> challenge.ChallengeCase:
    """The case of a sample pull request whose prompt reads `event` and `config`, at the signal of the
    event, or at `signal`, a signal without an event, when the case has no event."""
    return challenge.ChallengeCase(
        project=Project(id=1, repo="acme/widget", primary_checkout=Path("<checkout>")),
        config=config,
        pr=PR,
        work_item_id=1,
        branch="feature",
        tier="auto",
        signal=signal if event is None else event.signal,
        event=event,
        protected_texts={},
        timeout=10,
    )


#: The config of a sample project whose values differ from the defaults, which the prompts of a pull request name.
CONFIG_OF_THE_PROMPTS = ProjectConfig.model_validate(
    {
        "project": {"specs_dir": "design/specs", "plans_dir": "design/plans"},
        "tiers": {"forecast_overrun_multiple": 2.5, "auto_max_cognitive_delta": 12},
        "guard": {"protected_paths": ["rules/", "AGENTS.md"]},
    }
)


@pytest.mark.parametrize(
    ("signal", "words"),
    [
        ("forecast", "reached 2.5 times the count"),
        ("complexity", "by more than 12."),
        ("review-fixes", "added more than 0.2 times"),
        ("protected-change", "starts with one of these paths: `rules/`, `AGENTS.md`."),
        ("protected-change", "by more than 300 bytes."),
    ],
)
def test_the_prompts_of_a_pull_request_name_the_values_of_the_config(
    tmp_path: Path, signal: PullRequestSignal, words: str
) -> None:
    """The prompts give the values of `yesmerge.toml`, so the run does not read the file."""
    request = challenge.PullRequestChallenge(pr=PR, signal=signal, reason=None, finding=None)
    assert words in challenge.pull_request_prompt(request, prompt_case(None, CONFIG_OF_THE_PROMPTS), tmp_path)


def test_the_prompt_of_a_pull_request_names_the_plan_folders_and_not_the_config_file(tmp_path: Path) -> None:
    """The prompt names the folders of the plans, and no part after the material sends the run to
    `yesmerge.toml`."""
    request = challenge.PullRequestChallenge(pr=PR, signal="forecast", reason=None, finding=None)
    prompt = challenge.pull_request_prompt(request, prompt_case(None, CONFIG_OF_THE_PROMPTS), tmp_path)
    assert "the plans are in these folders: `design/specs`, `design/plans`." in prompt
    questions = prompt.split("## Questions that can help")[1]
    assert "yesmerge.toml`" not in questions


def test_a_dropped_protected_instruction_may_stand_in_an_installed_standard(tmp_path: Path) -> None:
    """Step 3 of the prompt at the signal `protected-change` searches the installed
    standards and skills, except the installed copy of a changed file. The verdict keeps an
    instruction that step 3 finds. The run may read the installed files."""
    installed = "~/.local/share/yesmerge/"
    request = challenge.PullRequestChallenge(pr=PR, signal="protected-change", reason=None, finding=None)
    event = SignalEvent(
        signal="protected-change",
        finding_id=None,
        checkpoint_id=None,
        score=None,
        line="over the limits",
        key="protected:x",
    )
    prompt = challenge.pull_request_prompt(request, prompt_case(event, ProjectConfig()), tmp_path)
    step_3 = prompt.split("\n3. Other places.")[1].split("\n4. ")[0]
    verdict = prompt.split("\n4. Verdict.")[1]
    assert f"{installed}`. Leave out the installed copy of a changed file" in step_3.splitlines()[0]
    assert "drops an instruction that the search of step 3 found in no other place" in verdict
    permissions = json.loads(workers.CHALLENGER_SETTINGS_FILE.read_text(encoding="utf-8"))["permissions"]
    assert f"Read({installed}**)" in permissions["allow"]


def test_the_prompt_at_failed_fixes_names_the_signal_in_its_event_line(tmp_path: Path) -> None:
    """The prompt names each signal by its name, and no signal by a number."""
    request = challenge.PullRequestChallenge(pr=PR, signal="failed-fixes", reason="three fixes failed", finding=None)
    prompt = challenge.pull_request_prompt(request, prompt_case(None, ProjectConfig()), tmp_path)
    assert (
        "\nThe signal `failed-fixes` has no recorded event. The session that wrote the change gave this reason, which "
        "names the failure: three fixes failed\n"
    ) in prompt
    assert not re.search(r"\bsignal \d", prompt, re.IGNORECASE)


#: Each signal whose challenger reads the prompt `challenger/pull_request.md`.
PULL_REQUEST_PROMPT_SIGNALS = [signal for signal in get_args(PullRequestSignal) if signal != "protected-change"]


def opening_words(signal: str) -> str:
    """The words of the paragraph of `signal` before its first slot, which name that one signal."""
    paragraph = (PACKAGE_PROMPTS / challenge.SIGNAL_PARAGRAPHS / f"{signal}.md").read_text(encoding="utf-8")
    return paragraph.splitlines()[0].split("$")[0]


@pytest.mark.parametrize("signal", PULL_REQUEST_PROMPT_SIGNALS)
def test_the_prompt_holds_only_the_paragraph_of_its_own_signal(tmp_path: Path, signal: PullRequestSignal) -> None:
    """The code knows the signal of the run, so the prompt holds no paragraph of another signal."""
    request = challenge.PullRequestChallenge(pr=PR, signal=signal, reason="three fixes failed", finding=None)
    prompt = challenge.pull_request_prompt(request, prompt_case(None, ProjectConfig()), tmp_path)
    answers = prompt.split("\n## The answers of your signal\n")[1].split("\n## ")[0]
    assert f"\n{opening_words(signal)}" in answers
    assert [other for other in PULL_REQUEST_PROMPT_SIGNALS if opening_words(other) in prompt] == [signal]


@pytest.mark.parametrize("signal", [signal for signal in PULL_REQUEST_PROMPT_SIGNALS if signal != "contradiction"])
def test_each_answer_that_the_prompt_names_fits_its_signal(tmp_path: Path, signal: PullRequestSignal) -> None:
    """The answer line of every prompt once gave `keep, apply the fix` as its example, and a
    challenger at the signal `complexity` copied it, so the code refused the report."""
    request = challenge.PullRequestChallenge(pr=PR, signal=signal, reason="three fixes failed", finding=None)
    prompt = challenge.pull_request_prompt(request, prompt_case(None, ProjectConfig()), tmp_path)
    spans = [span.removeprefix("ANSWER: ") for span in re.findall(r"`([^`\n]*)`", prompt)]
    named = [span for span in spans if span in ANSWER_OF_TEXT]
    assert named
    for text in named:
        read_answer(f"## Verdict\n\nANSWER: {text}\nOUTSIDE: none\nCAUSE: code", signal, tmp_path)


@pytest.mark.parametrize("answer", ["keep", "change-rewrite", "change"])
def test_the_prompt_at_contradiction_names_each_answer_of_the_signal_and_its_material(
    tmp_path: Path, answer: Answer
) -> None:
    """The challenger at the signal `contradiction` answers in the words of the signal, which the
    command reads, and reads the files of the contradiction that the material holds."""
    request = challenge.PullRequestChallenge(
        pr=PR, signal="contradiction", reason="the choices", finding=None, other=94
    )
    prompt = challenge.pull_request_prompt(request, prompt_case(None, ProjectConfig(), "contradiction"), tmp_path)
    words = answer_words("contradiction", answer)
    assert f"`{words}`" in prompt
    assert "which names the decision and the two choices: the choices\n" in prompt
    assert all(f"`{name}`" in prompt for name in ("pull_request.md", "other.md", "other.patch"))
    read = read_answer(f"## Verdict\n\nANSWER: {words}\nOUTSIDE: none\nCAUSE: code", "contradiction", tmp_path)
    assert read.answer == answer


def challenge_run(role: ModelRole, checkout: Path) -> headless_runs.ChallengeRun:
    """The run of a challenger on the model of `role` in `checkout`, as `run_until_answered` hands it to
    `run_challenger`."""
    return headless_runs.ChallengeRun(
        role=role,
        prompt="the prompt",
        checkout=checkout,
        environment={},
        logs=checkout,
        purpose=RunPurpose(name="the challenger", pr=PR),
    )


def test_a_codex_run_reads_its_report_from_the_file_of_its_o_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs = FakeRuns(answered("keep"))
    monkeypatch.setattr(command, "run_to_log", runs)
    run = headless_runs.run_challenger(challenge_run("codex-strong", tmp_path), tmp_path / "run-1.log")
    assert runs.commands[0][:10] == [
        "codex",
        "exec",
        "-m",
        MODEL_OF_ROLE["codex-strong"],
        "-c",
        f"model_reasoning_effort={EFFORT_OF_ROLE['codex-strong']}",
        "-s",
        "read-only",
        "-c",
        'web_search="live"',
    ]
    assert (run.session_id, run.report) == ("019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b", answered("keep")[1])


def test_a_claude_run_and_its_start_check_get_the_workers_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`yesmerge.origins.command` drops the Claude token at the start of another vendor's CLI."""
    runs = FakeRuns(answered("keep"))
    monkeypatch.setattr(command, "run_to_log", runs)
    checked: list[Mapping[str, str]] = []

    def start_check(_program: str, _folder: Path, environment: Mapping[str, str]) -> None:
        checked.append(environment)

    monkeypatch.setattr(agent_clis, "failed_start", start_check)
    environment = {config.CLAUDE_TOKEN_VARIABLE: "the-workers-token", "WORKER_SETTING": "on"}
    started = dataclasses.replace(challenge_run("claude-strong", tmp_path), environment=environment)
    headless_runs.run_challenger(started, tmp_path / "run-1.log")
    for seen in (checked[0], runs.environments[0]):
        assert seen.get(config.CLAUDE_TOKEN_VARIABLE) == "the-workers-token"
        assert seen["WORKER_SETTING"] == "on"


@pytest.mark.parametrize("role", ["claude-strong", "codex-strong"])
def test_the_report_of_a_run_drops_its_turn_end_line(
    role: ModelRole, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exit_status, report = answered("keep")
    monkeypatch.setattr(command, "run_to_log", FakeRuns((exit_status, f"{report}\n\nGATE: done\n")))
    run = headless_runs.run_challenger(challenge_run(role, tmp_path), tmp_path / "run-1.log")
    assert run.report == f"{report}\n"


def test_the_report_of_a_claude_run_leaves_out_what_the_run_wrote_on_its_standard_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A warning of the CLI stays out of the report, and stays in the error log."""

    def warning_run(*_: object) -> list[str]:
        result = json.dumps({"type": "result", "result": "ANSWER: keep"})
        return python_command(f"import sys\nprint({result!r})\nprint('warning', file=sys.stderr)")

    monkeypatch.setattr(headless_runs, "report_command", warning_run)
    log = tmp_path / "run-1.log"
    run = headless_runs.run_challenger(challenge_run("claude-strong", tmp_path), log)
    assert (run.report, command.error_log_of(log).read_text(encoding="utf-8")) == ("ANSWER: keep\n", "warning\n")


def test_a_claude_run_reports_its_result_text_and_stores_the_limits_of_its_newest_event_at_its_start(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run prints a stream of JSON lines, and an older event of the same run gives way."""
    _, report = answered("keep")
    stream = "".join(
        json.dumps(line) + "\n"
        for line in (
            {"type": "system", "subtype": "init"},
            limits_event(0.40),
            limits_event(0.51),
            {"type": "result", "subtype": "success", "result": report, "num_turns": 2},
        )
    )
    monkeypatch.setattr(command, "run_to_log", FakeRuns((0, stream)))
    run = headless_runs.run_challenger(challenge_run("claude-strong", tmp_path), tmp_path / "run-1.log")
    assert run.report == f"{report}\n"
    [(vendor, at, percent)] = connection.execute("SELECT vendor, at, seven_day_percent FROM usage_samples").fetchall()
    assert (vendor, datetime.fromisoformat(at), percent) == ("claude", run.started_at, 51.0)


def test_a_codex_run_stores_no_claude_limits(
    connection: sqlite3.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(command, "run_to_log", FakeRuns((0, json.dumps(limits_event(0.51)))))
    headless_runs.run_challenger(challenge_run("codex-strong", tmp_path), tmp_path / "run-1.log")
    assert connection.execute("SELECT count(*) FROM usage_samples").fetchone() == (0,)


def limits_event(utilization: float) -> dict[str, object]:
    """A `rate_limit_event` line of `claude -p` with the weekly window at `utilization`."""
    window = {"utilization": utilization, "resetsAt": 1797458400, "status": "allowed"}
    return {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"seven_day": window}}}


def run_report(model: str, session_id: str | None, log: Path) -> headless_runs.RunReport:
    """A run on `model` of the session `session_id` that exited 0."""
    return headless_runs.RunReport(
        model=model, session_id=session_id, exit_status=0, report="", log=log, started_at=NOW, ended_at=NOW
    )


#: The error of a read of a folder: POSIX names the path a folder, and Windows refuses the access.
FOLDER_READ_ERROR = "Permission denied" if sys.platform == "win32" else "Is a directory"


@pytest.mark.parametrize(
    ("role", "session_id", "rollout", "usage", "printed"),
    [
        ("claude-strong", CODEX_SESSION, "file", None, ""),
        ("codex-strong", None, "file", {}, ""),
        ("codex-strong", CODEX_SESSION, "file", {"gpt-5.6-sol": FIRST_TOTAL}, ""),
        (
            "codex-strong",
            CODEX_SESSION,
            None,
            {},
            f"0 Codex rollouts under {{root}} carry the session id {CODEX_SESSION}",
        ),
        ("codex-strong", CODEX_SESSION, "folder", {}, FOLDER_READ_ERROR),
    ],
    ids=["claude", "codex-without-session", "codex-rollout", "codex-without-rollout", "codex-unreadable-rollout"],
)
def test_the_tokens_of_a_codex_run_come_from_its_rollout_and_a_claude_run_stores_none(  # noqa: PLR0913
    codex_home: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    role: ModelRole,
    session_id: str | None,
    rollout: Literal["file", "folder"] | None,
    usage: dict[str, TokenCounts] | None,
    printed: str,
) -> None:
    """The tokens of a Codex inventor stood only in the log of its run, which left with
    the worktree. A folder in place of the rollout makes its read raise an `OSError`."""
    if rollout is not None:
        write_rollout(codex_home, CODEX_SESSION, META, SOL_TURN, FIRST_COUNT)
    if rollout == "folder":
        (written,) = codex_home.glob(f"*/*/*/rollout-*-{CODEX_SESSION}.jsonl")
        written.unlink()
        written.mkdir()
    log = tmp_path / "run-1.log"
    assert headless_runs.run_usage(run_report(MODEL_OF_ROLE[role], session_id, log)) == usage
    out = capsys.readouterr().out
    assert printed.format(root=codex_home) in out
    assert ("warning: YesMerge stores no tokens" in out) == bool(printed)


def test_the_tokens_of_a_run_of_no_vendor_raise(tmp_path: Path) -> None:
    with pytest.raises(YesMergeError, match="yesmerge counts no tokens of a run of the direction check on the model"):
        headless_runs.run_usage(run_report("mistral-large", "conversation-1", tmp_path / "run-1.log"))


def test_a_gemini_run_without_a_kept_answer_counts_no_tokens_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", tmp_path / "answers")
    assert headless_runs.run_usage(run_report("gemini-4-argon-high", "conversation-1", tmp_path / "run-1.log")) == {}
    assert "kept no Antigravity answer of the conversation conversation-1" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("limit", "argv", "limits", "failure"),
    [
        (
            "timeout",
            python_command(f"print('started', flush=True)\n{SLEEPER}"),
            (0.5, 5.0),
            "the run did not finish within its time limit",
        ),
        ("no-output", python_command(SLEEPER), (30.0, 0.2), "the run wrote no output within its first-output limit"),
    ],
)
def test_a_run_killed_at_a_limit_fails_once_and_logs_one_error(  # noqa: PLR0913
    limit: command.StopLimit,
    argv: list[str],
    limits: tuple[float, float],
    failure: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run killed at its time limit raised out of the retry loop, so that
    `yesmerge challenge designs` lost the report of the other inventor."""
    time_limit, first_output_limit = limits

    def hanging_run(*_: object) -> list[str]:
        return argv

    monkeypatch.setattr(headless_runs, "report_command", hanging_run)
    codex_origin = dataclasses.replace(VENDOR_ORIGINS["codex"], first_output_seconds=first_output_limit)
    monkeypatch.setitem(VENDOR_ORIGINS, "codex", codex_origin)
    started = dataclasses.replace(challenge_run("codex-strong", tmp_path), time_limit_seconds=time_limit)
    [attempt] = headless_runs.run_until_answered(started, str)
    assert (attempt.run.stopped, attempt.answer, attempt.failure) == (limit, None, failure)
    errors = [line["message"] for line in tool_runs() if line["level"] == "ERROR"]
    if limit == "timeout":
        assert errors == [
            f"the challenger of PR #{PR} failed, and its retry rule allows no other run; the runs ended: a timeout"
        ]
        assert runner_errors() == []
        return
    assert errors == []
    [(project, error, level)] = runner_errors()
    assert (project, level) == (None, "ERROR")
    assert error.startswith(f"the headless run on {MODEL_OF_ROLE['codex-strong']} stopped: `{argv[0]}` wrote no output")
    log = tmp_path / "run-1.log"
    assert f"its logs are {log} and {command.error_log_of(log)}" in error


#: The text of backlog issue 41 at the top of `requirement.md`.
ISSUE_41 = "# Backlog issue #41 by acme (OWNER): Issue 41\n\nthe body of the issue\n"


@pytest.mark.parametrize(
    ("branch", "parents", "outside_parent", "text"),
    [
        ("backlog/41", {}, None, ISSUE_41),
        (
            "backlog/41",
            {41: 20, 20: 10},
            None,
            f"{ISSUE_41}\n# Parent issue #20 by acme (OWNER): Issue 20\n\nthe goal\n\n# Parent issue #10 by acme (OWNER): Issue 10\n\n\n",
        ),
        ("backlog/41", {}, "acme/gadget", f"{ISSUE_41}\n# Parent issue acme/gadget#5 by acme (OWNER): Issue 5\n\n\n"),
        ("feature", {41: 20}, None, f"# Pull request #{PR} by acme (OWNER): PR {PR}\n\n\n"),
    ],
)
def test_the_requirement_is_the_issue_with_its_parents_or_the_body_of_the_pull_request(  # noqa: PLR0913 -- the columns of the parametrize table; one case object would hide each value of a row
    fake_github: FakeGithub, branch: str, parents: dict[int, int], outside_parent: str | None, text: str
) -> None:
    fake_github.issues[41] = ("Issue 41", "the body of the issue")
    fake_github.issues[20] = ("Issue 20", "the goal")
    fake_github.parents.update(parents)
    if outside_parent is not None:
        fake_github.outside_parents[41] = IssueReference(repo=outside_parent, number=5)
    fake_github.add(PR, branch, "OPEN")
    case = challenge.ChallengeCase(
        project=Project(id=1, repo="acme/widget", primary_checkout=Path.cwd()),
        config=ProjectConfig(),
        pr=PR,
        work_item_id=1,
        branch=branch,
        tier="human",
        signal="escalation",
        event=None,
        protected_texts={},
        timeout=10,
    )
    assert challenge.requirement(case) == text


def test_the_review_text_holds_the_comments_on_the_diff_and_the_conversation() -> None:
    comments = PullRequestComments(
        on_diff=(
            DiffComment(
                id=1,
                url=COMMENT_URL,
                in_reply_to_id=None,
                path="src/a.py",
                line=3,
                original_line=3,
                body="a finding",
                author="msoikis",
                created_at=NOW,
                author_role="OWNER",
            ),
            DiffComment(
                id=2,
                url=COMMENT_URL,
                in_reply_to_id=1,
                path="src/a.py",
                line=None,
                original_line=3,
                body="fixed",
                author="msoikis",
                created_at=datetime(2026, 10, 6, 12, 30, tzinfo=timezone(timedelta(hours=3))),
                author_role="OWNER",
            ),
        ),
        conversation=(
            Comment(
                id=9, url=COMMENT_URL, body="the summary", author="claude-bot", author_role="MEMBER", created_at=NOW
            ),
        ),
    )
    text = challenge.review_text(comments)
    assert "### src/a.py:3, comment 1, by msoikis (OWNER) at 2026-10-06 09:00 UTC\n\na finding" in text
    assert (
        "### src/a.py:file, comment 2, a reply to comment 1, by msoikis (OWNER) at 2026-10-06 09:30 UTC\n\nfixed"
        in text
    )
    assert "### Conversation comment 9, by claude-bot (MEMBER) at 2026-10-06 09:00 UTC\n\nthe summary" in text


def test_the_store_refuses_a_second_answer_of_one_finding(
    database: sqlite3.Connection, fake_github: FakeGithub
) -> None:
    (finding,) = findings(database, work_item(database, fake_github), ("escalated", 8))
    answer = stored(1, "keep-fix").model_copy(update={"signal": "escalation", "event_key": finding_key(finding)})
    add_challenge(database, answer)
    with pytest.raises(YesMergeError, match="already holds an answer"):
        add_challenge(database, answer)


@pytest.mark.parametrize(
    ("earlier_key", "refused"),
    [("round:2", True), ("checkpoint:3", False)],
    ids=["same-key", "other-key"],
)
def test_the_store_refuses_a_second_answer_of_one_event_key(  # noqa: PLR0913
    database: sqlite3.Connection, fake_github: FakeGithub, earlier_key: str | None, refused: bool
) -> None:
    item = work_item(database, fake_github)
    add_challenge(database, stored(item, "keep").model_copy(update={"event_key": earlier_key}))
    answer = stored(item, "keep").model_copy(update={"event_key": "round:2"})
    if refused:
        with pytest.raises(YesMergeError, match="already holds an answer"):
            add_challenge(database, answer)
    else:
        add_challenge(database, answer)
    assert len(rows(database)) == (1 if refused else 2)


def test_the_store_keeps_each_answer_at_the_signal_failed_fixes(
    database: sqlite3.Connection, fake_github: FakeGithub
) -> None:
    item = work_item(database, fake_github)
    answer = stored(item, "change").model_copy(update={"signal": "failed-fixes"})
    add_challenge(database, answer)
    add_challenge(database, answer)
    assert rows(database) == [("failed-fixes", "change", None)] * 2


def test_an_answer_stored_during_the_run_refuses_the_answer_of_the_run(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A second call answers round 2 while the first call's run goes on, after the first call's check."""
    item = work_item(database, fake_github)
    second_round(database, item, monkeypatch, 8)
    runs = FakeRuns(answered("keep"))

    def run_while_another_call_answers(  # noqa: PLR0913 -- the signature of `run_to_log`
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
        answer = stored(item, "change").model_copy(update={"event_key": second_review_key(ROUND_1_HEAD)})
        add_challenge(database, answer)
        return runs(started, folder, environment, log, purpose=purpose, time_limit=time_limit, error_log=error_log)

    assert challenge_pr(monkeypatch, run_while_another_call_answers, "second-review") == 1
    assert "the event of this second-review answer already holds an answer" in capsys.readouterr().err
    assert rows(database) == [("second-review", "change", second_review_key(ROUND_1_HEAD))]
    assert challenger_comments(fake_github) == []


def test_a_report_that_fails_to_post_is_acted_on_and_exits_1_with_the_stored_answer(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_item(database, fake_github, "human")
    fake_github.writes_fail = True
    assert challenge_pr(monkeypatch, FakeRuns(answered("change")), "failed-fixes") == 1
    printed = capsys.readouterr()
    assert rows(database) == [("failed-fixes", "change", None)]
    (answer,) = database.execute("SELECT id FROM challenges").fetchone()
    assert f"the comment on #{PR} was not posted" in printed.err
    printed_command = f'yesmerge sql --readonly "SELECT report FROM challenges WHERE id = {answer}"'
    assert (
        f"error: the challenger's report did not reach #{PR} in full; read it with `{printed_command}`\n"
    ) in printed.err
    assert challenge.next_step("failed-fixes", "change") in printed.out
    assert main(shlex.split(printed_command)[1:]) == 0
    (report,) = database.execute("SELECT report FROM challenges WHERE id = ?", (answer,)).fetchone()
    assert report.splitlines()[0] in capsys.readouterr().out


def test_an_act_that_raises_after_a_failed_post_still_leaves_the_command_that_reads_the_report(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failed_measure(*_: object) -> None:
        raise YesMergeError("the read of the closed direction issues failed")

    work_item(database, fake_github, "human")
    fake_github.writes_fail = True
    monkeypatch.setattr(challenge, "_measure_same_cause", failed_measure)
    report = answered("change", "OUTSIDE: src/yesmerge/cli/shell.py")
    assert challenge_pr(monkeypatch, FakeRuns(report), "failed-fixes") == 1
    printed = capsys.readouterr().err
    assert "error: the challenger's report did not reach #" in printed
    assert printed.index("did not reach") < printed.index("the read of the closed direction issues failed")


#: The backlog issue whose Forecast line forecasts 10 code lines, and its branch.
FORECAST_ISSUE = 30
FORECAST_BRANCH = f"backlog/{FORECAST_ISSUE}"


def overrun_forecast(database: sqlite3.Connection, fake_github: FakeGithub, work_item_id: int) -> int:
    """The issue `FORECAST_ISSUE`, whose Forecast line forecasts 10 code lines, and checkpoints that
    built 100. Return the id of the feature checkpoint, the event of the signal `forecast`."""
    body = item_body(ItemText(why="why", where="a.py", source="task T1", forecast=10))
    fake_github.issues[FORECAST_ISSUE] = ("the task", body)
    return add_checkpoint(database, checkpoint_row(work_item_id, 2, "feature", lines=200)).id


def test_forecast_stores_its_checkpoint_demotes_on_change_and_refuses_a_second_call(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    item = work_item(database, fake_github, branch=FORECAST_BRANCH)
    feature = overrun_forecast(database, fake_github, item)
    found = find_work_item(database, item)
    assert found is not None
    records = PullRequestRecords(database, registered_project(database, Path.cwd()), found, Path.cwd(), 10)
    assert [event.key for event in unanswered_events(records, REVIEW_RECORD_SIGNALS)] == [f"checkpoint:{feature}"]
    runs = FakeRuns(answered("change"))
    assert challenge_pr(monkeypatch, runs, "forecast") == 0
    assert "forecast 10 code lines, built +100" in runs.commands[0][-1]
    assert "gave this reason" not in runs.commands[0][-1]
    assert database.execute("SELECT signal, answer, event_key FROM challenges").fetchall() == [
        ("forecast", "change", f"checkpoint:{feature}")
    ]
    assert challenger_comments(fake_github)[0].splitlines()[0].endswith(f"checkpoint {feature} · answer `change`")
    assert tier_causes(database)[-1] == ("human", "forecast-overrun")
    assert unanswered_events(records, REVIEW_RECORD_SIGNALS) == []
    assert challenge_pr(monkeypatch, FakeRuns(), "forecast") == 1
    assert f"checkpoint {feature} holds an answer already" in capsys.readouterr().err


def test_the_unanswered_events_run_the_challenger_and_a_demotion_ends_the_events_of_tier_auto(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    item = work_item(database, fake_github, branch=FORECAST_BRANCH)
    body = item_body(ItemText(why="why", where="a.py", source="task T1", forecast=10))
    fake_github.issues[FORECAST_ISSUE] = ("the task", body)
    for identifier, cognitive in ((1, 40), (2, 35)):
        add_checkpoint(database, checkpoint_row(item, identifier, "feature", cognitive=cognitive, lines=200))
    monkeypatch.setattr(command, "run_to_log", FakeRuns(answered("change")))
    assert challenge.challenge_unanswered_events(PR, REVIEW_RECORD_SIGNALS) == 0
    out = capsys.readouterr().out
    assert "signal forecast fired, and its event holds no answer: checkpoint 1" in out
    assert "running the challenger on checkpoint 1" in out
    assert f"takes {challenge.RUN_MINUTES}" in out
    assert "signal complexity" not in out
    assert rows(database) == [("forecast", "change", "checkpoint:1")]
    assert tier_causes(database)[-1] == ("human", "forecast-overrun")


def test_a_keep_on_forecast_leaves_the_complexity_event_of_the_same_checkpoint_to_its_own_run(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = work_item(database, fake_github, branch=FORECAST_BRANCH)
    body = item_body(ItemText(why="why", where="a.py", source="task T1", forecast=10))
    fake_github.issues[FORECAST_ISSUE] = ("the task", body)
    add_checkpoint(database, checkpoint_row(item, 1, "feature", lines=100))
    add_checkpoint(database, checkpoint_row(item, 2, "feature", cognitive=40, lines=200))
    runs = FakeRuns(answered("keep"), answered("keep"))
    monkeypatch.setattr(command, "run_to_log", runs)
    assert challenge.challenge_unanswered_events(PR, REVIEW_RECORD_SIGNALS) == 0
    assert rows(database) == [("forecast", "keep", "checkpoint:2"), ("complexity", "keep", "checkpoint:2")]


def test_an_event_whose_runs_fail_runs_once_and_exits_1(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = work_item(database, fake_github, branch=FORECAST_BRANCH)
    overrun_forecast(database, fake_github, item)
    runs = FakeRuns(*[EXITED] * 4)
    monkeypatch.setattr(command, "run_to_log", runs)
    assert challenge.challenge_unanswered_events(PR, REVIEW_RECORD_SIGNALS) == 1
    assert len(runs.commands) == 4
    assert rows(database) == []


def test_complexity_demotes_with_the_trigger_challenge(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = work_item(database, fake_github)
    ladder: list[tuple[int, CheckpointKind, int]] = [(1, "feature", 40), (2, "feature", 35)]
    for identifier, kind, cognitive in ladder:
        add_checkpoint(database, checkpoint_row(item, identifier, kind, cognitive=cognitive))
    assert challenge_pr(monkeypatch, FakeRuns(answered("change")), "complexity") == 0
    assert database.execute("SELECT signal, event_key FROM challenges").fetchall() == [("complexity", "checkpoint:2")]
    assert tier_causes(database)[-1] == ("human", "challenge")


PROTECTED_FILE = "plugin/skills/rules/SKILL.md"
PROTECTED_MEASURE = f"markdown changes to protected paths at tier auto, over the limits of a small change: {PROTECTED_FILE} (+900 bytes)"


def over_the_limits(records: PullRequestRecords, pr: int) -> ProtectedChanges:
    """The gate's measure of a protected change over the limits, without git and GitHub."""
    return ProtectedChanges(
        uncovered=(),
        over_the_limits=(f"{PROTECTED_FILE} (+900 bytes)",),
        small=(),
        fingerprint="f1",
        texts={PROTECTED_FILE: FileTexts(before="the old rule", after="the new rule")},
    )


class ProtectedChangeCase(NamedTuple):
    """The small-change check's answer at the signal `protected-change` and the text of its `ITEM:`
    line, the stored answer, the tier rows after it, and the refusal of a second call."""

    answer: str
    item: str
    stored: Answer
    tiers: list[tuple[str, str]]
    second_call: str


@pytest.mark.parametrize(
    "case",
    [
        ProtectedChangeCase(
            "small", "none", "keep", [("auto", INTAKE_REASON["auto"])], "the protected change holds an answer already"
        ),
        ProtectedChangeCase(
            "not small",
            "none",
            "change",
            [("auto", INTAKE_REASON["auto"]), ("human", "list-item")],
            f"the signal protected-change has not fired on PR #{PR}",
        ),
        ProtectedChangeCase(
            "not small",
            "8",
            "change",
            [("auto", INTAKE_REASON["auto"]), ("human", "list-item")],
            f"the signal protected-change has not fired on PR #{PR}",
        ),
    ],
    ids=["small", "not small", "not small on item 8"],
)
def test_the_small_change_check_answers_the_pull_request_and_demotes_on_item_8_at_not_small(  # noqa: PLR0913 -- the fixtures and the case
    case: ProtectedChangeCase,
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(direction_events, "protected_changes_at_head", over_the_limits)
    work_item(database, fake_github)
    names = (f"merge_base/{PROTECTED_FILE}", f"head/{PROTECTED_FILE}")
    runs = MaterialReadingRuns(answered(case.answer, f"ITEM: {case.item}"), names=names)
    assert challenge_pr(monkeypatch, runs, "protected-change") == 0
    assert f"The event: {PROTECTED_MEASURE}." in runs.commands[0][-1]
    assert [runs.seen[name] for name in names] == ["the old rule", "the new rule"]
    assert database.execute("SELECT signal, answer, event_key FROM challenges").fetchall() == [
        ("protected-change", case.stored, "protected:f1")
    ]
    header = challenger_comments(fake_github)[0].splitlines()[0]
    assert header.startswith(f"**The small-change check {MODEL_OF_ROLE['claude-strong']}** · signal `protected-change`")
    assert header.endswith(f"the protected change · answer `{case.answer}`")
    assert tier_causes(database) == case.tiers
    [newest_reason] = database.execute("SELECT reason FROM tier_changes ORDER BY at DESC, id DESC LIMIT 1").fetchone()
    [answer_id] = database.execute("SELECT id FROM challenges").fetchone()
    demoted = case.stored == "change"
    assert moving_answer(newest_reason) == (answer_id if demoted else None)
    printed = capsys.readouterr().out.splitlines()
    assert printed[-1] == challenge.SMALL_CHANGE_STEPS[case.stored]
    if demoted:
        assert newest_reason == (
            f"{CHALLENGE_REASON_PREFIX}the small-change check answered not small, answer {answer_id}, "
            'list item 8: "the process documents"'
        )
        assert (
            f"the small-change check {MODEL_OF_ROLE['claude-strong']}, 0 minutes: not small, list item 8, answer {answer_id}"
            in printed
        )
        assert challenge.SMALL_CHANGE_APPROVAL in printed
    assert challenge_pr(monkeypatch, FakeRuns(), "protected-change") == 1
    assert case.second_call in capsys.readouterr().err


@pytest.mark.parametrize("answer", ["keep", "change"])
def test_the_small_change_check_refuses_the_answer_words_of_the_challenger_and_runs_again(  # noqa: PLR0913 -- the fixtures and the case
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    monkeypatch.setattr(direction_events, "protected_changes_at_head", over_the_limits)
    work_item(database, fake_github)
    runs = FakeRuns(answered(answer, "ITEM: none"), answered("small", "ITEM: none"))
    assert challenge_pr(monkeypatch, runs, "protected-change") == 0
    assert len(runs.commands) == 2
    assert rows(database) == [("protected-change", "keep", "protected:f1")]


def test_two_failed_runs_of_the_small_change_check_demote_with_the_trigger_challenge(  # noqa: PLR0913 -- the fixtures
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(direction_events, "protected_changes_at_head", over_the_limits)
    work_item(database, fake_github)
    assert challenge_pr(monkeypatch, FakeRuns((0, "no answer"), (0, "no answer")), "protected-change") == 1
    assert tier_causes(database)[-1] == ("human", "challenge")
    [newest_reason] = database.execute("SELECT reason FROM tier_changes ORDER BY at DESC, id DESC LIMIT 1").fetchone()
    assert newest_reason == f"{CHALLENGE_REASON_PREFIX}2 runs of the small-change check failed"
    (comment,) = challenger_comments(fake_github)
    assert comment.startswith("**The small-change check, 2 failed runs** · signal `protected-change`")
    assert capsys.readouterr().out.splitlines()[-1] == challenge.next_step_of_row(challenge.FAILED_RUNS)


def test_runs_that_each_exit_with_an_error_keep_the_tier_and_the_next_call_runs_again(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Both runs of a challenger exited 1 on a Cloudflare block, and the demotion left no
    command that could run the challenger at the signal `protected-change` again."""
    monkeypatch.setattr(direction_events, "protected_changes_at_head", over_the_limits)
    work_item(database, fake_github)
    assert challenge_pr(monkeypatch, FakeRuns(BLOCKED, BLOCKED), "protected-change") == 1
    printed = capsys.readouterr().out.splitlines()
    assert printed[0] == challenge.EXITED_RUNS
    assert printed[-2:] == [
        f"PR #{PR} keeps tier auto; after the human's ruling, `yesmerge challenge pr {PR} --signal protected-change` can run "
        "the challenger again",
        challenge.next_step_of_row(challenge.EXITED_RUNS),
    ]
    assert rows(database) == []
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]
    assert challenge_pr(monkeypatch, FakeRuns(answered("small", "ITEM: none")), "protected-change") == 0
    assert rows(database) == [("protected-change", "keep", "protected:f1")]


ROUND_1_HEAD, ROUND_2_HEAD = "1" * 40, "2" * 40
FIX_DIFF = "--- a/src/a.py\n+++ b/src/a.py\n@@ -10 +10,2 @@\n-old\n+new 10\n+new 11\n"


def second_round(  # noqa: PLR0913
    database: sqlite3.Connection,
    work_item_id: int,
    monkeypatch: pytest.MonkeyPatch,
    score: int,
    round_2_url: str = f"https://github.com/acme/widget/pull/{PR}#discussion_r2",
) -> None:
    """Round 1 at one head, and round 2 at a later head with one accepted finding of the score. The
    comment of `round_2_url` sits on a line that a fix of round 1 changed."""
    for review_number, head in ((1, ROUND_1_HEAD), (2, ROUND_2_HEAD)):
        run = review_run(work_item_id, review_number, head)
        finding = NewReviewFinding(
            artifact="code",
            dedup_key=f"{PR}-code-{review_number:02d}",
            comment_url=f"https://github.com/acme/widget/pull/{PR}#discussion_r1"
            if review_number == 1
            else round_2_url,
            severity_claimed="must-fix",
            gate_failed="none",
            score=score,
            fix_disposition="as-proposed",
            note=None,
        )
        add_review_run(database, run, [finding])
    comment = DiffComment(
        id=2,
        url=COMMENT_URL,
        in_reply_to_id=None,
        path="src/a.py",
        line=None,
        original_line=11,
        body="a finding",
        author="msoikis",
        created_at=NOW,
        author_role="OWNER",
    )

    def diff_comments(repo: str, number: int, timeout: float) -> list[DiffComment]:
        return [comment]

    def diff(folder: Path, base: str, head: str, timeout: float) -> str:  # noqa: PLR0913
        assert (base, head) == (ROUND_1_HEAD, ROUND_2_HEAD)
        return FIX_DIFF

    def fetch_commit(folder: Path, commit: str, timeout: float) -> None:
        assert commit in {ROUND_1_HEAD, ROUND_2_HEAD}

    monkeypatch.setattr(github, "diff_comments", diff_comments)
    monkeypatch.setattr(git, "diff", diff)
    monkeypatch.setattr(git, "fetch_commit", fetch_commit)


def review_run(work_item_id: int, review_number: int, head: str) -> NewReviewRun:
    return NewReviewRun(
        work_item_id=work_item_id,
        head_sha=head,
        review_number=review_number,
        vendor="codex",
        model="gpt-5.6-sol",
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status="ok",
        independence="clean",
        independence_note=None,
        started_at=NOW.replace(hour=review_number),
        duration_s=None,
        recorded_at=NOW,
        reviewer_session_id=None,
    )


@pytest.mark.parametrize(("score", "reads"), [(8, True), (1, False)])
def test_the_second_review_reads_the_diff_comments_through_the_records_only_after_a_serious_finding(  # noqa: PLR0913 -- three fixtures and the two values of a case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    score: int,
    reads: bool,
) -> None:
    """A score of 8 is serious, a score of 1 is not. The records read the comments through
    `read_diff_comments`, once per event, and never from GitHub."""
    item = work_item(database, fake_github)
    second_round(database, item, monkeypatch, score)
    found = find_work_item(database, item)
    assert found is not None
    assert reads_diff_comments(database, found) is reads
    asked: list[int] = []
    on_diff = github.diff_comments("acme/widget", PR, 10)

    def read_diff_comments(pr: int) -> list[DiffComment]:
        asked.append(pr)
        return on_diff

    def ask_github(_repo: str, _number: int, _timeout: float) -> list[DiffComment]:
        pytest.fail("the records asked GitHub")

    monkeypatch.setattr(github, "diff_comments", ask_github)
    project = registered_project(database, Path.cwd())
    records = PullRequestRecords(database, project, found, Path.cwd(), 10, read_diff_comments=read_diff_comments)
    events = events_of_signal(records, "second-review")
    assert (len(events), asked) == ((1, [PR]) if reads else (0, []))


def test_a_smell_of_round_1_raises_second_review_after_a_round_2_without_a_serious_finding(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The challenger reads the smell sentence, and the command reads no diff comment for a smell."""
    second_round(database, work_item(database, fake_github), monkeypatch, 1)
    database.execute(f"UPDATE review_findings SET smells = '[\"breadth\"]' WHERE dedup_key = '{PR}-code-01'")
    database.commit()

    def ask_github(_repo: str, _number: int, _timeout: float) -> list[DiffComment]:
        pytest.fail("the records asked GitHub for the diff comments of a smell")

    monkeypatch.setattr(github, "diff_comments", ask_github)
    runs = FakeRuns((0, "## 11. Verdict\nThe design holds.\nANSWER: keep\nOUTSIDE: none\nCAUSE: code"))
    assert challenge_pr(monkeypatch, runs, "second-review") == 0
    assert (
        "recorded a smell on a finding: finding 1, the smells breadth, with the score 1 of 10" in runs.commands[0][-1]
    )
    assert rows(database) == [("second-review", "keep", second_review_key(ROUND_1_HEAD))]


def test_change_rewrite_at_second_review_is_stored_keeps_the_tier_and_prints_the_subject_and_the_rule(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    second_round(database, work_item(database, fake_github), monkeypatch, 8)
    report = "## 11. Verdict\nRewrite, likely.\nThe subject is the parser. Its rule: every path quotes once.\nANSWER: change, rewrite\nOUTSIDE: none\nCAUSE: design"
    runs = FakeRuns((0, report))
    assert challenge_pr(monkeypatch, runs, "second-review") == 0
    assert "found a finding on a line that a fix of round 1 changed: finding 2, on `" in runs.commands[0][-1]
    assert rows(database) == [("second-review", "change-rewrite", second_review_key(ROUND_1_HEAD))]
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]
    out = capsys.readouterr().out
    assert (
        "the subject and its rule:\nRewrite, likely.\nThe subject is the parser. Its rule: every path quotes once.\n"
        in out
    )
    assert challenge.next_step("second-review", "change-rewrite") in out
    assert challenger_comments(fake_github)[0].splitlines()[0].endswith("round 2 · answer `change, rewrite`")


@pytest.mark.parametrize(
    "earlier_key", [second_review_key("0" * 40), SECOND_REVIEW_KEY], ids=["earlier-cycle", "migrated-round-2"]
)
def test_an_answer_of_an_earlier_cycle_leaves_round_2_of_the_newest_cycle_to_answer(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    earlier_key: str | None,
) -> None:
    """A row that migration 22 keyed `round:2` answered round 2 of the cycle before each cycle had an
    event of its own."""
    item = work_item(database, fake_github)
    add_challenge(database, stored(item, "keep").model_copy(update={"event_key": earlier_key}))
    second_round(database, item, monkeypatch, 8)
    assert challenge_pr(monkeypatch, FakeRuns(answered("keep")), "second-review") == 0
    assert rows(database)[-1] == ("second-review", "keep", second_review_key(ROUND_1_HEAD))
    assert len(rows(database)) == 2
    assert capsys.readouterr().out.splitlines()[-1] == challenge.next_step("second-review", "keep")


def test_change_rewrite_without_a_verdict_heading_says_that_the_heading_is_missing(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    second_round(database, work_item(database, fake_github), monkeypatch, 8)
    runs = FakeRuns((0, "Rewrite, likely.\nANSWER: change, rewrite\nOUTSIDE: none\nCAUSE: design"))
    assert challenge_pr(monkeypatch, runs, "second-review") == 0
    assert f"the subject and its rule:\n{challenge.NO_VERDICT}\n" in capsys.readouterr().out


def test_a_score_of_9_at_second_review_gets_a_run_whose_keep_keeps_the_tier(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    second_round(database, work_item(database, fake_github), monkeypatch, 9)
    assert challenge_pr(monkeypatch, FakeRuns(answered("keep")), "second-review") == 0
    assert rows(database) == [("second-review", "keep", second_review_key(ROUND_1_HEAD))]
    assert tier_causes(database) == [("auto", INTAKE_REASON["auto"])]


def test_change_rewrite_outside_second_review_makes_a_failed_run(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_item(database, fake_github, "human")
    runs = FakeRuns(answered("change, rewrite"), answered("change, rewrite"))
    assert challenge_pr(monkeypatch, runs, "failed-fixes") == 1
    assert rows(database) == []


#: The URL of a round-2 finding, and how the call at the signal `second-review` is refused.
UNPLACED_FINDINGS = {
    "conversation-comment": (
        f"https://github.com/acme/widget/pull/{PR}#issuecomment-5",
        f"the signal second-review has not fired on PR #{PR}",
    ),
    "comment-gone": (f"https://github.com/acme/widget/pull/{PR}#discussion_r9", "GitHub holds no comment"),
}


@pytest.mark.parametrize("case", UNPLACED_FINDINGS.values(), ids=UNPLACED_FINDINGS.keys())
def test_a_finding_of_round_2_without_a_line_lands_on_no_fix_and_a_lost_comment_is_refused(  # noqa: PLR0913
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: tuple[str, str],
) -> None:
    url, refusal = case
    second_round(database, work_item(database, fake_github), monkeypatch, 8, url)
    runs = FakeRuns()
    assert challenge_pr(monkeypatch, runs, "second-review") == 1
    assert refusal in capsys.readouterr().err
    assert runs.commands == []


def test_a_body_at_the_limit_of_github_is_posted_whole(fake_github: FakeGithub) -> None:
    body = "x" * github.COMMENT_LENGTH_LIMIT
    assert headless_runs.post_comment("o/r", 7, body, 1.0)
    assert fake_github.comments == [(7, body)]


@pytest.mark.parametrize(
    ("body", "joiner", "count"),
    [
        ("\n\n".join(["y" * 998] * 140), "\n", 3),
        ("\n" * (github.COMMENT_LENGTH_LIMIT + 1), "\n", 2),
        ("z" * (2 * github.COMMENT_LENGTH_LIMIT), "", 3),
    ],
    # Short names, because pytest puts the name of the running test into a variable of the environment,
    # and Windows holds at most 32767 characters in one.
    ids=["paragraphs", "newlines", "one-line"],
)
def test_a_body_over_the_limit_of_github_is_posted_as_numbered_parts_that_join_to_the_body(  # noqa: PLR0913
    fake_github: FakeGithub, body: str, joiner: str, count: int
) -> None:
    assert headless_runs.post_comment("o/r", 7, body, 1.0)
    texts = [text for _, text in fake_github.comments]
    assert len(texts) == count
    assert all(len(text) <= github.COMMENT_LENGTH_LIMIT for text in texts)
    heads = [f"*Part {index} of {count}*\n\n" for index in range(1, count + 1)]
    assert all(text.startswith(head) for text, head in zip(texts, heads, strict=True))
    parts = [text.removeprefix(head) for text, head in zip(texts, heads, strict=True)]
    assert joiner.join(parts) == body


def test_a_failed_post_is_printed_and_returns_false(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.writes_fail = True
    assert not headless_runs.post_comment("o/r", 7, "z" * (2 * github.COMMENT_LENGTH_LIMIT), 1.0)
    assert capsys.readouterr().err == "the comment on #7 was not posted: `gh api` exited 1: HTTP 502\n"


#: The pull request of another session that a contradiction of `PR` names.
OTHER = 94
#: A pull request of another session that closed without a merge.
CLOSED_OTHER = 95
#: The decision and the two choices of a sample contradiction.
CONTRADICTION_REASON = "#94 makes every review round wait for the evidence; this PR lets round 2 start without it"
#: Each answer of the challenger at the signal `contradiction`, with the answer that the table `challenges` stores.
CONTRADICTION_ANSWERS: dict[str, Answer] = {
    "keep this choice": "keep",
    "take the other choice": "change-rewrite",
    "ask the human": "change",
}


def challenge_contradiction(monkeypatch: pytest.MonkeyPatch, runs: StartedRuns, other: int = OTHER) -> int:
    """Run `yesmerge challenge pr` at the signal `contradiction` on `PR` and the PR `other`."""
    monkeypatch.setattr(command, "run_to_log", runs)
    named = ["--other", str(other), "--reason", CONTRADICTION_REASON]
    return main(["challenge", "pr", str(PR), "--signal", "contradiction", *named])


def set_contradictions(value: str) -> None:
    """Set `[tiers.human] contradictions` of the project's `yesmerge.toml` to `value`."""
    settings = Path.cwd() / "yesmerge.toml"
    text = settings.read_text(encoding="utf-8")
    settings.write_text(f'{text}[tiers.human]\ncontradictions = "{value}"\n', encoding="utf-8")


def tier_reasons(database: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return database.execute("SELECT tier, cause, reason FROM tier_changes ORDER BY at, id").fetchall()


@pytest.mark.parametrize("tier", ["auto", "human"])
@pytest.mark.parametrize("switch", ["auto", "human"])
@pytest.mark.parametrize("words", list(CONTRADICTION_ANSWERS))
def test_the_challenger_settles_a_contradiction_and_the_answer_moves_the_tier_by_the_switch(  # noqa: PLR0913 -- four fixtures and the three values of a case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    words: str,
    switch: str,
    tier: Tier,
) -> None:
    """`ask the human` moves a tier-auto PR on item 9 at both values of the switch. Each other answer
    moves a tier-auto PR with the trigger `contradiction`, which the switch keeps at `auto`. A
    tier-human PR keeps its tier at every answer."""
    work_item(database, fake_github, tier)
    fake_github.add(OTHER, "backlog/90", "MERGED")
    set_contradictions(switch)
    stored_as = CONTRADICTION_ANSWERS[words]
    assert challenge_contradiction(monkeypatch, FakeRuns(answered(words))) == 0
    (answer_id,) = [row[0] for row in database.execute("SELECT id FROM challenges")]
    assert rows(database) == [("contradiction", stored_as, None)]
    printed = capsys.readouterr().out
    assert printed.splitlines()[-1] == challenge.next_step("contradiction", stored_as)
    assert printed.splitlines()[-1].startswith(f"Invoke the `direction-check` skill, and act on the row `{words}` ")
    assert (challenge.CHOICE_HEADING in printed) == (stored_as == "change-rewrite")
    assert challenger_comments(fake_github)[0].splitlines()[0].endswith(f"answer `{words}`")
    moved = tier == "auto" and (stored_as == "change" or switch == "human")
    trigger = "list-item" if stored_as == "change" else "contradiction"
    newest = tier_reasons(database)[-1]
    if moved:
        assert (newest[0], newest[1], moving_answer(newest[2])) == ("human", trigger, answer_id)
    else:
        assert newest == (tier, "criterion 1: a bug with a confirmed cause" if tier == "auto" else "list: secrets", "")
    assert fake_github.labels[PR] == [f"tier:{'human' if moved else tier}"]
    kept = tier == "auto" and not moved
    assert ("PR #7 keeps its tier: `[tiers.human] contradictions` is at `auto`." in printed) == kept
    assert (f"PR #{PR} is tier human already and keeps its tier" in printed) == (tier == "human")


def test_ask_the_human_at_contradiction_quotes_item_9_for_the_gate(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_item(database, fake_github)
    fake_github.add(OTHER, "backlog/90", "OPEN")
    assert challenge_contradiction(monkeypatch, FakeRuns(answered("ask the human"))) == 0
    reason = tier_reasons(database)[-1][2]
    assert reason.endswith(', list item 9: "a disagreement between two sources that survives verification"')


@pytest.mark.parametrize(
    ("other", "refusal"),
    [
        (PR, f"--other names PR #{PR} itself"),
        (OTHER, f"--other names #{OTHER}, which is no PR of acme/widget"),
        (CLOSED_OTHER, f"--other names PR #{CLOSED_OTHER}, which closed without a merge"),
    ],
    ids=["the-pr-itself", "no-pr", "a-closed-pr"],
)
def test_a_contradiction_with_the_pr_itself_with_no_pr_or_with_a_closed_pr_is_refused_before_any_run(  # noqa: PLR0913 -- four fixtures and the two values of a case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    other: int,
    refusal: str,
) -> None:
    work_item(database, fake_github)
    fake_github.gone_pull_requests.add(OTHER)
    fake_github.add(CLOSED_OTHER, "backlog/80", "CLOSED")
    runs = FakeRuns()
    assert challenge_contradiction(monkeypatch, runs, other) == 1
    assert refusal in capsys.readouterr().err
    assert (runs.commands, fake_github.comments, rows(database)) == ([], [], [])


def test_a_failed_read_of_the_other_pr_stops_the_command_before_any_run(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    work_item(database, fake_github)
    fake_github.add(OTHER, "backlog/90", "OPEN")
    fake_github.failing_pull_requests.add(OTHER)
    runs = FakeRuns()
    assert challenge_contradiction(monkeypatch, runs) == 1
    assert (runs.commands, rows(database), tier_causes(database)[-1][0]) == ([], [], "auto")


def numbered_diff(repo: str, number: int, timeout: float) -> str:
    """A diff that names its pull request, as `github.diff` gives a diff."""
    return f"the diff of #{number}\n"


@pytest.mark.parametrize(("state", "line"), [("MERGED", "State: merged at "), ("OPEN", "State: open\n")])
def test_the_material_of_a_contradiction_holds_both_pull_requests_on_a_backlog_branch(  # noqa: PLR0913 -- three fixtures and the two values of a case
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    state: PullRequestState,
    line: str,
) -> None:
    fake_github.issues[41] = ("The task", "the task's body")
    work_item(database, fake_github, branch="backlog/41")
    fake_github.bodies[PR] = "**Decisions I made**\n- round 2 starts without the evidence"
    fake_github.add(OTHER, "backlog/90", state)
    fake_github.titles[OTHER] = "Wait for the evidence"
    fake_github.bodies[OTHER] = "every round waits for the evidence"
    monkeypatch.setattr(github, "diff", numbered_diff)
    names = ("requirement.md", "pull_request.md", "other.md", "other.patch", "diff.patch")
    runs = MaterialReadingRuns(answered("keep this choice"), names=names)
    assert challenge_contradiction(monkeypatch, runs) == 0
    assert runs.seen["requirement.md"].startswith("# Backlog issue #41 by acme (OWNER): The task")
    assert runs.seen["pull_request.md"] == (
        f"# Pull request #{PR} by acme (OWNER): PR {PR}\n\n**Decisions I made**\n- round 2 starts without the evidence\n"
    )
    other = runs.seen["other.md"]
    assert other.startswith(f"# Pull request #{OTHER} by acme (OWNER): Wait for the evidence\n\n{line}")
    assert other.endswith("\n\nevery round waits for the evidence\n")
    assert (runs.seen["diff.patch"], runs.seen["other.patch"]) == (f"the diff of #{PR}\n", f"the diff of #{OTHER}\n")
    assert (Path.cwd() / ".git" / headless_runs.LOGS_FOLDER_NAME / f"pr-{PR}-contradiction-other-{OTHER}").is_dir()


def test_two_failed_runs_at_contradiction_go_to_the_human_and_exited_runs_keep_the_tier(  # noqa: PLR0913 -- four fixtures
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The runs fail as at every other signal: a refused answer, such as `change`, and a report
    without its lines fail, and the PR moves with the trigger `challenge`."""
    work_item(database, fake_github)
    fake_github.add(OTHER, "backlog/90", "MERGED")
    exited = FakeRuns(*[(1, "Error: connection refused")] * 4)
    assert challenge_contradiction(monkeypatch, exited) == 1
    assert capsys.readouterr().out.splitlines()[-1] == challenge.next_step_of_row(challenge.EXITED_RUNS)
    assert tier_causes(database)[-1][0] == "auto"
    failed = FakeRuns(answered("change"), (0, "a report without its lines"))
    assert challenge_contradiction(monkeypatch, failed) == 1
    assert capsys.readouterr().out.splitlines()[-1] == challenge.next_step_of_row(challenge.FAILED_RUNS)
    assert rows(database) == []
    assert tier_causes(database)[-1] == ("human", "challenge")


def test_a_second_call_on_the_same_other_pr_stores_a_second_answer(
    database: sqlite3.Connection, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer row holds no event key, so a second decision against the same PR gets a run of its own."""
    work_item(database, fake_github)
    fake_github.add(OTHER, "backlog/90", "MERGED")
    set_contradictions("auto")
    runs = FakeRuns(answered("keep this choice"), answered("take the other choice"))
    assert challenge_contradiction(monkeypatch, runs) == 0
    assert challenge_contradiction(monkeypatch, runs) == 0
    assert rows(database) == [("contradiction", "keep", None), ("contradiction", "change-rewrite", None)]
