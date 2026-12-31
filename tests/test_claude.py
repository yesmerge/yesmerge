import json
import os
import re
import sys
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import CALL_TIMEOUT, REMOTE_CONTROL_ID, exited_pid, session_file_text
from platform_marks import only_on_posix
from programs import write_program

from yesmerge.models import HEADLESS_PERMISSION_MODE, ClaudeSession, YesMergeError
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import claude, transcripts
from yesmerge.origins.child_processes import shown_command
from yesmerge.origins.claude import install_plugin, plugin_row
from yesmerge.origins.command import CommandTimedOutError

#: The row of the plugin and one built-in row of `claude plugin list --json`, recorded on 2026-12-16
#: with Claude Code 2.1.348 in a folder whose settings do not enable the plugin, trimmed.
RECORDED_PLUGIN_LIST = """[
  {"id": "yesmerge@yesmerge", "version": "6948db36659f", "scope": "project", "enabled": false,
   "installPath": "/Users/alex/.claude/plugins/cache/yesmerge/yesmerge/6948db36659f",
   "projectPath": "/Users/alex/dev/acme/shop-app", "projectEnabled": false},
  {"id": "cc-plugin-privacy@builtin", "version": "unknown", "scope": "user", "enabled": true,
   "displayName": "Privacy", "category": "security", "defaultEnabled": true}
]"""
#: Rows of `claude agents --json` recorded on this machine on 2026-09-25, one of each shape. The
#: waiting row is the wedge probe of 2026-09-23, rebuilt from its job state and from the fields the
#: stalled-worker-recovery spec recorded for a session held on a permission prompt.
RECORDED_SESSION_LIST = """[
  {"id": "35383413", "cwd": "/Users/alex/dev/acme/shop-app-worktrees/programme-board/T1",
   "kind": "background", "startedAt": 1788579440887, "sessionId": "35383413-4d9b-4310-b013-556a426977d2",
   "name": "programme-board/T1", "state": "blocked"},
  {"pid": 23040, "cwd": "/Users/alex/dev/acme/shop-app", "kind": "interactive",
   "startedAt": 1790170202385, "sessionId": "659e4c87-0e05-4375-84bf-8841fe31e7e2",
   "name": "Dev cycle data model infrastructure", "status": "busy"},
  {"pid": 29883, "id": "5cd168d0", "cwd": "/Users/alex/dev/acme/shop-app-worktrees/review-arm-rulings",
   "kind": "background", "startedAt": 1790283132433, "sessionId": "5cd168d0-f3e3-49b0-81a4-ee4d60db9532",
   "name": "review-arm-rulings", "status": "idle", "state": "blocked"},
  {"pid": 51514, "id": "b647c6c8", "cwd": "/private/tmp/wedge-probe-cwd", "kind": "background",
   "startedAt": 1790141275058, "sessionId": "b647c6c8-dbc6-4c5c-a60d-e2b11b3b0cfc", "name": "wedge-probe",
   "status": "waiting", "waitingFor": "permission prompt", "state": "working"}
]"""

#: The job timeline of `review-arm-rulings`, recorded on this machine on 2026-09-25, with the
#: text of its last line shortened.
RECORDED_TIMELINE = (
    '{"at":"2026-09-24T20:52:19.583Z","state":"working","detail":"Checking merge gate status for PR 709","text":""}\n'
    '{"at":"2026-09-24T20:55:07.564Z","state":"working","detail":"checking PR #709 status","text":""}\n'
    '{"at":"2026-09-24T20:55:49.770Z","state":"blocked","detail":"PR #709 ready for approval","text":"GATE: approval"}\n'
)
LAST_RECORDED_PROGRESS = datetime(2026, 9, 24, 20, 55, 49, 770000, tzinfo=UTC)


