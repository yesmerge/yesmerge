import json
import shlex
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from benchmark_fakes import TOY_ROADMAP, point_at_fake_docker, write_answers
from platform_marks import only_on_posix
from test_benchmark_run import trajectory
from test_linux_scenario import logged_calls

from benchmark import __main__ as benchmark_main
from benchmark import container, records, run
from benchmark import step as steps
from benchmark.records import (
    AnyRecord,
    Cap,
    CheckpointRecord,
    Grade,
    Handover,
    Record,
    StepRecord,
    TrajectoryRecord,
)
from benchmark.step import Progress
from benchmark.yesmerge_step import (
    CAP_REASON,
    CATCHES_HEADER,
    CODEX_AND_GEMINI_TOKENS_HEADER,
    FINDINGS_HEADER,
    cap_item,
    catches,
    codex_and_gemini_tokens,
    issue_of_item,
)
from yesmerge.models.challenges import ChallengeSubject, NewChallenge, NewFailedChallengeRun, NewShadowRanking
from yesmerge.models.deliveries import DeliveryStep
from yesmerge.models.reviews import FixDisposition, GateFailed, NewReviewFinding, NewReviewRun, Vendor
from yesmerge.models.usage import TokenCounts, UsageByModel
from yesmerge.models.work import NewWorkItem
from yesmerge.store.challenges import add_challenge, add_failed_challenge_runs, add_shadow_ranking
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project
from yesmerge.store.reviews import add_review_run
from yesmerge.store.work import add_work_item

REPOSITORY = "test-account/benchmark-yesmerge-1-abcdef"
REASON = f"--reason {shlex.quote(CAP_REASON)}"
#: The session list of the container: the worker of issue 7, a stopped worker of issue 7, and the worker of issue 70.
SESSIONS = [
    {
        "sessionId": "s7",
        "id": "w7",
        "name": "backlog/7",
        "kind": "background",
        "pid": 901,
        "cwd": "/w/7",
        "startedAt": 0,
    },
    {"sessionId": "s7-old", "id": "o7", "name": "backlog/7", "kind": "background", "cwd": "/w/7", "startedAt": 0},
    {
        "sessionId": "s70",
        "id": "w70",
        "name": "backlog/70",
        "kind": "background",
        "pid": 902,
        "cwd": "/w/70",
        "startedAt": 0,
    },
]
#: The open human-action issues: issue 12 for a command of #9, issue 13 for a command of #90, and issue 14.
HUMAN_ACTIONS = [
    {"number": 12, "body": '**Why:** Run it.\n\n**Source:** command 1 of the section "After the merge" of #9\n'},
    {"number": 13, "body": '**Why:** Run it.\n\n**Source:** command 1 of the section "After the merge" of #90\n'},
    {"number": 14, "body": "**Why:** Sign in.\n\n**Source:** the session of PR #9\n"},
]


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return point_at_fake_docker(tmp_path, monkeypatch)


class CapCase(NamedTuple):
    """The pull requests of the item's branch and the deliveries that the container prints, the
    commands that the cap runs, and the record of the cap."""

    pulls: list[dict[str, object]]
    deliveries: list[dict[str, object]]
    commands: list[str]
    cap: Cap
    sub_issues: tuple[tuple[str, str, int], ...] = ()


def cap_replies(case: CapCase) -> tuple[tuple[str, str, int], ...]:
    """The answers of the container to the reads of the cap of issue 7 in `case`."""
    return (
        ("gh repo view", REPOSITORY, 0),
        *case.sub_issues,
        ("issues/7/sub_issues", "[]", 0),
        ("gh pr list --head backlog/7", json.dumps(case.pulls), 0),
        ("yesmerge deliveries --json", json.dumps({"deliveries": case.deliveries}), 0),
        ("claude agents --json", json.dumps(SESSIONS), 0),
        ("--label human-action", json.dumps(HUMAN_ACTIONS), 0),
    )


def cap_acts(log: Path) -> list[str]:
    """The `yesmerge` and the closing commands that the driver ran from the start of the cap, the
    runner switch off, to its end, the switch on, in their order, without the cap's reason."""
    scripts = [call["arguments"].rsplit("\n", 1)[-1] for call in logged_calls(log)]
    acts = [
        script.removesuffix(f" {REASON}")
        for script in scripts
        if script.startswith(("yesmerge", "gh pr close", "gh issue close"))
    ]
    start = next(index for index, act in enumerate(acts) if act.endswith("--runner off"))
    end = next(index for index, act in enumerate(acts) if act.endswith("--runner on"))
    return acts[start : end + 1]


