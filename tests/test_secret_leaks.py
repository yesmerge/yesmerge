"""The leak check of `secret_leaks`: a fake secret value in a place that others read fails the test."""

import os
from collections.abc import Callable
from pathlib import Path
from textwrap import dedent

import pytest
from conftest import CALL_TIMEOUT
from secret_leaks import CHILD_OUTPUT, FAKE_SECRETS, PRINTED_OUTPUT, SecretWatch

from yesmerge.cli import doctor, worker_start
from yesmerge.config import files
from yesmerge.config.files import dotenv_values as read_dotenv
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.origins import desktop, github, ntfy, slack
from yesmerge.origins.command import CLAUDE_TOKEN_VARIABLE

#: The fake value of the Claude token, which every test's environment holds.
FAKE_TOKEN = FAKE_SECRETS[CLAUDE_TOKEN_VARIABLE]

#: The tests that the leak check runs on in a pytest of their own. Each `leaks_` test puts the fake
#: token in one place, and the last test names only the variable.
LEAKING_TESTS = dedent(
    f"""
    import logging
    import os
    import subprocess
    import sys

    from yesmerge.store.logs import log_folder


    def test_leaks_in_unread_output():
        print(os.environ["{CLAUDE_TOKEN_VARIABLE}"])


    def test_leaks_in_read_output(capsys):
        print(os.environ["{CLAUDE_TOKEN_VARIABLE}"])
        capsys.readouterr()


    def test_leaks_in_a_log_record():
        logging.getLogger("leak").warning(os.environ["{CLAUDE_TOKEN_VARIABLE}"])


    def test_leaks_in_a_log_file():
        log_folder().mkdir(parents=True)
        (log_folder() / "runner-errors-2026-12.jsonl").write_text(os.environ["{CLAUDE_TOKEN_VARIABLE}"])


    def test_leaks_in_the_output_of_a_child_process():
        subprocess.run(
            [sys.executable, "-c", "import os; print(os.environ['{CLAUDE_TOKEN_VARIABLE}'])"],
            capture_output=True,
            check=True,
        )


    def test_names_only_the_variable():
        print("the worker environment file holds {CLAUDE_TOKEN_VARIABLE}")
    """
)
#: The fixture of `conftest.py` that the watch needs, for the pytest of `LEAKING_TESTS`.
TEMPORARY_STATE = dedent(
    """
    import pytest


    @pytest.fixture
    def temporary_state(tmp_path, monkeypatch):
        path = tmp_path / "state" / "yesmerge.db"
        monkeypatch.setenv("YESMERGE_DB", str(path))
        return path
    """
)


