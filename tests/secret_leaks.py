"""The leak check of the known secrets. Every test runs with a fake value in each known secret
variable, and the check fails the test when a fake value appears in a place that others read: the
printed output, a log line, a notice or a GitHub post. A secret's value may still reach the service
that owns it, such as the webhook URL that a Slack post goes to. A reviewer of one diff misses a leak
that a later edit brings, so the check runs on every test.

The check reads these places:

- the printed output: what the test printed and did not read, each read of `capsys` or `capfd`,
  and the output that a child process of `subprocess.run` gave back
- the log lines: Python's log records, and the files of YesMerge's logs
- the notices: the posts of `fake_slack` and `fake_ntfy`, and the banners of `fake_desktop`
- the GitHub posts: the arguments of each call to `fake_github`

`conftest.py` loads this module as a plugin."""

import os
import subprocess
import sys
from collections.abc import Callable, Generator, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import pytest
from _pytest.capture import CaptureResult

from yesmerge.config import files
from yesmerge.config.files import dotenv_values as read_dotenv
from yesmerge.models.notices import NTFY_TOPIC_VARIABLE, REPORTS_CHANNEL_VARIABLE, YESMERGE_CHANNEL_VARIABLE
from yesmerge.origins.command import CLAUDE_TOKEN_VARIABLE
from yesmerge.store.connection import DATABASE_PATH_VARIABLE, chosen_database_path
from yesmerge.store.logs import log_folder

#: The fake value of each known secret variable that every test sets in its environment for its
#: whole run. Each value is a text that no other code writes. YesMerge reads the Slack and the ntfy
#: variables of this table only from dotenv files, so their values here change no test's behavior.
#: These values catch code that passes on the whole environment, such as the environment of a child
#: process. The watch learns the values that YesMerge reads from a dotenv file, as
#: `learning_dotenv_reader` says. The fixtures `fake_slack` and `fake_ntfy` give
#: `YESMERGE_SLACK_WEBHOOK_URL` and `YESMERGE_NTFY_TOPIC_URL` their fake values, because a set value
#: makes YesMerge post.
FAKE_SECRETS: dict[str, str] = {
    CLAUDE_TOKEN_VARIABLE: "sk-ant-oat01-fake-token-of-the-leak-check",
    YESMERGE_CHANNEL_VARIABLE: "https://hooks.slack.com/services/TFAKE/BFAKE/fake-main-channel-of-the-leak-check",
    REPORTS_CHANNEL_VARIABLE: "https://hooks.slack.com/services/TFAKE/BFAKE/fake-reports-channel-of-the-leak-check",
    NTFY_TOPIC_VARIABLE: "https://ntfy.sh/fake-topic-of-the-leak-check",
}
#: The place of the output that the test read through `capsys` or `capfd`.
PRINTED_OUTPUT = "the printed output"
#: The place of the output that a child process gave back to the test.
CHILD_OUTPUT = "the output of a child process"
#: The fewest characters of a value that the watch learns from a dotenv file. A test's placeholder,
#: such as `x`, is shorter, and would match texts that leak nothing.
SHORTEST_LEARNED_VALUE = 8


@dataclass
class SecretWatch:
    """The secret values of one test, each with its variable, and each text that the test sent to a
    place that others read, with the name of the place."""

    secrets: dict[str, str] = field(
        default_factory=lambda: {value: variable for variable, value in FAKE_SECRETS.items()}
    )
    seen: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def add_secret(self, variable: str, value: str) -> None:
        """Watch `value` too, a fake value that a fixture or a test file gave `variable`."""
        self.secrets[value] = variable

    def saw(self, place: str, text: str) -> None:
        self.seen.append((place, text))

    def leaks(self, sections: Iterable[tuple[str, str]]) -> list[str]:
        """One line for each secret variable and each place whose text holds a value of the variable.
        The lines cover the seen texts and the report sections of pytest, such as `Captured stdout
        call`. An empty list when no text holds a secret value."""
        texts = [*self.seen, *sections]
        found = {
            f"the fake value of {variable} appears in {place}"
            for place, text in texts
            for value, variable in self.secrets.items()
            if value in text
        }
        return sorted(found)


