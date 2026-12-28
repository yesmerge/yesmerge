"""The health step of the runner pass: the signature
of a message and of a record, the title and the body of an issue, the routing of a record to the
signature row of its issue, and passes of the step over a project with one `jsonl` source in a
temporary folder. Fakes stand in for GitHub, the Slack webhook and
the desktop banner."""

import json
import shlex
import sqlite3
import sys
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import pytest
from conftest import CALL_TIMEOUT, COMMENT_URL, FakeDesktop, FakeGithub, FakeSlack, MakeRepository, git
from sample_rows import VALID_ROWS, insert

from yesmerge import config, notices
from yesmerge.cli import backlog, health_monitor
from yesmerge.cli.gate import GateRun
from yesmerge.cli.health_monitor import (
    HEALTH_LOG,
    PREVIOUS_READ_CURSOR,
    REPEATED_PROBLEMS_CURSOR,
    REPORT_CURSOR,
    monitor,
)
from yesmerge.config import private_text
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL, URGENT_LABEL, ItemText, item_body, parse_body
from yesmerge.domain.direction import DIRECTION_LABEL
from yesmerge.domain.escapes import ESCAPE_LABEL
from yesmerge.domain.health import (
    LOG_ERROR_LABEL,
    Evidence,
    MovedIssue,
    PassSignature,
    TasksClosing,
    UrgentLine,
    closing_of_public_tasks,
    issue_title,
    issue_why,
    pass_title,
    pass_why,
    public_task_numbers,
    report_week,
    signature,
    signature_hash,
    signature_text,
    urgent_notice_text,
)
from yesmerge.models import Project, YesMergeError
from yesmerge.models.escapes import EscapeLine, NewEscape
from yesmerge.models.github import Comment, Issue, IssueReference, NewIssue
from yesmerge.models.health import LevelClass, Record, Sample, SignatureState, SignedRecord, SourceCursor
from yesmerge.origins import github
from yesmerge.project import HealthSection, ProjectConfig
from yesmerge.store.connection import open_database
from yesmerge.store.escapes import add_escape
from yesmerge.store.health import (
    CLOSE_GRACE,
    DROP_TERM,
    SAMPLES_KEPT,
    add_record,
    close_row,
    mark_issued,
    open_row,
    put_cursor,
    signature_rows,
    source_cursor,
)
from yesmerge.store.logs import log_folder
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text
from yesmerge.store.transaction import write_transaction

NOW = datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
JERUSALEM = ZoneInfo("Asia/Jerusalem")
BOOM = "the export of order 41 failed"
DOWN = "the database is down"
#: The command of a log source that prints `no logs` on its standard error and exits 1. The source
#: splits its command as a shell does, which reads a backslash as an escape, so the path of Python takes
#: forward slashes.
FAILING_COMMAND = (Path(sys.executable).as_posix(), "-c", "import sys; sys.exit('no logs')")
SLOW = "the export is slow"


KEYCHAIN = "the Keychain sign-in failed with token_expired, so the usage comes from the headers of a model call"


def hash_of(message: str) -> str:
    return signature_hash(f"api: {message}".replace("41", "<n>"))


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        (KEYCHAIN, KEYCHAIN),
        ("KeyError: 'rate_limits'", "KeyError: 'rate_limits'"),
        (
            "could not stop session 5a82989c in /Users/x/dev/wt-12: exit 3",
            "could not stop session <id> in <path> exit <n>",
        ),
        ("yesmerge: msoikis/devcycle: HTTP 502 after 30 s", "yesmerge: msoikis/devcycle: HTTP <n> after <n> s"),
        (
            "`git -C ~/dev/wt fetch` exited 1:\n  see https://x.io/a",
            "`git -C <path> fetch` exited <n>: see <url>",
        ),
        (
            'ERR Request failed error="timeout" connIndex=0 dest=https://shop.example.com/orders/caf%C3%A9-2.html type=http',
            'ERR Request failed error="timeout" connIndex=<n> dest=<url> type=http',
        ),
        ("cannot open postgres://db:5432/x?id=3, retrying", "cannot open <url> retrying"),
        ("commit deadbeef and word abcdefab and 1234567", "commit deadbeef and word abcdefab and <n>"),
    ],
    ids=[
        "unchanged",
        "exception-line",
        "session-and-path",
        "repository-name",
        "home-path-and-url",
        "url-after-equals",
        "url-of-another-scheme",
        "no-id",
    ],
)
def test_the_signature_replaces_urls_paths_ids_and_numbers(message: str, expected: str) -> None:
    assert signature(message) == expected


def test_a_long_signature_gives_a_title_cut_at_100_characters() -> None:
    title = issue_title(KEYCHAIN)
    assert (
        title == "Health review: the Keychain sign-in failed with token_expired, so the usage comes from the headers…"
    )
    assert issue_title("x" * 200) == f"Health review: {'x' * 84}…"
    assert issue_title("KeyError: 'rate_limits'") == "Health review: KeyError: 'rate_limits'"


CLOUDFLARED = 'cloudflared: <n>-<n>-<n>T<n>:<n>:<n>Z ERR error="stream <n> canceled"'


@pytest.mark.parametrize(
    ("signature_text", "expected"),
    [
        (CLOUDFLARED, 'Health review: cloudflared: ERR error="stream <n> canceled"'),
        ("at <n>-<n>-<n> <n>:<n>:<n>,<n> the job failed", "Health review: at the job failed"),
        ("sent <n>-<n>-<n>T<n>:<n>:<n>.<n>+<n>:<n>", "Health review: sent"),
        ("<n>-<n>-<n>T<n>:<n>Z", "Health review: <n>-<n>-<n>T<n>:<n>Z"),
        ("version <n>-<n>-<n>T<n>:<n>:<n>Zbeta", "Health review: version <n>-<n>-<n>T<n>:<n>:<n>Zbeta"),
    ],
    ids=["iso-time", "logging-time", "time-zone-offset", "time-alone", "time-inside-a-word"],
)
def test_a_title_leaves_out_the_time_of_its_signature(signature_text: str, expected: str) -> None:
    assert issue_title(signature_text) == expected


def test_the_title_of_a_pass_of_many_signatures_leaves_out_the_time_of_the_first() -> None:
    assert (
        pass_title([CLOUDFLARED, BOOM])
        == 'Health review: 2 signatures, first cloudflared: ERR error="stream <n> canceled"'
    )


def _long_samples(file: str | None) -> tuple[Sample, ...]:
    """Four samples of a long raw text, a minute apart, the newest first."""
    return tuple(
        Sample(at=NOW - timedelta(minutes=minute), level="ERROR", service=None, text="x" * 40_000, file=file)
        for minute in range(4)
    )


def test_a_long_error_gives_a_body_within_the_limit_of_github() -> None:
    body = issue_why(
        "x" * 40_000, Evidence(count=3, first_at=NOW, last_at=NOW, samples=_long_samples(None), source="api")
    )
    assert len(body) < 65_536
    assert "x…`" in body


@pytest.mark.parametrize(
    ("file", "place"),
    [("runner-errors-2026-10.jsonl", "`runner-errors-2026-10.jsonl`"), (None, "the source api")],
    ids=["a-file", "no-file"],
)
def test_an_issue_names_the_time_and_the_log_file_of_each_line_and_leaves_out_its_raw_text(
    file: str | None, place: str
) -> None:
    body = issue_why(
        "api: boom", Evidence(count=4, first_at=NOW, last_at=NOW, samples=_long_samples(file), source="api")
    )
    assert "x" * 100 not in body
    assert "```" not in body
    assert body.endswith(
        f"The newest lines of the signature:\n\n- 2026-10-01 09:00:00 UTC, {place}\n"
        f"- 2026-10-01 08:59:00 UTC, {place}\n- 2026-10-01 08:58:00 UTC, {place}"
    )


@pytest.mark.parametrize(("count", "sections"), [(2, 2), (15, 15), (400, 0)])
def test_an_issue_of_many_long_signatures_names_each_one_within_the_limit_of_github(count: int, sections: int) -> None:
    evidence = Evidence(count=3, first_at=NOW, last_at=NOW, samples=_long_samples("api-2026-10.jsonl"), source="api")
    texts = [f"{number} {'x' * 40_000}" for number in range(count)]
    body = pass_why([PassSignature(signature_text=text, evidence=evidence, earlier=None) for text in texts], None)
    assert len(body) < 65_536
    assert body.count("### Signature ") == sections
    assert body.count("```") % 2 == 0
    assert all(signature_hash(text) in body for text in texts)


MOVED = MovedIssue(issue_repo="acme/reports", repo="acme/widget", checkout=Path("/work/my widget"))


