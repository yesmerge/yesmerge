"""The Codex reader's read of `codex app-server`: the requests it sends, the answer it takes, the
check of the answer, the row a pass writes, and the contract test against this machine's server."""

import json
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from runner_error_lines import runner_errors
from test_codex_sessions import RECORDED, codex_rows, write_rollout

from yesmerge.cli.usage import read_codex
from yesmerge.config import MachineConfig
from yesmerge.models.usage import FailedRow, FailureKind, Sample
from yesmerge.origins import codex_app_server, command
from yesmerge.store.rows import utc_text

NOW = datetime(2026, 12, 9, 14, 0, tzinfo=UTC)
MACHINE = MachineConfig()
#: The `rateLimits` of the answer of codex-cli 0.174.0 on this machine on 2026-12-09, trimmed.
RATE_LIMITS: dict[str, object] = {
    "limitId": "codex",
    "limitName": None,
    "primary": {"usedPercent": 0, "windowDurationMins": 300, "resetsAt": 1796844033},
    "secondary": {"usedPercent": 50, "windowDurationMins": 10080, "resetsAt": 1796907045},
    "planType": "plus",
}
SAMPLE = Sample(
    at=NOW,
    seven_day_percent=50.0,
    seven_day_resets_at=datetime.fromtimestamp(1796907045, UTC),
    window_started_at=datetime.fromtimestamp(1796907045, UTC) - timedelta(days=7),
    five_hour_percent=0.0,
    five_hour_resets_at=datetime.fromtimestamp(1796844033, UTC),
    fable_percent=None,
)
#: The lines that the server writes before its answer to the request of the limits.
INITIALIZE_ANSWER = json.dumps({"id": 0, "result": {"userAgent": "yesmerge/0.174.0", "platformOs": "macos"}})
NOTICE = json.dumps({"method": "remoteControl/status/changed", "params": {"status": "disabled"}})


def local_minute(moment: datetime) -> str:
    """`moment` in the local time zone, to the minute, as a line of the Codex reader writes it. The C
    runtime of Windows reads no winter time of `jerusalem_time`, so the hour differs by platform."""
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def answer(**result: object) -> str:
    """The answer to the request of the limits, with the recorded `rateLimits` changed by `result`."""
    return json.dumps({"id": 1, "result": {"rateLimits": RATE_LIMITS} | result})


def serve(monkeypatch: pytest.MonkeyPatch, *lines: str) -> list[list[str]]:
    """Stand in a server that writes the initialize answer, a notice and `lines`, and return the
    requests of each start of the server, one method per request."""
    starts: list[list[str]] = []

    def answer_line(  # noqa: PLR0913 -- the fake takes the parameters of `answer_line`, which it stands in for
        server_command: Sequence[str], requests: str, timeout: float, is_answer: Callable[[str], bool]
    ) -> str:
        assert tuple(server_command) == ("codex", "app-server")
        starts.append([json.loads(request)["method"] for request in requests.splitlines()])
        return next(line for line in (INITIALIZE_ANSWER, NOTICE, *lines) if is_answer(line))

    monkeypatch.setattr(codex_app_server, "answer_line", answer_line)
    return starts


def test_the_answer_after_the_handshake_gives_the_sample_of_its_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    starts = serve(monkeypatch, answer())
    assert codex_app_server.read_limits(NOW, 30.0) == SAMPLE
    assert starts == [["initialize", "initialized", "account/rateLimits/read"]]


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        (json.dumps({"id": 1, "error": {"code": -32600, "message": "not signed in"}}), "command_failed"),
        (json.dumps({"id": 1, "result": {}}), "invalid_answer"),
        (answer(rateLimits=RATE_LIMITS | {"limitId": "premium"}), "invalid_answer"),
        (answer(rateLimits=RATE_LIMITS | {"secondary": None}), "invalid_answer"),
        ("not json", "invalid_answer"),
    ],
    ids=["error", "no-limits", "other-limit", "no-week", "not-json"],
)
def test_an_answer_that_is_no_codex_sample_gives_a_failed_row(
    monkeypatch: pytest.MonkeyPatch, line: str, kind: FailureKind
) -> None:
    serve(monkeypatch, line)
    assert codex_app_server.read_limits(NOW, 30.0) == FailedRow(at=NOW, kind=kind)


def test_a_server_that_fails_gives_a_failed_command() -> None:
    assert codex_app_server.read_limits(NOW, 30.0) == FailedRow(at=NOW, kind="command_failed")


@pytest.mark.usefixtures("jerusalem_time")
def test_a_server_sample_leaves_the_rollouts_unread_and_holds_the_next_read(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, codex_sessions_root: Path
) -> None:
    write_rollout(codex_sessions_root, "one", [RECORDED])
    starts = serve(monkeypatch, answer())
    assert read_codex(connection, MACHINE, NOW).startswith(f"sample: at {local_minute(NOW)}, week 50%, resets ")
    assert codex_rows(connection) == [(utc_text(NOW), 0, None, 50.0, None)]
    held = read_codex(connection, MACHINE, NOW + timedelta(seconds=239))
    assert held == "no call: the newest row is 239 s old, under the shortest gap of 240 s"
    assert len(starts) == 1


@pytest.mark.usefixtures("jerusalem_time")
def test_an_invalid_server_answer_goes_to_the_error_log_before_the_rollouts_are_read(
    connection: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    serve(monkeypatch, json.dumps({"id": 1, "result": {}}))
    failed, fallback = read_codex(connection, MACHINE, NOW).splitlines()
    assert failed == f"failed row: invalid_answer at {local_minute(NOW)}"
    assert fallback == "the session files: no Codex reading in the rollouts"
    assert runner_errors() == [(None, f"the Codex reader: {failed}", "ERROR")]


@pytest.mark.contract
def test_the_server_of_this_machine_gives_a_codex_sample(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(codex_app_server, "answer_line", command.answer_line)
    now = datetime.now(UTC)
    assert isinstance(codex_app_server.read_limits(now, MACHINE.call_timeout_seconds), Sample)
