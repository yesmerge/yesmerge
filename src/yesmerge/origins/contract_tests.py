"""The contract tests of YesMerge's own checkout, the tests marked `contract`, which check the interfaces
of Claude Code, Codex, GitHub and launchd that YesMerge reads. The origin runs them as a human runs
them, `uv run pytest -m contract`, and reads each failure back from pytest's JUnit XML report."""

import re
import tempfile
from pathlib import Path
from xml.etree import ElementTree

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.names import TOOL_NAME
from yesmerge.origins.command import run_allowing_exits
from yesmerge.origins.log_sources import COMMAND_TIMEOUT_SECONDS

#: The pytest mark of a contract test. `tests/clean_environment.py` keeps the real home folder for a
#: run that selects exactly this mark.
CONTRACT_MARK = "contract"
#: pytest exits 0 when every test passed and 1 when a test failed. Every other status means pytest
#: could not run the tests.
_ANSWERING_EXITS = (0, 1)
#: The part of the command source's timeout that the start of `yesmerge` and of `uv run` takes.
_START_MARGIN_SECONDS = 15.0
#: The health monitor runs the tests as a `command` source, so a run ends before that source's
#: timeout, and a run that takes longer fails as an error of the tests. The test of the timeout in
#: `tests/test_contract_test_source.py` holds the measured time of a run.
_RUN_TIMEOUT_SECONDS = COMMAND_TIMEOUT_SECONDS - _START_MARGIN_SECONDS
#: The JUnit XML elements of a test that did not pass: a failed assertion, and an error in a fixture
#: or in the collection of a test module.
_FAILED_RESULTS = ("failure", "error")
#: The innermost causes that uv prints under `error sending request for url` while the machine has no
#: network: a failed name lookup, no route, and a timeout. uv prints that outer line for a refused
#: connection and for a certificate that fails verification too, which a wrong setting causes.
#: `uv run` builds YesMerge on every call, as `pyproject.toml` says, and asks PyPI for the build
#: requirements when its cached answer is older than the ten minutes that the `Cache-Control` header
#: of PyPI's answer gives.
_NO_NETWORK = re.compile(r"dns error|Network is unreachable|timed out", re.IGNORECASE)


class UnfinishedRunError(YesMergeError):
    """A run of the contract tests that exited with a status of `_ANSWERING_EXITS` and wrote no JUnit
    XML report, such as a run whose `uv run` could not build YesMerge and exited 1. `output` holds
    the run's standard error, which names the cause."""

    def __init__(self, message: str, output: str) -> None:
        super().__init__(message)
        self.output = output

    @property
    def lost_connection(self) -> bool:
        """Whether the run failed on a request while the machine had no network, which a later run
        repairs once the network is back."""
        return _NO_NETWORK.search(self.output) is not None


class FailedTest(FrozenModel):
    """One contract test that failed: its dotted name and the first line of its failure."""

    name: str
    message: str


def failed_tests(checkout: Path) -> list[FailedTest]:
    """Run the contract tests in `checkout` and return each test that failed. `--frozen` keeps `uv`
    from rewriting the checkout's lock file. A run that wrote no report raises `UnfinishedRunError`.
    Every other run that pytest could not finish raises `YesMergeError` naming the command."""
    with tempfile.TemporaryDirectory(prefix=f"{TOOL_NAME}-contract-") as folder:
        report = Path(folder) / "contract.xml"
        command = ("uv", "run", "--frozen", "pytest", "-m", CONTRACT_MARK, "-p", "no:cacheprovider")
        output = run_allowing_exits(
            (*command, f"--junitxml={report}"), _RUN_TIMEOUT_SECONDS, checkout, _ANSWERING_EXITS
        )
        if not report.exists():
            raise UnfinishedRunError(f"`{' '.join(command)}` in {checkout} wrote no JUnit XML report", output)
        try:
            return _failures_of_report(report.read_text(encoding="utf-8"))
        except ElementTree.ParseError as error:
            raise YesMergeError(
                f"`{' '.join(command)}` in {checkout} wrote an unreadable JUnit XML report: {error}"
            ) from error


def _failures_of_report(report: str) -> list[FailedTest]:
    """Each test case of a JUnit XML report that holds a failure or an error."""
    failures: list[FailedTest] = []
    for case in ElementTree.fromstring(report).iter("testcase"):
        for result in case:
            if result.tag in _FAILED_RESULTS:
                classname, name = case.get("classname", ""), case.get("name", "")
                message = (result.get("message") or "").strip() or result.tag
                full_name = f"{classname}.{name}" if classname else name
                failures.append(FailedTest(name=full_name, message=message.splitlines()[0]))
    return failures
