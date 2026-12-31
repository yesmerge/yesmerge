"""`yesmerge attention`, from the command line to the rows of `notice_clocks`, the banners, the Slack
lines and the ntfy messages."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import FakeDesktop, FakeNtfy, FakeSlack, RegisteredCheckout
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.models.notice_clocks import NoticeClock, stop_item_key
from yesmerge.project.templates import write_template_files
from yesmerge.store.connection import open_database
from yesmerge.store.notice_clocks import find_notice_clock
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text

START = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
DECISION = "a decision waits for you"


@pytest.fixture(autouse=True)
def checkout(registered_checkout: RegisteredCheckout, tmp_path: Path) -> Path:
    """The registered repository with the template files as the current folder, project 1, beside
    project 2, which is not."""
    write_template_files(registered_checkout.folder)
    add_project(registered_checkout.connection, "acme/gadget", tmp_path / "gadget")
    return registered_checkout.folder


def add_lease(session_id: str, branch: str, hours: int, *, ended: bool = True, project_id: int = 1) -> None:  # noqa: PLR0913
    """A lease of the session on a new work item of the branch, started `hours` after `START`."""
    started_at = START + timedelta(hours=hours)
    with open_database() as connection:
        (item_id,) = connection.execute(
            "INSERT INTO work_items (project_id, branch, started_at) VALUES (?, ?, ?) RETURNING id",
            (project_id, branch, utc_text(started_at)),
        ).fetchone()
        lease: dict[str, object] = {
            "work_item_id": item_id,
            "session_id": session_id,
            "acquired_by": "human",
            "started_at": utc_text(started_at),
        }
        if ended:
            lease |= {"ended_at": utc_text(started_at + timedelta(minutes=30)), "end_reason": "gate-done"}
        insert(connection, "leases", lease)


def item(item_key: str, project_id: int = 1) -> NoticeClock | None:
    with open_database() as connection:
        return find_notice_clock(connection, project_id, item_key)


def run(capsys: pytest.CaptureFixture[str], *arguments: str, exit_code: int = 0) -> str:
    """What the command printed, after what earlier commands printed."""
    capsys.readouterr()
    assert main(["attention", *arguments]) == exit_code
    return capsys.readouterr().out.strip()


def test_a_notice_of_a_key_goes_once_with_its_text(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    text = "PR #641 waits for your yes"
    assert run(capsys, "notify", "pr:641", "--text", text) == "pr:641: sent the banner and the Slack line"
    assert run(capsys, "notify", "pr:641", "--text", text) == "pr:641: its notice went out already"
    assert fake_desktop.banners == fake_slack.lines == [f"acme/widget: {text}"]
    notified = item("pr:641")
    assert notified is not None
    assert notified.notified_at is not None


def test_a_report_without_a_webhook_exits_0_and_names_the_missing_slack_variable(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    capsys.readouterr()
    assert main(["attention", "notify", "health-report:2026-11-16", "--text", "the week"]) == 0
    printed = capsys.readouterr()
    assert printed.out.strip() == "health-report:2026-11-16: sent the banner"
    assert printed.err.strip().startswith(
        "health-report:2026-11-16: found no Slack webhook in SLACK_YESMERGE_REPORTS_WEBHOOK_URL, so the notice"
        " reaches no Slack channel"
    )
    assert fake_desktop.banners == ["acme/widget: the week"]


@pytest.mark.parametrize(
    ("leases", "item_key"),
    [
        ([("plan/T7", 0, False)], "decision:plan/T7"),
        ([("plan/T6", 0, True), ("plan/T7", 2, True)], "decision:plan/T7"),
        ([("plan/T7", 2, True), ("plan/T6", 0, True)], "decision:plan/T7"),
        ([], "session:s-1"),
    ],
    ids=["open-lease", "newest-ended-lease", "newest-by-start", "no-lease"],
)
def test_a_decision_notice_names_the_branch_of_the_sessions_newest_lease(  # noqa: PLR0913
    capsys: pytest.CaptureFixture[str],
    fake_desktop: FakeDesktop,
    leases: list[tuple[str, int, bool]],
    item_key: str,
) -> None:
    for branch, hours, ended in leases:
        add_lease("s-1", branch, hours, ended=ended)
    add_lease("s-2", "plan/T9", 5)
    stop_key = stop_item_key(item_key, DECISION)
    assert run(capsys, "notify", "--session", "s-1", "--text", DECISION) == f"{stop_key}: sent the banner"
    assert fake_desktop.banners == [f"acme/widget: {DECISION} ({item_key})"]
    assert item(stop_key) is not None


def test_a_lease_on_another_project_names_no_branch(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    add_lease("s-1", "plan/T7", 0, project_id=2)
    stop_key = stop_item_key("session:s-1", DECISION)
    assert run(capsys, "notify", "--session", "s-1", "--text", DECISION) == f"{stop_key}: sent the banner"


def test_a_decision_of_a_new_text_is_a_new_stop_and_the_same_text_goes_once(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    add_lease("s-1", "plan/T7", 0)
    later = "a second decision waits for you"
    for text in (DECISION, DECISION, later):
        run(capsys, "notify", "--session", "s-1", "--text", text)
    assert fake_desktop.banners == [
        f"acme/widget: {DECISION} (decision:plan/T7)",
        f"acme/widget: {later} (decision:plan/T7)",
    ]


@pytest.mark.parametrize(
    "arguments",
    [["notify", "--text", DECISION], ["notify", "pr:641", "--session", "s-1", "--text", DECISION]],
    ids=["neither-key-nor-session", "key-and-session"],
)
def test_the_command_line_refuses_an_item_it_cannot_name(
    capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    with pytest.raises(SystemExit) as refusal:
        main(["attention", *arguments])
    assert refusal.value.code == 2


@pytest.mark.parametrize(
    ("item", "priority"),
    [(["health-report:2026-11-16"], "3"), (["--session", "s-1"], "4")],
    ids=["a-key-is-a-report", "a-decision-needs-you"],
)
def test_a_notice_of_a_key_is_a_report_and_a_decision_needs_the_human(  # noqa: PLR0913 -- the fixtures and the case
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, fake_ntfy: FakeNtfy, item: list[str], priority: str
) -> None:
    run(capsys, "notify", *item, "--text", "a line")
    assert [post.priority for post in fake_ntfy.posts] == [priority]


@pytest.mark.parametrize(
    ("item", "class_name", "priority"),
    [
        (["test:urgent"], "urgent", "5"),
        (["test:needs-you"], "needs-you", "4"),
        (["test:good-news"], "good-news", "3"),
        (["test:watch"], "watch", "2"),
        (["--session", "s-1"], "report", "3"),
    ],
    ids=["urgent", "needs-you", "good-news", "watch", "a-decision-as-a-report"],
)
def test_a_given_class_sets_the_priority_of_the_notice(  # noqa: PLR0913 -- the fixtures and the case
    capsys: pytest.CaptureFixture[str],
    fake_desktop: FakeDesktop,
    fake_ntfy: FakeNtfy,
    item: list[str],
    class_name: str,
    priority: str,
) -> None:
    run(capsys, "notify", *item, "--text", "a test of the sound", "--class", class_name)
    assert [post.priority for post in fake_ntfy.posts] == [priority]


def test_the_command_line_refuses_a_class_it_does_not_know(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as refusal:
        main(["attention", "notify", "test:loud", "--text", "a line", "--class", "loud"])
    assert refusal.value.code == 2
    assert "no class is named loud" in capsys.readouterr().err


def test_a_link_gives_the_notice_of_a_key_the_button_of_the_report(
    capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop, fake_slack: FakeSlack
) -> None:
    """The brief of the weekly report reads the printed line that names the Slack line."""
    page = "http://127.0.0.1:8010/health-reports/acme/widget/2026-12-06.md"
    printed = run(capsys, "notify", "health-report:2026-11-29", "--text", "a summary", "--link", page)
    assert printed == "health-report:2026-11-29: sent the banner and the Slack line"
    button = {"type": "button", "text": {"type": "plain_text", "text": "Open the report"}, "url": page}
    section = {"type": "section", "text": {"type": "plain_text", "text": "acme/widget: a summary"}}
    assert fake_slack.blocks == [[section, {"type": "actions", "elements": [button]}]]


def test_a_notice_of_a_session_takes_no_link(capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop) -> None:
    arguments = ["notify", "--session", "s-1", "--text", DECISION, "--link", "http://127.0.0.1:8010/"]
    assert main(["attention", *arguments]) == 1
    assert "a notice of --session takes no --link" in capsys.readouterr().err
    assert fake_desktop.banners == []