@pytest.mark.parametrize(
    ("session_id", "expected"),
    [
        (
            "35383413-4d9b-4310-b013-556a426977d2",
            {"short_id": "35383413", "kind": "background", "pid": None, "state": "blocked", "status": None},
        ),
        (
            "659e4c87-0e05-4375-84bf-8841fe31e7e2",
            {"short_id": None, "kind": "interactive", "pid": 23040, "state": None, "status": "busy"},
        ),
        (
            "5cd168d0-f3e3-49b0-81a4-ee4d60db9532",
            {
                "short_id": "5cd168d0",
                "kind": "background",
                "pid": 29883,
                "status": "idle",
                "started_at": datetime(2026, 9, 24, 20, 52, 12, 433000, tzinfo=UTC),
                "cwd": Path("/Users/alex/dev/acme/shop-app-worktrees/review-arm-rulings"),
            },
        ),
        ("b647c6c8-dbc6-4c5c-a60d-e2b11b3b0cfc", {"status": "waiting", "waiting_for": "permission prompt"}),
    ],
    ids=["background-without-process", "interactive", "background-with-process", "waiting"],
)
def test_each_recorded_row_reads_as_a_session(session_id: str, expected: dict[str, object]) -> None:
    sessions = {session.session_id: session for session in claude.parse_session_list(RECORDED_SESSION_LIST)}
    assert {field: getattr(sessions[session_id], field) for field in expected} == expected


@pytest.mark.parametrize(
    "output",
    [
        "not json",
        '{"sessionId": "a"}',
        '[{"name": "x", "kind": "interactive", "cwd": "/", "startedAt": 1}]',
        '[{"sessionId": "a", "name": "x", "kind": "remote", "cwd": "/", "startedAt": 1}]',
        '[{"sessionId": "a", "name": "x", "kind": "interactive", "cwd": "/", "startedAt": 1, "pid": 0}]',
    ],
    ids=["not-json", "not-a-list", "no-session-id", "unknown-kind", "pid-zero"],
)
def test_an_unreadable_session_list_raises_an_error_that_names_the_command(output: str) -> None:
    with pytest.raises(YesMergeError, match=re.escape("`claude agents --json` printed what this YesMerge cannot")):
        claude.parse_session_list(output)


#: The short id of the background session whose timeline a test writes.
TIMELINE_SHORT_ID = "5cd168d0"


def write_timeline(jobs_root: Path, timeline: str) -> Path:
    path = jobs_root / TIMELINE_SHORT_ID / "timeline.jsonl"
    path.parent.mkdir()
    path.write_text(timeline)
    return path


@pytest.mark.parametrize(
    ("timeline", "expected"),
    [
        (RECORDED_TIMELINE, LAST_RECORDED_PROGRESS),
        (RECORDED_TIMELINE + '{"at":"2026-09-24T20:56', LAST_RECORDED_PROGRESS),
        (RECORDED_TIMELINE + "\n\n", LAST_RECORDED_PROGRESS),
        ("", None),
        ("\n\n", None),
    ],
    ids=["recorded", "half-written-last-line", "trailing-blank-lines", "empty", "blank-lines-only"],
)
def test_the_last_progress_is_the_time_of_the_last_complete_timeline_line(
    tmp_path: Path, timeline: str, expected: datetime | None
) -> None:
    write_timeline(tmp_path, timeline)
    assert claude.last_progress_at(TIMELINE_SHORT_ID, tmp_path) == expected


def test_a_session_without_a_timeline_has_no_last_progress(tmp_path: Path) -> None:
    assert claude.last_progress_at("b647c6c8", tmp_path) is None


#: Two moments of a session's activity, the earlier first.
EARLIER = datetime(2026, 10, 31, 8, 0, tzinfo=UTC)
LATER = EARLIER + timedelta(minutes=5)


@pytest.mark.parametrize(
    ("last_record", "last_progress", "expected"),
    [
        (EARLIER, LATER, LATER),
        (LATER, EARLIER, LATER),
        (EARLIER, None, EARLIER),
        (None, LATER, LATER),
        (None, None, None),
    ],
    ids=["progress-later", "record-later", "record-only", "progress-only", "neither"],
)
def test_the_last_activity_is_the_later_of_the_last_record_and_the_last_progress(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    last_record: datetime | None,
    last_progress: datetime | None,
    expected: datetime | None,
) -> None:
    session = claude.parse_session_list(RECORDED_SESSION_LIST)[2]

    def recorded(_session_id: str) -> datetime | None:
        return last_record

    def progressed(_session: ClaudeSession) -> datetime | None:
        return last_progress

    monkeypatch.setattr(transcripts, "last_record_at", recorded)
    monkeypatch.setattr(claude, "last_progress_of", progressed)
    assert claude.last_activity(session) == expected