def expected_acts(case: CapCase) -> list[str]:
    switch = f"yesmerge project set {REPOSITORY} --runner"
    return [f"{switch} off", "yesmerge deliveries --json", *case.commands, f"{switch} on"]


#: The cap of an item before its pull request, with an open one, and after its merge, whose delivery
#: still runs.
THREE_MOMENTS = (
    CapCase([], [], ["yesmerge backlog drop 7"], Cap()),
    CapCase([{"number": 9, "state": "OPEN"}], [], ["gh pr close 9", "yesmerge backlog drop 7"], Cap()),
    CapCase(
        [{"number": 9, "state": "MERGED"}],
        [
            {"pr": 9, "stage": 2, "closed_at": None, "owner_pid": 812, "owner_alive": True},
            {"pr": 5, "stage": 4, "closed_at": "2027-01-04T09:00:00+00:00"},
        ],
        ["yesmerge resolve 9", "yesmerge backlog drop 12", "gh issue close 7"],
        Cap(resolved_stage=2),
    ),
)
THREE_MOMENT_IDS = ("before its pull request", "with an open pull request", "after its merge")


@pytest.mark.parametrize(
    "case",
    [
        *THREE_MOMENTS,
        CapCase(
            [],
            [{"pr": 21, "stage": 4, "closed_at": "2027-01-04T09:00:00+00:00", "note": CAP_REASON}],
            ["gh pr close 22", "yesmerge backlog drop 31", "gh issue close 20", "yesmerge backlog drop 7"],
            Cap(resolved_stage=4),
            (
                (
                    "issues/7/sub_issues",
                    json.dumps([{"number": 20, "state": "open"}, {"number": 19, "state": "closed"}]),
                    0,
                ),
                ("issues/20/sub_issues", json.dumps([{"number": 31, "state": "open"}]), 0),
                ("issues/31/sub_issues", "[]", 0),
                ("issues/19/sub_issues", "[]", 0),
                ("gh pr list --head backlog/19", "[]", 0),
                ("gh pr list --head backlog/20", json.dumps([{"number": 21, "state": "MERGED"}]), 0),
                ("gh pr list --head backlog/31", json.dumps([{"number": 22, "state": "OPEN"}]), 0),
            ),
        ),
        CapCase(
            [],
            [{"pr": 21, "stage": 4, "closed_at": "2027-01-04T09:00:00+00:00", "note": CAP_REASON}],
            ["gh pr close 22", "yesmerge backlog drop 31", "yesmerge backlog drop 7"],
            Cap(resolved_stage=4),
            (
                (
                    "issues/7/sub_issues",
                    json.dumps([{"number": 20, "state": "closed"}, {"number": 19, "state": "closed"}]),
                    0,
                ),
                ("issues/20/sub_issues", json.dumps([{"number": 31, "state": "open"}]), 0),
                ("issues/31/sub_issues", "[]", 0),
                ("issues/19/sub_issues", "[]", 0),
                ("gh pr list --head backlog/19", "[]", 0),
                ("gh pr list --head backlog/20", json.dumps([{"number": 21, "state": "MERGED"}]), 0),
                ("gh pr list --head backlog/31", json.dumps([{"number": 22, "state": "OPEN"}]), 0),
            ),
        ),
        CapCase(
            [{"number": 9, "state": "OPEN"}],
            [{"pr": 9, "stage": 0, "closed_at": None}],
            ["yesmerge resolve 9", "yesmerge backlog drop 12", "gh pr close 9", "yesmerge backlog drop 7"],
            Cap(resolved_stage=0),
        ),
        CapCase(
            [{"number": 9, "state": "MERGED"}],
            [
                {"pr": 9, "stage": 0, "closed_at": "2027-01-04T08:00:00+00:00", "note": CAP_REASON},
                {"pr": 9, "stage": 3, "closed_at": "2027-01-04T09:00:00+00:00", "note": CAP_REASON},
            ],
            ["yesmerge backlog drop 12", "gh issue close 7"],
            Cap(resolved_stage=3),
        ),
        CapCase(
            [{"number": 9, "state": "OPEN"}],
            [{"pr": 9, "stage": 0, "closed_at": "2027-01-04T09:00:00+00:00", "note": CAP_REASON}],
            ["yesmerge backlog drop 12", "gh pr close 9", "yesmerge backlog drop 7"],
            Cap(resolved_stage=0),
        ),
        CapCase(
            [{"number": 9, "state": "OPEN"}],
            [
                {"pr": 9, "stage": 0, "closed_at": "2027-01-04T08:00:00+00:00", "note": CAP_REASON},
                {"pr": 9, "stage": 0, "closed_at": "2027-01-04T09:00:00+00:00", "note": "the probe failed"},
            ],
            ["gh pr close 9", "yesmerge backlog drop 7"],
            Cap(),
        ),
    ],
    ids=[
        *THREE_MOMENT_IDS,
        "of a split item whose sub-issue merged",
        "on a resume of a split item whose merged sub-issue an earlier run closed",
        "in a delivery before its merge",
        "on a resume after its merge",
        "on a resume of a delivery before its merge",
        "on a resume after a newer delivery that another reason closed",
    ],
)
def test_the_cap_of_a_yesmerge_item_ends_its_delivery_or_drops_its_issue(fake_docker: Path, case: CapCase) -> None:
    log = write_answers(
        fake_docker,
        *cap_replies(case),
    )

    cap = cap_item(trajectory(TOY_ROADMAP), 7)

    assert cap == case.cap
    assert cap_acts(log) == expected_acts(case)
    stops = [call["arguments"] for call in logged_calls(log) if "claude stop" in call["arguments"]]
    stopped = ["kill -0 901 2>/dev/null || exit 0", "claude stop w7", "timeout 60 tail --pid=901 -f /dev/null"]
    assert [stop.splitlines()[-3:] for stop in stops] == [stopped]
    stopped = [call["arguments"] for call in logged_calls(log) if "\nkill 812\n" in call["arguments"]]
    assert bool(stopped) is (case.cap.resolved_stage == 2)


