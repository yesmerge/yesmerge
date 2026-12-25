import json
import shlex
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from benchmark_fakes import TOY_ROADMAP, point_at_fake_docker, write_answers
from platform_marks import only_on_posix
from test_benchmark_run import trajectory
from test_linux_scenario import logged_calls

from benchmark import container
from benchmark.records import Cap
from benchmark.yesmerge_step import CAP_REASON, cap_item, issue_of_item, review_tokens
from yesmerge.models.reviews import NewReviewRun, Vendor
from yesmerge.models.usage import TokenCounts, UsageByModel
from yesmerge.models.work import NewWorkItem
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


@pytest.mark.parametrize(
    "case",
    [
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
        "before its pull request",
        "with an open pull request",
        "after its merge",
        "in a delivery before its merge",
        "on a resume after its merge",
        "on a resume of a delivery before its merge",
        "on a resume after a newer delivery that another reason closed",
    ],
)
def test_the_cap_of_a_yesmerge_item_ends_its_delivery_or_drops_its_issue(fake_docker: Path, case: CapCase) -> None:
    log = write_answers(
        fake_docker,
        ("gh repo view", REPOSITORY, 0),
        ("gh pr list --head backlog/7", json.dumps(case.pulls), 0),
        ("yesmerge deliveries --json", json.dumps({"deliveries": case.deliveries}), 0),
        ("claude agents --json", json.dumps(SESSIONS), 0),
        ("--label human-action", json.dumps(HUMAN_ACTIONS), 0),
    )

    cap = cap_item(trajectory(TOY_ROADMAP), 7)

    assert cap == case.cap
    scripts = [call["arguments"].rsplit("\n", 1)[-1] for call in logged_calls(log)]
    acts = [
        script.removesuffix(f" {REASON}")
        for script in scripts
        if script.startswith(("yesmerge", "gh pr close", "gh issue close"))
    ]
    switch = f"yesmerge project set {REPOSITORY} --runner"
    assert acts == [f"{switch} off", "yesmerge deliveries --json", *case.commands, f"{switch} on"]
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

    tokens = review_tokens(trajectory(TOY_ROADMAP), NOW, NOW + timedelta(hours=4))

    assert tokens == {CODEX_MODEL: newest[CODEX_MODEL] + first[CODEX_MODEL]} | gemini