@pytest.mark.parametrize(
    "line",
    ["not json", '{"state":"working"}', '{"at":"2026-09-24T20:55:49"}', '["2026-09-24T20:55:49Z"]'],
    ids=["not-json", "no-time", "time-without-zone", "not-an-object"],
)
def test_an_unreadable_timeline_line_raises_an_error_that_names_the_file_and_the_line(
    tmp_path: Path, line: str
) -> None:
    timeline = write_timeline(tmp_path, RECORDED_TIMELINE + line + "\n")
    with pytest.raises(YesMergeError, match=re.escape(f"{timeline}, line 4: a record this YesMerge cannot read")):
        claude.last_progress_at(TIMELINE_SHORT_ID, tmp_path)


def list_one_session(monkeypatch: pytest.MonkeyPatch, pid: int | None) -> None:
    """Make the session list print one background session, `listed`, with the given process."""
    row = {"sessionId": "listed", "name": "widget/T1", "kind": "background", "cwd": "/", "startedAt": 1, "pid": pid}

    def print_session_list(command: Sequence[str], timeout: float) -> str:
        return json.dumps([row])

    monkeypatch.setattr(claude, "run", print_session_list)


@pytest.mark.parametrize(
    ("listed_pid", "expected"),
    [(os.getpid, True), (lambda: None, False), (exited_pid, False)],
    ids=["live-process", "no-process", "exited-process"],
)
def test_a_listed_session_is_alive_while_its_process_answers(
    monkeypatch: pytest.MonkeyPatch, listed_pid: Callable[[], int | None], expected: bool
) -> None:
    list_one_session(monkeypatch, listed_pid())
    assert claude.is_alive("listed", CALL_TIMEOUT) is expected


def test_a_session_missing_from_the_list_is_not_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    list_one_session(monkeypatch, os.getpid())
    assert claude.is_alive("another", CALL_TIMEOUT) is False


#: The settings file of a headless session.
SETTINGS = Path("/settings.json")


@pytest.mark.parametrize(
    ("effort", "settings", "options_and_prompt"),
    [
        (
            "xhigh",
            SETTINGS,
            [
                *("--effort", "xhigh", *claude.STREAM_OPTIONS),
                *("--settings", str(SETTINGS), "--permission-mode", HEADLESS_PERMISSION_MODE),
                *("--", "--not-an-option"),
            ],
        ),
        (
            None,
            None,
            [
                *(*claude.STREAM_OPTIONS, "--setting-sources", "project", "--tools", ""),
                *("--", claude.NO_TOOLS_LINE + "--not-an-option"),
            ],
        ),
    ],
    ids=["settings-file", "project-settings-and-no-tools"],
)
def test_a_headless_session_starts_with_its_id_model_and_access_and_its_prompt_after_the_options(
    effort: str | None, settings: Path | None, options_and_prompt: list[str]
) -> None:
    session = claude.HeadlessSession(session_id="s-1", model="claude-opus-5-5", effort=effort, settings=settings)
    assert claude.headless_command(session, "--not-an-option") == [
        "claude",
        "-p",
        "--session-id",
        "s-1",
        "--model",
        "claude-opus-5-5",
        *options_and_prompt,
    ]


def test_a_headless_session_with_a_plugin_folder_names_the_folder_before_the_prompt() -> None:
    plugin = Path("/cache/1")
    session = claude.HeadlessSession(
        session_id="s-1", model="claude-opus-5-5", effort=None, settings=SETTINGS, plugin_folder=plugin
    )
    started = claude.headless_command(session, "review it")
    assert started[started.index("--plugin-dir") + 1] == str(plugin)
    assert started[-2:] == ["--", "review it"]


@pytest.mark.parametrize(
    ("printed", "text"),
    [
        ('{"type": "system"}\nwarning\n{"type": "result", "result": "the answer"}\n', "warning\nthe answer\n"),
        ('{"type": "system"}\n{"type": "assistant"}\n', ""),
        ('{"type": "result", "subtype": "error_during_execution"}\n[1]\n', "[1]\n"),
    ],
    ids=["result-after-standard-error", "killed-before-the-result", "result-without-text"],
)
def test_the_printed_text_of_a_stream_is_each_line_of_no_object_and_the_text_of_the_result(
    printed: str, text: str
) -> None:
    assert claude.printed_text(printed) == text


#: What `claude --bg` printed on this machine on 2026-09-26, with the name shortened.
RECORDED_START = """backgrounded · e579a083 · t15-probe
  claude agents             list sessions
  claude attach e579a083    open in this terminal
  claude stop e579a083      stop this session
"""


