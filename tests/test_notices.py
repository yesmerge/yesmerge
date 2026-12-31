"""The notices of the launch notes that the runner pass sends, from the launch notes to the banners,
the Slack lines, the notice clock and the notices log."""

import json
import shlex
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import SESSION_LINK, FakeDesktop, FakeNtfy, FakeSlack, NtfyPost, RegisteredCheckout
from runner_error_lines import runner_errors
from sample_rows import insert

from yesmerge import config
from yesmerge.cli.launch_notices import PassStart, notify_project_launches
from yesmerge.domain.display import local_time
from yesmerge.domain.launch_notes import ANY_OUTCOME, FINISHED_OUTCOMES, closed_after_note
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.notices import Notice, NoticeClass, NoticeLink
from yesmerge.models.work import Outcome, WorkItem
from yesmerge.notices import NTFY_LINE_CHARACTERS, notice_files, ntfy_topic_url, send_notice, webhook_url
from yesmerge.origins import desktop, ntfy, slack
from yesmerge.project import load_project_config
from yesmerge.project.templates import write_template_files
from yesmerge.store.connection import open_database
from yesmerge.store.launch_notes import put_launch_note
from yesmerge.store.notice_clocks import claim_notice_once, find_notice_clock
from yesmerge.store.projects import project_of_id
from yesmerge.store.rows import utc_text

SINCE = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
BEFORE = SINCE - timedelta(days=1)
AFTER = SINCE + timedelta(hours=2)
FAILED = "stage A failed: the worktree exists"
ATTENTION = '[attention]\nwebhook_env_file = ".env"\nwebhook_variables = ["SLACK_URL"]\n'
STALLED = Notice(item_key="supervisor:stalled PR:x", text="x stalled", notice_class=NoticeClass.WATCH)


@pytest.fixture(autouse=True)
def checkout(registered_checkout: RegisteredCheckout) -> Path:
    """The registered repository with the template files as the current folder."""
    write_template_files(registered_checkout.folder)
    return registered_checkout.folder


def put_note(branch: str, kind: LaunchNoteKind = "failed", reason: str = FAILED) -> LaunchNote:
    note = LaunchNote(project_id=1, branch=branch, kind=kind, reason=reason, since=SINCE)
    with open_database() as connection:
        return put_launch_note(connection, note)


def add_work_item(branch: str, started_at: datetime, closed_at: datetime | None) -> None:
    row = {"project_id": 1, "branch": branch, "started_at": utc_text(started_at)}
    if closed_at is not None:
        row |= {"closed_at": utc_text(closed_at), "outcome": "completed"}
    with open_database() as connection:
        insert(connection, "work_items", row)


def notified_at(branch: str) -> datetime | None:
    with open_database() as connection:
        item = find_notice_clock(connection, 1, f"launch:{branch}")
    return None if item is None else item.notified_at


def notify(capsys: pytest.CaptureFixture[str]) -> tuple[bool, str, str]:
    """Whether every send of `notify_project_launches` went out, and what it printed to each stream,
    for a pass that read no launch note at its start."""
    capsys.readouterr()
    since = PassStart(datetime.now(UTC), frozenset())
    with open_database() as connection:
        all_sent = notify_project_launches(connection, project_of_id(connection, 1), 1.0, since=since)
    printed = capsys.readouterr()
    return all_sent, printed.out.strip(), printed.err.strip()


def notice(branch: str, kind: str = "failed", reason: str = FAILED) -> str:
    return f"acme/widget: {branch} did not launch, {kind} since {local_time(SINCE)}: {reason}"


def failed_sends(temporary_state: Path) -> list[dict[str, str]]:
    """The lines of the notices log, without their times."""
    lines: list[dict[str, str]] = []
    for log in (temporary_state.parent / "logs").glob("notices-*.jsonl"):
        for text in log.read_text(encoding="utf-8").splitlines():
            line = json.loads(text)
            del line["at"]
            lines.append(line)
    return lines