def test_a_fake_secret_in_output_or_a_log_fails_the_test_and_a_named_variable_passes(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytester.makeconftest(TEMPORARY_STATE)
    pytester.makepyfile(test_leaks=LEAKING_TESTS)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    # The inner pytest shows no captured output, which holds the fake token and which `runpytest_subprocess`
    # prints into this test's own output.
    result = pytester.runpytest_subprocess("-p", "secret_leaks", "-p", "no:cacheprovider", "--show-capture=no")
    result.assert_outcomes(passed=6, errors=5)
    leak = f"the fake value of {CLAUDE_TOKEN_VARIABLE} appears in"
    result.stdout.fnmatch_lines_random(
        [
            f"*{leak} Captured stdout call*",
            f"*{leak} {PRINTED_OUTPUT}*",
            f"*{leak} Captured log call*",
            f"*{leak} the log file runner-errors-2026-12.jsonl*",
            f"*{leak} {CHILD_OUTPUT}*",
        ]
    )
    assert FAKE_TOKEN not in result.stdout.str()


@pytest.mark.parametrize(
    ("seen", "sections", "leaks"),
    [
        ([], [("Captured stdout call", "no secret here")], []),
        (
            [("a Slack post", f"token {FAKE_TOKEN}")],
            [],
            [f"the fake value of {CLAUDE_TOKEN_VARIABLE} appears in a Slack post"],
        ),
        (
            [("a Slack post", FAKE_TOKEN), ("a Slack post", FAKE_TOKEN)],
            [("Captured stderr call", FAKE_TOKEN)],
            [
                f"the fake value of {CLAUDE_TOKEN_VARIABLE} appears in Captured stderr call",
                f"the fake value of {CLAUDE_TOKEN_VARIABLE} appears in a Slack post",
            ],
        ),
    ],
    ids=["none", "one-place", "each-place-once"],
)
def test_the_watch_names_each_variable_and_place_of_a_fake_value_once(
    seen: list[tuple[str, str]], sections: list[tuple[str, str]], leaks: list[str]
) -> None:
    watch = SecretWatch(seen=seen)
    assert watch.leaks(sections) == leaks


def test_a_value_that_a_fixture_adds_is_watched_too() -> None:
    watch = SecretWatch()
    watch.add_secret("A_WEBHOOK", "http://127.0.0.1:1/secret-path")
    watch.saw("an ntfy post", "posted to http://127.0.0.1:1/secret-path")
    assert watch.leaks([]) == ["the fake value of A_WEBHOOK appears in an ntfy post"]


def _post_to_github() -> None:
    github.add_comment("acme/widget", 7, f"[Claude] the token is {FAKE_TOKEN}", CALL_TIMEOUT)


def _post_to_slack() -> None:
    url = slack.webhook_url()
    assert url is not None
    slack.post_line(url, Notice(item_key="k", text=FAKE_TOKEN, notice_class=NoticeClass.NEEDS_YOU), CALL_TIMEOUT)


def _post_to_ntfy() -> None:
    url = ntfy.topic_url()
    assert url is not None
    ntfy.publish(url, ntfy.NtfyMessage(title="a title", line=FAKE_TOKEN, priority=3), CALL_TIMEOUT)


def _show_a_banner() -> None:
    desktop.show_banner(FAKE_TOKEN, CALL_TIMEOUT)


@pytest.mark.parametrize(
    ("fake_fixture", "send", "place"),
    [
        ("fake_github", _post_to_github, "the GitHub call add_comment"),
        ("fake_slack", _post_to_slack, "a Slack post"),
        ("fake_ntfy", _post_to_ntfy, "an ntfy post"),
        ("fake_desktop", _show_a_banner, "a desktop banner"),
    ],
)
def test_each_fake_of_a_notice_service_and_of_github_shows_the_watch_what_it_took(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own; one parametrized tuple would hide the names of its values
    fake_fixture: str, send: Callable[[], None], place: str, request: pytest.FixtureRequest, secret_watch: SecretWatch
) -> None:
    request.getfixturevalue(fake_fixture)
    send()
    assert secret_watch.leaks([]) == [f"the fake value of {CLAUDE_TOKEN_VARIABLE} appears in {place}"]
    secret_watch.seen.clear()


@pytest.mark.parametrize(
    ("fake_fixture", "variable"),
    [("fake_slack", slack.WEBHOOK_URL_VARIABLE), ("fake_ntfy", ntfy.TOPIC_URL_VARIABLE)],
)
def test_the_fake_of_a_notice_service_has_the_watch_watch_its_url(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own; one parametrized tuple would hide the names of its values
    fake_fixture: str, variable: str, request: pytest.FixtureRequest, secret_watch: SecretWatch
) -> None:
    request.getfixturevalue(fake_fixture)
    assert secret_watch.secrets[os.environ[variable]] == variable


def test_every_test_runs_with_the_fake_value_of_each_known_secret_variable() -> None:
    assert {variable: os.environ.get(variable) for variable in FAKE_SECRETS} == FAKE_SECRETS


@pytest.mark.parametrize(
    ("value", "learned"), [("sk-ant-oat01-of-a-test-file", True), ("x", False)], ids=["value", "placeholder"]
)
def test_the_watch_learns_a_secret_value_that_yesmerge_reads_from_a_dotenv_file(  # noqa: PLR0913 -- pytest passes each fixture and each parametrized value as a parameter of its own; one parametrized tuple would hide the names of its values
    value: str, learned: bool, tmp_path: Path, secret_watch: SecretWatch
) -> None:
    env_file = tmp_path / "worker.env"
    env_file.write_text(f"{CLAUDE_TOKEN_VARIABLE}={value}\nOTHER=not-a-secret-value\n")
    assert files.first_dotenv_value(env_file, [CLAUDE_TOKEN_VARIABLE]) == value
    assert (secret_watch.secrets.get(value) == CLAUDE_TOKEN_VARIABLE) is learned
    assert "not-a-secret-value" not in secret_watch.secrets
    assert read_dotenv not in {vars(doctor)["dotenv_values"], vars(worker_start)["dotenv_values"]}
