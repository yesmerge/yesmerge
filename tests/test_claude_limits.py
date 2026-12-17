"""The reader of the Claude limits: the command line of the turn, and the sample of its
`rate_limit_event` line. A fake `run_to_its_end` stands in for the turn, so no test starts one."""

import json
import subprocess
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from yesmerge.models import YesMergeError
from yesmerge.models.usage import FailedRow, Sample
from yesmerge.origins import claude_limits

NOW = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
WEEK_RESET = 1796853600
FIVE_HOUR_RESET = 1796840662
TURN = claude_limits.LimitsTurn(model="claude-haiku-5-5", timeout=30.0, environment={"HOME": "/home"})
#: The event of the Haiku turn of 2026-12-09, word for word.
EVENT = {
    "type": "rate_limit_event",
    "rate_limit_info": {
        "status": "allowed",
        "resetsAt": WEEK_RESET,
        "rateLimitType": "seven_day",
        "overageStatus": "allowed",
        "overageResetsAt": 1798761600,
        "isUsingOverage": False,
        "unifiedWindows": {"seven_day": {"utilization": 0.51, "resetsAt": WEEK_RESET, "status": "allowed"}},
    },
}
WEEK_SAMPLE = Sample(
    at=NOW,
    seven_day_percent=51.0,
    seven_day_resets_at=datetime.fromtimestamp(WEEK_RESET, UTC),
    window_started_at=datetime.fromtimestamp(WEEK_RESET, UTC) - timedelta(weeks=1),
    five_hour_percent=None,
    five_hour_resets_at=None,
    fable_percent=None,
)


class FakeRun:
    """The turn's process: its standard output and its exit status, or the error of a turn that
    could not start or ran past its time limit."""

    def __init__(self, stdout: str, returncode: int = 0, error: YesMergeError | None = None) -> None:
        self.stdout, self.returncode, self.error = stdout, returncode, error
        self.calls: list[tuple[list[str], float, Path, dict[str, str] | None]] = []

    def run_to_its_end(  # noqa: PLR0913 -- the signature of the faked function
        self, command: Sequence[str], timeout: float, folder: Path, *, environment: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(command), timeout, folder, environment))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(list(command), self.returncode, self.stdout, "")


def lines(*records: object) -> str:
    return "".join(json.dumps(record) + "\n" for record in records)


def read(monkeypatch: pytest.MonkeyPatch, run: FakeRun) -> Sample | FailedRow | None:
    monkeypatch.setattr(claude_limits, "run_to_its_end", run.run_to_its_end)
    return claude_limits.read_limits(TURN, NOW)


def test_the_turn_runs_on_its_model_with_no_tool_no_settings_and_no_saved_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = FakeRun(lines({"type": "system", "subtype": "init"}, EVENT, {"type": "result", "subtype": "success"}))
    assert read(monkeypatch, run) == WEEK_SAMPLE
    [(command, timeout, _, environment)] = run.calls
    assert command == [
        "claude",
        "-p",
        "Reply with the one word ok",
        "--model",
        "claude-haiku-5-5",
        "--output-format",
        "stream-json",
        "--verbose",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--no-session-persistence",
    ]
    assert (timeout, environment) == (30.0, {"HOME": "/home"})


def test_the_five_hour_window_and_the_newest_event_give_the_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    newer = json.loads(json.dumps(EVENT))
    newer["rate_limit_info"]["unifiedWindows"]["five_hour"] = {"utilization": 0.123, "resetsAt": FIVE_HOUR_RESET}
    sample = read(monkeypatch, FakeRun(lines(EVENT, newer)))
    assert sample == WEEK_SAMPLE.model_copy(
        update={"five_hour_percent": 12.3, "five_hour_resets_at": datetime.fromtimestamp(FIVE_HOUR_RESET, UTC)}
    )


@pytest.mark.parametrize(
    ("run", "row"),
    [
        (FakeRun(lines({"type": "result", "subtype": "success"})), None),
        (FakeRun("not json\n", returncode=1), FailedRow(at=NOW, kind="network")),
        (FakeRun("", error=YesMergeError("`claude` did not finish within 30.0 s")), FailedRow(at=NOW, kind="network")),
        (FakeRun(lines(EVENT), returncode=1), WEEK_SAMPLE),
    ],
    ids=["no-event", "failed-turn", "timeout", "event-of-a-failed-turn"],
)
def test_a_turn_without_the_event_gives_no_row_or_a_network_failure(  # noqa: PLR0913 -- the fixture and the case
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, row: Sample | FailedRow | None
) -> None:
    assert read(monkeypatch, run) == row


def event_with_status(status: str) -> dict[str, object]:
    event = json.loads(json.dumps(EVENT))
    event["rate_limit_info"]["status"] = status
    return event


RATE_LIMITED = FailedRow(at=NOW, kind="rate_limited")
#: The assistant line of a request that the API refused with a rate limit, and the system line of a
#: retry after such a refusal.
REFUSED_ANSWER: dict[str, object] = {"type": "assistant", "error": "rate_limit", "message": {"content": []}}
RETRY = {"type": "system", "subtype": "api_retry", "error": "rate_limit"}


@pytest.mark.parametrize(
    ("run", "row"),
    [
        (FakeRun(lines(event_with_status("rejected")), returncode=1), RATE_LIMITED),
        (
            FakeRun(lines({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}), returncode=1),
            RATE_LIMITED,
        ),
        (FakeRun(lines(event_with_status("rejected"), event_with_status("allowed"))), WEEK_SAMPLE),
        (FakeRun(lines(event_with_status("allowed_warning"))), WEEK_SAMPLE),
        (FakeRun(lines(REFUSED_ANSWER, {"type": "result", "is_error": True}), returncode=1), RATE_LIMITED),
        (FakeRun(lines(RETRY, {"type": "result", "is_error": True}), returncode=1), FailedRow(at=NOW, kind="network")),
    ],
    ids=[
        "rejected-event",
        "rejected-event-without-windows",
        "allowed-after-rejected",
        "allowed-warning",
        "refused-answer-without-event",
        "retry-without-event",
    ],
)
def test_a_refused_request_gives_a_rate_limited_row(  # noqa: PLR0913 -- the fixture and the case
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, row: Sample | FailedRow
) -> None:
    assert read(monkeypatch, run) == row


@pytest.mark.parametrize(
    ("windows", "fields"),
    [
        ({}, ("rate_limit_info.unifiedWindows.seven_day",)),
        ({"seven_day": {"utilization": -0.1, "resetsAt": WEEK_RESET}}, ("seven_day_percent",)),
        (
            {"seven_day": {"utilization": 0.5, "resetsAt": WEEK_RESET}, "five_hour": {"utilization": 0.1}},
            ("rate_limit_info.unifiedWindows.five_hour.resetsAt",),
        ),
    ],
    ids=["no-week", "negative", "five-hour-without-reset"],
)
def test_an_unreadable_event_gives_an_invalid_answer_with_each_failed_field(
    windows: dict[str, object], fields: tuple[str, ...]
) -> None:
    event = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": windows}}
    row = claude_limits.row_of_event(json.dumps(event), NOW)
    assert row == FailedRow(at=NOW, kind="invalid_answer", fields=fields)
