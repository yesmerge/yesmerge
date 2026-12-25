"""`yesmerge review`, from the command line to the rows. Fakes stand in for GitHub, whose comments
are those of a PR of the made-up repository acme/shop-app, trimmed."""

import json
import sqlite3
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import (
    COMMENT_URL,
    RECORDED_FINDINGS_LINE,
    FakeGithub,
    RegisteredCheckout,
    github_sample,
    write_transcript,
)
from reviews_scene import SKIP_REASON
from sample_rows import insert
from test_codex import FIRST_COUNT, FIRST_TOTAL, META, SOL_TURN, write_rollout

from yesmerge.cli import challenge, main
from yesmerge.cli import review as review_cli
from yesmerge.cli.challenge import SignalReadError
from yesmerge.cli.direction_events import REVIEW_RECORD_SIGNALS
from yesmerge.domain.review_launch import ArmRun, launch_independence
from yesmerge.models import YesMergeError
from yesmerge.models.challenges import NewChallenge, finding_key
from yesmerge.models.github import Comment, DiffComment, PullRequestComments, ReviewThread
from yesmerge.models.reviews import MAX_SCORE, SERIOUS_SCORE, FindingPlace, PriorRound, ReviewSummary
from yesmerge.models.usage import TokenCounts
from yesmerge.origins import antigravity, github
from yesmerge.store.challenges import add_challenge
from yesmerge.store.reviews import (
    comment_urls,
    has_review_number,
    review_runs_of,
    review_status,
    review_summary,
    set_finding_places,
    stage_e_findings_of_work_item,
)

pytestmark = pytest.mark.usefixtures("claude_home", "codex_home")

