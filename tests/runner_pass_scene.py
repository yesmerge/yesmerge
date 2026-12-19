"""The scene of the tests of `yesmerge runner pass`: the registered checkout, the `scene` fixture and
the helpers that read the printed lines and the logs of a pass. A clone of a bare `origin` stands in
for the project, whose open PRs and backlog issues each test adds. Fakes stand in for the Claude CLI,
GitHub, the process table, the kernel's memory readings and the desktop banner, so no test starts or
stops a real session. `conftest.py` loads this module as a plugin, so each test file gets the fixtures
`checkout` and `scene`."""

import os
import re
import sqlite3
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import (
    FakeClaude,
    FakeGithub,
    MakeRepository,
    RegisteredCheckout,
    change_settings,
    registered,
    response_line,
    write_transcript,
)
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.domain.backlog import ItemText, item_body
from yesmerge.models.github import BACKLOG_LABEL
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.usage import TokenCounts
from yesmerge.models.work import AcquiredBy, Claim, Intake, NewWorkItem, Outcome
from yesmerge.store.connection import open_database
from yesmerge.store.launch_notes import put_launch_note
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text
from yesmerge.store.work import add_work_item, claim, end_lease

#: The fixtures that every test of the pass uses.
SCENE_FIXTURES = (
    "guarded",
    "fake_claude",
    "fake_github",
    "fake_desktop",
    "claude_home",
    "own_process_table",
    "midday_time",
    "machine",
    "usage_allows",
)

YESMERGE_TOML = """
[project]
worktrees_root = '{root}'

[runner]
worker_model = "echo claude-opus-5-5"
"""
#: The intake of a work item at tier auto.
TIER_AUTO = Intake(tier="auto", criterion="criterion 1")
#: The seconds that a step, the pass of a project or a launch took.
SECONDS = r"took \d+\.\d s"
#: The text of a line that holds only the seconds of a step or of the pass of a project.
SECONDS_LINE = rf"[^:]+: (?:\S+ )?{SECONDS}$"
#: A line of a pass other than a `SECONDS_LINE`, whose group holds the line without the local time and
#: without the seconds of a launch.
PASS_LINE = re.compile(rf"^\d\d:\d\d (?!{SECONDS_LINE})(.*?)(?:; {SECONDS})?$")
#: A dry-run line of the supervisor step about a subject that the step leaves alone.
LEFT_ALONE = re.compile(r'^supervisor: .* is ".*": (nothing to do|no action yet)$')
ENDED = "the worker ended without a PR"
#: How long ago `Scene.ended_without_a_pr` starts its work item, before the start of a `Scene.lease`.
EARLIER_ITEM_AGE = timedelta(hours=3)
#: How long ago `Scene.note` writes a note.
NOTE_AGE = timedelta(minutes=5)