@pytest.mark.parametrize(
    ("printed", "short_id"),
    [
        (RECORDED_START, "e579a083"),
        ("note: started a copy as 7c1d2e3f\nbackgrounded · 7c1d2e3f · t1\n", "7c1d2e3f"),
        ("", None),
    ],
    ids=["recorded", "a-copy", "nothing"],
)
def test_a_background_start_returns_the_short_id_that_the_cli_prints(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, printed: str, short_id: str | None
) -> None:
    runs: list[tuple[Sequence[str], float, Path | None, object]] = []

    def start(command: Sequence[str], timeout: float, *, environment: object, folder: Path | None) -> str:  # noqa: PLR0913
        settings = Path(command[command.index("--settings") + 1])
        runs.append((command, timeout, folder, json.loads(settings.read_text(encoding="utf-8"))))
        return printed

    monkeypatch.setattr(claude, "run", start)
    worker = background_worker(tmp_path, "go", "s-1")
    if short_id is None:
        with pytest.raises(claude.StartOutcomeUnknownError, match="printed what this YesMerge cannot read") as raised:
            claude.start_background(worker, CALL_TIMEOUT)
        assert str(raised.value).endswith("s-1 <the worker's prompt>` printed what this YesMerge cannot read: ''")
        assert f"--settings {worker.settings} " in str(raised.value)
    else:
        assert claude.start_background(worker, CALL_TIMEOUT) == short_id
    ((command, limit, folder, settings),) = runs
    arguments = ["--permission-mode", HEADLESS_PERMISSION_MODE]
    arguments += ["--model", "claude-opus-5-5", "--effort", "high", "--resume", "s-1", "go"]
    assert command[:6] == ["claude", "--bg", "--brief", "--name", "t1", "--settings"]
    assert command[7:] == arguments
    assert Path(command[6]) == worker.session_settings
    assert is_private(worker.session_settings)
    assert json.loads(worker.session_settings.read_text(encoding="utf-8")) == settings
    assert (limit, folder) == (120.0, tmp_path)
    assert settings == {"env": {"KEPT": "shipped", "SHARED": "project"}, "permissions": {"allow": ["Bash"]}}


def background_worker(folder: Path, prompt: str, resume: str | None) -> claude.BackgroundWorker:
    """A worker named t1 in `folder`, whose settings file there holds an `env` that its variables partly override."""
    settings = folder / "settings.json"
    settings.write_text(
        json.dumps({"env": {"KEPT": "shipped", "SHARED": "shipped"}, "permissions": {"allow": ["Bash"]}}),
        encoding="utf-8",
    )
    return claude.BackgroundWorker(
        name="t1",
        prompt=prompt,
        resume=resume,
        folder=folder,
        environment={},
        settings=settings,
        variables={"SHARED": "project"},
        session_settings=folder / "session-settings.json",
        model="claude-opus-5-5",
        effort="high",
    )


def is_private(file: Path) -> bool:
    """Whether only the owner of `file` may read it: mode 0600 on POSIX. On Windows `os.stat` reads
    only the read-only bit, and the access list of the profile folder keeps the file private."""
    return sys.platform == "win32" or file.stat().st_mode & 0o777 == 0o600