PR = 635
#: The tier of a work item. A command that names the PR of an untiered work item reads GitHub first.
TIER_ROW = {
    "work_item_id": 1,
    "tier": "auto",
    "cause": "criterion 1",
    "reason": "",
    "at": "2026-09-25T09:00:00.000000+00:00",
}
HEAD = "c4f1" * 10
OTHER_HEAD = "9e0b" * 10
PAGE_HEAD = "a7d2" * 10
SESSION = "5f0e7a52-1c9e-4d3b-9a57-0b1c2d3e4f50"
URL = f"https://github.com/acme/widget/pull/{PR}#discussion_r4056221652"
#: The comment URLs that the runs of the PR recorded, by vendor and review number.
URLS: dict[tuple[str, int], list[str]] = {
    ("claude", 1): [
        f"https://github.com/acme/widget/pull/{PR}#discussion_r{number}"
        for number in (4056221652, 4056221655, 4056221657, 4056221663, 4056221664)
    ]
    + [f"https://github.com/acme/widget/pull/{PR}#issuecomment-5747900335"],
    ("codex", 1): [f"https://github.com/acme/widget/pull/{PR}#discussion_r{n}" for n in (4056225775, 4056225803)],
    ("claude", 2): [f"https://github.com/acme/widget/pull/{PR}#discussion_r4056259765"],
}


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    """The registered repository `acme/widget` as the current folder, with an open work item of PR
    #635."""
    (registered_checkout.folder / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n', encoding="utf-8")
    connection = registered_checkout.connection
    insert(
        connection,
        "work_items",
        {"project_id": 1, "branch": "feature", "pr_number": PR, "started_at": "2026-09-25T09:00:00.000000+00:00"},
    )
    insert(connection, "tier_changes", TIER_ROW)
    return connection


class FakeThreads:
    """The review threads of the PR on GitHub, and the id of each thread that a command resolved. The
    read of the threads fails while `failing` is set."""

    def __init__(self) -> None:
        self.threads: list[ReviewThread] = []
        self.resolved: list[tuple[str, str]] = []
        self.failing = False

    def review_threads(self, repo: str, number: int, timeout: float) -> list[ReviewThread]:
        if self.failing:
            raise YesMergeError("`gh api graphql` exited 1: HTTP 502")
        return self.threads

    def resolve_review_thread(self, repo: str, thread_id: str, timeout: float) -> None:
        self.resolved.append((repo, thread_id))


@pytest.fixture(autouse=True)
def threads(monkeypatch: pytest.MonkeyPatch) -> FakeThreads:
    fake = FakeThreads()
    monkeypatch.setattr(github, "review_threads", fake.review_threads)
    monkeypatch.setattr(github, "resolve_review_thread", fake.resolve_review_thread)
    return fake


#: The id of the comment that `URL` names.
URL_COMMENT_ID = 4056221652


def payload(run: dict[str, Any] | None = None, findings: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The JSON of one Codex run of review 1 at `HEAD` with one finding, with `run` changed."""
    finding = {
        "artifact": "code",
        "dedup_key": f"{PR}-code-01",
        "comment_url": URL,
        "severity_claimed": "must-fix",
        "gate_failed": "none",
        "score": 8,
        "fix_disposition": "as-proposed",
    }
    recorded_run = {
        "pr": PR,
        "head_sha": HEAD,
        "review_started_at": "2026-09-25T10:00:00+03:00",
        "implementer_model": "claude-opus-5-5",
        "vendor": "codex",
        "model": "gpt-5.6-sol",
        "review_number": 1,
        "status": "ok",
        "independence": "clean",
        "reviewer_session_id": SESSION,
    }
    return {"run": recorded_run | (run or {}), "findings": [finding] if findings is None else findings}


#: The URL of a second finding of the run of `payload`.
SECOND_URL = f"https://github.com/acme/widget/pull/{PR}#discussion_r4056221655"
#: Two findings of one run on one dedup key, which the record of a run refuses.
SHARED_KEY_FINDINGS = [payload()["findings"][0], payload()["findings"][0] | {"comment_url": SECOND_URL}]
#: The finding of `payload()` without `severity_claimed`, as `RUBRIC.md` asks the implementer to write it.
FINDING_WITHOUT_TAG: dict[str, Any] = {
    key: value for key, value in payload()["findings"][0].items() if key != "severity_claimed"
}
#: The refusal of `SHARED_KEY_FINDINGS`, which names both findings.
SHARED_KEY_REFUSAL = (
    f"dedup_key {PR}-code-01 names two findings of the run, {URL} and {SECOND_URL}; give each finding of one run "
    "its own dedup_key, and share a key only between findings of two runs"
)


def record(tmp_path: Path, recorded: dict[str, Any]) -> int:
    path = tmp_path / "round.json"
    path.write_text(json.dumps(recorded), encoding="utf-8")
    return main(["review", "record", "--json", str(path)])


def stored(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    """Each run's head, vendor, start, session and findings, as the dedup key and the URL."""
    return database.execute(
        "SELECT head_sha, vendor, started_at, reviewer_session_id, "
        "(SELECT group_concat(dedup_key || ' ' || coalesce(comment_url, '')) FROM review_findings WHERE run_id = review_runs.id) "
        "FROM review_runs ORDER BY id"
    ).fetchall()


def test_a_record_writes_the_run_and_its_findings_and_warns_of_a_session_nothing_carries(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(tmp_path, payload()) == 0
    assert stored(database) == [(HEAD, "codex", "2026-09-25T07:00:00.000000+00:00", SESSION, f"{PR}-code-01 {URL}")]
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"recorded review run 1 of PR #{PR} with 1 findings",
        "warning: no Claude transcript, no Codex rollout and no kept Antigravity answer carries the reviewer "
        f"session id {SESSION}, so the close of the work item counts none of this run's tokens",
    ]
    assert RECORDED_FINDINGS_LINE.search(lines[0].encode())


@pytest.mark.usefixtures("database")
def test_a_record_resolves_each_open_thread_of_its_findings_that_holds_a_reply(
    tmp_path: Path, threads: FakeThreads, capsys: pytest.CaptureFixture[str]
) -> None:
    second_url = f"https://github.com/acme/widget/pull/{PR}#discussion_r7"
    conversation_url = f"https://github.com/acme/widget/pull/{PR}#issuecomment-8"
    finding = payload()["findings"][0]
    findings = [
        finding,
        finding | {"dedup_key": f"{PR}-code-02", "comment_url": second_url},
        finding | {"dedup_key": f"{PR}-code-03", "comment_url": conversation_url},
    ]
    threads.threads = [
        ReviewThread(
            id=name,
            resolved=resolved,
            first_comment="x",
            first_comment_id=comment_id,
            trusted_comment_count=count,
            first_comment_author="acme",
            first_comment_author_role="OWNER",
        )
        for name, resolved, comment_id, count in [
            ("replied", False, URL_COMMENT_ID, 2),
            ("unreplied", False, 7, 1),
            ("already-resolved", True, URL_COMMENT_ID, 2),
            ("of-another-comment", False, 9, 2),
        ]
    ]
    assert record(tmp_path, payload(findings=findings)) == 0
    assert threads.resolved == [("acme/widget", "replied")]
    assert "resolved 1 review threads that hold a reply" in capsys.readouterr().out.splitlines()


@pytest.mark.usefixtures("database")
def test_a_failed_read_of_the_threads_keeps_the_record_and_says_to_record_the_run_again(
    tmp_path: Path, threads: FakeThreads, capsys: pytest.CaptureFixture[str]
) -> None:
    threads.failing = True
    assert record(tmp_path, payload()) == 0
    assert (
        "warning: recorded run 1; record it again to resolve its replied review threads: "
        "`gh api graphql` exited 1: HTTP 502"
    ) in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("exit_status", [0, 1])
def test_a_record_runs_the_challenger_on_the_signals_and_exits_with_its_status(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, exit_status: int
) -> None:
    calls: list[tuple[int, tuple[str, ...]]] = []

    def challenged(pr: int, signals: tuple[str, ...]) -> int:
        calls.append((pr, signals))
        return exit_status

    monkeypatch.setattr(review_cli, "challenge_unanswered_events", challenged)
    assert record(tmp_path, payload()) == exit_status
    assert calls == [(PR, REVIEW_RECORD_SIGNALS)]
    assert len(stored(database)) == 1


def test_a_failed_signal_check_after_the_record_names_the_stored_run_and_exits_0(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failed_read(*_: object) -> None:
        raise SignalReadError("`gh api` exited 1: HTTP 502")

    monkeypatch.setattr(review_cli, "challenge_unanswered_events", failed_read)
    assert record(tmp_path, payload()) == 0
    assert len(stored(database)) == 1
    assert capsys.readouterr().out.splitlines()[-1] == (
        "warning: recorded run 1; the signal check failed: `gh api` exited 1: HTTP 502"
    )


def test_a_failed_challenge_after_the_record_fails_the_command(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def failed_challenge(*_: object) -> None:
        raise YesMergeError("the evidence file coverage.xml of [direction] evidence does not exist")

    monkeypatch.setattr(review_cli, "challenge_unanswered_events", failed_challenge)
    assert record(tmp_path, payload()) == 1
    assert len(stored(database)) == 1
    assert "coverage.xml of [direction] evidence does not exist" in capsys.readouterr().err


#: The tokens of the kept answer of the Gemini reviewer, on the model of its run.
GEMINI_TOKENS = TokenCounts(input=100, output=20, cache_read=300)


def keep_gemini_answer(_folder: Path) -> None:
    usage = antigravity.AnswerUsage(input_tokens=100, output_tokens=20, cache_read_tokens=300)
    antigravity.keep(antigravity.Answer(conversation_id=SESSION, status=antigravity.SUCCESS, usage=usage))


#: The start of the error of a read of a folder as a file. Windows refuses the open of a folder with
#: the error of a denied access.
FOLDER_READ_ERROR = "[Errno 13] Permission denied" if sys.platform == "win32" else "[Errno 21] Is a directory"


def write_unreadable_rollout(folder: Path) -> None:
    """A folder in place of the rollout, whose read raises an `OSError`."""
    write_rollout(folder / "codex-sessions", SESSION, META)
    (written,) = (folder / "codex-sessions").glob(f"*/*/*/rollout-*-{SESSION}.jsonl")
    written.unlink()
    written.mkdir()


def write_cut_answer(_folder: Path) -> None:
    """A kept answer whose write a crash cut short, which no longer parses as JSON."""
    keep_gemini_answer(_folder)
    path = antigravity.answer_file(SESSION)
    path.write_text(path.read_text(encoding="utf-8")[:20], encoding="utf-8")


#: What carries a reviewer's session id, written into the folder that the `claude_home`, the
#: `codex_home` or the `answers` fixture makes in the test's folder: a Claude transcript, a Codex
#: rollout, a kept Antigravity answer, a folder in place of a rollout, a kept answer that a crash
#: cut short, or nothing.
CARRIERS: dict[str, tuple[str, str, Callable[[Path], None]]] = {
    "claude-transcript": (
        "claude",
        "claude-opus-5-5",
        lambda folder: write_transcript(folder / "claude-home", SESSION, []),
    ),
    "codex-rollout": (
        "codex",
        "gpt-5.6-sol",
        lambda folder: write_rollout(folder / "codex-sessions", SESSION, META, SOL_TURN, FIRST_COUNT),
    ),
    "gemini-answer": ("gemini", "gemini-4-argon-high", keep_gemini_answer),
    "unreadable-rollout": ("codex", "gpt-5.6-sol", write_unreadable_rollout),
    "unreadable-answer": ("gemini", "gemini-4-argon-high", write_cut_answer),
    "no-rollout": ("codex", "gpt-5.6-sol", lambda _folder: None),
}


@pytest.fixture
def answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of the kept Antigravity answers, under the test's folder."""
    root = tmp_path / "answers"
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", root)
    return root


@pytest.mark.usefixtures("answers")
@pytest.mark.parametrize(
    ("carrier", "usage", "printed"),
    [
        ("claude-transcript", None, None),
        ("codex-rollout", {"gpt-5.6-sol": FIRST_TOTAL}, None),
        ("gemini-answer", {"gemini-4-argon-high": GEMINI_TOKENS}, None),
        (
            "unreadable-rollout",
            None,
            f"warning: YesMerge stores no tokens of the run in review_runs: {FOLDER_READ_ERROR}",
        ),
        (
            "unreadable-answer",
            None,
            "warning: YesMerge stores no tokens of the run in review_runs: 1 validation error for Answer",
        ),
        (
            "no-rollout",
            None,
            f"warning: no Claude transcript, no Codex rollout and no kept Antigravity answer carries the reviewer session id {SESSION}",
        ),
    ],
    ids=["claude", "codex", "gemini", "unreadable-rollout", "unreadable-answer", "no-rollout"],
)
def test_a_record_stores_the_tokens_of_a_codex_or_gemini_session_and_warns_once_of_tokens_it_cannot_read(  # noqa: PLR0913 -- three fixtures and the three values of a case, which a model of the case would only rename
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    carrier: str,
    usage: dict[str, TokenCounts] | None,
    printed: str | None,
) -> None:
    """A Claude run stores no tokens, because its session's usage records hold them."""
    vendor, model, write_carrier = CARRIERS[carrier]
    write_carrier(tmp_path)
    assert record(tmp_path, payload({"vendor": vendor, "model": model})) == 0
    assert [run.usage for run in review_runs_of(database, 1)] == [usage]
    lines = capsys.readouterr().out.splitlines()
    warnings = [line for line in lines if line.startswith("warning:")]
    assert f"recorded review run 1 of PR #{PR} with 1 findings" in lines
    assert len(warnings) == (printed is not None)
    assert printed is None or warnings[0].startswith(printed)


def test_a_second_record_of_a_run_keeps_its_stored_tokens(tmp_path: Path, database: sqlite3.Connection) -> None:
    assert record(tmp_path, payload()) == 0
    write_rollout(tmp_path / "codex-sessions", SESSION, META, SOL_TURN, FIRST_COUNT)
    assert record(tmp_path, payload()) == 0
    assert [run.usage for run in review_runs_of(database, 1)] == [None]


@pytest.mark.parametrize(
    ("recorded", "refusal"),
    [
        (payload({"head_sha": HEAD[:8]}), "run.head_sha: String should have at least 40 characters"),
        (payload({"head_sha": f"{HEAD}0"}), "run.head_sha: String should have at most 40 characters"),
        (
            payload({"review_started_at": "2026-09-25T10:00:00"}),
            "run.review_started_at: Input should have timezone info",
        ),
        (payload({"tier": "auto"}), "run.tier: Extra inputs are not permitted"),
        (payload({"status": "quota"}), "a run with status quota carries no findings"),
        (payload(findings=[payload()["findings"][0] | {"comment_url": None}]), "635-code-01: carries no comment_url"),
        (
            payload(findings=[payload()["findings"][0] | {"fix_disposition": "none"}]),
            "gate_failed none with fix_disposition none",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"gate_failed": "1"}]),
            "gate_failed 1 with fix_disposition as-proposed",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"dedup_key": "7-code-01"}]),
            "dedup_key 7-code-01 must read 635-code-<nn>",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"dedup_key": "635-spec-01"}]),
            "dedup_key 635-spec-01 must read 635-code-<nn>",
        ),
        (payload(findings=SHARED_KEY_FINDINGS), SHARED_KEY_REFUSAL),
        (payload(findings=[FINDING_WITHOUT_TAG]), "findings.0.severity_claimed: Field required"),
        (
            payload(findings=[payload()["findings"][0] | {"fix_disposition": "escalated"}]),
            "fix_disposition escalated with escalation_reason None",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"escalation_reason": "tier"}]),
            "fix_disposition as-proposed with escalation_reason tier",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"smells": ["repeat"], "score": 6}]),
            "smell repeat needs a score of 7 or more, not 6",
        ),
        (
            payload(
                findings=[
                    payload()["findings"][0]
                    | {"smells": ["breadth"], "gate_failed": "2", "fix_disposition": "none", "score": 5}
                ]
            ),
            "smells ['breadth'] on a finding that failed gate 2",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"smells": ["breadth", "breadth"]}]),
            "smells ['breadth', 'breadth'] names a smell twice",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"same_defect_as": f"{PR}-code-01"}]),
            "same_defect_as names the finding's own dedup_key",
        ),
        (
            payload(findings=[payload()["findings"][0] | {"same_defect_as": "7-code-01"}]),
            f"same_defect_as 7-code-01 of {PR}-code-01 must read {PR}-<artifact>-<nn>",
        ),
    ],
    ids=[
        "short-head",
        "long-head",
        "naive-start",
        "unknown-key",
        "failed-run-with-findings",
        "no-comment-url",
        "passed-without-disposition",
        "failed-with-disposition",
        "key-of-another-pr",
        "key-of-another-artifact",
        "one-key-on-two-findings-of-the-run",
        "no-severity-without-a-launch-file",
        "escalated-without-a-reason",
        "reason-without-an-escalation",
        "repeat-below-7",
        "smell-on-a-failed-finding",
        "smell-twice",
        "same-defect-as-itself",
        "same-defect-as-a-key-of-another-pr",
    ],
)
def test_a_record_the_rules_refuse_writes_nothing(  # noqa: PLR0913
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    recorded: dict[str, Any],
    refusal: str,
) -> None:
    assert record(tmp_path, recorded) == 1
    error = capsys.readouterr().err
    assert error.startswith(f"yesmerge: {tmp_path / 'round.json'} is refused: ")
    assert refusal in error
    assert stored(database) == []