@pytest.fixture(autouse=True)
def secret_watch(temporary_state: Path) -> Generator[SecretWatch]:
    """Set each variable of `FAKE_SECRETS` to its fake value, and record each read of the printed
    output. At the end, record the text of each readable file in the log folder of the test's
    database, which `temporary_state` of `conftest.py` sets, and in the log folder of the database
    that `YESMERGE_DB` names at the end. The fixture takes the first folder's path at the start,
    because a test may undo its `monkeypatch` early. The fixture sets the variables and wraps the
    reads with a `MonkeyPatch` of its own, which such an undo leaves in place. A test that sets a
    variable through its own `monkeypatch` gets the fake value back at that patch's teardown, and
    the next test sets the variable again. Returns the watch, to which the
    fakes of the notice services and of GitHub add what they took."""
    watch = SecretWatch()
    logs = log_folder()
    read_output: Callable[[pytest.CaptureFixture[str]], CaptureResult[str]] = pytest.CaptureFixture[str].readouterr

    def recorded_read(capture: pytest.CaptureFixture[str]) -> CaptureResult[str]:
        result = read_output(capture)
        watch.saw(PRINTED_OUTPUT, f"{_text(result.out)}{_text(result.err)}")
        return result

    with pytest.MonkeyPatch.context() as own_patches:
        for variable, value in FAKE_SECRETS.items():
            own_patches.setenv(variable, value)
        own_patches.setattr(pytest.CaptureFixture, "readouterr", recorded_read)
        own_patches.setattr(subprocess, "run", recorded_child_run(watch))
        reader = learning_dotenv_reader(watch)
        # `yesmerge.config.files` first, so that a module which imports the reader later gets the wrapper.
        own_patches.setattr(files, "dotenv_values", reader)
        for module in list(sys.modules.values()):
            if module.__name__.startswith("yesmerge.") and getattr(module, "dotenv_values", None) is read_dotenv:
                own_patches.setattr(module, "dotenv_values", reader)
        yield watch
    # A test that moves its database to another folder writes its logs beside the new database.
    # The path skips the guard of `database_path`, because a test of that guard names the default database.
    folders = {logs, chosen_database_path().parent / logs.name} if os.environ.get(DATABASE_PATH_VARIABLE) else {logs}
    for path in sorted(path for folder in folders for path in folder.rglob("*")):
        # A test of an unreadable file takes the file's read permission away.
        if path.is_file() and os.access(path, os.R_OK):
            watch.saw(f"the log file {path.name}", path.read_text(errors="replace"))


def learning_dotenv_reader(watch: SecretWatch) -> Callable[[Path], dict[str, str]]:
    """`dotenv_values` of `yesmerge.config.files`, which also has the watch watch the value of each
    variable of `FAKE_SECRETS` that the file sets. A test writes such a value into a file, such as a
    token into the worker environment file, and YesMerge reads the value there."""

    def read(path: Path) -> dict[str, str]:
        values = read_dotenv(path)
        for variable in FAKE_SECRETS:
            value = values.get(variable, "")
            if len(value) >= SHORTEST_LEARNED_VALUE:
                watch.add_secret(variable, value)
        return values

    return read


def recorded_child_run(watch: SecretWatch) -> Callable[..., subprocess.CompletedProcess[str | bytes | None]]:
    """`subprocess.run`, which also shows the watch the output that the child gave back. A hook of
    YesMerge that a test runs as a child prints to Claude Code in production."""
    # The cast drops the overloads of `subprocess.run`, which the wrapper passes on unread.
    run_child = cast(Callable[..., subprocess.CompletedProcess[str | bytes | None]], subprocess.run)

    def run(*arguments: object, **options: object) -> subprocess.CompletedProcess[str | bytes | None]:
        completed = run_child(*arguments, **options)
        for output in (completed.stdout, completed.stderr):
            if output is not None:
                watch.saw(CHILD_OUTPUT, _text(output))
        return completed

    return run


def _text(output: str | bytes) -> str:
    """The text of a read of `capsys` or of `capsysbinary`."""
    return output.decode(errors="replace") if isinstance(output, bytes) else output


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Fail the teardown of a test whose watch found a fake value. At the teardown, the report's
    sections hold every unread output and log record of the test's setup, call and teardown."""
    report = yield
    # A test keeps its fixture values until its teardown is reported.
    watch = item.funcargs.get("secret_watch") if isinstance(item, pytest.Function) else None
    if report.when == "teardown" and isinstance(watch, SecretWatch):
        leaks = watch.leaks(report.sections)
        if leaks:
            report.outcome = "failed"
            report.longrepr = "a known secret leaked:\n" + "\n".join(leaks)
    return report
