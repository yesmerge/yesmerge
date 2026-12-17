"""`yesmerge health contract-tests --since <time>`, the `command` source of YesMerge's own `[health]`
section that runs the contract tests once a day. A fake stands in for pytest."""

import json
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from xml.sax.saxutils import quoteattr

import pytest

from yesmerge.cli import main
from yesmerge.origins import contract_tests

#: How gh printed a lost connection on 2026-11-11, with the network cut by a proxy on a refused port.
LOST_CONNECTION = (
    'Post "https://api.github.com/graphql": proxyconnect tcp: dial tcp 127.0.0.1:9: connect: connection refused'
)
#: The failure of a contract test whose gh command lost the connection.
LOST_CONNECTION_FAILURE = f"yesmerge.models.YesMergeError: `gh repo view acme/widget` exited 1: {LOST_CONNECTION}"
CONTRACT_REPORT = f"""<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" tests="5">
<testcase classname="tests.test_claude" name="test_passes" time="0.1"/>
<testcase classname="tests.test_claude" name="test_skips"><skipped message="not in a session"/></testcase>
<testcase classname="tests.test_github" name="test_the_tier_labels_exist">
<failure message="yesmerge.models.YesMergeError: `gh label list --json nme` exited 1: Unknown JSON field: &quot;nme&quot;&#10;more">trace</failure>
</testcase>
<testcase classname="tests.test_github" name="test_the_repository_name_is_github_s_spelling">
<failure message={quoteattr(LOST_CONNECTION_FAILURE)}>trace</failure>
</testcase>
<testcase classname="tests.test_codex" name="test_rollouts"><error message="failed on setup with &quot;KeyError: 'x'&quot;">trace</error></testcase>
</testsuite></testsuites>
"""


#: The signature of `run_allowing_exits` of `yesmerge.origins.command`.
type RunAllowingExits = Callable[[Sequence[str], float, Path, Collection[int]], str]

#: The last lines of the standard error of `uv run` on 2026-11-11, when the name of the index did not
#: resolve, when `HTTPS_PROXY` named a port that refused connections, and when no certificate
#: authority was trusted. The last line of each comes after uv's line `client error (Connect)`.
UV_FAILED_REQUEST = """  × Failed to build `yesmerge @ file:///Users/someone/yesmerge`
  ├─▶ Failed to fetch: `https://pypi.org/simple/hatchling/`
  ├─▶ error sending request for url (https://pypi.org/simple/hatchling/)
  ├─▶ client error (Connect)
  {}
"""
UV_WITHOUT_DNS = UV_FAILED_REQUEST.format(
    "├─▶ dns error\n  ╰─▶ failed to lookup address information: nodename nor servname provided, or\n      not known"
)
UV_WITH_A_REFUSING_PROXY = UV_FAILED_REQUEST.format("╰─▶ Connection refused (os error 61)")
UV_WITHOUT_A_TRUSTED_CERTIFICATE = UV_FAILED_REQUEST.format("╰─▶ invalid peer certificate: UnknownIssuer")
#: The standard error of a run whose pytest could not start.
PYTEST_THAT_CANNOT_START = "ModuleNotFoundError: No module named '_pytest'\n"


def printed_lines(capsys: pytest.CaptureFixture[str]) -> list[tuple[str, str, str | None]]:
    """The level, the message and the service of each JSON line the command printed."""
    lines = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    return [(line["level"], line["message"], line["service"]) for line in lines]


def fake_pytest_writing(report: str | None, runs: list[Path], timeouts: list[float] | None = None) -> RunAllowingExits:
    """A fake `run_allowing_exits` that records the folder of each run, and its timeout when given
    `timeouts`, and writes `report`, if any, where pytest writes its JUnit XML report."""

    def fake(command: Sequence[str], timeout: float, folder: Path, allowed: Collection[int]) -> str:  # noqa: PLR0913
        runs.append(folder)
        if timeouts is not None:
            timeouts.append(timeout)
        if report is not None:
            Path(command[-1].removeprefix("--junitxml=")).write_text(report, encoding="utf-8")
        return ""

    return fake


def fake_run_without_a_report(errors: str) -> RunAllowingExits:
    """A fake `run_allowing_exits` that writes no JUnit XML report and returns `errors` as the run's
    standard error."""

    def fake(command: Sequence[str], timeout: float, folder: Path, allowed: Collection[int]) -> str:  # noqa: PLR0913
        return errors

    return fake