#: The launch file of the Claude arm of review 1 at `HEAD`, as `yesmerge review launch` writes it.
LAUNCH = {
    "vendor": "claude",
    "model": "claude-opus-5-5",
    "effort": None,
    "head_sha": HEAD,
    "review_started_at": "2026-09-25T10:00:00+03:00",
    "finished_at": "2026-09-25T10:07:00+03:00",
    "duration_s": 420.0,
    "exit_status": 0,
    "reviewer_session_id": SESSION,
    "comment_urls": [URL],
    "page": False,
    "timed_out": False,
    "head_moved": False,
}
#: The triage of `LAUNCH`'s arm: the record of `payload` without the fields of the launch file.
TRIAGE = {
    "run": {
        "pr": PR,
        "review_number": 1,
        "implementer_model": "claude-opus-5-5",
        "status": "ok",
    },
    "findings": payload()["findings"],
}
#: The launch file of the Codex arm of review 1 at `HEAD`, which ended before `LAUNCH` started.
EARLIER_LAUNCH = LAUNCH | {
    "vendor": "codex",
    "review_started_at": "2026-09-25T09:50:00+03:00",
    "finished_at": "2026-09-25T09:55:00+03:00",
}
#: The launch file of the Codex arm of review 1 at `HEAD`, which ran beside `LAUNCH`.
OVERLAPPING_LAUNCH = EARLIER_LAUNCH | {"finished_at": "2026-09-25T10:03:00+03:00"}


@pytest.mark.parametrize(
    ("other", "independence"),
    [
        (None, "clean"),
        (OVERLAPPING_LAUNCH, "clean"),
        (EARLIER_LAUNCH, "unknown"),
        (EARLIER_LAUNCH | {"head_sha": "1" * 40}, "clean"),
        (EARLIER_LAUNCH | {"exit_status": 1, "comment_urls": []}, "clean"),
    ],
    ids=["alone", "overlapping", "ended-before", "ended-before-at-another-head", "failed-before"],
)
def test_the_independence_of_a_run_is_unknown_when_another_run_of_its_head_ended_before_it_started(
    other: dict[str, Any] | None, independence: str
) -> None:
    run = ArmRun.model_validate(LAUNCH)
    round_runs = [run] if other is None else [run, ArmRun.model_validate(other)]
    assert launch_independence(run, round_runs) == independence


@pytest.mark.parametrize(
    ("triage_run", "other", "independence"),
    [
        ({}, OVERLAPPING_LAUNCH, "clean"),
        ({}, EARLIER_LAUNCH, "unknown"),
        ({"independence": "contaminated"}, OVERLAPPING_LAUNCH, "contaminated"),
    ],
    ids=["overlapping", "ended-before", "contaminated"],
)
def test_a_record_with_the_launch_file_writes_the_independence_of_the_round(  # noqa: PLR0913
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    triage_run: dict[str, str],
    other: dict[str, Any],
    independence: str,
) -> None:
    (tmp_path / "codex_launch.json").write_text(json.dumps(other), encoding="utf-8")
    assert record_launched(tmp_path, TRIAGE | {"run": TRIAGE["run"] | triage_run}, LAUNCH) == 0
    assert database.execute("SELECT independence FROM review_runs").fetchall() == [(independence,)]
    printed = "independence unknown: another reviewer run of the round posted comments" in capsys.readouterr().out
    assert printed == (independence == "unknown")


def test_a_triage_file_names_independence_only_as_contaminated(tmp_path: Path, database: sqlite3.Connection) -> None:
    with pytest.raises(YesMergeError) as refused:
        review_cli.record(
            *write_launched(tmp_path, TRIAGE | {"run": TRIAGE["run"] | {"independence": "clean"}}, LAUNCH)
        )
    assert "run.independence: Input should be 'contaminated'" in str(refused.value)
    assert stored(database) == []


