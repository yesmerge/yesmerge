"""The two origins of a notice: the Slack webhook and the desktop banner."""

import base64
import errno
import os
import socket
import ssl
import time
from collections.abc import Sequence
from http.client import InvalidURL, RemoteDisconnected
from pathlib import Path
from urllib.error import URLError
from urllib.request import OpenerDirector

import pytest
from conftest import CALL_TIMEOUT, SESSION_LINK, FakeSlack
from platform_marks import only_on_posix
from programs import write_program

from yesmerge import config
from yesmerge.config.files import first_dotenv_value
from yesmerge.models import YesMergeError
from yesmerge.models.notices import Notice, NoticeClass, NoticeLink
from yesmerge.origins import command, desktop, slack, webhooks
from yesmerge.origins.webhooks import RetryLaterError


def line_notice(text: str, link: NoticeLink | None = None) -> Notice:
    return Notice(item_key="k", text=text, notice_class=NoticeClass.NEEDS_YOU, link=link)


def test_a_slack_line_posts_its_text_as_json(fake_slack: FakeSlack) -> None:
    url = slack.webhook_url()
    assert url is not None
    slack.post_line(url, line_notice('a "quoted" line\\ and a second'), CALL_TIMEOUT)
    assert fake_slack.lines == ['a "quoted" line\\ and a second']
    assert fake_slack.blocks == [None]


@pytest.mark.parametrize(("length", "shown"), [(40, 40), (3001, 3000)], ids=["short", "past-the-section-limit"])
def test_a_slack_line_with_a_link_gets_a_button_that_opens_the_link(
    fake_slack: FakeSlack, length: int, shown: int
) -> None:
    url = slack.webhook_url()
    assert url is not None
    text = "x" * length
    slack.post_line(
        url, line_notice(text, NoticeLink(name="PR #5", url="https://github.com/acme/widget/pull/5")), CALL_TIMEOUT
    )
    assert fake_slack.lines == [text]
    button = {
        "type": "button",
        "text": {"type": "plain_text", "text": "Open PR #5"},
        "url": "https://github.com/acme/widget/pull/5",
    }
    section = {"type": "section", "text": {"type": "plain_text", "text": "x" * shown}}
    assert fake_slack.blocks == [[section, {"type": "actions", "elements": [button]}]]


PR_LINK = NoticeLink(name="PR #5", url="https://github.com/acme/widget/pull/5")


@pytest.mark.parametrize(
    ("link", "session_link", "buttons"),
    [
        (PR_LINK, None, [PR_LINK]),
        (None, SESSION_LINK, [SESSION_LINK]),
        (PR_LINK, SESSION_LINK, [PR_LINK, SESSION_LINK]),
    ],
    ids=["link", "session-link", "both"],
)
def test_a_slack_line_gets_a_button_for_its_link_and_one_for_its_session_link(  # noqa: PLR0913 -- the fixture and the case
    fake_slack: FakeSlack, link: NoticeLink | None, session_link: NoticeLink | None, buttons: list[NoticeLink]
) -> None:
    url = slack.webhook_url()
    assert url is not None
    notice = Notice(
        item_key="k", text="a line", notice_class=NoticeClass.NEEDS_YOU, link=link, session_link=session_link
    )
    slack.post_line(url, notice, CALL_TIMEOUT)
    elements = [
        {"type": "button", "text": {"type": "plain_text", "text": f"Open {button.name}"}, "url": button.url}
        for button in buttons
    ]
    section = {"type": "section", "text": {"type": "plain_text", "text": "a line"}}
    assert fake_slack.blocks == [[section, {"type": "actions", "elements": elements}]]


@pytest.mark.parametrize(
    ("status", "reason", "retry_later"),
    [
        (302, "Found", False),
        (404, "Not Found", False),
        (429, "Too Many Requests", True),
        (503, "Service Unavailable", True),
    ],
    ids=["redirected", "refused", "rate-limited", "slack-fails"],
)
def test_a_failed_slack_line_names_the_status_and_not_the_url(  # noqa: PLR0913
    fake_slack: FakeSlack, status: int, reason: str, retry_later: bool
) -> None:
    url = slack.webhook_url()
    assert url is not None
    fake_slack.status = status
    fake_slack.location = url
    with pytest.raises(YesMergeError) as raised:
        slack.post_line(url, line_notice("a line"), CALL_TIMEOUT)
    assert str(raised.value) == f"the Slack webhook took no line: HTTP Error {status}: {reason}"
    assert isinstance(raised.value, RetryLaterError) is retry_later


def test_a_url_without_a_scheme_is_refused_without_naming_it() -> None:
    with pytest.raises(YesMergeError) as raised:
        slack.post_line("hooks.slack.com/services/T0/B0/SECRET", line_notice("a line"), CALL_TIMEOUT)
    assert str(raised.value) == "the Slack webhook holds no http or https URL"