def test_the_settings_with_variables_are_private_and_removed_on_exit(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash"]}}), encoding="utf-8")
    with claude.settings_with_variables(settings, {"TOKEN": "secret"}) as written:
        assert is_private(written)
        assert json.loads(written.read_text(encoding="utf-8")) == {
            "permissions": {"allow": ["Bash"]},
            "env": {"TOKEN": "secret"},
        }
    assert not written.exists()


def test_a_second_write_of_the_settings_replaces_the_first_and_keeps_it_private(tmp_path: Path) -> None:
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash"]}}), encoding="utf-8")
    written = tmp_path / "written.json"
    written.write_text("{}", encoding="utf-8")
    written.chmod(0o644)
    claude.write_settings_with_variables(settings, {"TOKEN": "new"}, written)
    assert is_private(written)
    assert json.loads(written.read_text(encoding="utf-8")) == {
        "permissions": {"allow": ["Bash"]},
        "env": {"TOKEN": "new"},
    }


@pytest.mark.parametrize(
    ("timeout", "limit"), [(CALL_TIMEOUT, 120.0), (300.0, 300.0)], ids=["call-timeout", "longer-call-timeout"]
)
def test_a_background_start_that_does_not_finish_names_no_prompt(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, timeout: float, limit: float
) -> None:
    def hang(command: Sequence[str], timeout: float, *, environment: object, folder: Path | None) -> str:  # noqa: PLR0913
        raise CommandTimedOutError(f"`{shown_command(command)}` did not finish within {timeout} s")

    monkeypatch.setattr(claude, "run", hang)
    prompt = 'You are the worker for backlog issue #7, "A title"\n\nRead CLAUDE.md.'
    worker = background_worker(tmp_path, prompt, None)
    with pytest.raises(claude.StartOutcomeUnknownError) as raised:
        claude.start_background(worker, timeout)
    shown = f"--model claude-opus-5-5 --effort high <the worker's prompt>` did not finish within {limit} s"
    assert str(raised.value).endswith(shown)
    assert "A title" not in str(raised.value)


@pytest.mark.contract
def test_the_session_of_this_run_is_listed_and_alive() -> None:
    session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")
    if session_id is None:
        pytest.skip("this run is not inside a Claude session")
    assert session_id in {session.session_id for session in claude.session_list(CALL_TIMEOUT)}
    assert claude.is_alive(session_id, CALL_TIMEOUT)


@pytest.mark.contract
def test_a_session_id_nobody_runs_is_not_alive() -> None:
    assert not claude.is_alive(str(uuid.uuid4()), CALL_TIMEOUT)


@pytest.mark.contract
def test_the_timeline_of_every_listed_background_session_reads() -> None:
    for session in claude.session_list(CALL_TIMEOUT):
        if session.short_id is not None:
            progress = claude.last_progress_at(session.short_id)
            # A running session may write its timeline at any moment, so the bound is the time after the read.
            assert progress is None or progress <= datetime.now(UTC)


#: The id of the session whose Remote Control id the tests read.
APP_SESSION = "4f0c2b8e-9a51-4d2e-b6c7-1e8d3a5f7b90"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (None, None),
        ({"35733.json": session_file_text(APP_SESSION, REMOTE_CONTROL_ID)}, REMOTE_CONTROL_ID),
        ({"35733.json": session_file_text(APP_SESSION, None)}, None),
        ({"4531.json": session_file_text(str(uuid.uuid4()), REMOTE_CONTROL_ID)}, None),
        (
            {"4531.json": '{"pid": 4531, "sessionId": "a-half-wr', "35733.json": session_file_text(APP_SESSION, None)},
            None,
        ),
    ],
    ids=["no-folder", "app-session", "worker", "another-session", "another-file-half-written"],
)
def test_the_remote_control_id_comes_from_the_file_of_the_session(
    claude_sessions_root: Path, files: dict[str, str] | None, expected: str | None
) -> None:
    if files is not None:
        claude_sessions_root.mkdir()
        for name, text in files.items():
            (claude_sessions_root / name).write_text(text)
    assert claude.remote_control_id(APP_SESSION) == expected


def test_an_unreadable_file_of_the_session_fails_the_remote_control_read(claude_sessions_root: Path) -> None:
    claude_sessions_root.mkdir()
    (claude_sessions_root / "35733.json").write_text(f'{{"pid": 35733, "note": "{APP_SESSION}"}}')
    with pytest.raises(YesMergeError, match="is no session file that YesMerge can read"):
        claude.remote_control_id(APP_SESSION)


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        (
            RECORDED_PLUGIN_LIST,
            claude.PluginRow.model_validate(
                {
                    "id": PLUGIN_ID,
                    "enabled": False,
                    "scope": "project",
                    "projectPath": "/Users/alex/dev/acme/shop-app",
                    "installPath": "/Users/alex/.claude/plugins/cache/yesmerge/yesmerge/6948db36659f",
                }
            ),
        ),
        ("[]", None),
    ],
    ids=["listed", "not-in-the-cache"],
)
def test_the_plugin_row_is_the_row_of_the_plugin_that_the_list_prints_in_the_folder(  # noqa: PLR0913 -- the fixtures and the case
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, printed: str, expected: claude.PluginRow | None
) -> None:
    runs: list[tuple[Sequence[str], Path | None]] = []

    def print_plugin_list(command: Sequence[str], timeout: float, *, environment: object, folder: Path) -> str:  # noqa: PLR0913 -- the fake takes the options of `run`
        runs.append((command, folder))
        return printed

    monkeypatch.setattr(claude, "run", print_plugin_list)
    assert plugin_row(tmp_path, None, CALL_TIMEOUT) == expected
    assert runs == [(claude.PLUGIN_LIST, tmp_path)]