def write_launched(tmp_path: Path, triage: dict[str, Any], launch: dict[str, Any]) -> tuple[Path, Path]:
    """Write `triage` and `launch` into the test's folder, and return the triage file and the launch file."""
    (tmp_path / "triage.json").write_text(json.dumps(triage), encoding="utf-8")
    (tmp_path / "claude_launch.json").write_text(json.dumps(launch), encoding="utf-8")
    return tmp_path / "triage.json", tmp_path / "claude_launch.json"


def record_launched(tmp_path: Path, triage: dict[str, Any], launch: dict[str, Any]) -> int:
    triage_file, launch_file = write_launched(tmp_path, triage, launch)
    return main(["review", "record", "--launch", str(launch_file), "--triage", str(triage_file)])


@pytest.mark.parametrize("launch_page", [{}, {"page": False}], ids=["launch-file", "launch-file-before-t2"])
def test_a_record_with_the_launch_file_takes_the_launch_fields_from_it(
    tmp_path: Path, database: sqlite3.Connection, launch_page: dict[str, bool]
) -> None:
    """A launch file written before the page review went holds `page: false`, and records as a run of stage E."""
    assert record_launched(tmp_path, TRIAGE, LAUNCH | launch_page) == 0
    assert database.execute(
        "SELECT head_sha, vendor, model, started_at, duration_s, reviewer_session_id, page, role, status "
        "FROM review_runs"
    ).fetchall() == [
        (HEAD, "claude", "claude-opus-5-5", "2026-09-25T07:00:00.000000+00:00", 420.0, SESSION, 0, "scheduled", "ok")
    ]
    assert database.execute("SELECT dedup_key, comment_url FROM review_findings").fetchall() == [(f"{PR}-code-01", URL)]


#: The launch's comment of the finding of `TRIAGE`, which a reviewer tagged a nit.
POSTED = {"comment_url": URL, "path": "src/a.py", "line": 12, "tag": "nit", "principle": "Once"}


@pytest.mark.parametrize(
    ("posted", "finding"),
    [
        ([POSTED], ("src/a.py", 12, "Once", "nit")),
        ([POSTED | {"tag": None, "principle": None}], ("src/a.py", 12, None, "must-fix")),
        ([], (None, None, None, "must-fix")),
    ],
    ids=["tagged", "untagged", "launch-file-before-the-facts"],
)
def test_a_record_with_the_launch_file_takes_the_effort_and_the_facts_of_each_posted_finding(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, posted: list[dict[str, object]], finding: tuple[object, ...]
) -> None:
    """The triage of `TRIAGE` tags its finding must-fix, and a tag of the launch file replaces it."""
    assert record_launched(tmp_path, TRIAGE, LAUNCH | {"effort": "high", "posted_findings": posted}) == 0
    assert database.execute("SELECT effort FROM review_runs").fetchall() == [("high",)]
    assert database.execute("SELECT path, line, principle, severity_claimed FROM review_findings").fetchall() == [
        finding
    ]


#: `TRIAGE` with no `severity_claimed` on its finding.
TRIAGE_WITHOUT_TAG: dict[str, Any] = TRIAGE | {"findings": [FINDING_WITHOUT_TAG]}


@pytest.mark.parametrize(
    "posted_and_severity",
    [([POSTED], "nit"), ([POSTED | {"tag": None}], "untagged"), ([], "untagged")],
    ids=["tagged", "untagged", "launch-file-before-the-facts"],
)
def test_a_triage_file_without_severity_claimed_takes_the_posted_tag(
    tmp_path: Path, database: sqlite3.Connection, posted_and_severity: tuple[list[dict[str, object]], str]
) -> None:
    posted, severity = posted_and_severity
    assert record_launched(tmp_path, TRIAGE_WITHOUT_TAG, LAUNCH | {"posted_findings": posted}) == 0
    assert database.execute("SELECT severity_claimed FROM review_findings").fetchall() == [(severity,)]


def test_a_second_record_writes_the_facts_of_a_launch_file_over_a_run_recorded_without_them(
    tmp_path: Path, database: sqlite3.Connection
) -> None:
    """The first record stands for a record before YesMerge stored the effort and the facts."""
    assert record_launched(tmp_path, TRIAGE, LAUNCH) == 0
    assert record_launched(tmp_path, TRIAGE, LAUNCH | {"effort": "high", "posted_findings": [POSTED]}) == 0
    assert database.execute("SELECT effort FROM review_runs").fetchall() == [(None,)]
    assert database.execute("SELECT path, line, principle, severity_claimed FROM review_findings").fetchall() == [
        ("src/a.py", 12, "Once", "nit")
    ]


#: The error line after `yesmerge: `, with `{triage}` for the path of the triage file and `{launch}` for the
#: path of the launch file.
_BOTH_FILES = "{triage} with the launch file {launch} is refused: "


@pytest.mark.parametrize(
    ("triage", "launch", "refusal"),
    [
        (
            TRIAGE | {"run": TRIAGE["run"] | {"model": "gpt-5.6-sol"}},
            LAUNCH,
            "{triage} is refused: run.model: Extra inputs are not permitted",
        ),
        (
            TRIAGE | {"run": TRIAGE["run"] | {"status": "quota"}},
            LAUNCH,
            _BOTH_FILES + "Value error, a run with status quota carries no findings",
        ),
        (
            TRIAGE,
            LAUNCH | {"head_sha": HEAD[:8]},
            _BOTH_FILES + "run.head_sha: String should have at least 40 characters",
        ),
        (
            TRIAGE,
            {key: value for key, value in LAUNCH.items() if key != "model"},
            "{launch} is refused: model: Field required",
        ),
        (
            TRIAGE,
            LAUNCH | {"posted_findings": [POSTED | {"comment_url": f"{URL}0"}]},
            f"{{triage}} names comment URLs that no posted finding of {{launch}} "
            f"holds: {URL}; copy each comment_url from comment_urls of the launch file",
        ),
        (
            TRIAGE | {"findings": SHARED_KEY_FINDINGS},
            LAUNCH,
            _BOTH_FILES + "Value error, " + SHARED_KEY_REFUSAL,
        ),
    ],
    ids=[
        "launch-field-in-triage",
        "failed-run-with-findings",
        "short-head-in-launch",
        "launch-without-model",
        "comment-url-of-no-posted-finding",
        "one-key-on-two-findings-of-the-run",
    ],
)
def test_a_record_with_a_launch_file_the_rules_refuse_names_the_file_and_writes_nothing(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, triage: dict[str, Any], launch: dict[str, Any], refusal: str
) -> None:
    with pytest.raises(YesMergeError) as refused:
        review_cli.record(*write_launched(tmp_path, triage, launch))
    assert str(refused.value) == refusal.format(triage=tmp_path / "triage.json", launch=tmp_path / "claude_launch.json")
    assert stored(database) == []


@pytest.mark.parametrize(
    ("launch", "status", "recorded"),
    [
        ({"exit_status": 1}, "ok", False),
        ({"exit_status": 1}, "error", True),
        ({"exit_status": -9, "timed_out": True}, "error", False),
        ({"exit_status": -9, "timed_out": True}, "timeout", True),
        ({"skip_reason": SKIP_REASON, "reviewer_session_id": None}, "skipped", True),
        ({"skip_reason": SKIP_REASON, "reviewer_session_id": None}, "error", False),
        ({}, "skipped", False),
    ],
    ids=[
        "failed-as-ok",
        "failed-as-error",
        "timed-out-as-error",
        "timed-out-as-timeout",
        "skipped-as-skipped",
        "skipped-as-error",
        "started-as-skipped",
    ],
)
def test_the_status_of_a_launched_run_fits_the_launch(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, launch: dict[str, Any], status: str, recorded: bool
) -> None:
    findings: list[dict[str, Any]] = payload()["findings"] if status == "ok" else []
    triage = {"run": TRIAGE["run"] | {"status": status}, "findings": findings}
    exit_code = record_launched(tmp_path, triage, LAUNCH | launch)
    assert (exit_code, len(stored(database))) == ((0, 1) if recorded else (1, 0))


