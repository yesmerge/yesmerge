"""The review summary of the detail panes, from the stored runs, findings and answers of a work item."""

import sqlite3
from datetime import timedelta

import pytest
from conftest import RegisteredCheckout
from reviews_scene import SKIP_REASON
from sample_rows import insert
from test_reviews import HEAD, OTHER_HEAD, PR, add_finding, add_run

from yesmerge.dashboard.review_panel import DecisionCount, FindingSquare, RoundReason, RunLine, review_panel
from yesmerge.models.challenges import second_review_key

STARTED = "2026-09-25T09:00:00.000000+00:00"
#: The head of the round 1 of an earlier cycle of stage E.
EARLIER_HEAD = "e3a1" * 10
#: The key of the event of the signal `second-review` of the cycle whose round 1 ran at `HEAD`.
HEAD_KEY = second_review_key(HEAD)


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    """The registered repository `acme/widget` with work item 1 of PR #635."""
    connection = registered_checkout.connection
    insert(connection, "work_items", {"project_id": 1, "branch": "feature", "pr_number": PR, "started_at": STARTED})
    return connection


def answer(database: sqlite3.Connection, given: tuple[str, str, str]) -> None:
    """One answer of the challenger on work item 1: the signal, the answer and the key of the event."""
    signal, given_answer, key = given
    row = {"project_id": 1, "kind": "pr", "work_item_id": 1, "signal": signal, "model": "claude-opus-5-5"}
    row |= {"answer": given_answer, "report": "the report", "started_at": STARTED, "ended_at": STARTED}
    row |= {"recorded_at": STARTED}
    insert(database, "challenges", row | {"event_key": key})


def test_a_work_item_without_a_run_of_stage_e_has_no_panel(database: sqlite3.Connection) -> None:
    add_run(database, page=True)
    assert review_panel(database, 1) is None


@pytest.mark.parametrize(
    ("triage", "decision"),
    [
        ({}, "fixed"),
        ({"fix_disposition": "escalated"}, "escalated"),
        ({"gate_failed": "1", "fix_disposition": "none"}, "gate-1"),
        ({"gate_failed": "2", "fix_disposition": "none"}, "gate-2"),
        ({"gate_failed": "3", "fix_disposition": "none"}, "gate-3"),
    ],
    ids=["fixed", "escalated", "gate-1", "gate-2", "gate-3"],
)
def test_each_square_takes_the_colour_of_its_triage_decision(
    database: sqlite3.Connection, triage: dict[str, object], decision: str
) -> None:
    add_finding(database, add_run(database), f"{PR}-code-01", **triage)
    panel = review_panel(database, 1)
    assert panel is not None
    assert [square.decision for square in panel.squares] == [decision]


def test_the_panel_holds_the_squares_the_counts_the_runs_and_the_reason_of_round_2(
    database: sqlite3.Connection,
) -> None:
    round_1 = add_run(database, duration_s=754.0)
    add_finding(database, round_1, f"{PR}-code-01", score=8, path="src/app.py", line=12)
    add_finding(database, round_1, f"{PR}-code-02", gate_failed="2", fix_disposition="none", comment_url=None)
    add_run(database, vendor="claude", model="claude-opus-5-5", status="quota")
    add_run(database, review_number=2, head_sha=OTHER_HEAD)
    panel = review_panel(database, 1)
    assert panel is not None
    assert panel.squares == (
        FindingSquare(
            decision="fixed",
            serious=True,
            hint=f"{PR}-code-01, round 1, score 8, src/app.py:12: fixed",
            comment_url=f"https://github.com/acme/widget/pull/{PR}#discussion_r4056221652",
        ),
        FindingSquare(
            decision="gate-2",
            serious=False,
            hint=f"{PR}-code-02, round 1, score 5: declined at gate 2",
            comment_url=None,
        ),
    )
    assert panel.decision_counts == (
        DecisionCount(decision="fixed", words="fixed", count=1),
        DecisionCount(decision="gate-2", words="declined at gate 2", count=1),
    )
    assert panel.runs[0] == RunLine(
        review_number=1,
        head="c4f1c4f",
        vendor="codex",
        role="scheduled",
        model="gpt-5.6-sol",
        end="ok",
        took=timedelta(seconds=754),
        finding_count=2,
    )
    assert [(run.vendor, run.end, run.took, run.finding_count) for run in panel.runs[1:]] == [
        ("claude", "quota", None, 0),
        ("codex", "ok", None, 0),
    ]
    assert panel.reasons == (
        RoundReason(
            review_number=2, round_1_head="c4f1c4f", text="round 1 holds 1 accepted finding, 1 of them scored 7 or more"
        ),
    )


