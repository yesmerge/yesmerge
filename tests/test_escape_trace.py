"""The lines of `yesmerge escapes trace`, built from rows without git or GitHub."""

from datetime import UTC, datetime

import pytest

from yesmerge.domain.direction import FindingPlace
from yesmerge.domain.escape_trace import CausingCommits, blamed_lines, finding_line, round_lines
from yesmerge.models.reviews import GateFailed, ReviewFinding, ReviewRun

NOW = datetime(2026, 11, 14, tzinfo=UTC)
CAUSING = CausingCommits(pr=366, written={"a" * 40, "b" * 40}, read_by_round_1={"a" * 40})


def run(run_id: int, review_number: int, head: str) -> ReviewRun:
    return ReviewRun(
        id=run_id,
        work_item_id=1,
        head_sha=head,
        review_number=review_number,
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


def place(path: str | None, line: int | None, gate: GateFailed) -> FindingPlace:
    finding = ReviewFinding(
        id=1,
        run_id=1,
        artifact="code",
        dedup_key="366-code-01",
        comment_url="https://github.com/acme/widget/pull/366#discussion_r1",
        severity_claimed="must-fix",
        gate_failed=gate,
        score=7,
        fix_disposition="none" if gate != "none" else "adapted",
        note=None,
    )
    return FindingPlace(finding=finding, head_sha="1" * 40, path=path, line=line)


@pytest.mark.parametrize(
    ("commit", "origin"),
    [("a" * 40, "round 1 or before"), ("b" * 40, "after round 1"), ("c" * 40, "not by #366")],
)
def test_the_origin_of_a_commit_places_it_against_the_causing_pr_and_its_round_1(commit: str, origin: str) -> None:
    assert CAUSING.origin(commit) == origin


def test_a_new_head_or_a_new_review_number_starts_a_round() -> None:
    runs = [run(1, 1, "1" * 40), run(2, 1, "1" * 40), run(3, 1, "2" * 40), run(4, 2, "2" * 40)]
    assert round_lines(runs) == [
        "round 1 at 11111111: codex scheduled ok, codex scheduled ok",
        "round 1 at 22222222: codex scheduled ok",
        "round 2 at 22222222: codex scheduled ok",
    ]


@pytest.mark.parametrize(
    ("finding_place", "middle"),
    [
        (place("a.py", 12, "none"), "a.py:12, score 7, accepted, fix adapted"),
        (place("a.py", None, "2"), "a.py:file, score 7, failed gate 2, fix none"),
        (place(None, None, "1"), "conversation, score 7, failed gate 1, fix none"),
    ],
)
def test_a_finding_line_names_the_place_the_gate_and_the_fix(finding_place: FindingPlace, middle: str) -> None:
    assert finding_line(finding_place, run(1, 2, "1" * 40)) == (
        f"round 2, codex, {middle}, https://github.com/acme/widget/pull/366#discussion_r1"
    )


def test_the_blamed_lines_join_the_consecutive_lines_of_one_commit() -> None:
    commit_of_line = {3: "a" * 40, 4: "a" * 40, 5: "b" * 40, 6: "a" * 40, 9: "a" * 40}
    assert blamed_lines("a.py", commit_of_line, CAUSING) == [
        "a.py:3-4: round 1 or before, aaaaaaaa",
        "a.py:5: after round 1, bbbbbbbb",
        "a.py:6: round 1 or before, aaaaaaaa",
        "a.py:9: round 1 or before, aaaaaaaa",
    ]