#: The triage of a failed run that leaves the status to the launch file.
_FAILED_TRIAGE: dict[str, Any] = {"run": {key: value for key, value in TRIAGE["run"].items() if key != "status"}}


@pytest.mark.parametrize(
    ("triage_status", "launch", "status"),
    [
        ({}, {"exit_status": 1, "status": "error"}, "error"),
        ({}, {"exit_status": -9, "timed_out": True, "status": "timeout"}, "timeout"),
        ({"status": "auth"}, {"exit_status": 1, "status": "error"}, "auth"),
        ({"status": "timeout"}, {"exit_status": -15, "status": "error"}, "timeout"),
        ({"status": "error"}, {"exit_status": 1}, "error"),
    ],
    ids=["launch-error", "launch-timeout", "rejected-token", "stopped-by-the-implementer", "launch-file-before-status"],
)
def test_a_record_takes_the_status_of_the_triage_file_or_else_of_the_launch_file(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    tmp_path: Path, database: sqlite3.Connection, triage_status: dict[str, str], launch: dict[str, Any], status: str
) -> None:
    triage = {"run": _FAILED_TRIAGE["run"] | triage_status}
    assert record_launched(tmp_path, triage, LAUNCH | {"comment_urls": []} | launch) == 0
    assert database.execute("SELECT status FROM review_runs").fetchall() == [(status,)]


@pytest.mark.parametrize(
    ("triage_status", "launch"),
    [
        ("ok", {"exit_status": 0, "status": "error"}),
        ("error", {"status": "ok"}),
        ("auth", {"status": "ok"}),
        ("quota", {"status": "error"}),
    ],
    ids=["refused-findings-as-ok", "posted-findings-as-error", "posted-findings-as-auth", "error-as-quota"],
)
def test_a_triage_file_replaces_the_status_of_the_launch_file_only_with_timeout_or_auth(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    tmp_path: Path, database: sqlite3.Connection, triage_status: str, launch: dict[str, Any]
) -> None:
    triage = {"run": _FAILED_TRIAGE["run"] | {"status": triage_status}}
    with pytest.raises(YesMergeError) as refused:
        review_cli.record(*write_launched(tmp_path, triage, LAUNCH | {"comment_urls": []} | launch))
    assert str(refused.value) == (
        f"{tmp_path / 'triage.json'} gives the status {triage_status} to the launch of {tmp_path / 'claude_launch.json'}, "
        f"whose launch file holds the status {launch['status']}; a triage file replaces the status of a failed "
        "launch only with timeout, for a run that you stopped, or with auth, for a rejected token"
    )
    assert stored(database) == []


def test_a_record_without_a_status_in_the_triage_file_and_the_launch_file_is_refused(
    tmp_path: Path, database: sqlite3.Connection
) -> None:
    """A launch file of an earlier YesMerge holds no status."""
    with pytest.raises(YesMergeError) as refused:
        review_cli.record(*write_launched(tmp_path, _FAILED_TRIAGE, LAUNCH | {"exit_status": 1}))
    assert str(refused.value) == (
        f"neither {tmp_path / 'triage.json'} nor its launch file {tmp_path / 'claude_launch.json'} names the status of the "
        "run; a launch file of an earlier YesMerge names none, so write the status in the triage file"
    )
    assert stored(database) == []


@pytest.mark.parametrize(
    ("launch_name", "launch_role", "role"),
    [
        ("claude_launch.json", {"role": "substitute"}, "substitute"),
        ("claude-reuse_launch.json", {"role": "reuse"}, "reuse"),
        ("claude-reuse_launch.json", {}, "reuse"),
        ("claude_launch.json", {}, "scheduled"),
    ],
    ids=["substitute", "reuse", "reuse-launch-file-before-role", "launch-file-before-role"],
)
def test_a_record_takes_the_role_from_the_launch_file(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    tmp_path: Path, database: sqlite3.Connection, launch_name: str, launch_role: dict[str, str], role: str
) -> None:
    (tmp_path / "triage.json").write_text(json.dumps(TRIAGE), encoding="utf-8")
    (tmp_path / launch_name).write_text(json.dumps(LAUNCH | {"status": "ok"} | launch_role), encoding="utf-8")
    assert (
        main(["review", "record", "--launch", str(tmp_path / launch_name), "--triage", str(tmp_path / "triage.json")])
        == 0
    )
    assert database.execute("SELECT role FROM review_runs").fetchall() == [(role,)]


def test_a_triage_file_that_names_the_role_is_refused(tmp_path: Path, database: sqlite3.Connection) -> None:
    with pytest.raises(YesMergeError) as refused:
        review_cli.record(*write_launched(tmp_path, TRIAGE | {"run": TRIAGE["run"] | {"role": "reuse"}}, LAUNCH))
    assert str(refused.value) == f"{tmp_path / 'triage.json'} is refused: run.role: Extra inputs are not permitted"
    assert stored(database) == []


@pytest.mark.parametrize(
    ("triage_note", "earlier_statuses", "note"),
    [
        (None, [], None),
        (None, ["timeout", "error"], "earlier failed launches: timeout, error"),
        ("permission: Bash(gh api)", ["error"], "permission: Bash(gh api); earlier failed launches: error"),
        ("permission: Bash(gh api)", [], "permission: Bash(gh api)"),
    ],
    ids=["none", "earlier-launches", "note-and-earlier-launches", "note"],
)
def test_a_record_adds_the_status_of_each_earlier_failed_launch_to_the_independence_note(  # noqa: PLR0913 -- two fixtures and the three values of a case, which a model of the case would only rename
    tmp_path: Path, database: sqlite3.Connection, triage_note: str | None, earlier_statuses: list[str], note: str | None
) -> None:
    triage = {"run": TRIAGE["run"] | {"independence_note": triage_note}, "findings": TRIAGE["findings"]}
    assert record_launched(tmp_path, triage, LAUNCH | {"status": "ok", "earlier_statuses": earlier_statuses}) == 0
    assert database.execute("SELECT independence_note FROM review_runs").fetchall() == [(note,)]


