import json
import os
import re
import subprocess
import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from programs import SLEEPER, python_command

from yesmerge.cli import heartbeat, main
from yesmerge.models import YesMergeError
from yesmerge.store.logs import log_folder


@pytest.fixture
def quick_heartbeat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(heartbeat, "HEARTBEAT_SECONDS", 0.6)
    monkeypatch.setattr(heartbeat, "CHECK_SECONDS", 0.1)


@pytest.fixture
def job_log(tmp_path: Path) -> Generator[Path]:
    """The log of a job that wrote two lines and still runs, with its output redirected to the log."""
    log = tmp_path / "job.log"
    with log.open("w", encoding="utf-8") as output:
        job = subprocess.Popen(python_command(f"print('first'); print('second', flush=True); {SLEEPER}"), stdout=output)
    while log.read_text(encoding="utf-8").count("\n") < 2:
        time.sleep(0.01)
    yield log
    job.kill()
    job.wait()


@pytest.mark.usefixtures("quick_heartbeat")
def test_a_heartbeat_of_a_running_job_prints_the_newest_line_and_that_the_job_runs(
    job_log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["heartbeat", str(job_log)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"newest line of {job_log}: second",
        "the job still runs; run `yesmerge heartbeat` again",
    ]


@pytest.mark.usefixtures("quick_heartbeat")
def test_a_heartbeat_of_an_ended_job_says_that_the_job_ended(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "job.log"
    log.write_text("all 12 tests passed\n\n", encoding="utf-8")
    assert main(["heartbeat", str(log)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"newest line of {log}: all 12 tests passed",
        "the job ended",
    ]


@pytest.mark.usefixtures("quick_heartbeat")
def test_a_heartbeat_of_a_missing_log_raises(tmp_path: Path) -> None:
    with pytest.raises(YesMergeError, match="is no file"):
        heartbeat.heartbeat(tmp_path / "missing.log")


@pytest.mark.usefixtures("quick_heartbeat")
def test_a_heartbeat_waits_for_the_log_of_a_job_that_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    log = tmp_path / "job.log"

    def start_the_job(_seconds: float) -> None:
        log.write_text("started\n", encoding="utf-8")

    monkeypatch.setattr("yesmerge.cli.heartbeat.time.sleep", start_the_job)
    assert heartbeat.heartbeat(log) == 0
    assert capsys.readouterr().out.splitlines()[0] == f"newest line of {log}: started"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("", "the log is empty"), ("one\ntwo\n  \n", "two"), ("x" * 70000 + "\nlast", "last")],
    ids=["empty", "blank-last-line", "longer-than-the-tail"],
)
def test_the_newest_line_is_the_last_line_that_holds_more_than_blank_space(
    tmp_path: Path, text: str, expected: str
) -> None:
    log = tmp_path / "job.log"
    log.write_text(text, encoding="utf-8")
    assert heartbeat.newest_line(log) == expected


#: A margin on the age of a log, so that a slow test run or a small step of the clock leaves the minutes as
#: they are.
_AGE_MARGIN_SECONDS = 30


def _age_the_log(log: Path, seconds: float) -> None:
    changed = time.time() - seconds - _AGE_MARGIN_SECONDS
    os.utime(log, (changed, changed))


@pytest.mark.usefixtures("quick_heartbeat")
def test_a_heartbeat_of_a_running_job_whose_log_stays_unchanged_prints_and_logs_a_stall(
    job_log: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _age_the_log(job_log, heartbeat.STALL_SECONDS + 5 * 60)
    assert main(["heartbeat", str(job_log)]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed[:2] == [
        f"newest line of {job_log}: second",
        "the job still runs; run `yesmerge heartbeat` again",
    ]
    assert printed[2].startswith("stall: the log has not changed since ")
    assert re.search(
        r", for 25 minutes, and the job may hang; the processes that hold the log open: \d+(, \d+)*$", printed[2]
    )
    paths = sorted(log_folder().glob(f"{heartbeat.HEARTBEAT_STALLS_LOG}-*.jsonl"))
    lines = [json.loads(line) for path in paths for line in path.read_text(encoding="utf-8").splitlines()]
    assert [(line["level"], line["log"], line["unchanged_minutes"], line["message"]) for line in lines] == [
        ("WARNING", str(job_log), 25, printed[2])
    ]


@pytest.mark.usefixtures("quick_heartbeat")
def test_a_stall_that_cannot_be_logged_is_still_printed(
    job_log: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(*_arguments: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr("yesmerge.cli.heartbeat.append_log_line", refuse)
    _age_the_log(job_log, heartbeat.STALL_SECONDS)
    assert main(["heartbeat", str(job_log)]) == 0
    captured = capsys.readouterr()
    assert captured.out.splitlines()[2].startswith("stall: ")
    assert "YesMerge could not write the log of heartbeat stalls: read-only file system" in captured.err


@pytest.mark.parametrize(
    ("unchanged_seconds", "stalls"),
    [(heartbeat.STALL_SECONDS - 1, False), (heartbeat.STALL_SECONDS, True)],
    ids=["one-second-short", "two-heartbeats"],
)
def test_a_log_stalls_after_two_heartbeats_unchanged(tmp_path: Path, unchanged_seconds: float, stalls: bool) -> None:
    log = tmp_path / "job.log"
    log.write_text("started\n", encoding="utf-8")
    now = datetime.fromtimestamp(log.stat().st_mtime, UTC) + timedelta(seconds=unchanged_seconds)
    assert (heartbeat.stall_line(log, now, {7}) is not None) == stalls


def test_a_stall_names_the_processes_that_hold_the_log_open(tmp_path: Path) -> None:
    log = tmp_path / "job.log"
    log.write_text("started\n", encoding="utf-8")
    now = datetime.fromtimestamp(log.stat().st_mtime, UTC) + timedelta(seconds=heartbeat.STALL_SECONDS)
    stall = heartbeat.stall_line(log, now, {41, 7})
    assert stall is not None
    assert stall.message.endswith("; the processes that hold the log open: 7, 41")