@pytest.mark.parametrize("count", [1, 2])
def test_a_moved_issue_asks_for_public_tasks_from_the_public_checkout_in_place_of_a_pr(count: int) -> None:
    evidence = Evidence(count=1, first_at=NOW, last_at=NOW, samples=(), source="api")
    signatures = [
        PassSignature(signature_text=f"api: {number}", evidence=evidence, earlier=None) for number in range(count)
    ]
    body = pass_why(signatures, MOVED)
    assert "in one PR" not in body
    assert "open no PR" in body
    assert f"`cd '{MOVED.checkout}' && yesmerge backlog file --label escape`" in body
    assert "one line `Public task: acme/widget#<m>` per filed issue" in body
    assert "`gh issue edit <this issue's number> --repo acme/reports --remove-label backlog`" in body
    assert "Run each read and each search of the code in that checkout." in body
    assert "in your own worktree, whose repository is acme/reports" in body


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        ("[Claude] Public task: acme/widget#12", [12]),
        ("Public task: acme/widget#12\nPublic task: Acme/Widget#3\nPublic task: acme/widget#12", [12, 3]),
        ("Public task: acme/other#12\nthe task acme/widget#4", []),
    ],
    ids=["one", "repeated-and-case", "other-repository"],
)
def test_the_lines_of_a_moved_review_name_its_public_tasks(text: str, numbers: list[int]) -> None:
    assert public_task_numbers(text, "acme/widget") == numbers


def public_task(number: int, closing: Literal["closed as completed", "closed as not planned"] | None) -> Issue:
    """Task `number` of the public repository, closed `number` minutes after `NOW` when `closing` says so."""
    return Issue(
        title=f"Task {number}",
        body="",
        created_at=NOW,
        labels=(),
        state="open" if closing is None else "closed",
        pull_request=False,
        closing=closing,
        closed_at=None if closing is None else NOW + number * MINUTE,
        author="acme",
        author_role="OWNER",
    )


@pytest.mark.parametrize(
    ("tasks", "expected"),
    [
        ([], None),
        ([public_task(1, "closed as completed"), public_task(2, None)], None),
        (
            [public_task(2, "closed as completed"), public_task(1, "closed as completed")],
            TasksClosing(closing="closed as completed", closed_at=NOW + 2 * MINUTE),
        ),
        (
            [public_task(1, "closed as completed"), public_task(2, "closed as not planned")],
            TasksClosing(closing="closed as not planned", closed_at=NOW + 2 * MINUTE),
        ),
        (
            [public_task(1, "closed as completed"), None],
            TasksClosing(closing="closed as not planned", closed_at=None),
        ),
    ],
    ids=["no-task", "one-open", "completed", "one-not-planned", "one-deleted"],
)
def test_a_moved_review_closes_once_every_public_task_closed(
    tasks: list[Issue | None], expected: TasksClosing | None
) -> None:
    assert closing_of_public_tasks(tasks) == expected


def test_the_title_of_a_pass_names_the_count_and_the_first_signature() -> None:
    assert pass_title(["api: the database is down"]) == "Health review: api: the database is down"
    assert pass_title(["api: the database is down", "api: the export is slow"]) == (
        "Health review: 2 signatures, first api: the database is down"
    )
    assert len(pass_title([KEYCHAIN, KEYCHAIN])) == 100


@pytest.mark.parametrize(
    ("service", "pattern", "expected"),
    [
        ("api", None, "api: the export of order <n> failed"),
        (None, None, "the export of order <n> failed"),
        ("api", r"^(the export) of", "api: the export"),
        ("api", r"^(nothing) matches", "api: the export of order <n> failed"),
    ],
    ids=["service", "no-service", "pattern", "pattern-without-a-match"],
)
def test_the_signature_of_a_record_carries_its_service_and_the_pattern_s_group(
    service: str | None, pattern: str | None, expected: str
) -> None:
    record = Record(source="app", at=NOW, level="ERROR", message=BOOM, service=service, text=BOOM)
    assert signature_text(record, pattern) == expected


@pytest.mark.parametrize(
    ("service", "message", "first_line"),
    [("api", DOWN, f"🔴 api: {DOWN}"), (None, "the database\n  is down", "🔴 the database is down")],
    ids=["service", "no-service-and-two-lines"],
)
def test_the_first_line_of_an_urgent_notice_names_the_cause(service: str | None, message: str, first_line: str) -> None:
    record = Record(source="app", at=NOW, level="CRITICAL", message=message, service=service, text=message)
    line = UrgentLine(
        repo="acme/widget",
        record=record,
        local_time="10:00",
        count=1,
        new=True,
        state="issued",
        issue=IssueReference(repo="acme/widget", number=1),
    )
    assert urgent_notice_text(line).splitlines()[:2] == [first_line, "acme/widget, CRITICAL at 10:00"]


def signed(text: str, at: datetime, level_class: LevelClass = "issue") -> SignedRecord:
    sample = Sample(at=at, level="ERROR", service=None, text=text)
    return SignedRecord(
        project_id=1,
        hash=signature_hash(text),
        signature=text,
        source="app",
        level_class=level_class,
        sample=sample,
        urgent=False,
        day="2026-10-16",
    )


def test_a_row_keeps_its_first_time_its_count_and_its_newest_ten_samples(connection: sqlite3.Connection) -> None:
    with write_transaction(connection):
        rows = [add_record(connection, signed("boom <n>", NOW + timedelta(minutes=minute))) for minute in range(12)]
    row = rows[-1]
    assert len(row.samples) == SAMPLES_KEPT
    assert (row.state, row.count, row.first_at, row.last_at) == ("waiting", 12, NOW, NOW + timedelta(minutes=11))
    assert [sample.at.minute for sample in row.samples] == list(range(2, 12))
    days = connection.execute("SELECT day, count FROM health_signature_days WHERE signature_id = ?", (row.id,))
    assert days.fetchall() == [("2026-10-16", 12)]


def test_a_record_goes_to_the_row_its_time_belongs_to(connection: sqlite3.Connection) -> None:
    with write_transaction(connection):
        first = add_record(connection, signed("boom", NOW))
        mark_issued(connection, first.id, IssueReference(repo="acme/widget", number=7), first.count)
        close_row(connection, first.id, NOW + 10 * MINUTE)
        end_of_the_grace = NOW + 10 * MINUTE + CLOSE_GRACE
        after_the_close = add_record(connection, signed("boom", end_of_the_grace + MINUTE))
        late = add_record(connection, signed("boom", NOW + 5 * MINUTE))
        in_the_grace = add_record(connection, signed("boom", end_of_the_grace))
        warning = add_record(connection, signed("boom", end_of_the_grace + 2 * MINUTE, "count"))
        again = add_record(connection, signed("boom", end_of_the_grace + 3 * MINUTE))
    assert after_the_close.id != first.id
    assert (late.id, late.count, late.state) == (first.id, 2, "closed")
    assert (in_the_grace.id, in_the_grace.count, in_the_grace.last_at) == (first.id, 3, end_of_the_grace)
    assert (again.id, again.count, again.state) == (after_the_close.id, 2, "waiting")
    assert (warning.state, warning.id not in (first.id, after_the_close.id)) == ("counting", True)
    days = connection.execute("SELECT signature_id, count FROM health_signature_days ORDER BY signature_id")
    assert days.fetchall() == [(first.id, 3), (after_the_close.id, 2), (warning.id, 1)]


@dataclass
class Scene:
    """A registered project whose `[health]` section names one `jsonl` source in its checkout."""

    connection: sqlite3.Connection
    project: Project
    log: Path
    github: FakeGithub
    config: ProjectConfig

    def write(self, level: str, message: str, at: datetime = NOW) -> None:
        line = {"at": at.isoformat(), "level": level, "error": message, "service": "api"}
        with self.log.open("a") as file:
            file.write(f"{json.dumps(line)}\n")

    def run(self, now: datetime = NOW) -> GateRun:
        return GateRun(
            connection=self.connection,
            project=self.project,
            config=self.config,
            timeout=CALL_TIMEOUT,
            now=now,
            cache=None,
            max_age=timedelta(minutes=5),
        )

    def monitor(self, now: datetime = NOW, *, dry_run: bool = False) -> None:
        monitor(self.run(now), dry_run=dry_run)

    def read_and_file(self, now: datetime = NOW) -> None:
        """Run the pass that reads the new lines, and the pass after it, which files their rows."""
        self.monitor(now)
        self.monitor(now)

    def row(self, message: str, level_class: LevelClass = "issue") -> tuple[object, ...]:
        """The state, the issue, the count, the reported count and the urgent mark of the message's open
        row."""
        found = open_row(self.connection, self.project.id, hash_of(message), level_class)
        assert found is not None
        return (found.state, found.issue_number, found.count, found.reported_count, found.urgent)

    def close(self, number: int, reason: Literal["completed", "not_planned"], at: datetime) -> None:
        """Close the issue on the fake GitHub, as a worker or the human would."""
        self.github.closed[number] = reason
        self.github.closed_at[number] = at


APP_SOURCE = {
    "name": "app",
    "kind": "jsonl",
    "glob": "logs/app-*.jsonl",
    "time": "json:at",
    "level": "json:level",
    "message": "json:error",
    "service": "json:service",
}
HEALTH_SECTION = {"sources": [APP_SOURCE]}


