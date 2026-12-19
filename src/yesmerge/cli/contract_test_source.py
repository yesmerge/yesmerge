"""`yesmerge health contract-tests --since <time>`, a `command` source of the `[health]` section of
YesMerge's own `yesmerge.toml`. The health monitor runs the command on every pass, with the time of
the source's last line. A day after that line, the command runs the contract tests in the current
folder, prints one ERROR line for each test that failed, or for a run that pytest could not finish,
and prints one INFO line that the tests ran. A test that failed on a command that could not reach
GitHub, or that GitHub refused for its rate limit or its sign-in, or on a read that GitHub answered
with a server failure, prints a WARNING line in place of the ERROR line. A run that wrote no report
because a request found the machine without network prints a WARNING line in place of the ERROR line
too. The INFO line moves the source's cursor, so the tests run once a day. A release of Claude Code,
Codex or GitHub that breaks an interface YesMerge reads becomes an issue that way."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from yesmerge.cli.error_log import has_github_cause
from yesmerge.models import YesMergeError
from yesmerge.origins import contract_tests
from yesmerge.origins.log_sources import CommandLine
from yesmerge.store.logs import LogLevel

#: How long after the source's last line the command runs the tests again.
_RUN_INTERVAL = timedelta(days=1)
#: The service of every line, which the signature of a failure starts with.
_SERVICE = "contract-tests"
#: The start of the message of a run that pytest could not finish.
_COULD_NOT_RUN = "the contract tests could not run: "


def contract_test_lines(since: datetime) -> int:
    """Print the lines of the contract tests when a day passed since `since`, else print nothing."""
    now = datetime.now(UTC)
    if now - since < _RUN_INTERVAL:
        return 0
    try:
        lines = [_failed_test_line(now, failed) for failed in contract_tests.failed_tests(Path.cwd())]
    except contract_tests.UnfinishedRunError as error:
        lines = [_unfinished_run_line(now, error)]
    except YesMergeError as error:
        lines = [_line(now, "ERROR", f"{_COULD_NOT_RUN}{error}")]
    ran = "1 failure" if len(lines) == 1 else f"{len(lines)} failures"
    for line in [*lines, _line(now, "INFO", f"the contract tests ran, with {ran}")]:
        print(line.model_dump_json())
    return 0


def _failed_test_line(at: datetime, failed: contract_tests.FailedTest) -> CommandLine:
    """The line of a failed test. A test that failed on a GitHub cause of `yesmerge.cli.error_log`,
    such as a gh command that reached no server, is a WARNING, because the runner's error log logs
    the cause in its own line: at WARNING for a lost connection, a rate limit and a server failure on
    a read, which a later run repairs, and at CRITICAL for a missing sign-in, which only the human
    repairs. Every other failure is an ERROR."""
    level: LogLevel = "WARNING" if has_github_cause(failed.message) else "ERROR"
    return _line(at, level, f"contract test {failed.name} failed: {failed.message}")


def _unfinished_run_line(at: datetime, error: contract_tests.UnfinishedRunError) -> CommandLine:
    """The line of a run that wrote no report, with the run's standard error after the message in its
    text. A lost connection is a WARNING, because a later run repairs the failure once the network
    is back. Every other cause is an ERROR."""
    message = f"{_COULD_NOT_RUN}{error}"
    level: LogLevel = "WARNING" if error.lost_connection else "ERROR"
    return CommandLine(
        at=at, level=level, message=message, service=_SERVICE, text=f"{message}\n{error.output}".rstrip()
    )


def _line(at: datetime, level: LogLevel, message: str) -> CommandLine:
    return CommandLine(at=at, level=level, message=message, service=_SERVICE, text=message)