@pytest.mark.parametrize("printed", ["{}", "not json", '[{"id": "yesmerge@yesmerge"}]'])
def test_an_unreadable_plugin_list_raises_an_error_that_names_the_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, printed: str
) -> None:

    def print_plugin_list(_command: Sequence[str], _timeout: float, **_options: object) -> str:
        return printed

    monkeypatch.setattr(claude, "run", print_plugin_list)
    with pytest.raises(YesMergeError, match="`claude plugin list --json` printed what this YesMerge cannot read"):
        plugin_row(tmp_path, None, CALL_TIMEOUT)


#: The command that installs the plugin at project scope.
PLUGIN_INSTALL = ("claude", "plugin", "install", PLUGIN_ID, "--scope", "project")
#: The command that adds the marketplace of a release tag.
MARKETPLACE_ADD = ("claude", "plugin", "marketplace", "add", "acme/yesmerge#v0.1220.1")


@pytest.mark.parametrize(
    ("known", "expected_runs"),
    [(False, [MARKETPLACE_ADD, PLUGIN_INSTALL]), (True, [PLUGIN_INSTALL])],
    ids=["new-marketplace", "known-marketplace"],
)
def test_the_plugin_install_adds_a_new_marketplace_then_installs_at_project_scope_in_the_folder(
    monkeypatch: pytest.MonkeyPatch, known: bool, expected_runs: list[tuple[str, ...]]
) -> None:
    """A known marketplace keeps its source, such as the marketplace of `main` on the maintainer's
    machine. The faked `run` never opens the folder."""
    folder = Path("checkout")
    runs: list[tuple[Sequence[str], Path | None]] = []

    def record(command: Sequence[str], timeout: float, *, folder: Path) -> str:
        runs.append((command, folder))
        return ""

    def answer(_timeout: float) -> bool:
        return known

    monkeypatch.setattr(claude, "has_marketplace", answer)
    monkeypatch.setattr(claude, "run", record)
    install_plugin("acme/yesmerge#v0.1220.1", folder)
    assert runs == [(command, folder) for command in expected_runs]


#: The marketplace of YesMerge and one other of `claude plugin marketplace list --json`, recorded on
#: 2026-12-16 with Claude Code 2.1.350, trimmed.
RECORDED_MARKETPLACE_LIST = """[
  {"name": "yesmerge", "source": "github", "repo": "acme/yesmerge",
   "installLocation": "/Users/alex/.claude/plugins/marketplaces/yesmerge"},
  {"name": "other", "source": "github", "repo": "acme/other"}
]"""


@pytest.mark.parametrize(
    ("printed", "expected"),
    [(RECORDED_MARKETPLACE_LIST, True), ('[{"name": "other"}]', False), ("[]", False)],
    ids=["listed", "another-marketplace", "none"],
)
def test_the_marketplace_is_known_when_the_list_names_it(
    monkeypatch: pytest.MonkeyPatch, printed: str, expected: bool
) -> None:
    def print_list(command: Sequence[str], timeout: float) -> str:
        return printed

    monkeypatch.setattr(claude, "run", print_list)
    assert claude.has_marketplace(5) is expected


def test_a_marketplace_list_that_is_no_json_list_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def print_an_object(command: Sequence[str], timeout: float) -> str:
        return "{}"

    monkeypatch.setattr(claude, "run", print_an_object)
    with pytest.raises(YesMergeError, match="claude plugin marketplace list --json"):
        claude.has_marketplace(5)