def test_an_unreachable_webhook_off_slacks_host_raises_for_its_setting() -> None:
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    with pytest.raises(YesMergeError, match="the Slack webhook took no line") as raised:
        slack.post_line(f"http://127.0.0.1:{port}/services/test", line_notice("a line"), CALL_TIMEOUT)
    assert not isinstance(raised.value, RetryLaterError)


@pytest.mark.parametrize(
    ("url", "failure", "retry_later"),
    [
        ("https://hooks.slack.com/services/T0", URLError(socket.gaierror(8, "nodename nor servname")), True),
        ("https://hooks.slack.com/services/T0", URLError(ConnectionRefusedError(61, "refused")), True),
        ("https://hooks.slack.com/services/T0", TimeoutError("timed out"), True),
        ("https://hooks.slack.com/services/T0", RemoteDisconnected("closed"), True),
        ("https://hooks.slack.com/services/T0", URLError(OSError(errno.ENETUNREACH, "unreachable")), True),
        ("https://hooks.slack.com:443x/services/T0", InvalidURL("nonnumeric port: '443x'"), False),
        ("https://hooks.slak.com/services/T0", URLError(socket.gaierror(8, "nodename nor servname")), False),
        ("https://hooks.slack.com/services/T0", URLError(ssl.SSLCertVerificationError(1, "failed")), False),
        ("hook://hooks.slack.com/services/T0", URLError("unknown url type: hook"), False),
    ],
    ids=[
        "lookup",
        "refused",
        "timeout",
        "cut",
        "no-route",
        "bad-port",
        "mistyped-host",
        "certificate",
        "unknown-scheme",
    ],
)
def test_only_a_lost_connection_to_slacks_host_raises_retry_later(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, url: str, failure: Exception, retry_later: bool
) -> None:
    def fail(*_arguments: object, **_keywords: object) -> None:
        raise failure

    monkeypatch.setattr(OpenerDirector, "open", fail)
    with pytest.raises(YesMergeError, match="the Slack webhook took no line") as raised:
        slack.post_line(url, line_notice("a line"), CALL_TIMEOUT)
    assert isinstance(raised.value, RetryLaterError) is retry_later


def test_the_banner_passes_its_text_as_an_argument_and_waits_at_most_the_banner_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[tuple[Sequence[str], float]] = []

    def run_or_leave_running(command: Sequence[str], wait: float) -> None:
        commands.append((command, wait))

    monkeypatch.setattr(desktop, "current_platform", lambda: "macos")
    monkeypatch.setattr(desktop, "run_or_leave_running", run_or_leave_running)
    desktop.show_banner('" & do shell script "true', CALL_TIMEOUT)
    script = (
        "-e",
        "on run argv",
        "-e",
        'display notification (item 1 of argv) with title "Claude Code" sound name "Funk"',
        "-e",
        "end run",
    )
    command = ("osascript", *script, "--", '" & do shell script "true')
    assert commands == [(command, desktop.BANNER_TIMEOUT_SECONDS)]


def test_the_windows_banner_runs_a_toast_script_that_reads_its_text_from_base64(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[tuple[Sequence[str], float]] = []

    def run_or_leave_running(command: Sequence[str], wait: float) -> None:
        commands.append((command, wait))

    monkeypatch.setattr(desktop, "current_platform", lambda: "windows")
    monkeypatch.setattr(desktop, "run_or_leave_running", run_or_leave_running)
    text = "PR #1 waits for your yes'); Remove-Item C:\\ ; ('"
    desktop.show_banner(text, CALL_TIMEOUT)
    [(banner, wait)] = commands
    assert (banner[:4], wait) == (
        ("powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand"),
        desktop.BANNER_TIMEOUT_SECONDS,
    )
    script = base64.b64decode(banner[4]).decode("utf-16-le")
    assert text not in script
    assert f"FromBase64String('{base64.b64encode(text.encode()).decode()}')" in script.splitlines()[0]
    assert "CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}" in script


@pytest.mark.parametrize(("platform", "shown"), [("macos", True), ("windows", True), ("linux", False), ("wsl", False)])
def test_only_macos_and_windows_show_a_banner(monkeypatch: pytest.MonkeyPatch, platform: str, shown: bool) -> None:
    monkeypatch.setattr(desktop, "current_platform", lambda: platform)
    assert desktop.has_banner() is shown


def test_a_banner_on_linux_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desktop, "current_platform", lambda: "linux")
    with pytest.raises(ValueError, match="the platform linux shows no banner"):
        desktop.show_banner("PR #1 waits for your yes", CALL_TIMEOUT)


