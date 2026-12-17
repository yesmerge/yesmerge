"""The log of tool runs: the level, the end and the message of each line."""

from collections.abc import Callable
from pathlib import Path

import pytest
from tool_run_lines import tool_runs

from yesmerge.store import tool_runs as tool_runs_log
from yesmerge.store.tool_runs import (
    EndedRun,
    RunPurpose,
    log_ended_run,
    log_lost_connection,
    log_spent_retries,
    log_unavailable_servers,
    log_usage_limit,
)

REVIEWER = RunPurpose(name="the codex reviewer run", pr=12)
LOG = Path("/x/codex.log")
ERROR_LOG = Path("/x/codex.log.err")


# A killed run of these cases ends by SIGTERM, because the `signal` module of Windows names no SIGKILL.
@pytest.mark.parametrize(
    ("run", "level", "end", "signal", "message"),
    [
        (
            EndedRun(program="codex", purpose=REVIEWER, end="exit", exit_status=0, duration_s=35.4, logs=[LOG]),
            "INFO",
            "exit",
            None,
            "`codex` for the codex reviewer run of PR #12 exited 0 after 35 s",
        ),
        (
            EndedRun(program="codex", purpose=REVIEWER, end="exit", exit_status=-15, duration_s=12.0, logs=[LOG]),
            "WARNING",
            "signal",
            "SIGTERM",
            "`codex` for the codex reviewer run of PR #12 was killed by SIGTERM after 12 s",
        ),
        (
            EndedRun(
                program="codex", purpose=REVIEWER, end="timeout", exit_status=-15, duration_s=3600.2, limit_s=3600.0
            ),
            "WARNING",
            "timeout",
            "SIGTERM",
            "`codex` for the codex reviewer run of PR #12 did not finish within 3600.0 s, so YesMerge killed it",
        ),
        (
            EndedRun(
                program="codex", purpose=REVIEWER, end="no-output", exit_status=-15, duration_s=60.1, limit_s=60.0
            ),
            "WARNING",
            "no-output",
            "SIGTERM",
            "`codex` for the codex reviewer run of PR #12 wrote no output within 60.0 s, so YesMerge killed it",
        ),
        (
            EndedRun(program="gh", purpose=None, end="timeout", exit_status=None, duration_s=30.0, limit_s=30.0),
            "WARNING",
            "timeout",
            None,
            "`gh` did not finish within 30.0 s, so YesMerge killed it",
        ),
        (
            EndedRun(program="git", purpose=None, end="exit", exit_status=-200, duration_s=None),
            "WARNING",
            "signal",
            "signal 200",
            "`git` was killed by signal 200",
        ),
    ],
    ids=["exit", "signal", "timeout", "no-output", "short-call-timeout", "unknown-signal"],
)
def test_each_end_of_a_run_gets_its_level_and_its_message(  # noqa: PLR0913 -- the values of the cases
    run: EndedRun, level: str, end: str, signal: str | None, message: str
) -> None:
    log_ended_run(run)
    [line] = tool_runs()
    assert (line["level"], line["end"], line["signal"], line["message"]) == (level, end, signal, message)


def test_a_line_names_the_purpose_the_pr_the_durations_and_the_logs_and_no_output() -> None:
    run = EndedRun(
        program="codex",
        purpose=REVIEWER,
        end="exit",
        exit_status=0,
        duration_s=35.0,
        first_output_s=1.5,
        logs=[LOG, ERROR_LOG],
    )
    log_ended_run(run)
    [line] = tool_runs()
    assert {key: value for key, value in line.items() if key not in {"level", "end", "signal", "message"}} == {
        "program": "codex",
        "purpose": "the codex reviewer run",
        "pr": 12,
        "exit_status": 0,
        "duration_s": 35.0,
        "first_output_s": 1.5,
        "log": f"{LOG} and {ERROR_LOG}",
    }


@pytest.mark.parametrize(
    ("log_runs", "expected"),
    [
        (
            log_spent_retries,
            (
                "ERROR",
                "retries-spent",
                None,
                str(LOG),
                "the codex reviewer run of PR #12 failed, and its retry rule allows no other run; "
                "the runs ended: timeout, quota",
            ),
        ),
        (
            log_usage_limit,
            (
                "WARNING",
                "usage-limit",
                None,
                str(LOG),
                "the codex reviewer run of PR #12 stopped at the usage limit of its vendor, and a run after the "
                "reset of the limit can succeed; the runs ended: timeout, quota",
            ),
        ),
        (
            log_lost_connection,
            (
                "WARNING",
                "no-connection",
                None,
                str(LOG),
                "the codex reviewer run of PR #12 found no connection to the API of its vendor, and a run after "
                "the connection comes back can succeed; the runs ended: timeout, quota",
            ),
        ),
        (
            log_unavailable_servers,
            (
                "WARNING",
                "servers-unavailable",
                None,
                str(LOG),
                "the codex reviewer run of PR #12 found the servers of its model unavailable, and a run after "
                "the servers recover can succeed; the runs ended: timeout, quota",
            ),
        ),
    ],
    ids=["spent-retries", "usage-limit", "lost-connection", "unavailable-servers"],
)
def test_the_runs_of_a_retry_rule_get_one_line_without_a_program(
    log_runs: Callable[[RunPurpose, list[str], Path], None], expected: tuple[str, str, None, str, str]
) -> None:
    log_runs(REVIEWER, ["timeout", "quota"], LOG)
    [line] = tool_runs()
    assert (line["level"], line["end"], line["program"], line["log"], line["message"]) == expected


def test_a_log_that_cannot_be_written_is_printed_and_the_caller_goes_on(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def full_disk(*_: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tool_runs_log, "append_log_line", full_disk)
    log_spent_retries(REVIEWER, ["error"], LOG)
    assert capsys.readouterr().err == (
        "yesmerge: the log of tool runs could not be written: [Errno 28] No space left on device\n"
    )