def test_the_plugin_rows_are_each_row_of_the_plugin(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rows = RECORDED_PLUGIN_LIST.strip()[1:-1]
    printed = f"[{rows.replace('/acme/shop-app', '/acme/widget')}, {rows}]"

    def print_plugin_list(command: Sequence[str], timeout: float, *, environment: object, folder: Path) -> str:  # noqa: PLR0913 -- the fake takes the options of `run`
        return printed

    monkeypatch.setattr(claude, "run", print_plugin_list)
    assert [row.project_path for row in claude.plugin_rows(tmp_path, None, 5)] == [
        Path("/Users/alex/dev/acme/widget"),
        Path("/Users/alex/dev/acme/shop-app"),
    ]


@pytest.mark.parametrize("folder", [None, Path("home")], ids=["current-folder", "named-folder"])
def test_the_marketplace_removal_runs_marketplace_remove_in_the_folder(
    monkeypatch: pytest.MonkeyPatch, folder: Path | None
) -> None:
    runs: list[tuple[Sequence[str], Path | None]] = []

    def record(command: Sequence[str], timeout: float, *, folder: Path | None) -> str:
        runs.append((command, folder))
        return ""

    monkeypatch.setattr(claude, "run", record)
    claude.remove_marketplace(folder)
    assert runs == [(("claude", "plugin", "marketplace", "remove", "yesmerge"), folder)]


#: The marketplace of a release tag in `claude plugin marketplace list --json`, recorded on 2026-12-24
#: with a scratch home folder, trimmed.
RECORDED_TAG_MARKETPLACE = (
    '[{"name": "yesmerge", "source": "github", "repo": "yesmerge/yesmerge", "ref": "v0.1220.1", '
    '"installLocation": "/Users/alex/.claude/plugins/marketplaces/yesmerge"}]'
)


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        (RECORDED_TAG_MARKETPLACE, "yesmerge/yesmerge#v0.1220.1"),
        (RECORDED_MARKETPLACE_LIST, "acme/yesmerge"),
        (
            '[{"name": "yesmerge", "source": "git", "url": "https://git.example/acme/yesmerge.git", "ref": "main"}]',
            "https://git.example/acme/yesmerge.git#main",
        ),
        ('[{"name": "other", "repo": "acme/other"}]', None),
    ],
    ids=["tag", "default-branch", "git-url", "no-marketplace"],
)
def test_the_marketplace_s_source_is_written_as_marketplace_add_reads_it(
    monkeypatch: pytest.MonkeyPatch, printed: str, expected: str | None
) -> None:
    def print_list(command: Sequence[str], timeout: float) -> str:
        return printed

    monkeypatch.setattr(claude, "run", print_list)
    row = claude.marketplace(5)
    assert (None if row is None else row.source()) == expected


def test_the_plugin_row_keeps_the_folder_of_the_installed_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def print_plugin_list(command: Sequence[str], timeout: float, *, environment: object, folder: Path) -> str:  # noqa: PLR0913 -- the fake takes the options of `run`
        return RECORDED_PLUGIN_LIST

    monkeypatch.setattr(claude, "run", print_plugin_list)
    row = plugin_row(tmp_path, None, CALL_TIMEOUT)

    assert row is not None
    assert row.install_path == Path("/Users/alex/.claude/plugins/cache/yesmerge/yesmerge/6948db36659f")


#: The Python source of a `claude` that writes its options and its prompt to the file `started`, writes an
#: answer into the transcript of its session, and then sleeps.
ANSWERING_CLAUDE = """
import json, os, pathlib, sys, time
session = sys.argv[sys.argv.index("--session-id") + 1]
pathlib.Path("started").write_text(json.dumps([sys.argv[1:], sys.stdin.read()]), encoding="utf-8")
transcript = pathlib.Path(os.environ["PROJECTS"]) / "folder" / (session + ".jsonl")
transcript.parent.mkdir()
message = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Open the site."}]}
transcript.write_text(json.dumps({"type": "assistant", "message": message}) + "\\n", encoding="utf-8")
time.sleep(600)
"""


#: On Windows, the batch file of the fake program takes no argument with a quotation mark.
@only_on_posix
def test_a_first_turn_ends_at_the_answer_and_runs_without_tools_and_hooks(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_program(tmp_path / "bin", "claude", ANSWERING_CLAUDE)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"), prepend=os.pathsep)
    environment = {**os.environ, "PROJECTS": str(claude_home / "projects")}
    turn = claude.FirstTurn(session_id=str(uuid.uuid4()), prompt="Read #44.", folder=tmp_path, environment=environment)
    claude.run_first_turn(turn, CALL_TIMEOUT)
    options, prompt = json.loads((tmp_path / "started").read_text(encoding="utf-8"))
    assert prompt == "Read #44."
    assert options[options.index("--tools") + 1] == ""
    assert json.loads(options[options.index("--settings") + 1]) == {"disableAllHooks": True}