@pytest.fixture
def pass_checkout(  # noqa: PLR0913
    tmp_path: Path, make_repository: MakeRepository, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> Generator[RegisteredCheckout]:
    """The registered primary checkout, a clone of a bare `origin`, as the current folder. A plugin
    cannot override `repository_folder` of `conftest`, so the fixture registers the clone itself."""
    checkout = make_repository.cloned(tmp_path, {"README.md": "# widget\n"})
    (checkout / "yesmerge.toml").write_text(YESMERGE_TOML.format(root=tmp_path / "worktrees"))
    with registered(checkout, monkeypatch) as opened:
        change_settings("acme/widget", {"runner_enabled": True, "backlog_auto_start": True})
        yield opened


@pytest.fixture
def checkout(pass_checkout: RegisteredCheckout) -> Path:
    return pass_checkout.folder


@dataclass(frozen=True)
class Scene:
    """The project's database, and the fakes of GitHub and the Claude CLI with its transcripts."""

    database: sqlite3.Connection
    github: FakeGithub
    claude: FakeClaude
    claude_home: Path
    checkout: Path

    def work_item(self, branch: str) -> None:
        add_work_item(self.database, NewWorkItem(project_id=1, branch=branch, intake=TIER_AUTO, at=datetime.now(UTC)))

    def add_closed_work_item(self, branch: str, outcome: Outcome, *, closed_after_the_note: bool) -> None:
        """A work item of the branch that closed as `outcome` a minute after or before the note that
        `note` writes."""
        self.work_item(branch)
        offset = timedelta(minutes=1) if closed_after_the_note else -timedelta(minutes=1)
        closed = utc_text(datetime.now(UTC) - NOTE_AGE + offset)
        self.database.execute(
            "UPDATE work_items SET closed_at = ?, outcome = ? WHERE branch = ?", (closed, outcome, branch)
        )

    def ended_without_a_pr(self, branch: str) -> None:
        """A work item of the branch that closed as dropped without a PR, and started before the work
        item that a later `lease` opens, so that the item of the lease is the branch's newest."""
        started = datetime.now(UTC) - EARLIER_ITEM_AGE
        add_work_item(self.database, NewWorkItem(project_id=1, branch=branch, intake=TIER_AUTO, at=started))
        self.database.execute(
            "UPDATE work_items SET closed_at = ?, outcome = 'dropped' WHERE branch = ?",
            (utc_text(datetime.now(UTC)), branch),
        )

    def lease(  # noqa: PLR0913
        self, branch: str, session: str, acquired_by: AcquiredBy, *, ended: bool, intake: Intake = TIER_AUTO
    ) -> None:
        """A lease of the branch that started two hours ago, bound to `session`, ended an hour ago
        when `ended`. A new work item of the branch has the intake `intake`."""
        now = datetime.now(UTC)
        started = now - timedelta(hours=2)
        request = Claim(
            project_id=1, branch=branch, session_id=session, acquired_by=acquired_by, at=started, intake=intake
        )
        opened = claim(self.database, request)
        if ended:
            end_lease(self.database, opened, "session-gone", now - timedelta(hours=1))

    def respond(self, session: str, text: str, ago: timedelta = timedelta(minutes=1)) -> None:
        """The session's last response ends with `text`, `ago` before now."""
        at = datetime.now(UTC) - ago
        write_transcript(self.claude_home, session, [response_line(f"m-{session}", "m", at, TokenCounts(), text)])

    def answer_the_human(self, session: str) -> None:
        """The session answers a question of the human after its last response, and ends the turn at
        `GATE: reply`."""
        reply = response_line(f"m-{session}-reply", "m", datetime.now(UTC), TokenCounts(), "Yes.\nGATE: reply")
        write_transcript(self.claude_home, session, [reply])

    def note(self, branch: str, kind: LaunchNoteKind) -> None:
        since = datetime.now(UTC) - NOTE_AGE
        row = LaunchNote(project_id=1, branch=branch, kind=kind, reason="the cap", since=since)
        put_launch_note(self.database, row)

    def file_issue(
        self, number: int, *labels: str, after: tuple[int, ...] = (), not_before: datetime | None = None
    ) -> None:
        """A backlog issue, which carries the mark and `labels`."""
        text = ItemText(why="because", where="a.py", source="a test", after=after, not_before=not_before)
        self.github.issues[number] = (f"Issue {number}", item_body(text))
        self.github.labels[number] = [BACKLOG_LABEL, *labels]

    def open_pull_requests(self, *branches: str) -> None:
        """An open PR at tier auto on each branch, numbered from 1 in the order of `branches`, each
        with its work item and with no worker, so that each reads orphaned."""
        for number, branch in enumerate(branches, start=1):
            self.github.add(number, branch, "OPEN", labels=["tier:auto"])
            self.work_item(branch)

    def leases(self) -> list[tuple[object, ...]]:
        return self.database.execute(
            "SELECT branch, session_id, acquired_by, end_reason FROM leases "
            "JOIN work_items ON work_items.id = work_item_id ORDER BY leases.id"
        ).fetchall()


@pytest.fixture
def scene(  # noqa: PLR0913
    pass_checkout: RegisteredCheckout, fake_github: FakeGithub, fake_claude: FakeClaude, claude_home: Path
) -> Scene:
    return Scene(pass_checkout.connection, fake_github, fake_claude, claude_home, pass_checkout.folder)


#: The first words of the lines of the sampler, the Codex reader, the tailer, the footprint log, the
#: cache prune and the pacing.
PASS_STEPS = (
    "the sampler: ",
    "the Codex reader: ",
    "the Gemini reader: ",
    "the tailer: ",
    "the job check: ",
    "the footprint log: ",
    "the cache prune: ",
    "the pacing: ",
)


def printed(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[str]:
    capsys.readouterr()
    assert main(["runner", "pass", *arguments]) == 0
    return capsys.readouterr().out.splitlines()


def passed(capsys: pytest.CaptureFixture[str], *arguments: str) -> list[str]:
    """The lines of a pass that start with the local time, without it, without the heading of the
    one project, without the lines of the steps of `PASS_STEPS`,
    and without the dry-run lines of the supervisor step about a subject it leaves alone."""
    lines = [match[1] for line in printed(capsys, *arguments) if (match := PASS_LINE.match(line))]
    return [
        line
        for line in lines
        if line != "the pass: acme/widget" and not line.startswith(PASS_STEPS) and not LEFT_ALONE.match(line)
    ]


def add_checkout(tmp_path: Path, make_repository: MakeRepository, repo: str, config_text: str) -> Path:  # noqa: PLR0913
    """Register another project, whose `main` holds only `yesmerge.toml`."""
    folder = tmp_path / repo.replace("/", "-")
    folder.mkdir()
    checkout = make_repository.cloned(folder, {"yesmerge.toml": config_text})
    with open_database() as connection:
        add_project(connection, repo, checkout)
    return checkout


def fill_the_board(scene: Scene) -> None:
    """#5 on feature/5, #8 on fix/old and #9 on hotfix read orphaned, and #6 on feature/6 reads in
    review, since a live worker runs it. The runner's worker of backlog/43 runs a turn, and issue #44
    waits at tier auto, #45 at tier human."""
    scene.github.add(5, "feature/5", "OPEN", labels=["tier:auto"])
    scene.github.add(6, "feature/6", "OPEN", labels=["tier:auto"])
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.github.add(8, "fix/old", "OPEN", datetime.now(UTC) - timedelta(days=3), labels=["tier:auto"])
    for branch in ("feature/5", "feature/6", "hotfix", "fix/old"):
        scene.work_item(branch)
    for number in (43, 44, 45):
        scene.file_issue(number)
    scene.lease("backlog/43", "worker-43", "runner", ended=False)
    scene.claude.list_session("worker-43", "background", os.getpid(), "work0043")
    scene.claude.sessions[-1] |= {"status": "busy"}
    scene.respond("worker-43", "The tests run.")
    scene.lease("feature/6", "worker-6", "runner", ended=False)
    scene.claude.list_session("worker-6", "background", os.getpid(), "work0006")


def hold_hotfix(scene: Scene) -> None:
    hold = {"work_item_id": 1, "decision": "hold", "said_at": "2026-09-26T07:00:00.000000+00:00", "words": ""}
    insert(
        scene.database, "approvals", hold | {"said_in_session": "", "head_sha": None, "recorded_at": hold["said_at"]}
    )


def resumed_session(arguments: list[str]) -> str | None:
    """The session that the `claude --bg` arguments resume, or None for a fresh worker."""
    return arguments[arguments.index("--resume") + 1] if "--resume" in arguments else None


def a_worker_resting_on_pr_9(scene: Scene, rested: timedelta, acquired_by: AcquiredBy = "runner") -> None:
    """The worker of #9 holds its lease, rests for `rested` after a turn that ended with no turn-end line,
    and its SessionEnd hook ends the lease when `claude stop` stops it."""
    scene.github.add(9, "hotfix", "OPEN", labels=["tier:auto"])
    scene.work_item("hotfix")
    scene.lease("hotfix", "worker-9", acquired_by, ended=False)
    scene.claude.list_session("worker-9", "background", os.getpid(), "work0009")
    scene.claude.end_the_turn("worker-9")
    scene.respond("worker-9", "I stopped here.", rested)

    def end_the_session_as_the_hook_does(short_id: str) -> None:
        scene.database.execute(
            "UPDATE leases SET ended_at = ?, end_reason = 'session-end' WHERE session_id = ? AND ended_at IS NULL",
            (utc_text(datetime.now(UTC)), "worker-9"),
        )
        scene.database.commit()
        scene.claude.sessions.clear()

    scene.claude.on_stop = end_the_session_as_the_hook_does