def test_a_day_after_the_last_line_the_command_prints_each_failure_and_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs: list[Path] = []
    monkeypatch.setattr(contract_tests, "run_allowing_exits", fake_pytest_writing(CONTRACT_REPORT, runs))
    monkeypatch.chdir(tmp_path)
    since = datetime.now(UTC) - timedelta(days=1, minutes=1)
    assert main(["health", "contract-tests", "--since", since.isoformat()]) == 0
    assert runs == [tmp_path]
    assert printed_lines(capsys) == [
        (
            "ERROR",
            "contract test tests.test_github.test_the_tier_labels_exist failed: "
            'yesmerge.models.YesMergeError: `gh label list --json nme` exited 1: Unknown JSON field: "nme"',
            "contract-tests",
        ),
        (
            "WARNING",
            "contract test tests.test_github.test_the_repository_name_is_github_s_spelling failed: "
            + LOST_CONNECTION_FAILURE,
            "contract-tests",
        ),
        (
            "ERROR",
            "contract test tests.test_codex.test_rollouts failed: failed on setup with \"KeyError: 'x'\"",
            "contract-tests",
        ),
        ("INFO", "the contract tests ran, with 3 failures", "contract-tests"),
    ]


def test_within_a_day_of_the_last_line_the_command_runs_nothing_and_prints_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs: list[Path] = []
    monkeypatch.setattr(contract_tests, "run_allowing_exits", fake_pytest_writing(CONTRACT_REPORT, runs))
    since = datetime.now(UTC) - timedelta(hours=23)
    assert main(["health", "contract-tests", "--since", since.isoformat()]) == 0
    assert (runs, capsys.readouterr().out) == ([], "")


#: The time of a whole run of the contract tests on 2026-11-01, and how many times that time a run
#: may take on a loaded machine. A run took more than 45 seconds at a load average of about 20.
MEASURED_RUN_SECONDS = 31.0
LOAD_FACTOR = 3


def test_the_run_may_take_three_times_its_measured_time(monkeypatch: pytest.MonkeyPatch) -> None:
    timeouts: list[float] = []
    monkeypatch.setattr(contract_tests, "run_allowing_exits", fake_pytest_writing(CONTRACT_REPORT, [], timeouts))
    since = datetime.now(UTC) - timedelta(days=2)
    assert main(["health", "contract-tests", "--since", since.isoformat()]) == 0
    [timeout] = timeouts
    assert timeout >= LOAD_FACTOR * MEASURED_RUN_SECONDS


def test_a_run_with_an_unreadable_report_prints_its_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(contract_tests, "run_allowing_exits", fake_pytest_writing("<testsuites>", []))
    since = datetime.now(UTC) - timedelta(days=2)
    assert main(["health", "contract-tests", "--since", since.isoformat()]) == 0
    [(level, message, _), ran] = printed_lines(capsys)
    assert (level, ran) == ("ERROR", ("INFO", "the contract tests ran, with 1 failure", "contract-tests"))
    assert message.startswith("the contract tests could not run: `uv run --frozen pytest -m contract")
    assert "wrote an unreadable JUnit XML report" in message


@pytest.mark.parametrize(
    ("errors", "level"),
    [
        (UV_WITHOUT_DNS, "WARNING"),
        (UV_WITH_A_REFUSING_PROXY, "ERROR"),
        (UV_WITHOUT_A_TRUSTED_CERTIFICATE, "ERROR"),
        (PYTEST_THAT_CANNOT_START, "ERROR"),
    ],
    ids=["no-network", "refusing-proxy", "untrusted-certificate", "pytest-cannot-start"],
)
def test_a_run_without_a_report_prints_its_standard_error_at_the_level_of_its_cause(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], errors: str, level: str
) -> None:
    monkeypatch.setattr(contract_tests, "run_allowing_exits", fake_run_without_a_report(errors))
    since = datetime.now(UTC) - timedelta(days=2)
    assert main(["health", "contract-tests", "--since", since.isoformat()]) == 0
    [line, ran] = [json.loads(text) for text in capsys.readouterr().out.splitlines()]
    assert (line["level"], ran["message"]) == (level, "the contract tests ran, with 1 failure")
    assert line["message"].startswith("the contract tests could not run: `uv run --frozen pytest -m contract")
    assert line["message"].endswith("wrote no JUnit XML report")
    assert line["text"] == f"{line['message']}\n{errors}".rstrip()


def test_a_time_without_its_offset_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["health", "contract-tests", "--since", "2026-10-18T05:00:00"])
    assert "a time without its offset" in capsys.readouterr().err
