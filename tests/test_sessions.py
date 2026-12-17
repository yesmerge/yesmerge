"""`yesmerge sessions`: each live session of the session list, with the work item it holds, its
start and last activity in local time, and its last turn-end line. A fake stands in for the Claude
CLI, and a temporary folder for its files."""

import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import FakeClaude, exited_pid, response_line, write_transcript

from yesmerge.cli import main
from yesmerge.models.usage import TokenCounts
from yesmerge.models.work import Claim, Intake
from yesmerge.store.work import claim

pytestmark = pytest.mark.usefixtures("jerusalem_time")


def test_the_live_sessions_are_listed_with_their_work_item_activity_and_turn_end_line(  # noqa: PLR0913
    fake_claude: FakeClaude, claude_home: Path, connection: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_claude.list_session("interactive-1", "interactive", os.getpid())
    fake_claude.list_session("background-1", "background", os.getpid(), "bg000001")
    fake_claude.list_session("background-2", "background", exited_pid(), "bg000002")
    intake = Intake(tier="auto", criterion="criterion 1: a task")
    request = Claim(
        project_id=1,
        branch="feature",
        session_id="interactive-1",
        acquired_by="human",
        at=datetime.now(UTC),
        intake=intake,
    )
    claim(connection, request)
    said_at = datetime(2026, 9, 24, 16, 19, tzinfo=UTC)
    write_transcript(
        claude_home,
        "interactive-1",
        [response_line("msg_1", "claude-opus-5-5", said_at, TokenCounts(), "Merged.\n\nGATE: done")],
    )
    (claude_home / "jobs" / "bg000001").mkdir(parents=True)
    (claude_home / "jobs" / "bg000001" / "timeline.jsonl").write_text('{"at": "2026-09-24T16:30:00Z"}\n')
    assert main(["sessions"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        'session interactive-1, interactive, "interactive worker"',
        "  work item      feature of acme/widget",
        "  started        2026-09-21 17:13",
        "  last activity  2026-09-24 19:19",
        "  last turn end  GATE: done",
        'session background-1, background, "background worker"',
        "  work item      none",
        "  started        2026-09-21 17:13",
        "  last activity  2026-09-24 19:30",
        "  last turn end  none",
    ]


@pytest.mark.usefixtures("fake_claude", "claude_home", "connection")
def test_no_live_session_is_said(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["sessions"]) == 0
    assert capsys.readouterr().out == "no live session\n"
