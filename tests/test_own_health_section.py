"""The `[health]` section of YesMerge's own `yesmerge.toml`: each source reads the lines that YesMerge's
writers log beside the database, with each line's level and the signature that its issue carries."""

import shlex
from datetime import UTC, datetime
from pathlib import Path

import pytest

from yesmerge import entry
from yesmerge.cli import command_parser
from yesmerge.cli.health_monitor import HEALTH_LOG, _HealthLogLine  # pyright: ignore[reportPrivateUsage]
from yesmerge.cli.supervisor import SUPERVISOR_LOG, _LogLine  # pyright: ignore[reportPrivateUsage]
from yesmerge.config.files import load_toml_model
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL
from yesmerge.domain.health import signature_text
from yesmerge.domain.supervision import State
from yesmerge.hooks.guard import GUARD_LOG, judged
from yesmerge.hooks.session_end import logged_failure
from yesmerge.models.github import DroppedItem
from yesmerge.notices import NOTICES_LOG, _FailedSend  # pyright: ignore[reportPrivateUsage]
from yesmerge.origins import log_sources
from yesmerge.project import HealthSection, ProjectConfig
from yesmerge.store.dropped_github_items import GithubRead, log_dropped_items
from yesmerge.store.logs import append_log_line, log_folder
from yesmerge.store.masked_github_texts import GithubWrite, log_masked_text
from yesmerge.store.quarantine_flags import QuarantineFlagLine, log_quarantine_flag
from yesmerge.store.runner_errors import RUNNER_ERRORS_LOG, log_runner_error
from yesmerge.store.tool_runs import EndedRun, RunPurpose, log_ended_run, log_spent_retries

ROOT = Path(__file__).parent.parent
NOW = datetime(2026, 10, 18, 5, 0, tzinfo=UTC)
#: A call that the guard cannot read, whose input pydantic copies into the error.
UNREADABLE_CALL = b'{"cwd": "/Users/x/dev/wt"}'
TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/Users/x/src/yesmerge/cli/usage.py", line 12, in sample\n'
    "    limits = answer['rate_limits']\n"
    "KeyError: 'rate_limits'\n"
)