def opened_scene(checkout: Path, fake_github: FakeGithub) -> Generator[Scene]:
    """The scene after its first pass, which reads nothing older than itself."""
    log = checkout / "logs" / "app-2026-10.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("")
    config = ProjectConfig(health=HealthSection.model_validate(HEALTH_SECTION))
    with open_database() as connection:
        project, _ = add_project(connection, "acme/widget", checkout)
        scene = Scene(connection, project, log, fake_github, config)
        scene.monitor()
        yield scene


def no_direction_checks(run: GateRun, *, dry_run: bool) -> None:
    """The health step's weekly opening of the direction checks, turned off."""


def default_project_config(primary_checkout: Path) -> ProjectConfig:
    """The default `yesmerge.toml`, with no dotenv file, for any checkout."""
    return ProjectConfig()


@pytest.fixture
def scene(tmp_path: Path, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch) -> Generator[Scene]:
    """The scene without the weekly opening of the direction checks, which the tests of the opening
    read. The scene's folder is no git checkout, so a notice reads the default `yesmerge.toml`, which
    names no dotenv file and so no ntfy topic."""
    monkeypatch.setattr(health_monitor, "_open_the_direction_checks", no_direction_checks)
    monkeypatch.setattr(notices, "load_project_config", default_project_config)
    yield from opened_scene(tmp_path / "widget", fake_github)


@pytest.fixture
def week_scene(tmp_path: Path, fake_github: FakeGithub, jerusalem_time: None) -> Generator[Scene]:
    """The scene with the weekly opening of the direction checks, on the local clock of Asia/Jerusalem."""
    yield from opened_scene(tmp_path / "widget", fake_github)


def health_log(*, unrouted: bool = False) -> list[dict[str, str]]:
    """The lines of the health log. The lines of the event `notice unrouted` come only with
    `unrouted`, because the scene's project finds no ntfy topic and so logs one at each pass."""
    path = log_folder() / f"{HEALTH_LOG}-2026-10.jsonl"
    lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [line for line in lines if unrouted or line["event"] != "notice unrouted"]


def test_a_pass_logs_the_notice_variables_that_find_no_url(scene: Scene) -> None:
    """The scene's first pass found no file, a dry run logs nothing, and a full file logs nothing."""
    machine_file = config.MACHINE_CONFIG_PATH.parent / "notices.env"
    machine_file.write_text("SLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/yesmerge\n")
    scene.monitor(dry_run=True)
    scene.monitor()
    machine_file.write_text(
        "SLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/yesmerge\n"
        "SLACK_YESMERGE_REPORTS_WEBHOOK_URL=https://hooks.example/reports\n"
        "NTFY_TOPIC_URL=https://ntfy.example/t\n"
    )
    scene.monitor()
    assert [(line["level"], line["project"], line["detail"]) for line in health_log(unrouted=True)] == [
        (
            "WARNING",
            "acme/widget",
            "no URL in SLACK_YESMERGE_REPORTS_WEBHOOK_URL, SLACK_YESMERGE_WEBHOOK_URL, NTFY_TOPIC_URL",
        ),
        ("WARNING", "acme/widget", "no URL in SLACK_YESMERGE_REPORTS_WEBHOOK_URL, NTFY_TOPIC_URL"),
    ]


def test_the_first_pass_reads_nothing_older_than_itself(scene: Scene) -> None:
    cursor = source_cursor(scene.connection, scene.project.id, "app")
    assert cursor is not None
    assert json.loads(cursor.cursor or "") == {str(scene.log): 0}


def test_a_source_added_after_a_pass_counts_the_lines_written_after_that_pass(scene: Scene) -> None:
    """A release added the source `quarantine-flags` and wrote 26 lines before the
    source's first read, which counted none of them."""
    flags = scene.log.with_name("flags-2026-10.jsonl")
    lines = [
        {"at": (NOW - MINUTE).isoformat(), "level": "ERROR", "error": BOOM, "service": "api"},
        {"at": (NOW + MINUTE).isoformat(), "level": "ERROR", "error": DOWN, "service": "api"},
    ]
    flags.write_text("".join(f"{json.dumps(line)}\n" for line in lines))
    added = {**APP_SOURCE, "name": "flags", "glob": "logs/flags-*.jsonl"}
    scene.config = ProjectConfig(health=HealthSection.model_validate(HEALTH_SECTION | {"sources": [APP_SOURCE, added]}))
    scene.monitor(NOW + 2 * MINUTE)
    assert scene.row(DOWN) == ("waiting", None, 1, 0, False)
    assert open_row(scene.connection, scene.project.id, hash_of(BOOM), "issue") is None
    previous_read = source_cursor(scene.connection, scene.project.id, PREVIOUS_READ_CURSOR)
    assert previous_read is not None and previous_read.cursor == (NOW + 2 * MINUTE).isoformat()


