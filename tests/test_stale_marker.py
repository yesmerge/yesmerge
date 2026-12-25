"""The guard's run logs a stale install marker once, with its age and the newest deploy step, in
`yesmerge.hooks.stale_marker`, and still judges the call."""

import io
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from yesmerge import entry
from yesmerge.hooks.stale_marker import report_stale_marker
from yesmerge.store.logs import append_log_line
from yesmerge.store.tool_runs import TOOL_RUNS_LOG, ToolRunLine

#: The age of a stale install marker in a test, a little over its life.
STALE_AGE_SECONDS = entry.INSTALL_MARKER_SECONDS + 5
#: The exit status of a guard that refuses the call.
REFUSED_STATUS = 2
#: The PR of the deploy step that a test logs after the marker's write.
DEPLOYED_PR = 449


def write_install_marker(age_seconds: int) -> datetime:
    """Write the install marker as an install did `age_seconds` ago, and return the time of the write."""
    marker = entry.install_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    written = time.time() - age_seconds
    os.utime(marker, (written, written))
    return datetime.fromtimestamp(written, UTC)


def log_deploy(at: datetime) -> None:
    """Log a deploy step of `DEPLOYED_PR` that ended at `at` after 17 s, as the step's wrapper does."""
    line = ToolRunLine(
        program="bash",
        purpose="the step deploy",
        pr=DEPLOYED_PR,
        end="exit",
        exit_status=0,
        signal=None,
        duration_s=17.4,
        first_output_s=None,
        log=None,
        message=f"`bash` for the step deploy of PR #{DEPLOYED_PR} exited 0 after 17 s",
    )
    append_log_line(TOOL_RUNS_LOG, at, "INFO", line)


def run_guard(monkeypatch: pytest.MonkeyPatch, folder: Path) -> int:
    """Run `yesmerge hook guard` as Claude Code runs it, on a Bash call of `ls` in `folder`."""
    call = {"session_id": "s", "tool_use_id": "t", "cwd": str(folder), "tool_name": "Bash"}
    hook_input = json.dumps(call | {"tool_input": {"command": "ls"}})
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(hook_input.encode()), encoding="ascii"))
    monkeypatch.setattr("sys.argv", ["yesmerge", "hook", "guard"])
    return entry.main()


def refusing_guard(_run: str) -> int:
    """A guard that refuses every call."""
    return REFUSED_STATUS


def log_lines(temporary_state: Path, name: str) -> list[dict[str, object]]:
    return [
        json.loads(line)
        for path in sorted((temporary_state.parent / "logs").glob(f"{name}-2*.jsonl"))
        for line in path.read_text().splitlines()
    ]


def test_a_stale_marker_gets_one_error_line_with_its_age_and_the_newest_deploy_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, temporary_state: Path
) -> None:
    written = write_install_marker(STALE_AGE_SECONDS)
    log_deploy(written - timedelta(minutes=5))
    log_deploy(written + timedelta(seconds=20))

    statuses = [run_guard(monkeypatch, tmp_path), run_guard(monkeypatch, tmp_path)]

    assert statuses == [0, 0]
    (line,) = log_lines(temporary_state, "hooks")
    marker = entry.install_marker()
    deploy_end = written + timedelta(seconds=20)
    assert (line["level"], line["hook"], line["marker"]) == ("ERROR", "guard", str(marker))
    assert STALE_AGE_SECONDS <= int(str(line["age_s"])) <= STALE_AGE_SECONDS + 5
    assert line["error"] == (
        f"the install marker {marker} stood for {line['age_s']} s, longer than its life of "
        f"{entry.INSTALL_MARKER_SECONDS} s; the newest deploy step ended at {deploy_end:%Y-%m-%d %H:%M:%S} UTC: "
        f"`bash` for the step deploy of PR #{DEPLOYED_PR} exited 0 after 17 s"
    )


def test_a_stale_marker_without_a_later_deploy_step_says_that_the_install_was_killed_or_still_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, temporary_state: Path
) -> None:
    written = write_install_marker(STALE_AGE_SECONDS)
    log_deploy(written - timedelta(minutes=5))

    assert run_guard(monkeypatch, tmp_path) == 0

    (line,) = log_lines(temporary_state, "hooks")
    assert str(line["error"]).endswith(
        "; no deploy step ended after the marker's last write, so a signal killed the install, or it still runs"
    )


def test_a_marker_written_again_gets_a_line_of_its_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, temporary_state: Path
) -> None:
    write_install_marker(STALE_AGE_SECONDS)
    run_guard(monkeypatch, tmp_path)
    write_install_marker(STALE_AGE_SECONDS + 60)
    run_guard(monkeypatch, tmp_path)

    assert [line["level"] for line in log_lines(temporary_state, "hooks")] == ["ERROR", "ERROR"]


@pytest.mark.parametrize("marker_age_seconds", [None, 5], ids=["no-marker", "install-runs"])
def test_no_stale_marker_writes_no_line(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, temporary_state: Path, marker_age_seconds: int | None
) -> None:
    if marker_age_seconds is not None:
        write_install_marker(marker_age_seconds)

    assert run_guard(monkeypatch, tmp_path) == 0

    assert log_lines(temporary_state, "hooks") == []


def test_a_failed_report_joins_the_guard_log_and_the_guard_still_judges_the_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, temporary_state: Path
) -> None:
    write_install_marker(STALE_AGE_SECONDS)
    monkeypatch.setitem(sys.modules, "yesmerge.hooks.stale_marker", None)
    monkeypatch.setattr("yesmerge.hooks.guard.guard", refusing_guard)

    assert run_guard(monkeypatch, tmp_path) == REFUSED_STATUS

    (line,) = log_lines(temporary_state, "guard")
    assert (line["level"], line["rule"]) == ("ERROR", "guard-error")
    assert str(line["reason"]).startswith("the report of a stale install marker failed: ModuleNotFoundError: ")


def test_a_failed_report_whose_log_line_fails_too_still_leaves_the_guard_to_judge_the_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Such as a stale marker beside a logs folder that takes no write."""
    write_install_marker(STALE_AGE_SECONDS)
    monkeypatch.setitem(sys.modules, "yesmerge.hooks.stale_marker", None)
    monkeypatch.setattr("yesmerge.hooks.guard.guard", refusing_guard)
    monkeypatch.setattr(entry, "append_guard_error", failing_log_write)

    assert run_guard(monkeypatch, tmp_path) == REFUSED_STATUS

    error = capsys.readouterr().err
    assert error.startswith("yesmerge: the report of a stale install marker failed: ModuleNotFoundError: ")
    assert error.endswith("; the guard log was not written: OSError: no space left on device\n")


def failing_log_write(_at: datetime, _reason: str) -> None:
    raise OSError("no space left on device")


@pytest.mark.parametrize("marker_age_seconds", [None, 5], ids=["removed", "written-again"])
def test_a_marker_that_an_install_removed_or_wrote_again_since_the_check_gets_no_line(
    temporary_state: Path, marker_age_seconds: int | None
) -> None:
    """The guard's run checks the marker before it imports the report."""
    if marker_age_seconds is not None:
        write_install_marker(marker_age_seconds)

    report_stale_marker(datetime.now(UTC))

    assert log_lines(temporary_state, "hooks") == []