@pytest.mark.parametrize(("item", "issue"), [("T01", 3), ("T01-B01", 4), ("T02", None)])
def test_a_resume_finds_the_issue_whose_body_holds_the_item(fake_docker: Path, item: str, issue: int | None) -> None:
    issues = [
        {"number": 3, "body": "## The human's words\n\n> The text.\n>\n> Item: T01"},
        {"number": 4, "body": "A fault.\n\nItem: T01-B01"},
    ]
    write_answers(fake_docker, ("gh issue list --state all", json.dumps(issues), 0))

    assert issue_of_item(trajectory(TOY_ROADMAP), item) == issue


NOW = datetime(2027, 1, 4, 9, tzinfo=UTC)
CODEX_MODEL = "gpt-6.1-sol"
GEMINI_MODEL = "gemini-4-pro"
MODELS: dict[Vendor, str] = {"codex": CODEX_MODEL, "gemini": GEMINI_MODEL, "claude": "claude-opus-5-5"}


class Reviewed(NamedTuple):
    """One review run to store: its round, its vendor, its reviewer session, its tokens, and its start
    in hours after `NOW`. Each run takes one hour, so a run that starts one hour before a window's
    end is recorded at the end."""

    number: int
    vendor: Vendor
    session: str
    usage: UsageByModel | None
    hours: int


def review_run(item: int, reviewed: Reviewed) -> NewReviewRun:
    started = NOW + timedelta(hours=reviewed.hours)
    return NewReviewRun(
        work_item_id=item,
        head_sha="a" * 40,
        review_number=reviewed.number,
        vendor=reviewed.vendor,
        model=MODELS[reviewed.vendor],
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status="ok",
        independence="clean",
        independence_note=None,
        started_at=started,
        duration_s=3600.0,
        recorded_at=started + timedelta(hours=1),
        reviewer_session_id=reviewed.session,
        usage=reviewed.usage,
    )


def run_on_this_machine(_container: str, script: str, _folder: str = "", _stdin: str | None = None) -> str:
    """Run `script` with bash on this machine, whose `yesmerge` reads the database that the test's
    `YESMERGE_DB` names."""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout


@only_on_posix
def test_the_review_tokens_of_a_step_count_each_codex_and_gemini_session_recorded_in_its_window_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = {CODEX_MODEL: TokenCounts(input=10, output=20, cache_read=30)}
    newest = {CODEX_MODEL: TokenCounts(input=15, output=25, cache_write=5, cache_read=35)}
    gemini = {GEMINI_MODEL: TokenCounts(input=7, output=8, cache_read=9)}
    with open_database() as connection:
        project, _ = add_project(connection, REPOSITORY, tmp_path)
        items = [
            add_work_item(connection, NewWorkItem(project_id=project.id, branch=branch, intake=None, at=NOW))
            for branch in ("backlog/7", "backlog/8")
        ]
        own, filed = (item.id for item in items if item is not None)
        stored = [
            (filed, Reviewed(1, "codex", "codex-before", first, -2)),
            (filed, Reviewed(2, "codex", "codex-at-the-start", first, -1)),
            (own, Reviewed(1, "codex", "codex-1", first, 0)),
            (own, Reviewed(1, "claude", "claude-1", None, 0)),
            (own, Reviewed(2, "codex", "codex-1", newest, 1)),
            (filed, Reviewed(1, "gemini", "gemini-1", gemini, 2)),
            (filed, Reviewed(2, "gemini", "gemini-at-the-end", gemini, 3)),
        ]
        for item, reviewed in stored:
            add_review_run(connection, review_run(item, reviewed), [])
    monkeypatch.setattr(container, "checked_run", run_on_this_machine)

    tokens = codex_and_gemini_tokens(trajectory(TOY_ROADMAP), NOW, NOW + timedelta(hours=4))

    assert tokens == {CODEX_MODEL: newest[CODEX_MODEL] + first[CODEX_MODEL]} | gemini


#: The end of each run of the direction check that the test stores, before every window of the test.
#: The store writes the row of each run at the real time of the write, and the test reads the same
#: clock between the writes to place the start and the end of the window.
RUN_ENDED_AT = datetime(2026, 1, 4, 9, tzinfo=UTC)


class StoredRun(NamedTuple):
    """One run of the direction check to store: its session, its model and its tokens. A Claude run
    has no tokens."""

    session: str
    model: str
    usage: UsageByModel | None


def answered_run(subject: ChallengeSubject, run: StoredRun) -> NewChallenge:
    return NewChallenge(
        **subject.model_dump(),
        model=run.model,
        session_id=run.session,
        answer=None,
        cause=None,
        outside_path=None,
        report="the report",
        started_at=RUN_ENDED_AT - timedelta(hours=1),
        ended_at=RUN_ENDED_AT,
        usage=run.usage,
    )


@only_on_posix
def test_the_tokens_of_a_step_count_each_codex_and_gemini_run_of_the_direction_check_written_in_its_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    inventor = {CODEX_MODEL: TokenCounts(input=10, output=20, cache_read=30)}
    judge = {GEMINI_MODEL: TokenCounts(input=1, output=2, cache_read=3)}
    shadow = {CODEX_MODEL: TokenCounts(input=4, output=5, cache_write=6, cache_read=7)}
    failed = {GEMINI_MODEL: TokenCounts(input=7, output=8, cache_read=9)}
    with open_database() as connection:
        project, _ = add_project(connection, REPOSITORY, tmp_path)
        subject = ChallengeSubject(
            project_id=project.id, kind="inventor", work_item_id=None, signal=None, path="src/app.py", issue=9
        )
        add_challenge(connection, answered_run(subject, StoredRun("inventor-before", CODEX_MODEL, inventor)))
        start = datetime.now(UTC)
        add_challenge(connection, answered_run(subject, StoredRun("inventor-1", CODEX_MODEL, inventor)))
        add_challenge(connection, answered_run(subject, StoredRun("claude-inventor", MODELS["claude"], None)))
        judged = subject.model_copy(update={"kind": "judge"})
        judge_row = add_challenge(connection, answered_run(judged, StoredRun("judge-1", GEMINI_MODEL, judge)))
        shadow_row = NewShadowRanking(
            judge_id=judge_row.id,
            model=CODEX_MODEL,
            session_id="shadow-1",
            report="the shadow report",
            first_title="the first entry",
            first_kind="cause",
            usage=shadow,
            started_at=RUN_ENDED_AT - timedelta(hours=1),
            ended_at=RUN_ENDED_AT,
        )
        add_shadow_ranking(connection, shadow_row)
        failed_run = NewFailedChallengeRun(
            **subject.model_dump(),
            model=GEMINI_MODEL,
            session_id="failed-1",
            failure="the run printed no report",
            usage=failed,
            started_at=RUN_ENDED_AT - timedelta(hours=1),
            ended_at=RUN_ENDED_AT,
        )
        add_failed_challenge_runs(connection, [failed_run])
        end = datetime.now(UTC)
        add_challenge(connection, answered_run(subject, StoredRun("inventor-after", CODEX_MODEL, inventor)))
    monkeypatch.setattr(container, "checked_run", run_on_this_machine)

    tokens = codex_and_gemini_tokens(trajectory(TOY_ROADMAP), start, end)

    assert tokens == {
        CODEX_MODEL: inventor[CODEX_MODEL] + shadow[CODEX_MODEL],
        GEMINI_MODEL: judge[GEMINI_MODEL] + failed[GEMINI_MODEL],
    }