#: The file that a test of `reveal_path` shows, in the form of a path of this platform.
REVEALED = Path("/work/a b/yesmerge.toml")


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("macos", (("open", "-R", str(REVEALED)), None)),
        ("linux", (("xdg-open", str(REVEALED.parent)), None)),
        ("wsl", (("xdg-open", str(REVEALED.parent)), None)),
        ("windows", (("explorer", "/select,", str(REVEALED)), (0, 1))),
    ],
)
def test_reveal_runs_the_file_manager_of_the_platform(
    monkeypatch: pytest.MonkeyPatch, platform: str, expected: tuple[tuple[str, ...], tuple[int, ...] | None]
) -> None:
    commands: list[tuple[tuple[str, ...], tuple[int, ...] | None]] = []

    def run(command: tuple[str, ...], timeout: float) -> str:
        commands.append((command, None))
        return ""

    def run_allowing_exits(command: tuple[str, ...], timeout: float, folder: Path, allowed: tuple[int, ...]) -> str:  # noqa: PLR0913 -- the fake takes the parameters of `command.run_allowing_exits`
        commands.append((command, allowed))
        return ""

    monkeypatch.setattr(desktop, "current_platform", lambda: platform)
    monkeypatch.setattr(desktop, "run", run)
    monkeypatch.setattr(desktop, "run_allowing_exits", run_allowing_exits)
    desktop.reveal_path(REVEALED, CALL_TIMEOUT)
    assert commands == [expected]


@pytest.mark.parametrize(
    ("platform", "editor"),
    [("macos", config.VSCODE_CLI), ("linux", "code"), ("wsl", "code"), ("windows", "code.cmd")],
)
def test_the_default_editor_is_the_vs_code_command_of_the_platform(
    monkeypatch: pytest.MonkeyPatch, platform: str, editor: str
) -> None:
    monkeypatch.setattr(config, "current_platform", lambda: platform)
    assert config.EditorSettings().command == (editor,)


# osascript exists only on macOS. Its fake on Windows is a batch file, which `cmd` starts only without
# the quotes of the banner's script.
@only_on_posix
def test_a_banner_slower_than_the_banner_timeout_is_left_to_show_late(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shown = tmp_path / "shown"
    write_program(tmp_path, "osascript", f"import time\ntime.sleep(0.5)\nopen({str(shown)!r}, 'w').close()\n")
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(desktop, "current_platform", lambda: "macos")
    monkeypatch.setattr(desktop, "run_or_leave_running", command.run_or_leave_running)
    monkeypatch.setattr(desktop, "BANNER_TIMEOUT_SECONDS", 0.1)
    desktop.show_banner("PR #1 waits for your yes", CALL_TIMEOUT)
    assert not shown.exists()
    deadline = time.monotonic() + CALL_TIMEOUT
    while not shown.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert shown.exists()


DOTENV = """# the alerts
EMPTY_URL=
export QUOTED_URL="https://hooks.example/quoted"
PLAIN_URL=https://hooks.example/plain
INLINE_COMMENT_URL=https://hooks.example/inline # prod
#COMMENTED_URL=https://hooks.example/commented
"""


@pytest.mark.parametrize(
    ("variables", "expected"),
    [
        (["QUOTED_URL"], "https://hooks.example/quoted"),
        (["PLAIN_URL", "QUOTED_URL"], "https://hooks.example/plain"),
        (["EMPTY_URL", "MISSING_URL", "QUOTED_URL"], "https://hooks.example/quoted"),
        (["INLINE_COMMENT_URL"], "https://hooks.example/inline"),
        (["COMMENTED_URL"], None),
        ([], None),
    ],
    ids=[
        "quoted-after-export",
        "the-first-set-wins",
        "empty-and-missing-are-skipped",
        "an-inline-comment",
        "a-comment",
        "no-variable",
    ],
)
def test_the_dotenv_webhook_is_the_first_variable_the_file_sets(
    tmp_path: Path, variables: list[str], expected: str | None
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(DOTENV, encoding="utf-8")
    assert first_dotenv_value(env_file, variables) == expected


def test_a_missing_dotenv_file_gives_no_webhook(tmp_path: Path) -> None:
    assert first_dotenv_value(tmp_path / ".env", ["QUOTED_URL"]) is None


@pytest.mark.parametrize(
    ("url", "host", "is_address"),
    [
        ("https://ntfy.sh/topic", None, True),
        ("http://10.0.0.2:8080/topic", None, True),
        ("ntfy.sh/topic", None, False),
        ("https://", None, False),
        ("ftp://ntfy.sh/topic", None, False),
        ("https://ntfy.sh/secret topic", None, False),
        ("http://[::1/topic", None, False),
        ("https://ntfy.sh/topic\t", None, False),
        ("https://hooks.slack.com/services/T/B/x", "hooks.slack.com", True),
        ("https://ntfy.sh/topic", "hooks.slack.com", False),
    ],
)
def test_a_web_address_has_an_http_scheme_a_host_and_the_named_host(
    url: str, host: str | None, is_address: bool
) -> None:
    assert webhooks.is_web_address(url, host) is is_address