def test_a_note_draws_one_banner_and_one_slack_line(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    put_note("plan/T7")
    before = datetime.now(UTC)
    assert notify(capsys) == (True, "launch:plan/T7: sent the banner and the Slack line", "")
    clock = notified_at("plan/T7")
    assert clock is not None
    assert before <= clock <= datetime.now(UTC)
    assert notify(capsys) == (True, "launch:plan/T7: its notice went out already", "")
    assert fake_desktop.banners == fake_slack.lines == [notice("plan/T7")]
    assert notified_at("plan/T7") == clock


@pytest.mark.parametrize("platform", ["linux", "wsl"])
def test_on_linux_a_note_draws_no_banner_and_keeps_its_claim(  # noqa: PLR0913 -- four fixtures and the value of a case, which a model of the case would only rename
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    fake_desktop: FakeDesktop,
    fake_slack: FakeSlack,
    platform: str,
) -> None:
    monkeypatch.setattr(desktop, "current_platform", lambda: platform)
    put_note("plan/T7")
    assert notify(capsys) == (True, "launch:plan/T7: sent the Slack line", "")
    assert notify(capsys) == (True, "launch:plan/T7: its notice went out already", "")
    assert fake_desktop.banners == []
    assert fake_slack.lines == [notice("plan/T7")]


def test_on_linux_a_note_without_a_channel_fails_and_takes_no_claim(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fake_desktop: FakeDesktop
) -> None:
    monkeypatch.setattr(desktop, "current_platform", lambda: "linux")
    put_note("plan/T7")
    with open_database() as connection:
        primary_checkout = project_of_id(connection, 1).primary_checkout
    assert notify(capsys) == (
        False,
        "",
        "launch:plan/T7: this platform shows no banner, and found no Slack webhook and no ntfy topic, so the notice"
        f" reaches no channel; `yesmerge doctor --project {shlex.quote(str(primary_checkout))}` shows each variable that it finds",
    )
    assert notified_at("plan/T7") is None
    assert fake_desktop.banners == []


def test_on_linux_a_note_without_a_channel_whose_notice_went_out_succeeds(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(desktop, "current_platform", lambda: "linux")
    put_note("plan/T7")
    with open_database() as connection:
        assert claim_notice_once(connection, 1, "launch:plan/T7", SINCE) is not None
    assert notify(capsys) == (True, "launch:plan/T7: its notice went out already", "")
    assert notified_at("plan/T7") == SINCE


def test_without_a_webhook_only_the_banner_goes_and_standard_error_says_so(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    put_note("plan/T7")
    with open_database() as connection:
        primary_checkout = project_of_id(connection, 1).primary_checkout
    assert notify(capsys) == (
        True,
        "launch:plan/T7: sent the banner",
        "launch:plan/T7: found no Slack webhook in SLACK_YESMERGE_WEBHOOK_URL, so the notice reaches no Slack"
        f" channel; `yesmerge doctor --project {shlex.quote(str(primary_checkout))}` shows each Slack variable that it finds",
    )
    assert fake_desktop.banners == [notice("plan/T7")]
    assert notify(capsys) == (True, "launch:plan/T7: its notice went out already", "")


def test_a_once_notice_goes_out_once_however_late_the_next_send(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    with open_database() as connection:
        project = project_of_id(connection, 1)
        assert send_notice(connection, project, STALLED, 5)
        assert send_notice(connection, project, STALLED, 5)
    assert capsys.readouterr().out.splitlines() == [
        "supervisor:stalled PR:x: sent the banner",
        "supervisor:stalled PR:x: its notice went out already",
    ]
    assert fake_desktop.banners == ["x stalled"]


def test_a_notice_reads_yesmerge_toml_once(checkout: Path, fake_desktop: FakeDesktop) -> None:
    (checkout / ".env").write_text("", encoding="utf-8")
    (checkout / "yesmerge.toml").write_text(f"{ATTENTION}unknown_key = 1\n", encoding="utf-8")
    with open_database() as connection:
        assert send_notice(connection, project_of_id(connection, 1), STALLED, 5)
    assert [error for _, error, _ in runner_errors() if "attention.unknown_key" in error] == [
        f"{checkout / 'yesmerge.toml'} sets attention.unknown_key, which this release of YesMerge does not define and"
        " ignores"
    ]


def test_a_once_notice_whose_slack_line_failed_goes_again(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    fake_slack.status = 500
    with open_database() as connection:
        project = project_of_id(connection, 1)
        assert not send_notice(connection, project, STALLED, 5)
        fake_slack.status = 200
        assert send_notice(connection, project, STALLED, 5)
        assert send_notice(connection, project, STALLED, 5)
    assert capsys.readouterr().out.splitlines() == [
        "supervisor:stalled PR:x: sent the banner",
        "supervisor:stalled PR:x: a send failed, so the next run tries again",
        "supervisor:stalled PR:x: sent the banner and the Slack line",
        "supervisor:stalled PR:x: its notice went out already",
    ]
    assert fake_desktop.banners == fake_slack.lines == ["x stalled", "x stalled"]


def machine_notices_file() -> Path:
    """The machine's notices file of the test, the default `[notices] environment_file`."""
    return config.MACHINE_CONFIG_PATH.parent / "notices.env"


MACHINE_TOPIC = "NTFY_TOPIC_URL=https://ntfy.example/machine\n"
PROJECT_CHANNEL = "SLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/project-channel\n"
MACHINE_CHANNEL = "SLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/machine-channel\n"


@pytest.mark.parametrize(
    ("environment", "project_dotenv", "attention", "machine_dotenv", "expected"),
    [
        (
            "https://hooks.example/environment",
            PROJECT_CHANNEL,
            ATTENTION,
            MACHINE_CHANNEL,
            "https://hooks.example/environment",
        ),
        (None, PROJECT_CHANNEL, ATTENTION, MACHINE_CHANNEL, "https://hooks.example/project-channel"),
        (None, "", ATTENTION, MACHINE_CHANNEL, "https://hooks.example/machine-channel"),
        (None, "", ATTENTION, "", "https://hooks.example/dotenv"),
        (None, PROJECT_CHANNEL, "", MACHINE_CHANNEL, "https://hooks.example/machine-channel"),
        (None, PROJECT_CHANNEL, "", "", None),
    ],
    ids=[
        "the-environment-wins",
        "the-project-channel",
        "the-machine-channel-before-the-project-default",
        "the-project-default",
        "no-attention-section",
        "nothing",
    ],
)
def test_the_webhook_comes_from_the_environment_then_the_project_then_the_machine(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment: str | None,
    project_dotenv: str,
    attention: str,
    machine_dotenv: str,
    expected: str | None,
) -> None:
    if environment is not None:
        monkeypatch.setenv(slack.WEBHOOK_URL_VARIABLE, environment)
    (checkout / ".env").write_text(f'SLACK_URL="https://hooks.example/dotenv"\n{project_dotenv}', encoding="utf-8")
    (checkout / "yesmerge.toml").write_text(attention, encoding="utf-8")
    machine_notices_file().write_text(machine_dotenv, encoding="utf-8")
    files = notice_files(checkout, load_project_config(checkout).attention)
    assert webhook_url(files, NoticeClass.WATCH) == expected


def test_each_class_posts_to_the_webhook_of_its_slack_channel_from_the_machine_file(  # noqa: PLR0913 -- the fixtures
    checkout: Path, monkeypatch: pytest.MonkeyPatch, fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    monkeypatch.delenv(slack.WEBHOOK_URL_VARIABLE)
    machine_notices_file().write_text(
        f"SLACK_YESMERGE_WEBHOOK_URL={fake_slack.url}/yesmerge\n"
        f"SLACK_YESMERGE_REPORTS_WEBHOOK_URL={fake_slack.url}/yesmerge-reports\n",
        encoding="utf-8",
    )
    with open_database() as connection:
        project = project_of_id(connection, 1)
        for notice_class in NoticeClass:
            notice = Notice(item_key=f"test:{notice_class}", text=str(notice_class), notice_class=notice_class)
            assert send_notice(connection, project, notice, 5)
    assert dict(zip(fake_slack.lines, fake_slack.paths, strict=True)) == {
        "Urgent": "/yesmerge",
        "Needs you": "/yesmerge",
        "Good news": "/yesmerge",
        "Watch": "/yesmerge",
        "Report": "/yesmerge-reports",
    }


def test_a_note_whose_work_item_closed_after_it_draws_no_notice(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    for branch in ("plan/T7", "plan/T8", "plan/T9"):
        put_note(branch)
    add_work_item("plan/T7", BEFORE, AFTER)
    add_work_item("plan/T8", BEFORE, None)
    add_work_item("plan/T9", BEFORE, BEFORE + timedelta(hours=1))
    assert notify(capsys)[1].splitlines() == [
        f"skipped the launch note of plan/T7: its work item closed at {local_time(AFTER)}",
        "launch:plan/T8: sent the banner",
        "launch:plan/T9: sent the banner",
    ]
    assert fake_desktop.banners == [notice("plan/T8"), notice("plan/T9")]
    assert notified_at("plan/T7") is None


def test_a_throttled_note_draws_no_notice(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    put_note("plan/T7", "throttled", "2.1 GB free, needs 3.0 GB")
    put_note("plan/T8")
    assert notify(capsys)[1].splitlines() == [
        "skipped the launch note of plan/T7: a throttle ends without the human",
        "launch:plan/T8: sent the banner and the Slack line",
    ]
    assert fake_desktop.banners == fake_slack.lines == [notice("plan/T8")]
    assert notified_at("plan/T7") is None


THROTTLED = "2.1 GB free, needs 3.0 GB"
#: The notes of `test_a_skip_prints_only_for_a_note_that_changed_or_whose_work_item_closed_in_the_pass`.
T7_THROTTLED = LaunchNote(project_id=1, branch="plan/T7", kind="throttled", reason=THROTTLED, since=SINCE)
T7_FAILED = T7_THROTTLED.model_copy(update={"kind": "failed", "reason": FAILED})
T8_FAILED = LaunchNote(project_id=1, branch="plan/T8", kind="failed", reason=FAILED, since=SINCE)


@pytest.mark.parametrize(
    ("started", "notes", "printed"),
    [
        (AFTER + timedelta(hours=1), (), ["plan/T7", "plan/T8"]),
        (AFTER + timedelta(hours=1), (T7_THROTTLED, T8_FAILED), []),
        (SINCE + timedelta(hours=1), (T7_THROTTLED, T8_FAILED), ["plan/T8"]),
        (AFTER + timedelta(hours=1), (T7_FAILED, T8_FAILED), ["plan/T7"]),
    ],
    ids=[
        "both-notes-new",
        "nothing-changed",
        "the-close-came-in-the-pass",
        "a-failed-note-became-throttled",
    ],
)
def test_a_skip_prints_only_for_a_note_that_changed_or_whose_work_item_closed_in_the_pass(  # noqa: PLR0913
    capsys: pytest.CaptureFixture[str], started: datetime, notes: tuple[LaunchNote, ...], printed: list[str]
) -> None:
    """plan/T7 carries a throttled note since `SINCE`, and the work item of plan/T8 closed at `AFTER`.
    The pass started at `started` and read `notes` then."""
    put_note("plan/T7", "throttled", THROTTLED)
    put_note("plan/T8")
    add_work_item("plan/T8", BEFORE, AFTER)
    skips = {
        "plan/T7": "skipped the launch note of plan/T7: a throttle ends without the human",
        "plan/T8": f"skipped the launch note of plan/T8: its work item closed at {local_time(AFTER)}",
    }
    since = PassStart(started, frozenset(notes))
    capsys.readouterr()
    with open_database() as connection:
        project = project_of_id(connection, 1)
        assert notify_project_launches(connection, project, 1.0, since=since)
    assert capsys.readouterr().out.splitlines() == [skips[branch] for branch in printed]


@pytest.mark.parametrize("slack_status", [None, 500], ids=["no-webhook", "slack-fails"])
def test_a_send_where_nothing_went_out_gives_the_claim_back(  # noqa: PLR0913 -- four fixtures and the value of a case, which a model of the case would only rename
    capsys: pytest.CaptureFixture[str],
    request: pytest.FixtureRequest,
    fake_desktop: FakeDesktop,
    temporary_state: Path,
    slack_status: int | None,
) -> None:
    if slack_status is not None:
        fake_slack: FakeSlack = request.getfixturevalue("fake_slack")
        fake_slack.status = slack_status
    put_note("plan/T7")
    fake_desktop.fails = True
    all_sent, out, err = notify(capsys)
    assert (all_sent, out) == (False, "launch:plan/T7: nothing went out, so the next run tries again")
    assert "launch:plan/T7: the banner failed: `osascript` exited 1: no notification center" in err
    assert notified_at("plan/T7") is None
    assert [line["channel"] for line in failed_sends(temporary_state)] == ["banner"] + ["Slack line"] * (
        slack_status is not None
    )
    fake_desktop.fails = False
    assert notify(capsys)[1].startswith("launch:plan/T7: sent the banner")
    assert fake_desktop.banners == [notice("plan/T7")]


@pytest.mark.parametrize(
    ("status", "reason", "level"),
    [(500, "Internal Server Error", "WARNING"), (404, "Not Found", "ERROR")],
    ids=["slack-fails", "webhook-refused"],
)
def test_a_failed_slack_line_after_a_banner_gives_the_claim_back(  # noqa: PLR0913 -- four fixtures and the three values of a case, which a model of the case would only rename
    capsys: pytest.CaptureFixture[str],
    fake_desktop: FakeDesktop,
    fake_slack: FakeSlack,
    temporary_state: Path,
    status: int,
    reason: str,
    level: str,
) -> None:
    put_note("plan/T7")
    fake_slack.status = status
    failure = f"the Slack webhook took no line: HTTP Error {status}: {reason}"
    assert notify(capsys) == (
        False,
        "launch:plan/T7: sent the banner\nlaunch:plan/T7: a send failed, so the next run tries again",
        f"launch:plan/T7: the Slack line failed: {failure}",
    )
    assert failed_sends(temporary_state) == [
        {
            "level": level,
            "repo": "acme/widget",
            "item_key": "launch:plan/T7",
            "channel": "Slack line",
            "error": failure,
        }
    ]
    assert notified_at("plan/T7") is None
    fake_slack.status = 200
    assert notify(capsys) == (True, "launch:plan/T7: sent the banner and the Slack line", "")
    assert notify(capsys) == (True, "launch:plan/T7: its notice went out already", "")
    assert len(fake_desktop.banners) == len(fake_slack.lines) == 2


@pytest.mark.parametrize(
    ("kind", "reason", "text"),
    [
        (
            "failed",
            "Traceback (most recent call last):\n  ...\nOSError: disk full",
            notice("plan/T7", "failed", "OSError: disk full"),
        ),
        (
            "capped",
            "resumed 2 times after a wedge",
            f"{notice('plan/T7', 'capped', 'resumed 2 times after a wedge')}. Only the human clears it: "
            "yesmerge note clear plan/T7 --reason <why>",
        ),
        ("failed", f"stage A failed in /{'a' * 250}", notice("plan/T7", "failed", f"stage A failed in /{'a' * 180}…")),
    ],
    ids=["last-line-of-a-failure", "capped", "long-token"],
)
def test_the_notice_names_what_failed(  # noqa: PLR0913
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, kind: LaunchNoteKind, reason: str, text: str
) -> None:
    put_note("plan/T7", kind, reason)
    notify(capsys)
    assert fake_desktop.banners == [text]


def _item(started_at: datetime, closed_at: datetime | None, closed_as: Outcome = "completed") -> WorkItem:
    outcome = None if closed_at is None else closed_as
    return WorkItem(
        id=1,
        project_id=1,
        branch="plan/T7",
        pr_number=None,
        started_at=started_at,
        closed_at=closed_at,
        outcome=outcome,
        usage=None,
    )


@pytest.mark.parametrize(
    ("items", "closed_at"),
    [
        ([], None),
        ([_item(BEFORE, None)], None),
        ([_item(BEFORE, BEFORE + timedelta(hours=1))], None),
        ([_item(BEFORE, AFTER)], AFTER),
        ([_item(BEFORE, BEFORE + timedelta(hours=1)), _item(SINCE, AFTER)], AFTER),
        ([_item(BEFORE, AFTER), _item(AFTER, None)], None),
    ],
    ids=["no-item", "open", "closed-before", "closed-after", "newest-closed-after", "closed-after-then-reopened"],
)
def test_a_note_stands_until_its_work_item_closes_after_it(items: list[WorkItem], closed_at: datetime | None) -> None:
    note = LaunchNote(project_id=1, branch="plan/T7", kind="failed", reason="x", since=SINCE)
    assert closed_after_note(note, items, ANY_OUTCOME) == closed_at


@pytest.mark.parametrize(("outcome", "closed_at"), [("resolved", AFTER), ("abandoned", None)])
def test_only_the_named_outcomes_end_a_note(outcome: Outcome, closed_at: datetime | None) -> None:
    note = LaunchNote(project_id=1, branch="plan/T7", kind="capped", reason="x", since=SINCE)
    assert closed_after_note(note, [_item(BEFORE, AFTER, outcome)], FINISHED_OUTCOMES) == closed_at


@pytest.mark.parametrize(
    ("notice_class", "priority"),
    [
        (NoticeClass.URGENT, "5"),
        (NoticeClass.NEEDS_YOU, "4"),
        (NoticeClass.GOOD_NEWS, "3"),
        (NoticeClass.WATCH, "2"),
        (NoticeClass.REPORT, "3"),
    ],
)
def test_a_notice_goes_to_ntfy_at_the_priority_of_its_class(  # noqa: PLR0913 -- the fixtures and the case
    capsys: pytest.CaptureFixture[str],
    fake_desktop: FakeDesktop,
    fake_ntfy: FakeNtfy,
    notice_class: NoticeClass,
    priority: str,
) -> None:
    with open_database() as connection:
        project = project_of_id(connection, 1)
        assert send_notice(connection, project, Notice(item_key="k", text="a line", notice_class=notice_class), 5)
    assert capsys.readouterr().out.splitlines() == ["k: sent the banner and the ntfy message"]
    assert fake_ntfy.posts == [NtfyPost(line="a line", title=f"{notice_class}: {project.repo}", priority=priority)]
    assert fake_desktop.banners == ["a line"]


ISSUE_LINK = NoticeLink(name="issue #7", url="https://github.com/acme/widget/issues/7")


@pytest.mark.parametrize(
    ("link", "session_link", "click"),
    [
        (ISSUE_LINK, None, ISSUE_LINK.url),
        (None, SESSION_LINK, SESSION_LINK.url),
        (ISSUE_LINK, SESSION_LINK, SESSION_LINK.url),
    ],
    ids=["link", "session-link", "both"],
)
def test_a_tap_on_the_ntfy_message_opens_the_session_else_the_link(  # noqa: PLR0913 -- the fixtures and the case
    fake_desktop: FakeDesktop,
    fake_slack: FakeSlack,
    fake_ntfy: FakeNtfy,
    link: NoticeLink | None,
    session_link: NoticeLink | None,
    click: str,
) -> None:
    with open_database() as connection:
        notice = Notice(
            item_key="k", text="a line", notice_class=NoticeClass.NEEDS_YOU, link=link, session_link=session_link
        )
        assert send_notice(connection, project_of_id(connection, 1), notice, 5)
    assert [post.click for post in fake_ntfy.posts] == [click]
    assert fake_slack.lines == fake_desktop.banners == ["a line"]


@pytest.mark.parametrize(
    ("first_line", "line"),
    [("word " * 100, "word " * 39 + "word…"), ("x" * 300, "x" * 199 + "…")],
    ids=["words", "one-long-word"],
)
def test_ntfy_gets_the_first_line_cut_and_slack_the_whole_text(  # noqa: PLR0913 -- the fixtures and the case
    fake_desktop: FakeDesktop, fake_slack: FakeSlack, fake_ntfy: FakeNtfy, first_line: str, line: str
) -> None:
    text = f"{first_line}\nthe second line"
    with open_database() as connection:
        notice = Notice(item_key="k", text=text, notice_class=NoticeClass.URGENT)
        assert send_notice(connection, project_of_id(connection, 1), notice, 5)
    assert [post.line for post in fake_ntfy.posts] == [line]
    assert len(line) == NTFY_LINE_CHARACTERS
    assert fake_slack.lines == fake_desktop.banners == [text]


@pytest.mark.parametrize(("status", "level"), [(503, "WARNING"), (404, "ERROR")], ids=["ntfy-fails", "refused"])
def test_a_failed_ntfy_message_gives_the_hour_back(  # noqa: PLR0913 -- the fixtures and the case
    capsys: pytest.CaptureFixture[str],
    fake_desktop: FakeDesktop,
    fake_ntfy: FakeNtfy,
    temporary_state: Path,
    status: int,
    level: str,
) -> None:
    fake_ntfy.status = status
    with open_database() as connection:
        project = project_of_id(connection, 1)
        assert not send_notice(connection, project, STALLED, 5)
        clock = find_notice_clock(connection, 1, STALLED.item_key)
    assert clock is not None
    assert clock.notified_at is None
    printed = capsys.readouterr()
    assert printed.out.splitlines() == [
        f"{STALLED.item_key}: sent the banner",
        f"{STALLED.item_key}: a send failed, so the next run tries again",
    ]
    assert "the ntfy topic took no line: HTTP Error" in printed.err
    assert "127.0.0.1" not in printed.err
    (failure,) = failed_sends(temporary_state)
    assert (failure["level"], failure["channel"]) == (level, "ntfy message")


@pytest.mark.parametrize(
    ("environment", "attention", "machine_dotenv", "expected"),
    [
        ("https://ntfy.example/environment", ATTENTION, "", "https://ntfy.example/environment"),
        (None, ATTENTION, MACHINE_TOPIC, "https://ntfy.example/dotenv"),
        (None, "", "", None),
        (None, f'{ATTENTION}ntfy_variables = ["NTFY_ALERT_TOPIC_URL"]\n', "", "https://ntfy.example/alert"),
        (None, "", MACHINE_TOPIC, "https://ntfy.example/machine"),
    ],
    ids=["the-environment-wins", "the-dotenv-file", "nothing", "a-named-variable", "the-machine-file"],
)
def test_the_ntfy_topic_comes_from_the_environment_then_the_project_then_the_machine(  # noqa: PLR0913 -- the fixtures and the case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    environment: str | None,
    attention: str,
    machine_dotenv: str,
    expected: str | None,
) -> None:
    if environment is not None:
        monkeypatch.setenv(ntfy.TOPIC_URL_VARIABLE, environment)
    (checkout / ".env").write_text(
        'SLACK_URL="https://hooks.example/dotenv"\nNTFY_TOPIC_URL=https://ntfy.example/dotenv\n'
        "NTFY_ALERT_TOPIC_URL=https://ntfy.example/alert\n",
        encoding="utf-8",
    )
    (checkout / "yesmerge.toml").write_text(attention, encoding="utf-8")
    machine_notices_file().write_text(machine_dotenv, encoding="utf-8")
    assert ntfy_topic_url(notice_files(checkout, load_project_config(checkout).attention)) == expected


@pytest.mark.parametrize(("kind", "priority"), [("capped", "4"), ("failed", "2")])
def test_a_capped_branch_needs_the_human_and_a_failed_launch_is_to_watch(  # noqa: PLR0913 -- the fixtures and the case
    capsys: pytest.CaptureFixture[str],
    fake_desktop: FakeDesktop,
    fake_ntfy: FakeNtfy,
    kind: LaunchNoteKind,
    priority: str,
) -> None:
    put_note("plan/T7", kind)
    assert notify(capsys)[0]
    assert [post.priority for post in fake_ntfy.posts] == [priority]