def test_a_new_source_whose_first_read_fails_keeps_the_previous_read_for_its_next_first_read(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    """A folder in place of the log file fails the read on every platform. Windows keeps a file that
    `chmod(0)` changed readable."""
    flags = scene.log.with_name("flags-2026-10.jsonl")
    line = {"at": (NOW + MINUTE).isoformat(), "level": "ERROR", "error": DOWN, "service": "api"}
    added = {**APP_SOURCE, "name": "flags", "glob": "logs/flags-*.jsonl"}
    scene.config = ProjectConfig(health=HealthSection.model_validate(HEALTH_SECTION | {"sources": [APP_SOURCE, added]}))
    flags.mkdir()
    scene.monitor(NOW + 2 * MINUTE)
    flags.rmdir()
    flags.write_text(f"{json.dumps(line)}\n", encoding="utf-8")
    previous_read = source_cursor(scene.connection, scene.project.id, PREVIOUS_READ_CURSOR)
    assert previous_read is not None and previous_read.cursor == NOW.isoformat()
    scene.monitor(NOW + 4 * MINUTE)
    assert scene.row(DOWN) == ("waiting", None, 1, 0, False)


def test_a_new_signature_files_one_issue_from_the_next_pass_and_a_warning_files_nothing(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.write("ERROR", BOOM.replace("41", "42"))
    scene.write("WARNING", SLOW)
    scene.write("INFO", "the export started")
    scene.monitor()
    assert (list(scene.github.issues), scene.row(BOOM)) == ([], ("waiting", None, 2, 0, False))
    scene.monitor()
    assert list(scene.github.issues) == [1]
    title, body = scene.github.issues[1]
    assert title == "Health review: api: the export of order <n> failed"
    assert "the health monitor read this error 2 times" in body
    assert f"Signature: {hash_of(BOOM)}" in body
    assert "against *Log levels* of the coding standard" in body
    assert "Then fix the cause of the error, correct a wrong level, or both, in one PR." in body
    assert body.index("Then fix the cause") < body.index("drop the issue with `yesmerge backlog drop`")
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL]
    assert scene.row(BOOM) == ("issued", 1, 2, 2, False)
    assert scene.row(SLOW, "count") == ("counting", None, 1, 0, False)
    assert [(line["event"], line["detail"]) for line in health_log()] == [
        ("issue filed", f"#1, signature {hash_of(BOOM)}")
    ]


def test_the_new_signatures_of_a_pass_file_one_issue_whose_rows_end_together(  # noqa: PLR0913
    scene: Scene, monkeypatch: pytest.MonkeyPatch, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    scene.write("ERROR", BOOM)
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    assert list(scene.github.issues) == [1]
    title, body = scene.github.issues[1]
    assert title == "Health review: 2 signatures, first api: the database is down"
    assert body.startswith("**Why:** the health monitor read 2 new error signatures. Check the level")
    assert (
        body.index("*Log levels*")
        < body.index("Fix their shared cause")
        < body.index("`yesmerge backlog drop`")
        < body.index("### Signature 1")
    )
    assert body.index(f"Signature: {hash_of(DOWN)}") < body.index(f"Signature: {hash_of(BOOM)}")
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL, URGENT_LABEL]
    assert (scene.row(BOOM), scene.row(DOWN)) == (("issued", 1, 1, 1, False), ("issued", 1, 1, 1, True))
    scene.write("ERROR", BOOM)
    scene.write("CRITICAL", DOWN)
    monkeypatch.setattr(backlog, "datetime", _Tomorrow)
    scene.monitor()
    (comment,) = [comment for _number, comment in scene.github.comments]
    assert comment.endswith(
        "Report: \n- `api: the export of order <n> failed`: 1 time since the last report, 2 times in all\n"
        "- `api: the database is down`: 1 time since the last report, 2 times in all"
    )
    scene.close(1, "completed", NOW + 10 * MINUTE)
    scene.monitor(NOW + 15 * MINUTE)
    closed = scene.connection.execute("SELECT state FROM health_signatures WHERE issue_number = 1")
    assert closed.fetchall() == [("closed",), ("closed",)]


def test_a_burst_whose_lines_reach_the_log_across_two_passes_files_one_issue(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.monitor()
    scene.write("ERROR", SLOW, at=NOW + MINUTE)
    scene.monitor(NOW + 5 * MINUTE)
    assert list(scene.github.issues) == [1]
    assert scene.github.issues[1][0] == "Health review: 2 signatures, first api: the export of order <n> failed"
    assert (scene.row(BOOM), scene.row(SLOW)) == (("issued", 1, 1, 1, False), ("issued", 1, 1, 1, False))


def test_a_log_rewritten_in_place_counts_only_its_line_after_the_previous_pass(scene: Scene) -> None:
    """A session masked a line of a log in place, and the stored offset fell inside a
    later line. The pass reads the log again from its start, and counts no line twice."""
    scene.write("ERROR", BOOM)
    scene.monitor(NOW + MINUTE)
    masked = {"at": NOW.isoformat(), "level": "ERROR", "error": BOOM}
    scene.log.write_text(f"{json.dumps(masked)}\n")
    scene.write("ERROR", BOOM, at=NOW + 2 * MINUTE)
    scene.monitor(NOW + 3 * MINUTE)
    assert scene.row(BOOM)[2] == 2
    assert scene.connection.execute("select count(*) from health_signatures").fetchone() == (1,)


def test_the_rows_of_a_source_with_labels_file_their_own_issue_with_those_labels(scene: Scene) -> None:
    sign_ins = scene.log.with_name("sign-ins-2026-10.jsonl")
    sign_ins.write_text("")
    labelled = {**APP_SOURCE, "name": "sign-ins", "glob": "logs/sign-ins-*.jsonl", "labels": [HUMAN_ACTION_LABEL]}
    section = {**HEALTH_SECTION, "sources": [APP_SOURCE, labelled]}
    scene.config = ProjectConfig(health=HealthSection.model_validate(section))
    scene.monitor()
    scene.write("ERROR", BOOM)
    line = {"at": NOW.isoformat(), "level": "ERROR", "error": DOWN, "service": "claude"}
    sign_ins.write_text(f"{json.dumps(line)}\n")
    scene.read_and_file()
    assert [title for title, _body in scene.github.issues.values()] == [
        "Health review: api: the export of order <n> failed",
        "Health review: claude: the database is down",
    ]
    assert scene.github.labels == {
        1: ["backlog", LOG_ERROR_LABEL],
        2: ["backlog", LOG_ERROR_LABEL, HUMAN_ACTION_LABEL],
    }


def test_a_line_after_its_issue_closed_as_completed_files_a_new_issue_naming_the_earlier_one(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.close(1, "completed", NOW + 10 * MINUTE)
    scene.write("ERROR", BOOM, at=NOW + 5 * MINUTE)
    scene.write("ERROR", BOOM, at=NOW + 11 * MINUTE + CLOSE_GRACE)
    scene.read_and_file(NOW + 12 * MINUTE + CLOSE_GRACE)
    assert list(scene.github.issues) == [1, 2]
    assert scene.github.comments == []
    assert scene.github.labels[2] == ["backlog", LOG_ERROR_LABEL]
    assert ESCAPE_LABEL not in scene.github.labels[2]
    body = scene.github.issues[2][1]
    assert "the health monitor read this error 1 time" in body
    assert "An earlier issue of this signature: #1, closed as completed on 2026-10-01." in body
    assert scene.row(BOOM) == ("issued", 2, 1, 1, False)
    closed = scene.connection.execute("SELECT count, state FROM health_signatures WHERE issue_number = 1")
    assert closed.fetchall() == [(2, "closed")]


def test_a_line_within_the_grace_after_the_close_joins_the_closed_issue_and_comments_there(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.write("ERROR", BOOM, at=NOW + MINUTE)
    scene.monitor(NOW + 2 * MINUTE)
    monkeypatch.setattr(backlog, "datetime", _Tomorrow)
    scene.write("ERROR", BOOM, at=NOW + 3 * MINUTE)
    scene.close(1, "completed", NOW + 10 * MINUTE)
    scene.monitor(NOW + 15 * MINUTE)
    assert len(scene.github.comments) == 1
    scene.write("ERROR", BOOM, at=NOW + 10 * MINUTE + CLOSE_GRACE)
    scene.monitor(NOW + 11 * MINUTE + CLOSE_GRACE)
    assert list(scene.github.issues) == [1]
    assert scene.github.comments[1] == (
        1,
        "Seen again via the health monitor.\n\nReport: 2 times since the last report, 4 times in all",
    )
    closed = scene.connection.execute("SELECT count, reported_count, state FROM health_signatures")
    assert closed.fetchall() == [(4, 4, "closed")]


def test_an_issue_closed_as_not_planned_keeps_its_row_counting_with_no_comment(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.close(1, "not_planned", NOW + MINUTE)
    scene.write("ERROR", BOOM, at=NOW + 2 * MINUTE)
    scene.monitor(NOW + 3 * MINUTE)
    scene.write("ERROR", BOOM, at=NOW + 4 * MINUTE)
    scene.monitor(NOW + 5 * MINUTE)
    assert (list(scene.github.issues), scene.github.comments) == ([1], [])
    assert scene.row(BOOM) == ("ignored", 1, 3, 1, False)


@pytest.mark.usefixtures("fake_desktop")
def test_an_urgent_line_after_the_term_of_a_drop_files_a_new_issue_naming_the_dropped_one(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, fake_slack: FakeSlack
) -> None:
    dropped_at = NOW + MINUTE
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    scene.close(1, "not_planned", dropped_at)
    scene.monitor(dropped_at + timedelta(days=3))
    scene.write("CRITICAL", DOWN, at=dropped_at + DROP_TERM)
    scene.monitor(dropped_at + DROP_TERM)
    assert (list(scene.github.issues), scene.row(DOWN)) == ([1], ("ignored", 1, 2, 1, True))
    notices_before = len(fake_slack.lines)
    monkeypatch.setattr(backlog, "datetime", _Tomorrow)
    returned_at = dropped_at + DROP_TERM + MINUTE
    scene.write("CRITICAL", DOWN, at=returned_at)
    scene.monitor(returned_at)
    assert list(scene.github.issues) == [1, 2]
    assert scene.github.labels[2] == ["backlog", LOG_ERROR_LABEL, URGENT_LABEL]
    assert (
        "An earlier issue of this signature: #1, closed as not planned or deleted. "
        "The error can have another cause this time." in scene.github.issues[2][1]
    )
    assert scene.row(DOWN) == ("issued", 2, 1, 1, True)
    assert len(fake_slack.lines) == notices_before + 1
    scene.write("CRITICAL", DOWN, at=returned_at + MINUTE)
    scene.monitor(returned_at + MINUTE)
    assert [number for number, _comment in scene.github.comments] == [2]
    ended = scene.connection.execute(
        "SELECT count, closed_at = ignored_at FROM health_signatures WHERE state = 'closed'"
    )
    assert ended.fetchall() == [(2, 1)]


@pytest.mark.usefixtures("fake_desktop")
def test_the_urgent_notice_of_a_dropped_row_that_ends_in_the_same_pass_names_the_drop(
    scene: Scene, fake_slack: FakeSlack
) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.close(1, "not_planned", NOW + MINUTE)
    scene.monitor(NOW + MINUTE)
    scene.write("CRITICAL", BOOM, at=NOW + DROP_TERM)
    scene.write("CRITICAL", BOOM, at=NOW + 2 * DROP_TERM)
    scene.monitor(NOW + 2 * DROP_TERM)
    assert [text.splitlines()[-1] for text in fake_slack.lines] == [
        "Its issue #1 was closed as not planned.",
        "Its urgent issue is #2, and a worker starts on it now.",
    ]


def test_a_line_below_the_urgent_levels_files_nothing_after_the_term_of_a_drop(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.close(1, "not_planned", NOW + MINUTE)
    scene.monitor(NOW + MINUTE)
    returned_at = NOW + 2 * DROP_TERM
    scene.write("ERROR", BOOM, at=returned_at)
    scene.read_and_file(returned_at)
    assert (list(scene.github.issues), scene.row(BOOM)) == ([1], ("ignored", 1, 2, 1, False))


def test_a_dry_run_lists_the_new_issue_of_an_urgent_line_after_the_term_of_a_drop(
    scene: Scene, capsys: pytest.CaptureFixture[str], fake_desktop: FakeDesktop
) -> None:
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    scene.close(1, "not_planned", NOW + MINUTE)
    scene.monitor(NOW + MINUTE)
    scene.write("CRITICAL", DOWN, at=NOW + 2 * MINUTE)
    scene.monitor(NOW + 2 * MINUTE, dry_run=True)
    assert "would list in a new issue" not in capsys.readouterr().out
    returned_at = NOW + 2 * DROP_TERM
    scene.write("CRITICAL", DOWN, at=returned_at)
    scene.monitor(returned_at, dry_run=True)
    assert capsys.readouterr().out.count("would list in a new issue in acme/widget: `api: the database is down`") == 1
    assert scene.row(DOWN) == ("ignored", 1, 1, 1, True)


def test_an_issue_that_lost_its_label_is_read_by_its_number(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.github.labels[1].remove(LOG_ERROR_LABEL)
    scene.close(1, "completed", NOW + MINUTE)
    scene.write("ERROR", BOOM, at=NOW + 2 * MINUTE + CLOSE_GRACE)
    scene.read_and_file(NOW + 3 * MINUTE + CLOSE_GRACE)
    assert list(scene.github.issues) == [1, 2]


def test_a_deleted_issue_leaves_its_row_counting_and_the_pass_reads_on(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.github.labels[1].remove(LOG_ERROR_LABEL)
    scene.github.unknown.add(1)
    scene.write("ERROR", BOOM, at=NOW + MINUTE)
    scene.write("ERROR", DOWN, at=NOW + MINUTE)
    scene.read_and_file(NOW + 2 * MINUTE)
    assert scene.row(BOOM) == ("ignored", 1, 2, 1, False)
    assert list(scene.github.issues) == [1, 2]


def test_a_failed_read_of_the_issue_states_reads_no_source(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.close(1, "completed", NOW + MINUTE)
    before = source_cursor(scene.connection, scene.project.id, "app")
    scene.write("ERROR", BOOM, at=NOW + 2 * MINUTE + CLOSE_GRACE)

    def unreachable(repo: str, label: str, state: str, timeout: float) -> list[object]:  # noqa: PLR0913
        raise YesMergeError("`gh api` exited 1: could not connect")

    with monkeypatch.context() as patched:
        patched.setattr(github, "issues_with_label", unreachable)
        with pytest.raises(YesMergeError, match="could not connect"):
            scene.monitor(NOW + 3 * MINUTE + CLOSE_GRACE)
    assert source_cursor(scene.connection, scene.project.id, "app") == before
    scene.read_and_file(NOW + 4 * MINUTE + CLOSE_GRACE)
    assert list(scene.github.issues) == [1, 2]
    assert scene.row(BOOM) == ("issued", 2, 1, 1, False)


def test_a_filing_that_fails_waits_for_the_next_pass_with_every_line_counted(scene: Scene) -> None:
    scene.write("ERROR", BOOM)
    scene.github.writes_fail = True
    scene.monitor()
    assert scene.row(BOOM) == ("waiting", None, 1, 0, False)
    scene.write("ERROR", BOOM)
    scene.monitor()
    scene.github.writes_fail = False
    scene.monitor()
    assert "the health monitor read this error 2 times" in scene.github.issues[1][1]
    assert scene.row(BOOM) == ("issued", 1, 2, 2, False)


def _time_out_after_making_the_issue(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the pass that reads the lines, then one pass whose GitHub makes the issue and then times out.
    GitHub holds the title as a public repository does, with the private text of the names file masked."""
    scene.monitor()
    made_then_timed_out = scene.github.create_issue

    def timed_out(repo: str, new: NewIssue, timeout: float) -> int:
        made_then_timed_out(repo, new.model_copy(update={"title": private_text.public_text(new.title)}), timeout)
        raise YesMergeError("`gh api` timed out after 30 seconds")

    with monkeypatch.context() as patched:
        patched.setattr(github, "create_issue", timed_out)
        scene.monitor()


def test_a_filing_that_timed_out_after_github_made_the_issue_takes_that_issue_next_pass(  # noqa: PLR0913
    scene: Scene, monkeypatch: pytest.MonkeyPatch, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    scene.write("ERROR", DOWN)
    scene.write("ERROR", BOOM)
    _time_out_after_making_the_issue(scene, monkeypatch)
    marked = open_row(scene.connection, scene.project.id, hash_of(BOOM), "issue")
    assert marked is not None and marked.state == "waiting"
    assert marked.filing_title == "Health review: 2 signatures, first api: the database is down"
    scene.write("CRITICAL", BOOM, at=NOW + MINUTE)
    scene.monitor(NOW + 2 * MINUTE)
    assert list(scene.github.issues) == [1]
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL, URGENT_LABEL]
    assert (scene.row(BOOM), scene.row(DOWN)) == (("issued", 1, 2, 2, True), ("issued", 1, 1, 1, False))
    issued = open_row(scene.connection, scene.project.id, hash_of(BOOM), "issue")
    assert issued is not None and issued.filing_title is None
    assert [line["detail"] for line in health_log()] == [
        f"#1, taken after a failed filing, signatures {hash_of(BOOM)}, {hash_of(DOWN)}"
    ]


def test_a_filing_that_timed_out_takes_the_issue_whose_title_a_public_repository_holds_masked(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_text.NAMES_FILE.write_text("database\n", encoding="utf-8")
    scene.write("ERROR", DOWN)
    _time_out_after_making_the_issue(scene, monkeypatch)
    scene.monitor(NOW + MINUTE)
    assert list(scene.github.issues) == [1]
    assert scene.row(DOWN) == ("issued", 1, 1, 1, False)


def test_a_new_signature_after_a_timed_out_filing_gets_its_own_issue(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.write("ERROR", BOOM)
    _time_out_after_making_the_issue(scene, monkeypatch)
    scene.write("ERROR", DOWN, at=NOW + MINUTE)
    scene.monitor(NOW + 2 * MINUTE)
    assert list(scene.github.issues) == [1, 2]
    assert (scene.row(BOOM), scene.row(DOWN)) == (("issued", 1, 1, 1, False), ("issued", 2, 1, 1, False))


class _Tomorrow:
    """The `datetime` of `yesmerge.cli.backlog` one day later, so that its recurrence falls on the next day."""

    @staticmethod
    def now(tz: tzinfo | None = None) -> datetime:
        return datetime.now(tz) + timedelta(days=1)


def test_a_known_signature_gets_one_recurrence_comment_a_day_while_new_lines_arrive(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.write("ERROR", BOOM)
    scene.monitor()
    scene.write("ERROR", BOOM)
    scene.monitor()
    assert [comment for _number, comment in scene.github.comments] == [
        "Seen again via the health monitor.\n\nReport: 1 time since the last report, 2 times in all"
    ]
    assert scene.row(BOOM) == ("issued", 1, 3, 2, False)
    monkeypatch.setattr(backlog, "datetime", _Tomorrow)
    scene.monitor()
    scene.monitor()
    assert len(scene.github.comments) == 2
    assert scene.github.comments[1][1].endswith("1 time since the last report, 3 times in all")
    assert scene.row(BOOM) == ("issued", 1, 3, 3, False)


def test_a_source_that_fails_sends_one_notice_until_it_reads_again_and_keeps_its_cursor(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    before = source_cursor(scene.connection, scene.project.id, "app")
    assert before is not None
    working = scene.config
    broken = {"name": "app", "kind": "command", "run": shlex.join(FAILING_COMMAND)}
    failing = ProjectConfig(health=HealthSection.model_validate(HEALTH_SECTION | {"sources": [broken]}))
    scene.config = failing
    scene.monitor()
    scene.monitor()
    after = source_cursor(scene.connection, scene.project.id, "app")
    assert after == before
    (line,) = fake_slack.lines
    assert line.startswith("health: acme/widget: the source app failed to read: ")
    assert line.endswith("exited 1: no logs")
    assert [line["event"] for line in health_log()] == ["source failure", "source failure"]
    scene.config = working
    scene.monitor()
    scene.config = failing
    scene.monitor()
    assert fake_slack.lines == [line, line]


def test_a_store_that_fails_inside_the_transaction_stores_no_cursor_and_no_row(  # noqa: PLR0913
    scene: Scene, monkeypatch: pytest.MonkeyPatch, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    before = source_cursor(scene.connection, scene.project.id, "app")
    scene.write("ERROR", BOOM)

    def locked(connection: sqlite3.Connection, record: SignedRecord) -> None:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patched:
        patched.setattr(health_monitor, "add_record", locked)
        scene.monitor()
    assert source_cursor(scene.connection, scene.project.id, "app") == before
    assert fake_slack.lines == ["health: acme/widget: the source app failed to read: database is locked"]
    assert signature_rows(scene.connection, scene.project.id, "waiting") == []
    scene.read_and_file()
    assert scene.row(BOOM) == ("issued", 1, 1, 1, False)


def test_an_urgent_line_files_an_urgent_issue_and_posts_where_the_row_stands(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    scene.connection.execute("DELETE FROM notice_clocks")
    scene.write("CRITICAL", DOWN)
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    first, second = fake_slack.lines
    assert first.splitlines()[0] == f"🔴 api: {DOWN}"
    assert first.splitlines()[1].startswith("acme/widget, CRITICAL at ")
    assert first.splitlines()[2:] == [
        json.dumps({"at": NOW.isoformat(), "level": "CRITICAL", "error": DOWN, "service": "api"}),
        "1 line, signature new.",
        "Its urgent issue is #1, and a worker starts on it now.",
    ]
    assert second.splitlines()[3:] == [
        "3 lines, signature known.",
        "Its urgent issue is #1, and a worker starts on it now.",
    ]
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL, URGENT_LABEL]
    assert scene.row(DOWN) == ("issued", 1, 3, 3, True)
    two_hours_ago = utc_text(datetime.now(UTC) - timedelta(hours=2))
    scene.connection.execute("UPDATE notice_clocks SET notified_at = ?", (two_hours_ago,))
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    assert len(fake_slack.lines) == 2


def test_an_error_line_then_an_urgent_line_of_a_new_signature_read_as_new(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    scene.write("ERROR", DOWN)
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    assert fake_slack.lines[0].splitlines()[3] == "2 lines, signature new."


def test_two_sources_that_name_one_urgent_signature_post_one_notice_of_its_newest_line(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    second = scene.log.parent / "other-2026-10.jsonl"
    second.write_text("")
    sources = [APP_SOURCE, APP_SOURCE | {"name": "other", "glob": "logs/other-*.jsonl"}]
    scene.config = ProjectConfig(health=HealthSection.model_validate(HEALTH_SECTION | {"sources": sources}))
    scene.write("ERROR", DOWN)
    scene.monitor()
    scene.write("CRITICAL", DOWN, at=NOW + 2 * MINUTE)
    late = {"at": (NOW + MINUTE).isoformat(), "level": "CRITICAL", "error": DOWN, "service": "api"}
    second.write_text(f"{json.dumps(late)}\n")
    scene.monitor(NOW + 3 * MINUTE)
    (notice,) = fake_slack.lines
    assert (NOW + 2 * MINUTE).isoformat() in notice
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL, URGENT_LABEL]


def test_a_known_signature_that_turns_urgent_labels_its_open_issue(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    scene.write("ERROR", DOWN)
    scene.read_and_file()
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL]
    scene.write("CRITICAL", DOWN)
    scene.monitor()
    assert scene.github.labels[1] == ["backlog", LOG_ERROR_LABEL, URGENT_LABEL]


def test_a_late_urgent_line_of_an_ended_incident_names_the_closed_issue(
    scene: Scene, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    scene.write("ERROR", DOWN)
    scene.read_and_file()
    scene.close(1, "completed", NOW + 10 * MINUTE)
    scene.write("CRITICAL", DOWN, at=NOW + 5 * MINUTE)
    scene.monitor(NOW + 15 * MINUTE)
    assert fake_slack.lines[-1].splitlines()[-1] == "Its issue #1 closed as completed."
    assert list(scene.github.issues) == [1]
    scene.write("CRITICAL", DOWN, at=NOW + 11 * MINUTE + CLOSE_GRACE)
    scene.monitor(NOW + 12 * MINUTE + CLOSE_GRACE)
    assert fake_slack.lines[-1].splitlines()[3:] == [
        "1 line, signature known.",
        "Its urgent issue is #2, and a worker starts on it now.",
    ]


def test_a_dry_run_prints_what_it_would_file_and_post_and_writes_nothing(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.connection.execute("UPDATE health_signatures SET urgent = 1")
    before = source_cursor(scene.connection, scene.project.id, "app")
    previous_read = source_cursor(scene.connection, scene.project.id, PREVIOUS_READ_CURSOR)
    scene.write("ERROR", BOOM)
    scene.write("CRITICAL", DOWN)
    scene.write("WARNING", SLOW)
    capsys.readouterr()
    scene.monitor(NOW + MINUTE, dry_run=True)
    printed = [line.split(" ", 1)[1] for line in capsys.readouterr().out.splitlines()]
    assert printed == [
        "health: would label #1 urgent",
        "health: app: read 3 lines at the error and warning levels",
        "health: would list in a new issue in acme/widget: `api: the database is down`",
        "health: would post the urgent notice of `api: the database is down`",
    ]
    assert source_cursor(scene.connection, scene.project.id, "app") == before
    assert source_cursor(scene.connection, scene.project.id, PREVIOUS_READ_CURSOR) == previous_read
    assert (list(scene.github.issues), scene.github.labels[1]) == ([1], ["backlog", LOG_ERROR_LABEL])


#: The issue repository that a test maps acme/widget to.
ISSUE_REPOSITORY = "acme/reports"


def map_the_issue_repository() -> None:
    """Name the issue repository of acme/widget in the machine config."""
    config.MACHINE_CONFIG_PATH.write_text(f'[health.issue_repos]\n"acme/widget" = "{ISSUE_REPOSITORY}"\n')


def issue_repo_of(scene: Scene, message: str) -> str | None:
    """The column `issue_repo` of the message's open row."""
    found = open_row(scene.connection, scene.project.id, hash_of(message), "issue")
    assert found is not None
    return found.issue_repo


def test_a_project_without_an_issue_repository_files_and_reads_in_its_own_repository(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    monkeypatch.setattr(backlog, "datetime", _Tomorrow)
    scene.write("ERROR", BOOM)
    scene.monitor()
    assert {repo for _name, repo in scene.github.repository_calls} == {"acme/widget"}
    assert "repository_is_private" not in scene.github.calls
    assert "conversation_comments" not in scene.github.calls
    assert ("add_comment", "acme/widget") in scene.github.repository_calls
    assert issue_repo_of(scene, BOOM) == "acme/widget"


def test_a_project_with_an_issue_repository_files_labels_comments_and_reads_there(  # noqa: PLR0913 -- the fixtures
    scene: Scene, monkeypatch: pytest.MonkeyPatch, fake_slack: FakeSlack, fake_desktop: FakeDesktop
) -> None:
    map_the_issue_repository()
    scene.write("ERROR", DOWN)
    scene.read_and_file()
    monkeypatch.setattr(backlog, "datetime", _Tomorrow)
    scene.write("CRITICAL", DOWN, at=NOW + MINUTE)
    scene.monitor(NOW + 2 * MINUTE)
    scene.close(1, "completed", NOW + 3 * MINUTE)
    scene.monitor(NOW + 4 * MINUTE)
    calls = scene.github.repository_calls
    assert {repo for _name, repo in calls} == {ISSUE_REPOSITORY}
    assert {"repository_is_private", "create_issue", "add_label", "add_comment", "label_list"} <= {
        name for name, _repo in calls
    }
    assert (
        fake_slack.lines[0].splitlines()[-1]
        == f"Its urgent issue is {ISSUE_REPOSITORY}#1, and a worker starts on it now."
    )
    closed = scene.connection.execute("SELECT state, issue_repo, issue_number FROM health_signatures")
    assert closed.fetchall() == [("closed", ISSUE_REPOSITORY, 1)]
    assert [line["detail"] for line in health_log()] == [f"{ISSUE_REPOSITORY}#1, signature {hash_of(DOWN)}"]


@pytest.mark.parametrize(
    ("public", "cause"),
    [
        (True, f"the issue repository {ISSUE_REPOSITORY} is public, so the step files nothing"),
        (False, f"`gh api repos/{ISSUE_REPOSITORY}` exited 1: HTTP 404"),
    ],
    ids=["public", "unreadable"],
)
def test_a_public_or_unreadable_issue_repository_gets_no_issue_and_the_rows_wait(  # noqa: PLR0913 -- the fixtures and the parameters
    scene: Scene, capsys: pytest.CaptureFixture[str], public: bool, cause: str
) -> None:
    map_the_issue_repository()
    (scene.github.public_repositories if public else scene.github.unreadable_repositories).add(ISSUE_REPOSITORY)
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    assert scene.github.issues == {}
    assert scene.row(BOOM) == ("waiting", None, 1, 0, False)
    assert issue_repo_of(scene, BOOM) is None
    assert (
        capsys.readouterr()
        .out.splitlines()[-1]
        .endswith(f"health: could not file the issue of 1 signatures, the next pass tries again: {cause}")
    )


def test_a_row_filed_before_the_column_reads_its_issue_in_the_project_s_repository(scene: Scene) -> None:
    """The new issue lies in the issue repository, so it names the earlier issue with its repository."""
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    with write_transaction(scene.connection):
        scene.connection.execute("UPDATE health_signatures SET issue_repo = NULL")
    map_the_issue_repository()
    scene.close(1, "completed", NOW + MINUTE)
    scene.github.repository_calls.clear()
    scene.write("ERROR", BOOM, at=NOW + 2 * MINUTE + CLOSE_GRACE)
    scene.read_and_file(NOW + 3 * MINUTE + CLOSE_GRACE)
    assert scene.github.repository_calls[0] == ("label_list", "acme/widget")
    assert ("create_issue", ISSUE_REPOSITORY) in scene.github.repository_calls
    assert "An earlier issue of this signature: acme/widget#1, closed as completed on" in scene.github.issues[2][1]
    assert issue_repo_of(scene, BOOM) == ISSUE_REPOSITORY


def test_a_timed_out_filing_takes_its_issue_in_the_repository_of_the_filing_after_the_key_changed(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    map_the_issue_repository()
    scene.write("ERROR", BOOM)
    _time_out_after_making_the_issue(scene, monkeypatch)
    assert issue_repo_of(scene, BOOM) == ISSUE_REPOSITORY
    config.MACHINE_CONFIG_PATH.write_text("")
    scene.github.repository_calls.clear()
    scene.monitor(NOW + MINUTE)
    assert scene.github.repository_calls == [("label_list", ISSUE_REPOSITORY)]
    assert list(scene.github.issues) == [1]
    assert (scene.row(BOOM), issue_repo_of(scene, BOOM)) == (("issued", 1, 1, 1, False), ISSUE_REPOSITORY)


def test_two_rows_with_one_number_in_two_repositories_get_a_recurrence_each(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    scene.write("ERROR", BOOM)
    scene.write("ERROR", DOWN)
    scene.read_and_file()
    with write_transaction(scene.connection):
        scene.connection.execute(
            "UPDATE health_signatures SET issue_repo = ? WHERE hash = ?", (ISSUE_REPOSITORY, hash_of(DOWN))
        )
        scene.connection.execute("UPDATE health_signatures SET count = count + 1")
    capsys.readouterr()
    scene.monitor(dry_run=True)
    lines = [line.split(" ", 1)[1] for line in capsys.readouterr().out.splitlines() if "recurrence" in line]
    assert lines == [
        "health: would record a recurrence on #1: `api: the export of order <n> failed`",
        f"health: would record a recurrence on {ISSUE_REPOSITORY}#1: `api: the database is down`",
    ]


def file_a_moved_review(scene: Scene, task: int) -> None:
    """File the review #1 of `BOOM` in the issue repository, and let its worker name the public task `task`
    of acme/widget in a comment."""
    map_the_issue_repository()
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.github.issues[task] = (f"Task {task}", "")
    scene.github.labels[task] = []
    body = f"[Claude] Public task: acme/widget#{task}"
    scene.github.conversation[1] = [
        Comment(id=1, url=COMMENT_URL, body=body, author="acme", author_role="OWNER", created_at=NOW)
    ]


def state_and_close_of(scene: Scene, message: str) -> tuple[SignatureState, datetime | None]:
    """The state and the close time of the message's one row."""
    states: tuple[SignatureState, ...] = ("issued", "closed", "ignored")
    rows = [row for state in states for row in signature_rows(scene.connection, scene.project.id, state)]
    rows = [row for row in rows if row.hash == hash_of(message)]
    assert len(rows) == 1
    return rows[0].state, rows[0].closed_at


@pytest.mark.parametrize(
    ("reason", "closing", "state", "closed_at"),
    [
        ("completed", "closed as completed", "closed", NOW + 2 * MINUTE),
        ("not_planned", "closed as not planned", "ignored", None),
    ],
    ids=["completed", "not-planned"],
)
def test_a_moved_review_stays_open_until_its_public_task_closes_then_closes_as_the_task_did(  # noqa: PLR0913 -- the fixtures and the parameters
    scene: Scene,
    capsys: pytest.CaptureFixture[str],
    reason: Literal["completed", "not_planned"],
    closing: str,
    state: str,
    closed_at: datetime | None,
) -> None:
    file_a_moved_review(scene, 7)
    checkout = shlex.quote(str(scene.project.primary_checkout))
    assert f"`cd {checkout} && yesmerge backlog file --label escape`" in scene.github.issues[1][1]
    scene.monitor(NOW + MINUTE)
    assert (1 in scene.github.closed, scene.row(BOOM)[0]) == (False, "issued")
    scene.close(7, reason, NOW + 2 * MINUTE)
    capsys.readouterr()
    scene.monitor(NOW + 3 * MINUTE, dry_run=True)
    line = f"health: would mark {ISSUE_REPOSITORY}#1 and its rows {closing}, since its public tasks closed"
    assert line in [line.split(" ", 1)[1] for line in capsys.readouterr().out.splitlines()]
    scene.monitor(NOW + 3 * MINUTE)
    assert scene.github.closed[1] == reason
    text = f"Every public task of this review has closed, acme/widget#7, so the health monitor marks it {closing}."
    assert scene.github.comments == [(1, text)]
    assert state_and_close_of(scene, BOOM) == (state, closed_at)
    ended = "SELECT count(*) FROM health_signatures WHERE coalesce(closed_at, ignored_at) = ?"
    assert scene.connection.execute(ended, (NOW + 2 * MINUTE,)).fetchone() == (1,)


def test_a_failed_close_of_a_moved_review_leaves_its_row_and_a_later_close_takes_the_task_s_time(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    """GitHub applied the close whose answer failed, so the next pass finds the review closed."""
    file_a_moved_review(scene, 7)
    scene.close(7, "completed", NOW + 2 * MINUTE)
    scene.github.failing.add("close_issue")
    scene.monitor(NOW + 3 * MINUTE)
    assert scene.row(BOOM)[0] == "issued"
    assert f"could not close {ISSUE_REPOSITORY}#1, the next pass tries again" in capsys.readouterr().out
    scene.github.failing.clear()
    scene.close(1, "completed", NOW + 3 * MINUTE)
    scene.monitor(NOW + 4 * MINUTE)
    assert scene.github.comments == []
    assert state_and_close_of(scene, BOOM) == ("closed", NOW + 2 * MINUTE)


def test_a_moved_review_closed_by_hand_waits_for_its_open_task_and_takes_the_task_s_close_time(scene: Scene) -> None:
    file_a_moved_review(scene, 7)
    scene.close(1, "completed", NOW + MINUTE)
    scene.monitor(NOW + 2 * MINUTE)
    assert state_and_close_of(scene, BOOM) == ("issued", None)
    scene.close(7, "completed", NOW + 3 * MINUTE)
    scene.monitor(NOW + 4 * MINUTE)
    assert state_and_close_of(scene, BOOM) == ("closed", NOW + 3 * MINUTE)


def test_a_failed_comment_after_the_close_of_a_moved_review_is_printed_and_its_row_closes(
    scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    file_a_moved_review(scene, 7)
    scene.close(7, "completed", NOW + 2 * MINUTE)
    scene.github.failing.add("add_comment")
    scene.monitor(NOW + 3 * MINUTE)
    assert scene.github.closed[1] == "completed"
    assert f"closed {ISSUE_REPOSITORY}#1, but could not comment on it" in capsys.readouterr().out
    assert state_and_close_of(scene, BOOM) == ("closed", NOW + 2 * MINUTE)


def test_a_moved_review_that_names_no_task_acts_on_its_own_close(scene: Scene) -> None:
    map_the_issue_repository()
    scene.write("ERROR", BOOM)
    scene.read_and_file()
    scene.close(1, "not_planned", NOW + MINUTE)
    scene.monitor(NOW + 2 * MINUTE)
    assert ("conversation_comments", ISSUE_REPOSITORY) in scene.github.repository_calls
    assert state_and_close_of(scene, BOOM) == ("ignored", None)


def test_a_project_without_a_health_section_gets_no_row_and_no_cursor(scene: Scene) -> None:
    scene.config = ProjectConfig()
    scene.connection.execute("DELETE FROM health_cursors")
    scene.write("ERROR", BOOM)
    scene.monitor()
    assert scene.connection.execute("SELECT count(*) FROM health_cursors").fetchone() == (0,)
    assert scene.connection.execute("SELECT count(*) FROM health_signatures").fetchone() == (0,)


@pytest.mark.parametrize(
    ("local", "first"),
    [
        (datetime(2026, 10, 18, 5, 59, tzinfo=JERUSALEM), date(2026, 10, 4)),
        (datetime(2026, 10, 18, 6, 0, tzinfo=JERUSALEM), date(2026, 10, 11)),
        (datetime(2026, 10, 14, 12, 0, tzinfo=JERUSALEM), date(2026, 10, 4)),
        (datetime(2026, 10, 17, 23, 59, tzinfo=JERUSALEM), date(2026, 10, 4)),
    ],
    ids=["sunday-before-six", "sunday-at-six", "wednesday", "saturday-night"],
)
@pytest.mark.usefixtures("jerusalem_time")
def test_the_report_s_week_is_the_week_before_the_newest_sunday_six_o_clock(local: datetime, first: date) -> None:
    week = report_week(local)
    assert (week.first, week.last, week.report_day) == (first, first + 6 * DAY, first + 7 * DAY)


def opened_week(scene: Scene) -> str | None:
    """The week that the row `repeated problems` of `health_cursors` holds, or None without the row."""
    stored = source_cursor(scene.connection, scene.project.id, REPEATED_PROBLEMS_CURSOR)
    return None if stored is None else stored.cursor


def put_week(scene: Scene, cursor_name: str, week: str | None) -> None:
    """Write `week` into the row `cursor_name` of `health_cursors`."""
    with write_transaction(scene.connection):
        put_cursor(scene.connection, SourceCursor(project_id=scene.project.id, source=cursor_name, cursor=week))


def test_the_first_pass_of_the_week_opens_the_week_s_direction_checks_once_and_files_no_report(
    week_scene: Scene,
) -> None:
    assert opened_week(week_scene) == "2026-09-20"
    week_scene.monitor(NOW + timedelta(days=2))
    assert opened_week(week_scene) == "2026-09-20"
    assert week_scene.github.issues == {}
    assert health_log() == []


def test_a_repeated_problems_cursor_without_a_week_raises(week_scene: Scene) -> None:
    put_week(week_scene, REPEATED_PROBLEMS_CURSOR, None)
    with pytest.raises(YesMergeError, match="holds no week"):
        week_scene.monitor(NEXT_REPORT_PASS)


#: The pass that opens the checks of the week from 2026-09-27, the first pass of Sunday 06:00 in Jerusalem.
NEXT_REPORT_PASS = datetime(2026, 10, 4, 3, 0, tzinfo=UTC)
#: Noon of the Tuesday of the week from 2026-09-27, in Jerusalem.
IN_THE_WEEK = datetime(2026, 9, 29, 9, 0, tzinfo=UTC)
APP = "src/app.py"


def commit_files(checkout: Path, paths: Sequence[str]) -> str:
    """Commit a change to each of the files, and return the commit."""
    for path in paths:
        (checkout / path).parent.mkdir(parents=True, exist_ok=True)
        with (checkout / path).open("a") as file:
            file.write("one more line\n")
    git(checkout, "add", *paths)
    git(checkout, "commit", "--quiet", "--message", f"change {', '.join(paths)}")
    return git(checkout, "rev-parse", "HEAD")


def repair(scene: Scene, pr_number: int, paths: Sequence[str], merged_at: datetime) -> None:  # noqa: PLR0913 -- a model of the repair would serve this helper alone
    """A repair PR whose merge changed the files, with its escape and its merged delivery."""
    item_id = pr_number
    row = {"id": item_id, "project_id": scene.project.id, "branch": f"backlog/{pr_number}", "pr_number": pr_number}
    insert(scene.connection, "work_items", row | {"started_at": utc_text(merged_at - DAY)})
    merge = commit_files(scene.project.primary_checkout, paths)
    delivery = {"work_item_id": item_id, "evaluated_head": "abc", "stage": 4, "merge_sha": merge}
    insert(scene.connection, "deliveries", delivery | {"merged_at": utc_text(merged_at)})
    with write_transaction(scene.connection):
        line = EscapeLine(introduced_pr=7, stage="E", cause="no-test")
        add_escape(scene.connection, NewEscape(**line.model_dump(), work_item_id=item_id))


def escalated_finding(scene: Scene, path: str, at: datetime) -> None:
    """An escalated finding on the file, of a reviewer run that succeeded."""
    item = {"id": 90, "project_id": scene.project.id, "branch": "feature", "pr_number": 90, "started_at": utc_text(at)}
    insert(scene.connection, "work_items", item)
    run = {"id": 91, "work_item_id": 90, "page": 0, "recorded_at": utc_text(at), "status": "ok"}
    insert(scene.connection, "review_runs", VALID_ROWS["review_runs"] | run)
    insert(scene.connection, "review_findings", VALID_ROWS["review_findings"] | {"run_id": 91, "path": path})


@pytest.fixture
def git_checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The scene's checkout as a git repository."""
    return make_repository(tmp_path / "widget", "https://github.com/acme/widget.git")


@pytest.fixture
def problem_scene(git_checkout: Path, fake_github: FakeGithub, jerusalem_time: None) -> Generator[Scene]:
    """The scene in a git checkout, after the pass that opened the checks of the week from 2026-09-20,
    with two repairs of the week from 2026-09-27 on `src/app.py` and one escalated finding on it, of work
    item 90. Three repairs also change the test file and `uv.lock`, a file of `ignored_paths`."""
    scenes = opened_scene(git_checkout, fake_github)
    scene = next(scenes)
    repair(scene, 41, [APP, "tests/test_app.py", "uv.lock"], IN_THE_WEEK)
    repair(scene, 42, [APP, "tests/test_app.py", "uv.lock"], IN_THE_WEEK + DAY)
    repair(scene, 43, ["tests/test_app.py", "uv.lock"], IN_THE_WEEK + DAY)
    escalated_finding(scene, APP, IN_THE_WEEK + 2 * DAY)
    yield scene
    scenes.close()


def direction_issues(scene: Scene) -> list[tuple[str, str | None]]:
    """The title and the Source line of each direction issue on the fake GitHub."""
    return [
        (title, parse_body(body).source)
        for number, (title, body) in scene.github.issues.items()
        if DIRECTION_LABEL in scene.github.labels[number]
    ]


def test_three_problems_of_the_week_on_a_file_open_its_direction_check_once(problem_scene: Scene) -> None:
    problem_scene.monitor(NEXT_REPORT_PASS)
    assert direction_issues(problem_scene) == [(f"Check the direction of {APP}", "repeated-problems")]
    (direction_body,) = (body for title, body in problem_scene.github.issues.values() if APP in title)
    assert parse_body(direction_body).why == (
        f"3 problems on {APP} since 2026-09-26 21:00 UTC: the escape repairs #41, #42, and 1 escalated defect"
    )
    assert opened_week(problem_scene) == "2026-09-27"
    problem_scene.monitor(NEXT_REPORT_PASS + DAY)
    assert len(problem_scene.github.issues) == 1


def test_a_second_escalated_finding_of_one_defect_counts_no_second_problem(problem_scene: Scene) -> None:
    """A second reviewer run of work item 90 reports the defect of the escalated finding on the file again."""
    run = {"id": 92, "work_item_id": 90, "page": 0, "review_number": 2, "status": "ok"}
    insert(
        problem_scene.connection,
        "review_runs",
        VALID_ROWS["review_runs"] | run | {"recorded_at": utc_text(IN_THE_WEEK + 3 * DAY)},
    )
    insert(problem_scene.connection, "review_findings", VALID_ROWS["review_findings"] | {"run_id": 92, "path": APP})
    problem_scene.monitor(NEXT_REPORT_PASS)
    (direction_body,) = (body for title, body in problem_scene.github.issues.values() if APP in title)
    assert parse_body(direction_body).why == (
        f"3 problems on {APP} since 2026-09-26 21:00 UTC: the escape repairs #41, #42, and 1 escalated defect"
    )


def test_a_failed_opening_leaves_the_week_and_the_next_pass_opens_again(
    problem_scene: Scene, fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.writes_fail = True
    problem_scene.monitor(NEXT_REPORT_PASS)
    assert (
        "health: could not open the direction checks of the week, the next pass tries again" in capsys.readouterr().out
    )
    assert (problem_scene.github.issues, opened_week(problem_scene)) == ({}, "2026-09-20")
    fake_github.writes_fail = False
    problem_scene.monitor(NEXT_REPORT_PASS)
    assert direction_issues(problem_scene) == [(f"Check the direction of {APP}", "repeated-problems")]
    assert opened_week(problem_scene) == "2026-09-27"


def test_a_week_whose_report_an_earlier_release_filed_opens_no_checks_again(problem_scene: Scene) -> None:
    """The step of an earlier release opened the checks when it filed the week's report, and wrote only
    the row `weekly report`."""
    problem_scene.connection.execute("DELETE FROM health_cursors WHERE source = ?", (REPEATED_PROBLEMS_CURSOR,))
    put_week(problem_scene, REPORT_CURSOR, "2026-09-27")
    problem_scene.monitor(NEXT_REPORT_PASS)
    assert (direction_issues(problem_scene), opened_week(problem_scene)) == ([], None)
    problem_scene.monitor(NEXT_REPORT_PASS + timedelta(weeks=1))
    assert opened_week(problem_scene) == "2026-10-04"


def test_the_problems_before_the_close_of_the_file_s_direction_issue_fire_nothing(problem_scene: Scene) -> None:
    body = item_body(ItemText(why="an earlier check", where=APP, source="sequence"))
    number = problem_scene.github.create_issue(
        "acme/widget", NewIssue(title="an earlier check", body=body, labels=(DIRECTION_LABEL,)), CALL_TIMEOUT
    ).number
    problem_scene.close(number, "completed", IN_THE_WEEK + DAY / 2)
    problem_scene.monitor(NEXT_REPORT_PASS)
    assert direction_issues(problem_scene) == [("an earlier check", "sequence")]
    assert opened_week(problem_scene) == "2026-09-27"


def test_a_dry_run_prints_the_direction_check_it_would_open(
    problem_scene: Scene, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    problem_scene.monitor(NEXT_REPORT_PASS, dry_run=True)
    printed = capsys.readouterr().out
    assert f"health: would open a direction check: signal repeated-problems fired on {APP}: 3 problems" in printed
    assert direction_issues(problem_scene) == []
