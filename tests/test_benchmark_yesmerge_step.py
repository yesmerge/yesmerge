import json
import shlex
from pathlib import Path
from typing import NamedTuple

import pytest
from benchmark_fakes import TOY_ROADMAP, point_at_fake_docker, write_answers
from test_benchmark_run import trajectory
from test_linux_scenario import logged_calls

from benchmark.records import Cap
from benchmark.yesmerge_step import CAP_REASON, cap_item, issue_of_item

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