@pytest.mark.parametrize(
    ("answers", "reason_of_round_3"),
    [
        (
            [("second-review", "keep", second_review_key(EARLIER_HEAD)), ("second-review", "change-rewrite", HEAD_KEY)],
            "the challenger answered change-rewrite at the signal second-review",
        ),
        (
            [
                ("second-review", "keep", second_review_key(EARLIER_HEAD)),
                ("second-review", "change", HEAD_KEY),
                ("escalation", "keep-fix", "finding:1"),
            ],
            "no stored rule started it, because no challenger answered keep or change-rewrite at the signal "
            "second-review",
        ),
    ],
    ids=["answer-of-the-cycle", "no-merging-answer-of-the-cycle"],
)
def test_a_later_round_names_the_rule_that_started_it_or_says_that_none_did(
    database: sqlite3.Connection, answers: list[tuple[str, str, str]], reason_of_round_3: str
) -> None:
    add_finding(database, add_run(database), f"{PR}-code-01", score=9, gate_failed="1", fix_disposition="none")
    for number in (2, 3, 4):
        add_run(database, review_number=number, head_sha=OTHER_HEAD)
    for given in answers:
        answer(database, given)
    panel = review_panel(database, 1)
    assert panel is not None
    assert [(reason.round_1_head, reason.text) for reason in panel.reasons] == [
        ("c4f1c4f", "no stored rule started it, because round 1 holds no accepted finding"),
        ("c4f1c4f", reason_of_round_3),
        ("c4f1c4f", "no stored rule started it, because the round policy ends at round 3"),
    ]


@pytest.mark.parametrize(
    ("reason", "end"),
    [(SKIP_REASON, f"skipped: {SKIP_REASON}"), (None, "skipped: reason not recorded")],
    ids=["reason-recorded", "recorded-before-the-reason"],
)
def test_a_run_that_round_1_skipped_shows_why(database: sqlite3.Connection, reason: str | None, end: str) -> None:
    add_run(database, vendor="gemini", model="gemini-3.1-pro", status="skipped", duration_s=0, skip_reason=reason)
    panel = review_panel(database, 1)
    assert panel is not None
    assert [(run.vendor, run.end, run.finding_count) for run in panel.runs] == [("gemini", end, 0)]


def test_the_database_refuses_a_skip_reason_on_a_run_that_started(database: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        add_run(database, status="ok", skip_reason=SKIP_REASON)


def test_the_reasons_read_the_newest_cycle_of_stage_e_alone(database: sqlite3.Connection) -> None:
    add_finding(database, add_run(database, head_sha=EARLIER_HEAD), f"{PR}-code-01", score=8)
    add_run(database, review_number=2, head_sha=EARLIER_HEAD)
    answer(database, ("second-review", "keep", second_review_key(EARLIER_HEAD)))
    add_run(database, review_number=3, head_sha=EARLIER_HEAD)
    add_finding(database, add_run(database), f"{PR}-code-02", score=8)
    add_finding(database, add_run(database, vendor="claude", model="claude-opus-5-5"), f"{PR}-code-03", score=7)
    add_run(database, review_number=2, head_sha=OTHER_HEAD)
    panel = review_panel(database, 1)
    assert panel is not None
    assert panel.reasons == (
        RoundReason(
            review_number=2,
            round_1_head="c4f1c4f",
            text="round 1 holds 2 accepted findings, 2 of them scored 7 or more",
        ),
    )