def a_finding(key: str, gate: GateFailed, fix: FixDisposition) -> NewReviewFinding:
    artifact = key.split("-")[1]
    return NewReviewFinding(
        artifact="spec" if artifact == "spec" else "code",
        dedup_key=key,
        comment_url=None,
        severity_claimed="must-fix",
        gate_failed=gate,
        score=5,
        fix_disposition=fix,
        note=None,
    )


def same_defect(finding: NewReviewFinding, first: str) -> NewReviewFinding:
    return finding.model_copy(update={"same_defect_as": first})


#: Writes one row of `evidence_checks`: the work item, the head, the check, whether it passed, and
#: the text of a stage-D check.
EVIDENCE_ROW = (
    'INSERT INTO evidence_checks (work_item_id, head_sha, "check", passed, detail, at, exercised) '
    "VALUES (?, ?, ?, ?, 'the detail', '2027-01-04T09:00:00.000000+00:00', ?)"
)
#: Writes one closed delivery: its work item, its step and its note.
DELIVERY_ROW = (
    "INSERT INTO deliveries (work_item_id, evaluated_head, stage, note, closed_at) "
    "VALUES (?, 'a', ?, ?, '2027-01-04T09:00:00.000000+00:00')"
)
#: Closes the work item `?` with the outcome `?`.
CLOSE_WORK_ITEM = "UPDATE work_items SET outcome = ?, closed_at = '2027-01-04T09:00:00.000000+00:00' WHERE id = ?"


def store_evidence(connection: sqlite3.Connection, item: int) -> None:
    """A failed test run, a failed stage-D check and a passed pre-commit run."""
    rows = [
        (item, "head-1", "tests", 0, None),
        (item, "head-1", "stage_d", 0, "the change"),
        (item, "head-2", "precommit", 1, None),
    ]
    connection.executemany(EVIDENCE_ROW, rows)


def store_findings(connection: sqlite3.Connection, item: int) -> None:
    """Three fixed defects of PR 7, and findings that the triage refused or left unfixed:
    - Codex links `7-code-02` to `7-code-01`, Claude raises the same defect as `7-code-02` alone,
      and round 2 of Codex raises `7-code-01` again: one defect.
    - Codex fixes `7-spec-01`: one defect of stage B.
    - Gemini declines `7-spec-02`, and fixes `7-spec-03` of the same defect: one defect of stage B."""
    runs = [
        (
            Reviewed(1, "codex", "codex-1", None, 0),
            [
                a_finding("7-code-01", "none", "as-proposed"),
                same_defect(a_finding("7-code-02", "none", "adapted"), "7-code-01"),
                a_finding("7-code-03", "1", "none"),
                a_finding("7-code-04", "none", "none"),
                a_finding("7-spec-01", "none", "replaced"),
            ],
        ),
        (Reviewed(1, "claude", "claude-1", None, 0), [a_finding("7-code-02", "none", "as-proposed")]),
        (
            Reviewed(1, "gemini", "gemini-1", None, 0),
            [a_finding("7-spec-02", "2", "none"), same_defect(a_finding("7-spec-03", "none", "adapted"), "7-spec-02")],
        ),
        (Reviewed(2, "codex", "codex-2", None, 1), [a_finding("7-code-01", "none", "adapted")]),
    ]
    for reviewed, findings in runs:
        add_review_run(connection, review_run(item, reviewed), findings)