@pytest.fixture
def own_section(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> HealthSection:
    """YesMerge's own section, with a home folder whose database is the test's own, so that the
    writers log where the section reads."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    # `Path.expanduser` reads `USERPROFILE` on Windows, not `HOME`.
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("YESMERGE_DB", str(home / ".local" / "state" / "yesmerge" / "yesmerge.db"))
    section = load_toml_model(ROOT / "yesmerge.toml", ProjectConfig).health
    assert section is not None
    return section


def read_every_file(section: HealthSection) -> list[tuple[str, str, str]]:
    """The source, the level and the signature of each record that each file source reads from the
    start of its files."""
    found: list[tuple[str, str, str]] = []
    for source in section.sources:
        if source.kind == "command":
            continue
        reading = log_sources.read(source, "{}" if source.kind == "jsonl" else "0", NOW, ROOT)
        found += [(source.name, r.level, signature_text(r, source.message_pattern)) for r in reading.records]
    return found


def test_each_source_reads_the_level_and_the_message_of_its_log(own_section: HealthSection) -> None:
    log_runner_error("acme/widget", "HTTP 502 after 30 s")
    with logged_failure("stop"):
        raise KeyError("rate_limits")
    failed_send = _FailedSend(repo="acme/widget", item_key="k", channel="Slack line", error="HTTP 500")
    append_log_line(NOTICES_LOG, NOW, "ERROR", failed_send)
    for level, result in (("INFO", "done"), ("ERROR", "`gh pr view 7` exited 1")):
        line = _LogLine(project="acme/widget", branch="b", state=State.CAPPED, action="act", result=result)
        append_log_line(SUPERVISOR_LOG, NOW, level, line)
    append_log_line(GUARD_LOG, NOW, "ERROR", judged(UNREADABLE_CALL, consume=False).line)
    entry.append_guard_error(NOW, "ImportError: no module")
    reviewer = RunPurpose(name="the codex reviewer run", pr=12)
    # A run killed by SIGTERM, because the `signal` module of Windows names no SIGKILL.
    for end in ("exit", "timeout"):
        log_ended_run(EndedRun(program="codex", purpose=reviewer, end=end, exit_status=-15, duration_s=60, limit_s=60))
    log_spent_retries(reviewer, ["timeout", "timeout"], Path("/x/codex.log"))
    for level, message in (("WARNING", "removed the flag of /x/0.169.0/rg"), ("CRITICAL", "/x/0.169.0/rg kept it")):
        log_quarantine_flag(QuarantineFlagLine(program="codex", file="/x/0.169.0/rg", message=message), level)
    stranger = DroppedItem(id=4056221655, author="stranger", author_role="CONTRIBUTOR")
    log_dropped_items(GithubRead(repo="acme/widget", number=7, read="conversation_comments"), [stranger])
    log_masked_text(GithubWrite(repo="acme/widget", write="add_comment", target=7), ("the home folder",))
    unrouted = _HealthLogLine(project="acme/widget", event="notice unrouted", detail="no URL in NTFY_TOPIC_URL")
    append_log_line(HEALTH_LOG, NOW, "WARNING", unrouted)
    filed = _HealthLogLine(project="acme/widget", event="issue filed", detail="#12, signature abcdef")
    append_log_line(HEALTH_LOG, NOW, "INFO", filed)
    unwritten = "yesmerge: the runner's error log could not be written: [Errno 28] No space left on device"
    unwritten_run = "yesmerge: the log of tool runs could not be written: [Errno 28] No space left on device"
    unwritten_flag = "yesmerge: the log of quarantine flags could not be written: [Errno 28] No space left on device"
    unwritten_drop = (
        "yesmerge: the log of dropped GitHub items could not be written: [Errno 28] No space left on device"
    )
    unwritten_mask = "yesmerge: the log of masked GitHub texts could not be written: [Errno 28] No space left on device"
    stderr = (
        f"yesmerge: msoikis/devcycle: HTTP 502\nyesmerge: HTTP 503\nthe Keychain sign-in failed\n{unwritten}\n"
        f"{unwritten_run}\n{unwritten_flag}\n{unwritten_drop}\n{unwritten_mask}\n{TRACEBACK}"
    )
    (log_folder() / "runner.err.log").write_text(stderr, encoding="utf-8")
    (log_folder() / "dashboard.err.log").write_text(
        f'127.0.0.1 - "GET /board HTTP/1.1" 500 -\n{TRACEBACK}', encoding="utf-8"
    )
    assert read_every_file(own_section) == [
        ("runner-errors", "ERROR", "acme/widget: HTTP <n> after <n> s"),
        ("hooks", "ERROR", "stop: KeyError: 'rate_limits'"),
        ("notices", "ERROR", "acme/widget: HTTP <n>"),
        ("supervisor", "INFO", "acme/widget: done"),
        ("supervisor", "ERROR", "acme/widget: `gh pr view <n>` exited <n>"),
        (
            "guard",
            "ERROR",
            "guard: ValidationError: <n> validation errors for ToolCall; session_id; Field required; tool_name; "
            "Field required",
        ),
        ("guard", "ERROR", "guard: ImportError: no module"),
        (
            "tool-runs",
            "WARNING",
            "codex: `codex` for the codex reviewer run of PR #<n> was killed by SIGTERM after <n> s",
        ),
        (
            "tool-runs",
            "WARNING",
            "codex: `codex` for the codex reviewer run of PR #<n> did not finish within <n> s, so YesMerge killed it",
        ),
        (
            "tool-runs",
            "ERROR",
            "the codex reviewer run of PR #<n> failed, and its retry rule allows no other run; the runs ended: timeout, timeout",
        ),
        ("quarantine-flags", "WARNING", "codex: removed the flag of <path>"),
        ("quarantine-flags", "CRITICAL", "codex: <path> kept it"),
        ("dropped-github-items", "WARNING", "acme/widget: conversation_comments dropped an item by a CONTRIBUTOR"),
        ("masked-github-texts", "WARNING", "acme/widget: add_comment masked the home folder"),
        ("health", "WARNING", "acme/widget: no URL in NTFY_TOPIC_URL"),
        ("health", "INFO", "acme/widget: #<n>, signature abcdef"),
        (
            "runner-stderr",
            "ERROR",
            "runner.err.log: yesmerge: the runner's error log could not be written: [Errno <n>] No space left on device",
        ),
        (
            "runner-stderr",
            "ERROR",
            "runner.err.log: yesmerge: the log of tool runs could not be written: [Errno <n>] No space left on device",
        ),
        (
            "runner-stderr",
            "ERROR",
            "runner.err.log: yesmerge: the log of quarantine flags could not be written: [Errno <n>] No space left on "
            "device",
        ),
        (
            "runner-stderr",
            "ERROR",
            "runner.err.log: yesmerge: the log of dropped GitHub items could not be written: [Errno <n>] No space left "
            "on device",
        ),
        (
            "runner-stderr",
            "ERROR",
            "runner.err.log: yesmerge: the log of masked GitHub texts could not be written: [Errno <n>] No space left "
            "on device",
        ),
        ("runner-stderr", "ERROR", "runner.err.log: KeyError: 'rate_limits'"),
        ("dashboard-stderr", "ERROR", "dashboard.err.log: KeyError: 'rate_limits'"),
    ]


def test_a_line_logged_before_the_levels_reads_without_one(own_section: HealthSection) -> None:
    """The step keeps no record outside the error and warning levels, so it ignores such a line."""
    path = log_folder() / f"{RUNNER_ERRORS_LOG}-2026-10.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(
        '{"at": "2026-10-01T00:00:00.000000+00:00", "project": null, "error": "an old failure"}\n', encoding="utf-8"
    )
    assert read_every_file(own_section) == [("runner-errors", "", "an old failure")]


def test_each_command_source_runs_a_command_that_the_parser_takes(own_section: HealthSection) -> None:
    commands = [source.run for source in own_section.sources if source.kind == "command"]
    assert commands == [
        "yesmerge health contract-tests",
        "yesmerge health agent-cli-upgrades",
        "yesmerge health agent-cli-sign-ins",
        "yesmerge health public-texts --replace",
        "uv run --no-sync python scripts/save_traffic.py",
    ]
    for run in commands[:-1]:
        assert run is not None
        program, *arguments = shlex.split(run)
        parsed = command_parser().parse_args([*arguments, "--since", NOW.isoformat()])
        assert (program, parsed.command, parsed.action, parsed.since) == ("yesmerge", "health", arguments[1], NOW)
    assert (ROOT / "scripts" / "save_traffic.py").is_file()


def test_the_issue_of_a_failed_sign_in_and_of_a_file_that_fails_its_signature_check_waits_for_the_human(
    own_section: HealthSection,
) -> None:
    labels = {source.name: source.labels for source in own_section.sources if source.labels}
    assert labels == {"quarantine-flags": (HUMAN_ACTION_LABEL,), "agent-cli-sign-ins": (HUMAN_ACTION_LABEL,)}