def test_the_record_of_a_skipped_run_prints_no_warning_of_its_tokens(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    triage: dict[str, Any] = {"run": TRIAGE["run"] | {"status": "skipped"}, "findings": []}
    assert record_launched(tmp_path, triage, LAUNCH | {"skip_reason": SKIP_REASON, "reviewer_session_id": None}) == 0
    assert "warning:" not in capsys.readouterr().out
    assert database.execute("SELECT status, reviewer_session_id, skip_reason FROM review_runs").fetchall() == [
        ("skipped", None, SKIP_REASON)
    ]


def test_a_second_record_of_a_skipped_run_recorded_without_its_reason_keeps_the_stored_run(
    tmp_path: Path, database: sqlite3.Connection
) -> None:
    """The cleared reason stands for a skipped run that YesMerge recorded before migration `0039`."""
    triage: dict[str, Any] = {"run": TRIAGE["run"] | {"status": "skipped"}, "findings": []}
    launch = LAUNCH | {"skip_reason": SKIP_REASON, "reviewer_session_id": None}
    assert record_launched(tmp_path, triage, launch) == 0
    database.execute("UPDATE review_runs SET skip_reason = NULL")
    assert record_launched(tmp_path, triage, launch) == 0
    assert database.execute("SELECT count(*), max(skip_reason) FROM review_runs").fetchall() == [(1, None)]


@pytest.mark.parametrize(
    "arguments",
    [["--launch", "claude_launch.json"], ["--json", "round.json", "--triage", "triage.json"]],
    ids=["launch-alone", "json-with-triage"],
)
def test_a_record_needs_launch_and_triage_together_or_json_alone(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    assert main(["review", "record", *arguments]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: yesmerge review record takes --launch and --triage together, or --json alone\n"
    )
    assert stored(database) == []


def test_a_failed_run_is_recorded_without_findings_and_without_a_session_id(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(tmp_path, payload({"status": "quota", "reviewer_session_id": None}, findings=[])) == 0
    assert stored(database) == [(HEAD, "codex", "2026-09-25T07:00:00.000000+00:00", None, None)]
    assert capsys.readouterr().out.splitlines()[1] == (
        "warning: the run names no reviewer session id, so the close of the work item counts none of this run's tokens"
    )


def test_a_second_record_that_changes_the_run_is_refused_and_names_the_stored_run(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(tmp_path, payload()) == 0
    assert record(tmp_path, payload({"model": "gpt-5.6-terra"})) == 1
    assert capsys.readouterr().err == (
        f"yesmerge: review run 1 already records the scheduled codex review 1 of {HEAD}, and the record changes the "
        "run's model; a second record of a run changes only the triage fields of its findings\n"
    )
    assert database.execute("SELECT model FROM review_runs").fetchall() == [("gpt-5.6-sol",)]


def test_a_second_record_with_other_dedup_keys_is_refused_and_keeps_the_stored_findings(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(tmp_path, payload()) == 0
    other = [
        payload()["findings"][0]
        | {"dedup_key": f"{PR}-code-02", "fix_disposition": "escalated", "escalation_reason": "measure"}
    ]
    assert record(tmp_path, payload(findings=other)) == 1
    assert capsys.readouterr().err == (
        f"yesmerge: review run 1 already records the scheduled codex review 1 of {HEAD}, and the record's dedup keys "
        f"['{PR}-code-02'] differ from the stored dedup keys ['{PR}-code-01']; a second record of a run changes only "
        "the triage fields of its findings\n"
    )
    assert stored(database) == [(HEAD, "codex", "2026-09-25T07:00:00.000000+00:00", SESSION, f"{PR}-code-01 {URL}")]


@pytest.fixture
def challenged_findings(monkeypatch: pytest.MonkeyPatch) -> list[int | None]:
    """The finding of each call of `yesmerge challenge pr` that a record makes, in place of the run."""
    findings: list[int | None] = []

    def challenge_pr(request: challenge.PullRequestChallenge) -> int:
        findings.append(request.finding)
        return 0

    monkeypatch.setattr(challenge, "challenge_pr", challenge_pr)
    return findings


def test_a_second_record_of_one_run_writes_the_new_triage_and_challenges_an_escalated_finding(  # noqa: PLR0913 -- four pytest fixtures, which pytest passes by name
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    challenged_findings: list[int | None],
) -> None:
    assert record(tmp_path, payload()) == 0
    capsys.readouterr()
    escalated = payload()["findings"][0] | {
        "comment_url": f"{URL}0",
        "fix_disposition": "escalated",
        "escalation_reason": "measure",
        "score": 9,
        "note": "about +6 cognitive",
    }
    assert record(tmp_path, payload(findings=[escalated])) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"updated the triage of review run 1 of PR #{PR} with 1 findings"
    assert "  running the challenger on finding 1 as `yesmerge challenge pr` does" in "\n".join(lines)
    assert challenged_findings == [1]
    assert database.execute(
        "SELECT id, run_id, comment_url, fix_disposition, score, note FROM review_findings"
    ).fetchall() == [(1, 1, f"{URL}0", "escalated", 9, "about +6 cognitive")]
    assert database.execute("SELECT count(*) FROM review_runs").fetchone() == (1,)


def test_the_escalated_findings_of_one_run_on_one_defect_start_one_challenger_and_store_the_triage_fields(
    tmp_path: Path, database: sqlite3.Connection, challenged_findings: list[int | None]
) -> None:
    first = payload()["findings"][0] | {
        "fix_disposition": "escalated",
        "escalation_reason": "cause",
        "smells": ["repeat"],
    }
    later = first | {"dedup_key": f"{PR}-code-02", "comment_url": SECOND_URL, "same_defect_as": f"{PR}-code-01"}
    assert record(tmp_path, payload(findings=[first, later])) == 0
    assert challenged_findings == [1]
    assert database.execute(
        "SELECT dedup_key, smells, same_defect_as, escalation_reason FROM review_findings ORDER BY id"
    ).fetchall() == [
        (f"{PR}-code-01", '["repeat"]', None, "cause"),
        (f"{PR}-code-02", '["repeat"]', f"{PR}-code-01", "cause"),
    ]


def test_a_second_record_writes_the_smell_over_the_stored_finding(tmp_path: Path, database: sqlite3.Connection) -> None:
    assert record(tmp_path, payload()) == 0
    assert (
        record(tmp_path, payload(findings=[payload()["findings"][0] | {"smells": ["breadth", "concentration"]}])) == 0
    )
    assert database.execute("SELECT id, smells FROM review_findings").fetchall() == [
        (1, '["breadth", "concentration"]')
    ]


@pytest.mark.parametrize(("score", "challenged"), [(8, []), (9, [2])])
def test_a_second_run_on_an_answered_defect_starts_no_challenger_below_the_score_of_the_human(  # noqa: PLR0913 -- five fixtures and the two values of a case
    tmp_path: Path,
    database: sqlite3.Connection,
    fake_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
    challenged_findings: list[int | None],
    score: int,
    challenged: list[int],
) -> None:
    """The escalated findings of one dedup_key make one event, until a later one scores 9."""

    def no_challenge(*_: object) -> int:
        return 0

    fake_github.add(PR, "feature", "OPEN")
    escalated = payload()["findings"][0] | {"fix_disposition": "escalated", "escalation_reason": "tier"}
    with monkeypatch.context() as patch:
        patch.setattr(review_cli, "challenge_unanswered_events", no_challenge)
        assert record(tmp_path, payload(findings=[escalated])) == 0
    keep = {"model": "claude-opus-5-5", "session_id": None, "answer": "keep-fix", "cause": None, "outside_path": None}
    subject = {"project_id": 1, "kind": "pr", "work_item_id": 1, "signal": "escalation", "path": None, "issue": None}
    times = {"report": "a keep", "started_at": datetime.now(UTC), "ended_at": datetime.now(UTC)}
    add_challenge(database, NewChallenge.model_validate(subject | keep | times | {"event_key": finding_key(1)}))
    second = escalated | {"comment_url": SECOND_URL, "score": score}
    assert record(tmp_path, payload({"vendor": "claude", "model": "claude-opus-5-5"}, [second])) == 0
    assert challenged_findings == challenged


def test_a_record_of_a_pr_without_a_numbered_item_takes_the_open_item_of_its_head_branch(
    tmp_path: Path, database: sqlite3.Connection, fake_github: FakeGithub
) -> None:
    insert(
        database, "work_items", {"project_id": 1, "branch": "second", "started_at": "2026-09-25T09:00:00.000000+00:00"}
    )
    insert(database, "tier_changes", TIER_ROW | {"work_item_id": 2})
    fake_github.add(640, "second", "OPEN")
    findings = [payload()["findings"][0] | {"dedup_key": "640-code-01"}]
    assert record(tmp_path, payload({"pr": 640}, findings)) == 0
    assert database.execute("SELECT id, pr_number FROM work_items WHERE branch = 'second'").fetchone() == (2, 640)
    assert database.execute("SELECT work_item_id FROM review_runs").fetchall() == [(2,)]


def test_a_pr_without_a_work_item_is_refused_and_names_the_commands_that_create_it(  # noqa: PLR0913
    tmp_path: Path, database: sqlite3.Connection, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(641, "no-item", "OPEN")
    assert main(["review", "status", "--pr", "641", "--head", HEAD, "--json"]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: no work item carries PR #641, and its branch no-item has no open one; "
        "`yesmerge work start` creates the work item of a branch, and the sweep, `yesmerge lease sweep`, creates the "
        "work item of each open PR that has none\n"
    )


def add_run(database: sqlite3.Connection, **changes: object) -> int:
    """A clean, scheduled Codex run of review 1 at `HEAD` that finished, with `changes`."""
    row = {
        "work_item_id": 1,
        "head_sha": HEAD,
        "review_number": 1,
        "vendor": "codex",
        "model": "gpt-5.6-sol",
        "implementer_model": "claude-opus-5-5",
        "role": "scheduled",
        "status": "ok",
        "independence": "clean",
        "started_at": "2026-09-25T10:00:00.000000+00:00",
        "recorded_at": "2026-09-25T10:30:00.000000+00:00",
    }
    return database.execute(
        f"INSERT INTO review_runs ({', '.join(row | changes)}) VALUES ({', '.join('?' * len(row | changes))}) RETURNING id",
        tuple((row | changes).values()),
    ).fetchone()[0]


def add_finding(database: sqlite3.Connection, run_id: int, key: str, **changes: object) -> None:
    row = {
        "run_id": run_id,
        "artifact": "code",
        "dedup_key": key,
        "comment_url": URL,
        "severity_claimed": "nit",
        "gate_failed": "none",
        "score": 5,
        "fix_disposition": "adapted",
    }
    insert(database, "review_findings", row | changes)


@pytest.mark.parametrize(
    "changes",
    [
        {"escalation_reason": "tier"},
        {"escalation_reason": "taste", "fix_disposition": "escalated"},
        {"smells": "taste"},
        {"smells": '["taste"]'},
        {"smells": '["breadth"]', "gate_failed": "2", "fix_disposition": "none"},
        {"smells": '["repeat"]', "score": 6},
        {"same_defect_as": f"{PR}-code-01"},
    ],
    ids=[
        "reason-without-an-escalation",
        "unknown-reason",
        "smells-not-a-list",
        "unknown-smell",
        "smell-on-a-failed-finding",
        "repeat-below-7",
        "same-defect-as-itself",
    ],
)
def test_the_table_refuses_a_triage_field_that_the_record_refuses(
    database: sqlite3.Connection, changes: dict[str, object]
) -> None:
    run_id = add_run(database)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        add_finding(database, run_id, f"{PR}-code-01", **changes)


@pytest.mark.parametrize(
    ("run", "clean"),
    [
        ({}, True),
        ({"independence": "unknown"}, True),
        ({"independence": "contaminated"}, False),
        ({"status": "quota"}, False),
        ({"head_sha": OTHER_HEAD}, False),
        ({"vendor": "claude", "model": "claude-opus-5-5", "role": "reuse"}, False),
    ],
    ids=["clean", "unknown-independence", "contaminated", "failed", "another-head", "reuse"],
)
def test_the_status_says_whether_a_run_that_finished_and_was_not_contaminated_reviewed_the_head(  # noqa: PLR0913
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], run: dict[str, object], clean: bool
) -> None:
    add_run(database, **run)
    assert main(["review", "status", "--pr", str(PR), "--head", HEAD, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["clean_review"] is clean


def test_the_status_names_the_head_of_each_vendors_newest_run_that_finished(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_run(database)
    add_run(database, vendor="claude", model="claude-opus-5-5")
    add_run(database, head_sha=OTHER_HEAD, review_number=2, started_at="2026-09-25T12:00:00.000000+00:00")
    add_run(
        database,
        vendor="claude",
        head_sha=OTHER_HEAD,
        review_number=2,
        status="quota",
        started_at="2026-09-25T12:00:00.000000+00:00",
    )
    assert main(["review", "status", "--pr", str(PR), "--head", OTHER_HEAD, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "clean_review": True,
        "newest_heads": {"codex": OTHER_HEAD, "claude": HEAD},
    }


@pytest.fixture
def comments(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's comments of PR #635."""
    answer = PullRequestComments(
        on_diff=tuple(github.parse_pages(DiffComment, github_sample("diff_comments"))),
        conversation=tuple(github.parse_pages(Comment, github_sample("conversation_comments"))),
    )

    def pull_request_comments(repo: str, number: int, timeout: float) -> PullRequestComments:
        assert (repo, number) == ("acme/widget", PR)
        return answer

    monkeypatch.setattr(github, "pull_request_comments", pull_request_comments)


def recorded_round(database: sqlite3.Connection) -> None:
    """The runs of PR #635: both vendors in review 1, and Claude alone in review 2."""
    for (vendor, review_number), urls in URLS.items():
        run_id = add_run(database, vendor=vendor, review_number=review_number)
        for index, url in enumerate(urls):
            add_finding(database, run_id, f"{PR}-code-{vendor}-{index}", comment_url=url)


def transcript(tmp_path: Path, vendor: str, review_number: int) -> int:
    arguments = ["--vendor", vendor, "--review-number", str(review_number), "--implementer-model", "claude-opus-5"]
    return main(["review", "transcript", "--pr", str(PR), *arguments, "--out", str(tmp_path / "prior.json")])


@pytest.mark.usefixtures("comments")
@pytest.mark.parametrize(
    ("vendor", "expected"),
    [
        (
            "claude",
            [
                (4056221652, "finding"),
                (4056221655, "finding"),
                (4056221657, "finding"),
                (4056221663, "finding"),
                (4056221664, "finding"),
                (4056247771, "reply"),
                (4056247892, "reply"),
                (4056247991, "reply"),
                (4056248146, "reply"),
                (4056248244, "reply"),
                (5747900335, "finding"),
            ],
        ),
        ("codex", [(4056225775, "finding"), (4056225803, "finding"), (4056248344, "reply"), (4056248422, "reply")]),
    ],
)
def test_the_transcript_holds_the_vendors_findings_and_the_replies_under_them(  # noqa: PLR0913
    tmp_path: Path,
    database: sqlite3.Connection,
    capsys: pytest.CaptureFixture[str],
    vendor: str,
    expected: list[tuple[int, str]],
) -> None:
    recorded_round(database)
    assert transcript(tmp_path, vendor, 1) == 0
    written = json.loads((tmp_path / "prior.json").read_text(encoding="utf-8"))
    assert [(entry["id"], entry["kind"]) for entry in written] == expected
    replies = sum(kind == "reply" for _, kind in expected)
    assert (
        capsys.readouterr().out == f"{tmp_path / 'prior.json'}: {len(expected) - replies} findings, {replies} replies\n"
    )


@pytest.mark.usefixtures("comments")
def test_the_transcript_scrubs_the_other_vendor_from_each_reply(tmp_path: Path, database: sqlite3.Connection) -> None:
    recorded_round(database)
    assert transcript(tmp_path, "claude", 1) == 0
    written = {
        entry["id"]: entry["body"] for entry in json.loads((tmp_path / "prior.json").read_text(encoding="utf-8"))
    }
    assert "the other reviewer filed the same defect" in written[4056247991]
    assert written[4056221652].startswith("[Claude] **must-fix**")


@pytest.mark.usefixtures("comments")
def test_a_round_without_findings_of_the_vendor_exits_1_with_no_recorded_findings(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_round(database)
    assert transcript(tmp_path, "codex", 2) == 1
    assert (
        capsys.readouterr().out
        == "no recorded findings for that vendor, round and role — nothing to hand the reviewer\n"
    )
    assert not (tmp_path / "prior.json").exists()


def test_the_transcript_of_a_review_number_without_a_run_is_refused(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_round(database)
    assert transcript(tmp_path, "claude", 3) == 1
    assert capsys.readouterr().err == (f"yesmerge: PR #{PR} holds no run of review 3\n")


def both_kinds(database: sqlite3.Connection) -> None:
    """Both vendors' runs of round 1 of stage E at `HEAD`, and both vendors' runs of page round 1
    of the page review at `PAGE_HEAD`, then the Claude run of its page round 2. Each run holds one
    finding, named by its kind, its review number and its vendor. The Claude finding of round 1 and
    of page round 1 is escalated."""
    for page, head, review_number in ((True, PAGE_HEAD, 1), (False, HEAD, 1), (True, PAGE_HEAD, 2)):
        kind = "page" if page else "round"
        for vendor in ("codex", "claude") if review_number == 1 else ("claude",):
            run_id = add_run(database, vendor=vendor, head_sha=head, review_number=review_number, page=page)
            disposition = "escalated" if vendor == "claude" and review_number == 1 else "adapted"
            url = f"https://github.com/acme/widget/pull/{PR}#issuecomment-{kind}-{review_number}-{vendor}"
            add_finding(
                database,
                run_id,
                f"{PR}-code-{kind}-{review_number}-{vendor}",
                comment_url=url,
                fix_disposition=disposition,
                score=8,
            )


def test_each_reader_reads_the_runs_of_stage_e_and_leaves_out_the_stored_page_review_runs(
    database: sqlite3.Connection,
) -> None:
    both_kinds(database)
    status = review_status(database, 1, HEAD)
    assert status.clean_review
    assert status.newest_heads == {"codex": HEAD, "claude": HEAD}
    assert not review_status(database, 1, PAGE_HEAD).clean_review
    assert has_review_number(database, 1, 1)
    assert not has_review_number(database, 1, 2)
    prior = PriorRound(vendor="codex", review_number=1, role="scheduled")
    assert comment_urls(database, 1, prior) == [f"https://github.com/acme/widget/pull/{PR}#issuecomment-round-1-codex"]


def test_the_rounds_and_the_findings_read_the_runs_of_stage_e_alone(database: sqlite3.Connection) -> None:
    both_kinds(database)
    assert review_summary(database, 1) == ReviewSummary(rounds=1, findings=2, serious=2)
    assert [finding.comment_url for finding in stage_e_findings_of_work_item(database, 1)] == [
        f"https://github.com/acme/widget/pull/{PR}#issuecomment-round-1-{vendor}" for vendor in ("codex", "claude")
    ]


def test_the_serious_findings_leave_out_a_finding_that_failed_a_gate(database: sqlite3.Connection) -> None:
    run_id = add_run(database)
    add_finding(database, run_id, f"{PR}-code-accepted", score=SERIOUS_SCORE)
    add_finding(database, run_id, f"{PR}-code-declined", score=MAX_SCORE, gate_failed="2", fix_disposition="none")
    add_finding(database, run_id, f"{PR}-code-minor", score=SERIOUS_SCORE - 1)
    assert review_summary(database, 1) == ReviewSummary(rounds=1, findings=3, serious=1)


def test_a_record_of_a_page_review_run_is_refused(
    tmp_path: Path, database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    assert record(tmp_path, payload(run={"page": True})) == 1
    assert "run.page" in capsys.readouterr().err
    assert database.execute("SELECT count(*) FROM review_runs").fetchone() == (0,)


def test_the_status_of_a_head_with_a_stored_page_review_run_alone_is_not_clean(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    add_run(database, page=True)
    assert main(["review", "status", "--pr", str(PR), "--head", HEAD, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["clean_review"] is False


def test_a_run_of_the_reuse_reviewer_is_recorded_and_adds_its_findings_and_no_round(
    tmp_path: Path, database: sqlite3.Connection
) -> None:
    assert record(tmp_path, payload(run={"vendor": "claude", "model": "claude-opus-5-5", "role": "reuse"})) == 0
    assert database.execute("SELECT vendor, role FROM review_runs").fetchall() == [("claude", "reuse")]
    assert review_summary(database, 1) == ReviewSummary(rounds=0, findings=1, serious=1)


def test_the_newest_head_of_a_vendor_is_the_head_of_its_arm_and_not_of_the_reuse_reviewer(
    database: sqlite3.Connection,
) -> None:
    add_run(database, vendor="claude", model="claude-opus-5-5")
    add_run(
        database,
        head_sha=OTHER_HEAD,
        started_at="2026-09-25T12:00:00.000000+00:00",
        **{"vendor": "claude", "model": "claude-opus-5-5", "role": "reuse"},
    )
    assert review_status(database, 1, OTHER_HEAD).newest_heads == {"claude": HEAD}


def github_comment[Model: Comment | DiffComment](model: type[Model], comment_id: int, **fields: object) -> Model:
    answer = {
        "id": comment_id,
        "html_url": COMMENT_URL,
        "user": {"login": "msoikis"},
        "author_association": "OWNER",
        "created_at": "2026-09-25T10:10:00Z",
    } | fields
    return model.model_validate(answer)


@pytest.fixture
def fill_comments(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub's comments of PR #635 that the fill reads: two on the diff, and two of the conversation."""
    on_diff = [
        github_comment(DiffComment, 1, path="src/a.py", line=14, original_line=12, body="[Claude] **nit**"),
        github_comment(DiffComment, 2, path="docs/b.md", line=None, body="[Codex] **nit**"),
    ]
    conversation = [
        github_comment(Comment, 3, body="[Claude] `src/c.py:7` **must-fix** text"),
        github_comment(Comment, 4, body="[Claude] **nit** — `src/d.py:9` is outside the diff"),
    ]

    def comments_of[Answer](answer: list[Answer]) -> Callable[[str, int, float], list[Answer]]:
        def read(repo: str, number: int, timeout: float) -> list[Answer]:
            assert (repo, number) == ("acme/widget", PR)
            return answer

        return read

    monkeypatch.setattr(github, "diff_comments", comments_of(on_diff))
    monkeypatch.setattr(github, "conversation_comments", comments_of(conversation))


@pytest.mark.usefixtures("fill_comments")
def test_the_fill_writes_the_place_of_each_finding_without_a_path_from_its_comment(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    run_id = add_run(database)
    pull_request = f"https://github.com/acme/widget/pull/{PR}"
    urls = {
        "on-a-line": "#discussion_r1",
        "on-a-file": "#discussion_r2",
        "in-the-conversation": "#issuecomment-3",
        "in-free-text": "#issuecomment-4",
        "gone": "#discussion_r5",
        "whole-review": "#pullrequestreview-6",
    }
    for key, anchor in urls.items():
        add_finding(database, run_id, key, comment_url=pull_request + anchor)
    add_finding(database, run_id, "placed", comment_url=f"{pull_request}#discussion_r1", path="kept.py", line=3)
    add_finding(database, run_id, "no-url", comment_url=None)
    assert main(["review", "fill-places"]) == 0
    assert dict(database.execute("SELECT dedup_key, json_array(path, line) FROM review_findings").fetchall()) == {
        "on-a-line": '["src/a.py",12]',
        "on-a-file": '["docs/b.md",null]',
        "in-the-conversation": '["src/c.py",7]',
        "in-free-text": "[null,null]",
        "gone": "[null,null]",
        "whole-review": "[null,null]",
        "placed": '["kept.py",3]',
        "no-url": "[null,null]",
    }
    assert capsys.readouterr().out.splitlines() == [
        f"acme/widget#{PR}: filled 3 of 5 findings",
        "filled 3, no place in the comment 1, comment gone 1, URL of no comment 1",
    ]


def test_a_place_leaves_a_finding_that_holds_a_path_as_it_was(database: sqlite3.Connection) -> None:
    add_finding(database, add_run(database), "placed", path="kept.py", line=3)
    (finding_id,) = database.execute("SELECT id FROM review_findings").fetchone()
    set_finding_places(database, [FindingPlace(finding_id=finding_id, path="other.py", line=9)])
    assert database.execute("SELECT path, line FROM review_findings").fetchall() == [("kept.py", 3)]