def store_deliveries(connection: sqlite3.Connection, project: int) -> None:
    """A merged delivery that its production check resolved, one that the cap resolved, one that
    completed, and one that never merged."""
    closes = [
        ("backlog/20", DeliveryStep.MIGRATED, "the probe of /parts failed", "resolved"),
        ("backlog/21", DeliveryStep.MERGED, CAP_REASON, "resolved"),
        ("backlog/22", DeliveryStep.VERIFIED, "the parts page works", "completed"),
        ("backlog/23", DeliveryStep.PREPARED, "the gate refused", None),
    ]
    for branch, stage, note, outcome in closes:
        item = add_work_item(connection, NewWorkItem(project_id=project, branch=branch, intake=None, at=NOW))
        assert item is not None
        connection.execute(DELIVERY_ROW, (item.id, int(stage), note))
        if outcome is not None:
            connection.execute(CLOSE_WORK_ITEM, (outcome, item.id))


def store_direction_checks(connection: sqlite3.Connection, project: int, item: int) -> None:
    """Two checks of a PR, one check of a file, and the run of an inventor, which answers nothing."""
    pr_check = ChallengeSubject(
        project_id=project, kind="pr", work_item_id=item, signal="complexity", path=None, issue=None
    )
    file_check = pr_check.model_copy(update={"kind": "file", "work_item_id": None, "signal": "repeated-problems"})
    inventor = file_check.model_copy(update={"kind": "inventor", "signal": None, "path": "src/app.py", "issue": 9})
    runs = [
        (pr_check, "keep"),
        (pr_check.model_copy(update={"signal": "failed-fixes"}), "change"),
        (file_check, "keep"),
        (inventor, None),
    ]
    for subject, answer in runs:
        run = answered_run(subject, StoredRun(subject.kind, CODEX_MODEL, None))
        add_challenge(connection, run.model_copy(update={"answer": answer}))


@only_on_posix
def test_the_catches_of_a_trajectory_count_each_stage_and_signal_and_each_defect_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_database() as connection:
        project, _ = add_project(connection, REPOSITORY, tmp_path)
        item = add_work_item(connection, NewWorkItem(project_id=project.id, branch="backlog/7", intake=None, at=NOW))
        assert item is not None
        store_evidence(connection, item.id)
        store_findings(connection, item.id)
        store_deliveries(connection, project.id)
        store_direction_checks(connection, project.id, item.id)
    monkeypatch.setattr(container, "checked_run", run_on_this_machine)

    found = catches(trajectory(TOY_ROADMAP))

    assert found == {
        "signal complexity, keep": 1,
        "signal failed-fixes, change": 1,
        "signal repeated-problems, keep": 1,
        "stage B, spec": 2,
        "stage D, stage_d": 1,
        "stage D, tests": 1,
        "stage E, code": 1,
        "stage G": 1,
    }


#: The container of the resumed trajectory of the system tests.
CONTAINER = "benchmark-yesmerge-0-abcdef"
#: The issue of each item that the resumed trajectory files.
FILED_ISSUE = 5


def resumed_trajectory(*written: Record) -> Path:
    """The folder of a stopped `yesmerge` trajectory whose records are `written`."""
    folder = run.RESULTS / "yesmerge-0"
    folder.mkdir(parents=True)
    (folder / run.CONTAINER_FILE).write_text(CONTAINER, encoding="utf-8")
    lines = "".join(f"{record.model_dump_json()}\n" for record in written)
    (folder / records.RECORDS_FILE).write_text(lines, encoding="utf-8")
    return folder


def resumed_answers(answers: Path, port: int, *replies: tuple[str, str, int]) -> Path:
    """The answers of a resumed `yesmerge` trajectory: first `replies`, such as the open issue 7 of the
    cap test, then the answers of the rest. The driver files each new item as issue `FILED_ISSUE`.
    Every other issue closed at the start of the test, inside the step cap of each new item."""
    closed_at = datetime.now(UTC).isoformat()
    return write_answers(
        answers,
        *replies,
        ("8000/tcp", f"127.0.0.1:{port}", 0),
        ("ss -ltnpH", "c0ffee 100 200", 0),
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("gh issue list --state all", "[]", 0),
        ("yesmerge backlog file", json.dumps({"number": FILED_ISSUE}), 0),
        ("gh issue view", closed_at, 0),
        ("FROM evidence_checks", f"{CATCHES_HEADER}\nstage D, tests\t2", 0),
        ("FROM review_findings JOIN", f"{FINDINGS_HEADER}\n1\tcode\t9-code-01\t9-code-01\t1", 0),
        ("yesmerge sql --readonly", CODEX_AND_GEMINI_TOKENS_HEADER, 0),
    )


def resume() -> int:
    return benchmark_main.main(["run", "--arm", "yesmerge", "--block", "0", "--roadmap", str(TOY_ROADMAP), "--resume"])


def written_records(folder: Path) -> list[AnyRecord]:
    return records.read(folder / records.RECORDS_FILE)


# The driver runs on the Docker host of macOS or Linux, and names the container's paths with `pathlib`.
@only_on_posix
@pytest.mark.usefixtures("driver_folders", "sign_ins_file")
@pytest.mark.parametrize("case", THREE_MOMENTS, ids=THREE_MOMENT_IDS)
def test_a_resumed_yesmerge_trajectory_ends_an_item_past_its_cap_and_goes_on(
    fake_docker: Path, seed_app: int, case: CapCase
) -> None:
    """The driver stopped a moment ago, after the step of issue 7 had worked for longer than the cap."""
    now = datetime.now(UTC)
    handover = Handover(
        arm="yesmerge", block=0, item="T01", issue=7, head="c0ffee", at=now - steps.STEP_CAP - timedelta(minutes=1)
    )
    folder = resumed_trajectory(handover)
    (folder / steps.PROGRESS_FOLDER).mkdir()
    (folder / steps.PROGRESS_FOLDER / "T01.json").write_text(Progress(saved_at=now).model_dump_json(), encoding="utf-8")
    log = resumed_answers(
        fake_docker,
        seed_app,
        ("gh issue view 7", "", 0),
        *cap_replies(case),
    )

    assert resume() == 0

    assert cap_acts(log) == expected_acts(case)
    done = written_records(folder)
    (capped, repaired) = [record for record in done if isinstance(record, StepRecord)][:2]
    assert (capped.item, capped.cap, capped.delivered) == ("T01", case.cap, False)
    assert (repaired.item, repaired.cap, repaired.delivered) == ("T01-B01", None, True)
    assert isinstance(done[-1], TrajectoryRecord)
    assert done[-1].catches == {"stage D, tests": 2, "stage E, code": 1}


@only_on_posix
@pytest.mark.usefixtures("driver_folders", "sign_ins_file")
def test_a_resume_takes_the_issue_of_an_item_without_its_hand_over_and_files_none(
    fake_docker: Path, seed_app: int
) -> None:
    """The network failed after GitHub created issue 8 of the bug report, before the driver wrote its
    hand-over."""
    at = datetime.now(UTC) - timedelta(hours=1)
    grades = (
        Grade(task="T00", test="the app answers", passed=True, runs=1),
        Grade(task="T01", test="hidden/T01_version.py", passed=False, runs=2),
    )
    folder = resumed_trajectory(
        Handover(arm="yesmerge", block=0, item="T01", issue=3, head="c0ffee", at=at),
        StepRecord(
            arm="yesmerge",
            block=0,
            item="T01",
            task="T01",
            stops=(),
            waits=(),
            tokens={},
            start=at,
            end=at,
            delivered=True,
        ),
        CheckpointRecord(
            arm="yesmerge", block=0, task="T01", checkpoint="first", grades=grades, served_commit="c0ffee"
        ),
    )
    earlier = [{"number": 8, "body": "## The human's words\n\n> A fault.\n>\n> Item: T01-B01"}]
    log = resumed_answers(fake_docker, seed_app, ("gh issue list --state all", json.dumps(earlier), 0))

    assert resume() == 0

    handovers = {record.item: record.issue for record in written_records(folder) if isinstance(record, Handover)}
    assert handovers == {"T01": 3, "T01-B01": 8, "T02": FILED_ISSUE, "T02-B01": FILED_ISSUE, "T02-B02": FILED_ISSUE}
    filings = [call["arguments"] for call in logged_calls(log) if "yesmerge backlog file" in call["arguments"]]
    assert len(filings) == 3
    assert not [filing for filing in filings if "Item: T01-B01" in filing]
