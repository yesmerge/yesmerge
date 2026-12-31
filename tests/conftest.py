import contextlib
import functools
import importlib.metadata
import io
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from typing import TYPE_CHECKING, Any, Literal, NoReturn
from uuid import uuid4

import psutil
import pytest
from clean_environment import read_local_zone
from pydantic import SecretBytes, SecretStr
from sample_rows import PARENT_ROWS, RANKED_LIST_PARENT_ROWS, insert

from yesmerge import addons
from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import main, own_terminal
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.cli.sql import HIDDEN_TABLES_VARIABLE
from yesmerge.cli.test_slots import SLOT_FILE_NAME, SLOTS_FOLDER_NAME
from yesmerge.config import MachineConfig
from yesmerge.config.files import load_toml_model
from yesmerge.config.github_apps import RegisteredApp, app_folder
from yesmerge.domain.guard import GUARD_MATCHER
from yesmerge.domain.guard.entry import guard_entry_command
from yesmerge.domain.guard.verdicts import GuardContext
from yesmerge.domain.model_prices import MODEL_PRICES
from yesmerge.domain.stop_notices import session_link
from yesmerge.models import MemoryPressure, PhysicalMemory, ProcessRow, ProjectSettingsChange, YesMergeError
from yesmerge.models.challenges import Challenge, Signal
from yesmerge.models.complexity import CheckpointKind, FileChange, FileTotals, NewCheckpoint
from yesmerge.models.github import (
    BACKLOG_LABEL,
    MODIFIED_STATUS,
    BacklogIssue,
    Branch,
    BranchPullRequest,
    ChangedFile,
    CheckRun,
    Closing,
    Comment,
    Comparison,
    DiffComment,
    FiledIssue,
    Issue,
    IssueCloseReason,
    IssueReference,
    IssueState,
    Label,
    LabelList,
    ListedIssue,
    Mergeable,
    MergeState,
    NamedItemState,
    NewIssue,
    OpenItem,
    OpenPullRequest,
    OpenPullRequests,
    PostedComment,
    PullRequest,
    PullRequestComments,
    PullRequestReview,
    PullRequestState,
    ReviewThread,
    SubIssueCount,
)
from yesmerge.models.usage import Sample, TokenCounts, TokenPrices
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import (
    agent_clis,
    antigravity,
    claude,
    claude_limits,
    codex,
    codex_app_server,
    codex_sessions,
    contract_tests,
    desktop,
    github,
    launchd,
    ntfy,
    processes,
    slack,
    systemd,
    task_scheduler,
    transcripts,
    wsl,
)
from yesmerge.origins import connection as network
from yesmerge.origins.command import CommandTimedOutError
from yesmerge.origins.command import run as run_command
from yesmerge.origins.github_app_token import AppSecrets, store_app
from yesmerge.project import ProjectConfig
from yesmerge.prompts import shared_file
from yesmerge.store.connection import database_path, open_database, take_lock
from yesmerge.store.migrate import latest_version, migrate, schema_version
from yesmerge.store.projects import add_project, change_project_settings, project_of_repo
from yesmerge.store.usage import add_usage_row

if TYPE_CHECKING:
    # The plugin loads through `pytest_plugins`, so that pytest rewrites its asserts.
    from secret_leaks import SecretWatch

# This module loads through `yesmerge.origins.windows_children`, only when a program first starts on
# Windows. A first import during a test that replaces `yesmerge.platform.program_on_path` would keep the
# test's fake.
importlib.import_module("yesmerge.origins.windows_programs")

#: The stored projects of `tests/existing_projects/` hold their own tests, such as the Python tests of
#: scenario C, which only a run inside the project can import.
collect_ignore = ["existing_projects"]
#: The plugins that give every test the fixtures `checkout` and `scene` of `runner_pass_scene`, which
#: the tests of `yesmerge runner pass` use, the `board_` fixtures of `widget_board`, which the tests
#: of the dashboard's board use, the `reviews_` fixtures of `reviews_scene`, which the tests of the
#: Reviews tab use, and the `usage_` fixtures of `usage_scene`, which the tests of the Usage tab and
#: the History tab use. A test file that defines its own `checkout` or `scene` uses its own. The
#: plugin `secret_leaks` gives every test the leak check of the known secrets, and `pytester` runs
#: that check's own tests. The plugin `duration_groups` gives the options `--test-group` and
#: `--store-file-durations`, by which the CI splits the Windows tests over two machines.
pytest_plugins = (
    "runner_pass_scene",
    "widget_board",
    "reviews_scene",
    "usage_scene",
    "secret_leaks",
    "pytester",
    "duration_groups",
)

#: The lock of the check and the copy of `copied_migrations`.
TEMPLATE_COPY_LOCK = threading.Lock()
#: The timeout a test passes to an origin function: the machine config's default call timeout.
CALL_TIMEOUT = MachineConfig().call_timeout_seconds
#: A program that writes its own niceness and then the niceness of its child. The `nice` of macOS
#: prints no niceness without arguments, so the program reads the niceness with `ps`.
NICENESS_OF_A_FAMILY = "ps -o nice= -p $$; sh -c 'ps -o nice= -p $$'"

#: The number of the newest migration.
LATEST_VERSION = latest_version()
#: Answers of `gh` in the shape that GitHub gives, trimmed, with a made-up repository, acme/shop-app.
GITHUB_SAMPLES = Path(__file__).parent / "github_samples"
GIGABYTE = 1024**3
#: How long `exited_pid` waits for the process list to drop the pid of an exited process.
EXITED_PID_WAIT_SECONDS = 10
#: How often `exited_pid` reads the process list while it waits.
EXITED_PID_POLL_SECONDS = 0.05
#: YesMerge's own checked-in `yesmerge.toml`.
OWN_PROJECT_CONFIG = Path(__file__).parents[1] / "yesmerge.toml"
#: The repository that the guard of every test sees as the source of the installed tool.
TOOL_REPOSITORY = "https://github.com/msoikis/devcycle"
#: The link of a comment, for a test that needs no link of its own.
COMMENT_URL = "https://github.com/acme/widget/pull/7#issuecomment-1"
#: When the fake GitHub opened issue 0. Issue n opened n minutes later.
FIRST_ISSUE_OPENED = datetime(2026, 9, 1, tzinfo=UTC)
#: How the fake GitHub answers the merge call: it merges and says so, refuses, merges and loses the
#: answer, or fails and then answers no read of a PR.
MergeAnswer = Literal["ok", "refused", "lost", "unreachable"]
#: The error of a merge call that the fake GitHub refuses, loses, or fails as unreachable.
MERGE_ERROR = "`gh api` exited 1: Head branch was modified"
#: The reason that the fake GitHub holds for each closing of an issue.
ISSUE_CLOSINGS: dict[Closing, IssueCloseReason] = {
    "closed as completed": "completed",
    "closed as not planned": "not_planned",
}


@pytest.fixture
def user_settings(tmp_path: Path) -> Path:
    """The test's user settings file of Claude Code."""
    return tmp_path / "claude" / "settings.json"


@pytest.fixture(autouse=True)
def claude_global_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The test's global config file of Claude Code, which records the trust of each folder. No test reads
    the real one."""
    path = tmp_path / ".claude.json"
    monkeypatch.setattr("yesmerge.cli.doctor.CLAUDE_GLOBAL_CONFIG", path)
    return path


@pytest.fixture(autouse=True)
def temporary_state(tmp_path: Path, user_settings: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every test gets its own database file, its own machine config, its own empty worker
    environment file, its own user settings file of Claude Code, its own home folder for the
    installed standards, its own missing names file of private names and its own empty folder of
    transcripts for a scan, which the fixture `claude_home` replaces. No test reaches the real ones.
    Returns the database path."""
    path = tmp_path / "state" / "yesmerge.db"
    monkeypatch.setenv("YESMERGE_DB", str(path))
    monkeypatch.setattr("yesmerge.config.MACHINE_CONFIG_PATH", tmp_path / "config.toml")
    (tmp_path / "worker.env").touch()
    monkeypatch.setattr("yesmerge.cli.doctor.USER_SETTINGS", user_settings)
    monkeypatch.setattr("yesmerge.cli.worktrees_entry.USER_SETTINGS", user_settings)
    monkeypatch.setattr("yesmerge.cli.guard_install.USER_SETTINGS", user_settings)
    monkeypatch.setattr("yesmerge.domain.guard.entry.USER_SETTINGS", user_settings)
    monkeypatch.setattr("yesmerge.cli.plugin_check.USER_SETTINGS", user_settings)
    monkeypatch.setattr("yesmerge.cli.worker_start.USER_SETTINGS", user_settings)
    monkeypatch.delenv(CLAUDE_CONFIG_VARIABLE, raising=False)
    monkeypatch.setattr("yesmerge.cli.standards.HOME", tmp_path / "home")
    monkeypatch.setattr("yesmerge.config.private_text.NAMES_FILE", tmp_path / "private-names.txt")
    no_transcripts = tmp_path / "no-transcripts"
    no_transcripts.mkdir()
    scan = transcripts.scan_transcripts

    def scan_of_no_transcripts(projects_root: Path = no_transcripts) -> transcripts.TranscriptScan:
        return scan(projects_root)

    monkeypatch.setattr(transcripts, "scan_transcripts", scan_of_no_transcripts)
    return path


@pytest.fixture(scope="session")
def migrated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A database file in WAL mode that the migrations built, once per test process."""
    path = tmp_path_factory.mktemp("migrated") / "yesmerge.db"
    with contextlib.closing(sqlite3.connect(path, autocommit=True)) as template:
        template.execute("PRAGMA synchronous = OFF")
        template.execute("PRAGMA journal_mode = WAL")
        migrate(template)
    return path


@pytest.fixture(autouse=True)
def no_pause_between_github_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test waits between two writes to a fake GitHub, or holds the lock of the machine's real
    writes. A test of the pause sets its own pause."""
    monkeypatch.setattr("yesmerge.store.github_write_pace.WRITE_LOCK", tmp_path / "github-writes.lock")
    monkeypatch.setattr("yesmerge.store.github_write_pace.WRITE_PAUSE_SECONDS", 0.0)


@pytest.fixture(autouse=True)
def copied_migrations(migrated_template: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every database that a test opens empty gets a copy of the migrated template before the
    migrations run, which takes a tenth of the time of the migrations. No connection that
    `open_database` opens syncs its commits to the disk, because a sync is slow on Windows. A test of the
    migrations of an empty file sets `yesmerge.store.connection.migrate` back to `migrate`, and so gets
    the syncs of the product."""

    def copy_then_migrate(connection: sqlite3.Connection) -> None:
        connection.execute("PRAGMA synchronous = OFF")
        # The lock keeps a second thread from copying over the rows that the first thread wrote.
        with TEMPLATE_COPY_LOCK:
            if schema_version(connection) == 0 and connection.execute("SELECT 1 FROM sqlite_schema").fetchone() is None:
                with contextlib.closing(sqlite3.connect(migrated_template)) as template:
                    template.backup(connection)
        migrate(connection)

    monkeypatch.setattr("yesmerge.store.connection.migrate", copy_then_migrate)


@pytest.fixture(autouse=True)
def installed_from_the_repository(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every verdict of the guard and every session start sees a tool installed from YesMerge's
    repository, and reads no record of the test run's own install. A `uv run` in the same checkout
    reinstalls YesMerge and removes that record for a moment, so a verdict that read the record would
    fail at random while such a `uv run` runs. A test of the upgrade steps sets its own install."""
    monkeypatch.setattr("yesmerge.hooks.guard.installed_repository", lambda: TOOL_REPOSITORY)
    monkeypatch.setattr("yesmerge.hooks.guard.installed_from_index", lambda: False)
    monkeypatch.setattr("yesmerge.origins.uv_tool.from_package_index", lambda: False)


#: The variable that makes `uv run` run in the environment as it is, with no sync.
UV_NO_SYNC_VARIABLE = "UV_NO_SYNC"


@pytest.fixture(autouse=True)
def uv_run_without_a_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every `uv run` that a test starts leaves the test run's own install of YesMerge as it is.
    `[tool.uv] reinstall-package` of `pyproject.toml` makes each `uv run` in this checkout reinstall
    YesMerge.
    The reinstall removes the package's metadata for a moment, so the version read of another
    pytest-xdist worker process would get `None` or `PackageNotFoundError`."""
    monkeypatch.setenv(UV_NO_SYNC_VARIABLE, "1")


@pytest.fixture(autouse=True)
def outside_a_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test runs a command as the human's terminal runs it, outside any Claude session and with
    no hidden tables. A reviewer run starts with hidden tables, and its `uv run pytest` would pass them
    to each test. A test of a command inside a session, or of a run with hidden tables, sets its
    variable itself."""
    monkeypatch.delenv(SESSION_MARKER_VARIABLE, raising=False)
    monkeypatch.delenv(HIDDEN_TABLES_VARIABLE, raising=False)


@pytest.fixture
def in_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The standard input and the standard output count as a terminal, as for a command that the
    human types, such as `yesmerge config notices`."""

    def is_a_terminal(descriptor: int) -> bool:
        return descriptor in {own_terminal.STANDARD_INPUT, own_terminal.STANDARD_OUTPUT}

    monkeypatch.setattr(os, "isatty", is_a_terminal)


@pytest.fixture(params=["inside a session", "without a terminal"])
def outside_its_own_terminal(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """A command that runs inside a Claude session, where the terminal checks pass, so that only the
    session marker refuses, or a command that runs in a shell without a terminal."""
    if request.param == "inside a session":
        monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")
        request.getfixturevalue("in_a_terminal")
        return

    def no_terminal(_descriptor: int) -> bool:
        return False

    monkeypatch.setattr(os, "isatty", no_terminal)


@pytest.fixture
def guarded(user_settings: Path) -> None:
    """The test's user settings file holds the guard's entry, so a worker may start."""
    user_settings.parent.mkdir(exist_ok=True)
    command = guard_entry_command()
    entry = {"matcher": GUARD_MATCHER, "hooks": [{"type": "command", "command": command}]}
    user_settings.write_text(json.dumps({"hooks": {"PreToolUse": [entry]}}), encoding="utf-8")


@pytest.fixture(autouse=True)
def no_kept_remote_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts with no read of a remote that the board keeps in the process."""
    monkeypatch.setattr("yesmerge.cli.remote_default_branch._answers", {})


@pytest.fixture
def programs_found(monkeypatch: pytest.MonkeyPatch) -> None:
    """The PATH finds every program, as `/usr/bin/<program>`, and the doctor finds the project shell, also
    on Windows, where no Git for Windows lies above `/usr/bin/git`."""

    def found(program: str) -> str:
        return f"/usr/bin/{program}"

    monkeypatch.setattr("yesmerge.cli.doctor.program_on_path", found)
    monkeypatch.setattr("yesmerge.platform.program_on_path", found)
    monkeypatch.setattr("yesmerge.cli.doctor.project_shell", lambda: ["bash", "-lc"])


def path_without(*missing: str) -> Callable[[str, Mapping[str, str]], bool]:
    """A fake of `agent_clis.on_the_path` whose PATH finds every agent CLI except `missing`."""

    def on_the_path(program: str, environment: Mapping[str, str]) -> bool:
        return program not in missing

    return on_the_path


#: The token of each App that `register_app` stores, in the format of a token of an installation.
APP_TOKEN = f"ghs_{'0' * 36}"


@pytest.fixture
def register_app() -> Callable[[str], Path]:
    """A function that stores an App of an owner on the test's machine, with a token that needs no
    renewal, and gives the App's `gh` folder. Its bot is `<owner>-yesmerge[bot]`."""

    def register(owner: str) -> Path:
        app = RegisteredApp(app_id=1, installation_id=7, slug=f"{owner.lower()}-yesmerge")
        store_app(owner, app, AppSecrets(key=SecretBytes(b"the key"), token=SecretStr(APP_TOKEN)))
        return app_folder(owner).gh

    return register


#: The call that prints the version of gh.
GH_VERSION_CALL = ["gh", "--version"]
#: The first line of `gh --version` of a gh that YesMerge works with.
SUPPORTED_GH_VERSION_LINE = "gh version 2.96.0 (2026-07-02)"


@pytest.fixture
def gh_signed_in(monkeypatch: pytest.MonkeyPatch) -> list[Sequence[str]]:
    """The doctor finds a gh of `SUPPORTED_GH_VERSION_LINE` that is signed in, without a call of the
    human's own gh. Returns the commands that the checks ran."""
    calls: list[Sequence[str]] = []

    def signed_in(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        calls.append(command)
        return SUPPORTED_GH_VERSION_LINE if list(command) == GH_VERSION_CALL else ""

    monkeypatch.setattr("yesmerge.origins.github.run", signed_in)
    return calls


#: The line that `yesmerge review record` prints for a run with findings, as a reader of the transcripts
#: finds it in a tool result, such as the count of the recorded findings.
RECORDED_FINDINGS_LINE = re.compile(rb"review run \d+ of PR #\d+ with [1-9]\d* findings")
#: The version of the distribution that holds the entry points of the sample add-ons.
SAMPLE_ADDON_VERSION = "1.0"
#: The name of the distribution that holds the entry points of the sample add-ons.
SAMPLE_DISTRIBUTION = "yesmerge-samples"


@pytest.fixture
def installed_samples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """A function that installs the named functions of `tests/sample_addon` as add-ons, each under the
    name that the keyword gives, such as `sample="sample_addon"`. It writes one `.dist-info` folder
    into a folder on `sys.path`, so the search reads the entry points through the real
    `importlib.metadata`, and it forgets the result of an earlier search. The search finds only the
    samples, also where the environment holds an add-on of the workspace."""

    def install(**functions: str) -> None:
        dist_info = tmp_path / "site" / f"yesmerge_samples-{SAMPLE_ADDON_VERSION}.dist-info"
        dist_info.mkdir(parents=True)
        (dist_info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {SAMPLE_DISTRIBUTION}\nVersion: {SAMPLE_ADDON_VERSION}\n"
        )
        lines = [f"{name} = sample_addon:{function}" for name, function in functions.items()]
        (dist_info / "entry_points.txt").write_text("\n".join([f"[{addons.ENTRY_POINT_GROUP}]", *lines, ""]))
        monkeypatch.syspath_prepend(dist_info.parent)  # pyright: ignore[reportUnknownMemberType] - pytest leaves the path untyped
        monkeypatch.setattr(addons, "entry_points", sample_entry_points)
        addons.installed_addons.cache_clear()

    return install


def sample_entry_points(group: str) -> tuple[importlib.metadata.EntryPoint, ...]:
    """The entry points of `group` that the distribution of the samples names."""
    return tuple(
        entry_point
        for entry_point in importlib.metadata.entry_points(group=group)
        if entry_point.dist is not None and entry_point.dist.name == SAMPLE_DISTRIBUTION
    )


@pytest.fixture(autouse=True)
def no_launchd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets its own LaunchAgents folder, systemd unit folder and task folder, and a test
    runs `launchctl`, `systemctl`, `loginctl`, `schtasks` and PowerShell only through a fake it sets
    itself, so no test loads a job into this user's scheduler. The tests run launchd's code on every
    platform, and a test of systemd or of the Task Scheduler sets its own platform."""
    monkeypatch.setattr("yesmerge.cli.service.current_platform", lambda: "macos")
    monkeypatch.setattr("yesmerge.config.paths.LAUNCH_AGENTS", tmp_path / "LaunchAgents")
    monkeypatch.setattr("yesmerge.config.paths.SYSTEMD_USER_UNITS", tmp_path / "systemd-user")
    monkeypatch.setattr(task_scheduler, "TASKS_FOLDER", tmp_path / "scheduled-tasks")
    monkeypatch.setattr("yesmerge.cli.service.MOVE_LOCK", tmp_path / "move.lock")

    def refuse(command: Sequence[str], timeout: float) -> str:
        raise AssertionError(f"a test ran {command} without a fake scheduler")

    monkeypatch.setattr(launchd, "run", refuse)
    monkeypatch.setattr(systemd, "run", refuse)
    monkeypatch.setattr(task_scheduler, "run", refuse)
    monkeypatch.setattr(wsl, "run", refuse)


@pytest.fixture(autouse=True)
def started_agent_clis(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every agent CLI of a test is on the PATH, and every agent run passes the start check, so that no
    test runs a real agent CLI. Every agent run finds no quarantine flag, so that no test reads or
    changes the files of a real agent CLI. A test of a missing CLI sets `agent_clis.on_the_path`
    itself, and a test of a failed start sets `agent_clis.failed_start` itself."""

    def on_the_path(_program: str, _environment: Mapping[str, str]) -> bool:
        return True

    def started(_program: str, _folder: Path, _environment: Mapping[str, str]) -> agent_clis.FailedStart | None:
        return None

    def cleared(_program: str, _environment: Mapping[str, str]) -> None:
        return None

    monkeypatch.setattr(agent_clis, "on_the_path", on_the_path)
    monkeypatch.setattr(agent_clis, "failed_start", started)
    monkeypatch.setattr(agent_clis, "clear_quarantine", cleared)


class FakeProbe:
    """Google's page `generate_204` as the connection check reads it: the status of its answer, or the
    exception that the request raises, and the host, the path and the timeout of each request."""

    def __init__(self) -> None:
        self.answer: int | Exception = network.ONLINE_STATUS
        self.requests: list[tuple[str, str, float]] = []
        self.closed = 0

    def __call__(self, host: str, *, timeout: float) -> FakeProbe.Connection:
        return FakeProbe.Connection(self, host, timeout)

    class Connection:
        """One connection of the check to the page."""

        def __init__(self, probe: FakeProbe, host: str, timeout: float) -> None:
            self.probe, self.host, self.timeout = probe, host, timeout

        def request(self, method: str, path: str) -> None:
            assert method == "GET"
            self.probe.requests.append((self.host, path, self.timeout))
            if isinstance(self.probe.answer, Exception):
                raise self.probe.answer

        def getresponse(self) -> FakeProbe.Response:
            assert isinstance(self.probe.answer, int)
            return FakeProbe.Response(self.probe.answer)

        def close(self) -> None:
            self.probe.closed += 1

    @dataclass(frozen=True)
    class Response:
        status: int


@pytest.fixture(autouse=True)
def probe(monkeypatch: pytest.MonkeyPatch) -> FakeProbe:
    """Every connection check of a test reads a fake page `generate_204`, which answers online until
    the test sets another answer, so that no test asks Google."""
    fake = FakeProbe()
    monkeypatch.setattr(network, "HTTPSConnection", fake)
    return fake


class FakePlugin:
    """The plugin `yesmerge@yesmerge` as the plugin reads and the plugin install of a test see it. By
    default the plugin is in the plugin cache and loads in every folder."""

    def __init__(self) -> None:
        #: The row that `claude plugin list --json` prints for the plugin, or None without one.
        self.row: claude.PluginRow | None = claude.PluginRow(id=PLUGIN_ID, enabled=True, scope="project")
        #: The error of each read and of each install, or None when they succeed.
        self.error: str | None = None
        #: Each folder whose plugin list a read printed, in order.
        self.reads: list[Path] = []
        #: The environment of each read that printed a plugin list, in order.
        self.environments: list[Mapping[str, str] | None] = []
        #: The marketplace source and the folder of each install, in order.
        self.installs: list[tuple[str, Path]] = []

    def plugin_row(
        self, folder: Path, environment: Mapping[str, str] | None, _timeout: float
    ) -> claude.PluginRow | None:
        if self.error is not None:
            raise YesMergeError(self.error)
        self.reads.append(folder)
        self.environments.append(environment)
        return self.row

    def install_plugin(self, marketplace_source: str, folder: Path) -> None:
        if self.error is not None:
            raise YesMergeError(self.error)
        self.installs.append((marketplace_source, folder))


@pytest.fixture(autouse=True)
def fake_plugin(monkeypatch: pytest.MonkeyPatch) -> FakePlugin:
    """No test runs a real `claude plugin` command. A test of the two functions themselves fakes
    `claude.run`, and calls the functions that it imported before this fixture replaced them."""
    fake = FakePlugin()
    monkeypatch.setattr(claude, "plugin_row", fake.plugin_row)
    monkeypatch.setattr(claude, "install_plugin", fake.install_plugin)
    return fake


@pytest.fixture(autouse=True)
def no_contract_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test runs the real contract tests, which would run pytest inside pytest. A test of the run
    fakes `contract_tests.run_allowing_exits` itself."""

    def refuse(command: Sequence[str], timeout: float, folder: Path, allowed: object) -> str:  # noqa: PLR0913
        raise AssertionError(f"a test ran {command} without a fake pytest")

    monkeypatch.setattr(contract_tests, "run_allowing_exits", refuse)


@pytest.fixture(autouse=True)
def no_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test posts to a real Slack webhook or a real ntfy topic, or shows a real banner. A test that
    sends a notice sets `fake_slack`, `fake_ntfy` and `fake_desktop` itself."""
    for variable in (slack.WEBHOOK_URL_VARIABLE, ntfy.TOPIC_URL_VARIABLE):
        monkeypatch.delenv(variable, raising=False)

    def refuse(command: Sequence[str], timeout: float) -> str:
        raise AssertionError(f"a test ran {command} without a fake desktop")

    monkeypatch.setattr(desktop, "run", refuse)
    monkeypatch.setattr(desktop, "run_or_leave_running", refuse)


@pytest.fixture(autouse=True)
def no_limits_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts a turn of `claude -p` for the Claude limits. A sampler that a test does not
    fake stores a failed row of kind `network`."""

    def refuse(command: Sequence[str], timeout: float, folder: Path, **options: object) -> NoReturn:
        raise YesMergeError(f"a test ran {command} without a fake turn")

    monkeypatch.setattr(claude_limits, "run_to_its_end", refuse)


@pytest.fixture(autouse=True)
def no_agy(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test runs `agy` for the limits of the Google plan. A Gemini reader that a test does not
    fake stores a failed row of kind `command_failed`."""

    def refuse(command: Sequence[str], timeout: float) -> str:
        raise YesMergeError(f"a test ran {command} without a fake agy")

    monkeypatch.setattr(antigravity, "run", refuse)


@pytest.fixture(autouse=True)
def no_codex_app_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test starts `codex app-server` for the Codex limits. A Codex reader that a test does not
    fake stores a failed row of kind `command_failed`, and then reads the session files."""

    def refuse(  # noqa: PLR0913 -- the fake takes the parameters of `answer_line`, which it stands in for
        command: Sequence[str], requests: str, timeout: float, is_answer: Callable[[str], bool]
    ) -> str:
        raise YesMergeError(f"a test ran {command} without a fake codex app-server")

    monkeypatch.setattr(codex_app_server, "answer_line", refuse)


@pytest.fixture(autouse=True)
def claude_sessions_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder in place of `~/.claude/sessions` that the Remote Control read reads, so no test
    reads the files of the real sessions. The folder does not exist until a test writes a session
    file. Returns the folder."""
    sessions = tmp_path / "claude-sessions"
    monkeypatch.setattr(claude, "SESSIONS_ROOT", sessions)
    return sessions


#: The Remote Control id that the tests give a session of the Claude app.
REMOTE_CONTROL_ID = "session_018giL1abcdefghijklmnop"
#: The link that opens the session of `REMOTE_CONTROL_ID` in the Claude app.
SESSION_LINK = session_link(REMOTE_CONTROL_ID)


def session_file_text(session_id: str, bridge_session_id: str | None) -> str:
    """A session file in the shape that Claude Code 2.1.330 wrote on 2026-11-21, with fewer fields. A
    session of the Claude app has the field `bridgeSessionId`, and a worker has none."""
    fields: dict[str, object] = {"pid": 35733, "sessionId": session_id, "kind": "interactive", "status": "idle"}
    if bridge_session_id is not None:
        fields |= {"bridgeSessionId": bridge_session_id, "entrypoint": "claude-desktop"}
    else:
        fields |= {"entrypoint": "cli"}
    return json.dumps(fields)


@pytest.fixture(autouse=True)
def codex_sessions_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder in place of `~/.codex/sessions` that the Codex reader reads, so no test reads the
    real rollouts. The folder does not exist until a test writes a rollout. Returns the folder."""
    sessions = tmp_path / "codex-sessions"
    reader = functools.partial(codex_sessions.newest_reading, sessions_root=sessions)
    monkeypatch.setattr(codex_sessions, "newest_reading", reader)
    return sessions


class FakeDesktop:
    """The banners a test showed, or a failing `osascript` when `fails` is set. The watch of the leak
    check reads each command."""

    def __init__(self, watch: SecretWatch) -> None:
        self.banners: list[str] = []
        self.fails = False
        self.watch = watch

    def run_or_leave_running(self, command: Sequence[str], wait: float) -> None:
        self.watch.saw("a desktop banner", repr(command))
        if self.fails:
            raise YesMergeError("`osascript` exited 1: no notification center")
        self.banners.append(command[-1])


@pytest.fixture
def pinned_opus_price(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fixed price of `claude-opus-5-5`, so a change of its list price breaks no cost test."""
    monkeypatch.setitem(
        MODEL_PRICES, "claude-opus-5-5", TokenPrices(input=15, output=75, cache_write=18.75, cache_read=1.5)
    )


@pytest.fixture
def fake_desktop(monkeypatch: pytest.MonkeyPatch, secret_watch: SecretWatch) -> FakeDesktop:
    """The fake banner of macOS on every platform, so that a notice shows its banner also on Linux."""
    fake = FakeDesktop(secret_watch)
    monkeypatch.setattr(desktop, "current_platform", lambda: "macos")
    monkeypatch.setattr(desktop, "run_or_leave_running", fake.run_or_leave_running)
    return fake


class FakeSlack:
    """A Slack incoming webhook on 127.0.0.1 that records the text and the path of each post and
    answers `status`, with the header `Location` when `location` is set. A GET answers 200, as the
    page of a redirect does. `url` is the address of the server, with no path."""

    def __init__(self) -> None:
        self.url = ""
        self.lines: list[str] = []
        self.paths: list[str] = []
        #: The Block Kit blocks of each post, or None for a post without blocks.
        self.blocks: list[object] = []
        self.status = 200
        self.location: str | None = None


@pytest.fixture
def fake_slack(monkeypatch: pytest.MonkeyPatch, secret_watch: SecretWatch) -> Generator[FakeSlack]:
    """The fake webhook, running, with `YESMERGE_SLACK_WEBHOOK_URL` set to its URL. The watch of the
    leak check watches the URL, and reads the body of each post."""
    fake = FakeSlack()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"]))
            secret_watch.saw("a Slack post", body.decode())
            payload = json.loads(body)
            fake.lines.append(payload["text"])
            fake.paths.append(self.path)
            fake.blocks.append(payload.get("blocks"))
            self.send_response(fake.status)
            if fake.location is not None:
                self.send_header("Location", fake.location)
            self.end_headers()

        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    fake.url = f"http://127.0.0.1:{server.server_port}"
    webhook_url = f"{fake.url}/services/test"
    monkeypatch.setenv(slack.WEBHOOK_URL_VARIABLE, webhook_url)
    secret_watch.add_secret(slack.WEBHOOK_URL_VARIABLE, webhook_url)
    yield fake
    server.shutdown()
    server.server_close()


@dataclass(frozen=True)
class NtfyPost:
    """One message that the fake ntfy topic took: its line and the headers that ntfy reads."""

    line: str
    title: str
    priority: str
    click: str | None = None


class FakeNtfy:
    """An ntfy topic on 127.0.0.1 that records each post and answers `status`."""

    def __init__(self) -> None:
        self.posts: list[NtfyPost] = []
        self.status = 200


@pytest.fixture
def fake_ntfy(monkeypatch: pytest.MonkeyPatch, secret_watch: SecretWatch) -> Generator[FakeNtfy]:
    """The fake topic, running, with `YESMERGE_NTFY_TOPIC_URL` set to its URL. The watch of the leak
    check watches the URL, and reads the line and the headers of each post."""
    fake = FakeNtfy()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            line = self.rfile.read(int(self.headers["Content-Length"])).decode()
            headers = self.headers
            post = NtfyPost(line=line, title=headers["Title"], priority=headers["Priority"], click=headers["Click"])
            secret_watch.saw("an ntfy post", f"{line}\n{headers}")
            fake.posts.append(post)
            self.send_response(fake.status)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    topic_url = f"http://127.0.0.1:{server.server_port}/test-topic"
    monkeypatch.setenv(ntfy.TOPIC_URL_VARIABLE, topic_url)
    secret_watch.add_secret(ntfy.TOPIC_URL_VARIABLE, topic_url)
    yield fake
    server.shutdown()
    server.server_close()


#: The record time of each row of `checkpoint_row`.
CHECKPOINT_TIME = datetime(2026, 10, 6, 9, tzinfo=UTC)


def checkpoint_row(  # noqa: PLR0913
    work_item_id: int, identifier: int, kind: CheckpointKind, *, cognitive: int = 0, lines: int = 100
) -> NewCheckpoint:
    """A checkpoint row of the work item whose one source file holds `cognitive` and `lines` at the head
    and 0 and 100 at the merge base, at a head that `identifier` numbers. Each line is a code line."""
    return NewCheckpoint(
        work_item_id=work_item_id,
        kind=kind,
        label="",
        base_sha="b" * 40,
        head_sha=f"{identifier:040d}",
        recorded_at=CHECKPOINT_TIME,
        cognitive_src=cognitive,
        cognitive_tests=0,
        cyclomatic_src=cognitive,
        source_lines=lines,
        source_functions=0,
        source_classes=0,
        source_parameters=0,
        per_file={
            "src/app.py": FileChange(
                base=FileTotals(cognitive=0, lines=100, code_lines=100),
                head=FileTotals(cognitive=cognitive, lines=lines, code_lines=lines),
            )
        },
    )


def github_sample(name: str) -> str:
    return (GITHUB_SAMPLES / f"{name}.json").read_text(encoding="utf-8")


def git(folder: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-c", "user.name=test", "-c", "user.email=test@example.com", "-C", str(folder), *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


WORKTREE_CALL_TIMED_OUT = "did not finish within 30.0 s"


def timed_out_worktree_call(subcommand: str) -> Callable[..., str]:
    """A stand-in for `yesmerge.origins.git.run` whose `git worktree <subcommand>` raises the error
    of a call past its timeout, and which runs every other command."""

    def call(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        if "worktree" in command and subcommand in command:
            raise YesMergeError(f"worktree {subcommand} {WORKTREE_CALL_TIMED_OUT}")
        return run_command(command, timeout, environment=environment)

    return call


def new_repository(folder: Path, origin_url: str | None) -> Path:
    """A git repository with one commit, and an `origin` remote when a URL is given. The repository
    runs no automatic maintenance, which would write in the background into a repository that a
    test copies."""
    folder.mkdir(parents=True)
    git(folder, "init", "--quiet", "--initial-branch=main")
    git(folder, "config", "maintenance.auto", "false")
    git(folder, "commit", "--quiet", "--allow-empty", "--message", "start")
    if origin_url is not None:
        git(folder, "remote", "add", "origin", origin_url)
    return folder.resolve()


#: The upstream, the bare `origin` and the clone of a cloned checkout.
UPSTREAM_FOLDER, ORIGIN_FOLDER, CLONE_FOLDER = "upstream", "origin.git", "widget"
CLONE_FOLDERS = (UPSTREAM_FOLDER, ORIGIN_FOLDER, CLONE_FOLDER)


class MakeRepository:
    """The maker of the git repositories of a test process. The maker builds each kind of repository
    once under `root`, and gives each call a copy, which takes less time than a build."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.template = new_repository(root / "repository", None)
        self.clones: dict[frozenset[tuple[str, str]], Path] = {}

    def __call__(self, folder: Path, origin_url: str | None) -> Path:
        """A git repository at `folder`, as `new_repository` says."""
        shutil.copytree(self.template, folder)
        if origin_url is not None:
            git(folder, "remote", "add", "origin", origin_url)
        return folder.resolve()

    def cloned(self, folder: Path, files: Mapping[str, str]) -> Path:
        """The clone `folder/widget` of a bare `folder/origin.git`, whose `main` holds `files`, by path."""
        key = frozenset(files.items())
        if key not in self.clones:
            self.clones[key] = self._built_clone(files)
        for name in CLONE_FOLDERS:
            shutil.copytree(self.clones[key] / name, folder / name)
        git(folder / CLONE_FOLDER, "remote", "set-url", "origin", str(folder / ORIGIN_FOLDER))
        return (folder / CLONE_FOLDER).resolve()

    def _built_clone(self, files: Mapping[str, str]) -> Path:
        """A new folder under `root` that holds the folders of `CLONE_FOLDERS`."""
        folder = self.root / f"clone-{len(self.clones)}"
        upstream = self(folder / UPSTREAM_FOLDER, None)
        for path, text in files.items():
            (upstream / path).parent.mkdir(parents=True, exist_ok=True)
            (upstream / path).write_text(text, encoding="utf-8")
        git(upstream, "add", ".")
        git(upstream, "commit", "--quiet", "--message", "the widget")
        git(folder, "clone", "--quiet", "--bare", str(upstream), str(folder / ORIGIN_FOLDER))
        git(folder, "clone", "--quiet", str(folder / ORIGIN_FOLDER), str(folder / CLONE_FOLDER))
        return folder


@pytest.fixture(scope="session")
def make_repository(tmp_path_factory: pytest.TempPathFactory) -> MakeRepository:
    """The maker of the git repositories of the test process."""
    return MakeRepository(tmp_path_factory.mktemp("repositories"))


@dataclass(frozen=True)
class RegisteredCheckout:
    """The checkout of a registered repository, and the open database that registers it."""

    folder: Path
    connection: sqlite3.Connection


@contextmanager
def registered(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[RegisteredCheckout]:
    """Register the repository at `folder` as `acme/widget`, project 1, with a connection open for the
    length of the block, and make `folder` the current folder until `monkeypatch` tears down."""
    with open_database() as connection:
        add_project(connection, "acme/widget", folder)
        monkeypatch.chdir(folder)
        yield RegisteredCheckout(folder=folder, connection=connection)


def change_settings(repo: str, change: ProjectSettingsChange) -> None:
    """Keep the values that `change` names in the row of the registered project `repo`, as an edit on
    the dashboard does."""
    with open_database() as connection:
        change_project_settings(connection, project_of_repo(connection, repo).id, change)


@pytest.fixture
def repository_folder(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """The repository that `registered_checkout` registers: `tmp_path/widget` with its GitHub `origin`.
    A test module that needs a repository of another shape, such as the clone of `MakeRepository.cloned`,
    defines its own `repository_folder`."""
    return make_repository(tmp_path / "widget", "https://github.com/acme/widget.git")


@pytest.fixture
def registered_checkout(repository_folder: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[RegisteredCheckout]:
    """The repository of `repository_folder`, registered as project 1 and made the current folder."""
    with registered(repository_folder, monkeypatch) as checkout:
        yield checkout


@pytest.fixture
def gadget(widget: Path, tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A second registered project, `acme/gadget`, with no work item and no plan, beside the `widget`
    of the test's module. Returns its checkout."""
    checkout = make_repository(tmp_path / "gadget", None)
    (checkout / "yesmerge.toml").write_text('[project]\ndefault_branch = "main"\n', encoding="utf-8")
    with open_database() as connection:
        add_project(connection, "acme/gadget", checkout)
    return checkout


@pytest.fixture
def database(registered_checkout: RegisteredCheckout) -> sqlite3.Connection:
    """The open database of the registered checkout. A test module that needs rows on top of the
    registration defines its own `database`."""
    return registered_checkout.connection


@contextmanager
def local_zone(monkeypatch: pytest.MonkeyPatch, zone: str) -> Generator[None]:
    """Make `zone` the local time zone inside the block. On Windows, `zone` must be a TZ string of three
    letters and a fixed offset, such as `IDT-3`, because the C runtime of Windows reads no other form."""
    monkeypatch.setenv("TZ", zone)
    read_local_zone()
    try:
        yield
    finally:
        monkeypatch.undo()
        read_local_zone()


#: The local time zone of `jerusalem_time`. The C runtime of Windows reads no summer time, so there the
#: zone stays three hours ahead of UTC, as Asia/Jerusalem is in the summer. A test of a moment in the
#: winter of Asia/Jerusalem takes the mark `only_on_posix`.
JERUSALEM_ZONE = "IDT-3" if sys.platform == "win32" else "Asia/Jerusalem"


@pytest.fixture
def jerusalem_time(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """The local time zone is Asia/Jerusalem, three hours ahead of UTC in September."""
    with local_zone(monkeypatch, JERUSALEM_ZONE):
        yield


def noon_zone(now: datetime) -> str:
    """The TZ string of a fixed offset from UTC, in whole minutes, in which the local clock reads
    `now` within the first minute after noon, never before noon."""
    minutes_ahead = math.ceil((now.replace(hour=12, minute=0, second=0, microsecond=0) - now) / timedelta(minutes=1))
    # A POSIX TZ string names the offset west of UTC, so a zone ahead of UTC takes a minus sign.
    sign = "-" if minutes_ahead >= 0 else "+"
    return f"NON{sign}{abs(minutes_ahead) // 60}:{abs(minutes_ahead) % 60:02d}"


@pytest.fixture
def midday_time(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """The local time zone is the noon zone of now. A test on the real clock that moves a time back by up
    to 12 hours then stays on the local day of now, and a test that counts whole hours since local
    midnight reads 12 for the first hour of the test."""
    with local_zone(monkeypatch, noon_zone(datetime.now(UTC))):
        yield


@pytest.fixture
def connection() -> Generator[sqlite3.Connection]:
    """The migrated database of the test, holding the parent rows of the samples."""
    with open_database() as opened:
        for table, row in (*PARENT_ROWS, *RANKED_LIST_PARENT_ROWS):
            insert(opened, table, row)
        yield opened


@pytest.fixture
def own_process_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process table that holds only this test's own process, which a fake session names to be
    alive, with no job under it."""
    row = ProcessRow(pid=os.getpid(), parent_pid=1, started_at=datetime.now(UTC), command="claude --bg")

    def table(timeout: float) -> list[ProcessRow]:
        return [row]

    monkeypatch.setattr(processes, "process_table", table)


class FakeMachine:
    """The kernel's memory readings: normal pressure and plenty of free memory, until a test says otherwise."""

    def __init__(self) -> None:
        self.pressure: MemoryPressure | None = MemoryPressure.NORMAL
        self.free_bytes = 64 * GIGABYTE
        self.total_bytes = 128 * GIGABYTE
        self.footprint_of: dict[int, int] = {}

    def footprints(self, timeout: float) -> dict[int, int]:
        return self.footprint_of

    def memory_pressure(self, timeout: float) -> MemoryPressure | None:
        return self.pressure

    def physical_memory(self, timeout: float) -> PhysicalMemory:
        return PhysicalMemory(free_bytes=self.free_bytes, total_bytes=self.total_bytes)


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> FakeMachine:
    fake = FakeMachine()
    monkeypatch.setattr(processes, "footprints", fake.footprints)
    monkeypatch.setattr(processes, "memory_pressure", fake.memory_pressure)
    monkeypatch.setattr(processes, "physical_memory", fake.physical_memory)
    return fake


@pytest.fixture
def usage_allows() -> None:
    """A Claude sample that the pacing rule passes: 10% of a week that resets in three days. The
    sample is five minutes old, past the sampler's shortest gap, so a pass that launches starts a turn."""
    now = datetime.now(UTC)
    sample = Sample(
        at=now - timedelta(minutes=5),
        seven_day_percent=10,
        seven_day_resets_at=now + timedelta(days=3),
        window_started_at=now - timedelta(days=4),
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )
    with open_database() as connection:
        add_usage_row(connection, "claude", sample)


def exited_pid() -> int:
    """The pid of a process that has exited and that `psutil.pid_exists` no longer finds. On Windows
    an exited process stays in the process list while another process holds a handle to it, such as
    a virus scanner. So the helper waits until the list drops the pid. The helper raises an
    `AssertionError` when the pid stays listed past `EXITED_PID_WAIT_SECONDS`, such as when a new
    process reused the pid."""
    pid = _run_to_exit()
    deadline = time.monotonic() + EXITED_PID_WAIT_SECONDS
    while psutil.pid_exists(pid):
        if time.monotonic() > deadline:
            raise AssertionError(f"the exited process {pid} still runs after {EXITED_PID_WAIT_SECONDS} seconds")
        time.sleep(EXITED_PID_POLL_SECONDS)
    return pid


def _run_to_exit() -> int:
    """Run a process that exits at once, wait for its exit, and return its pid. Python deletes the
    `Popen` object at the return. On Windows the deletion closes this process's handle to the child.
    `exited_pid` needs that handle closed before it polls, or the pid stays listed until the deadline."""
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    return child.pid


@dataclass(frozen=True)
class BackgroundStart:
    """One `claude --bg` the fake Claude CLI ran: its arguments, with `STARTED_SETTINGS` in place of
    the path of its settings file, its folder, its environment and what its settings file held."""

    arguments: list[str]
    folder: Path | None
    environment: Mapping[str, str] | None
    settings: dict[str, Any]


#: What `BackgroundStart.arguments` holds in place of the path of the settings file, which has a path
#: of its own for each branch.
STARTED_SETTINGS = "<the settings file of the start>"


class FakeClaude:
    """The Claude CLI as the tests see it: a session list the test sets, and a record of every
    `claude stop`, every stop of the background host and every `claude --bg`. Each `claude --bg` lists a busy background session with
    this test's own process, unless `start_fails` is set."""

    def __init__(self) -> None:
        self.sessions: list[dict[str, object]] = []
        self.stopped: list[str] = []
        self.started: list[BackgroundStart] = []
        self.list_fails = False
        #: How many times a command read `claude agents --json`.
        self.list_reads = 0
        #: How many seconds `claude agents --json` takes. A call whose timeout is shorter times out.
        self.list_seconds = 0.0
        self.stop_fails = False
        #: How many times a command ran the stop of the CLI's background host, and whether the stop fails.
        self.host_stops = 0
        self.host_stop_fails = False
        self.start_fails = False
        self.start_times_out = False
        #: What a session's SessionEnd hook does when `claude stop` stops the session with this short id.
        self.on_stop: Callable[[str], None] | None = None

    def list_session(  # noqa: PLR0913
        self,
        session_id: str,
        kind: str,
        pid: int | None,
        short_id: str | None = None,
        place: tuple[str, Path] | None = None,
    ) -> None:
        """List a session in a turn. `place` is the session's name and folder, which default to
        `<kind> worker` and `/`."""
        name, cwd = place or (f"{kind} worker", Path("/"))
        self.sessions.append(
            {
                "sessionId": session_id,
                "id": short_id,
                "name": name,
                "kind": kind,
                "pid": pid,
                "status": "busy",
                "cwd": str(cwd),
                "startedAt": 1790000000000,
            }
        )

    def end_the_turn(self, session_id: str) -> None:
        """List the session as between turns."""
        session = next(session for session in self.sessions if session["sessionId"] == session_id)
        session["status"] = "idle"

    def run(  # noqa: PLR0913
        self,
        command: Sequence[str],
        timeout: float,
        *,
        environment: Mapping[str, str] | None = None,
        folder: Path | None = None,
    ) -> str:
        match list(command):
            case ["claude", "agents", "--json"] if self.list_fails:
                raise YesMergeError("`claude agents --json` exited 1: not logged in")
            case ["claude", "agents", "--json"] if self.list_seconds > timeout:
                raise YesMergeError(f"`claude agents --json` did not finish within {timeout} s")
            case ["claude", "agents", "--json"]:
                self.list_reads += 1
                return json.dumps(self.sessions)
            case ["claude", "stop", _] if self.stop_fails:
                raise YesMergeError("`claude stop` exited 1: no such session")
            case ["claude", "stop", short_id]:
                self.stopped.append(short_id)
                if self.on_stop is not None:
                    self.on_stop(short_id)
                return ""
            case ["claude", "daemon", "stop", "--any", "--keep-workers"]:
                self.host_stops += 1
                if self.host_stop_fails:
                    raise YesMergeError(
                        "`claude daemon stop --any --keep-workers` exited 1: control socket unreachable"
                    )
                return "stopped\n"
            case ["claude", "--bg", *arguments]:
                return self._start(arguments, folder, environment)
            case _:
                raise AssertionError(f"the fake Claude CLI got {command}")

    def _start(self, arguments: list[str], folder: Path | None, environment: Mapping[str, str] | None) -> str:
        if self.start_fails:
            raise YesMergeError("`claude --bg` exited 1: Workspace not trusted")
        if self.start_times_out:
            raise CommandTimedOutError("`claude --bg` did not finish within 30.0 s")
        at = arguments.index("--settings") + 1
        settings = json.loads(Path(arguments[at]).read_text(encoding="utf-8"))
        shown = [*arguments[:at], STARTED_SETTINGS, *arguments[at + 1 :]]
        self.started.append(BackgroundStart(shown, folder, environment, settings))
        short_id = f"{len(self.started):08x}"
        name = arguments[arguments.index("--name") + 1]
        place = None if folder is None else (name, folder)
        self.list_session(f"{short_id}-session", "background", os.getpid(), short_id, place)
        return f"backgrounded \N{MIDDLE DOT} {short_id} \N{MIDDLE DOT} {name}\n  claude agents   list sessions"


@pytest.fixture
def fake_claude(monkeypatch: pytest.MonkeyPatch) -> FakeClaude:
    fake = FakeClaude()
    monkeypatch.setattr(claude, "run", fake.run)
    return fake


@pytest.fixture
def claude_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder in place of `~/.claude`, whose `projects` folder the transcript reads and
    whose `jobs` folder the job timeline read search. A transcript's creation time is its
    modification time on every system, since Linux reports no creation time. Returns the folder."""
    home = tmp_path / "claude-home"
    (home / "projects").mkdir(parents=True)
    for name in (
        "transcript_files",
        "response_texts",
        "newest_model_response",
        "has_answer",
        "last_record_at",
        "last_prompt_at",
        "folders_worked_in",
        "usage_by_model",
        "human_messages",
        "readable_tail",
        "every_transcript",
        "scan_transcripts",
        "transcript_activity",
    ):
        read = functools.partial(getattr(transcripts, name), projects_root=home / "projects")
        monkeypatch.setattr(transcripts, name, read)
    monkeypatch.setattr(claude, "last_progress_at", functools.partial(claude.last_progress_at, jobs_root=home / "jobs"))
    monkeypatch.setattr(transcripts, "created_at", modified_at)
    return home


def modified_at(path: Path) -> datetime:
    """When the file at `path` was last written, in place of its creation time, which Linux does
    not report."""
    return datetime.fromtimestamp(path.stat().st_mtime, UTC)


@pytest.fixture
def codex_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder in place of `~/.codex/sessions`, where the rollouts are read. Returns the folder."""
    sessions = tmp_path / "codex-sessions"
    sessions.mkdir()
    for name in ("rollouts", "usage_by_model"):
        monkeypatch.setattr(codex, name, functools.partial(getattr(codex, name), sessions_root=sessions))
    return sessions


def response_line(message_id: str, model: str, at: datetime, counts: TokenCounts, text: str = "") -> str:  # noqa: PLR0913
    """One transcript line of a model response of the session `s-1` in the folder `/src/widget`, as the
    Claude CLI writes it."""
    usage = {
        "input_tokens": counts.input,
        "output_tokens": counts.output,
        "cache_creation_input_tokens": counts.cache_write,
        "cache_read_input_tokens": counts.cache_read,
    }
    message = {"id": message_id, "model": model, "content": [{"type": "text", "text": text}], "usage": usage}
    line = {"type": "assistant", "uuid": f"u-{message_id}", "timestamp": at.isoformat(), "message": message}
    return json.dumps(line | {"sessionId": "s-1", "cwd": "/src/widget"})


def write_transcript(claude_home: Path, session_id: str, lines: Sequence[str]) -> None:
    """Append `lines` to the session's transcript under `claude_home`."""
    path = claude_home / "projects" / "-src-widget" / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as transcript:
        transcript.writelines(f"{line}\n" for line in lines)


class Human:
    """The human, typing messages that the transcripts of the test record."""

    def __init__(self, claude_home: Path, checkout: Path) -> None:
        self.claude_home = claude_home
        self.checkout = checkout

    def says(self, words: str, minutes_ago: float = 5, session: str = "s-human", **where: object) -> datetime:
        """Write the message as a typed turn, or with `queued=True` as a message typed while the
        model worked, or with `kind="bg"` into a background session. Return its time."""
        at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
        record: dict[str, object] = {
            "uuid": str(uuid4()),
            "timestamp": at.isoformat(),
            "sessionId": session,
            "cwd": str(where.get("folder", self.checkout)),
        }
        if "kind" in where:
            record["sessionKind"] = where["kind"]
        human = {"kind": "human"}
        if where.get("queued"):
            record |= {"type": "attachment", "attachment": {"type": "queued_command", "prompt": words, "origin": human}}
        else:
            record |= {"type": "user", "message": {"role": "user", "content": words}, "origin": human}
        write_transcript(self.claude_home, session, [json.dumps(record)])
        return at


class FakeGithub:
    """GitHub as the tests see it: every PR, with its branch, its state, when it opened and its labels,
    the head `head_sha` that every PR has unless `heads` gives the PR its own, the merge base that
    `compare` answers, the pairs `compare` was asked about, and the comments a command posted. A
    command finds, edits and deletes only the dated comments of a conversation, not the comments it
    posted. Also every issue, with its title, its body, its labels, when it
    opened, why and when it closed, and each file edit a PR opened. Issues and PRs share the numbers and the
    labels. A PR changes the files that `changed_files` names, and has no review thread. Also the failed CI runs, those whose job GitHub never
    started, and the runs a test reran. Every write other than `merge` fails while `writes_fail` is
    set, and `merge_answer` alone decides how a merge answers. The read of a
    number in `unknown` fails. A merge merges the PR's branch into `main` of the origin of
    `origin_clone`, as `merge_answer` says. An issue's sub-issues are the issues that name it in
    `parents`. Also the repositories: the spelling GitHub gives each, the ones `gh` cannot read, and
    the labels of each. A call of a function named in `failing` raises, and so does a diff while
    `diff_too_large` is set."""

    def __init__(self) -> None:
        #: When the fake opened. A PR opens at this time unless the test says otherwise.
        self.now = datetime.now(UTC)
        #: The name of each function of `github` that the code called, in the order of the calls.
        self.calls: list[str] = []
        #: The name and the repository of each call of a function of `github` whose first argument
        #: names a repository, in the order of the calls.
        self.repository_calls: list[tuple[str, str]] = []
        #: The repositories that anyone can read. Every other repository is private.
        self.public_repositories: set[str] = set()
        #: The PRs whose read fails, as GitHub's answer of HTTP 502 makes it fail.
        self.failing_pull_requests: set[int] = set()
        #: The PRs that GitHub does not show, whose read by number finds no PR.
        self.gone_pull_requests: set[int] = set()
        #: The open PRs that are drafts.
        self.drafts: set[int] = set()
        #: Whether GitHub can merge each PR into the default branch.
        self.mergeable: Mergeable = "UNKNOWN"
        #: Whether the rules of the default branch let GitHub merge each PR.
        self.merge_state: MergeState = "UNKNOWN"
        #: The names of the functions of `github` whose call fails, as GitHub's answer of HTTP 502 makes it fail.
        self.failing: set[str] = set()
        self.diff_too_large = False
        self.pull_requests: dict[int, tuple[str, PullRequestState, datetime]] = {}
        self.issues: dict[int, tuple[str, str]] = {}
        self.closed: dict[int, IssueCloseReason | Literal["completed"]] = {}
        self.unknown: set[int] = set()
        self.labels: dict[int, list[str]] = {}
        #: The issues and PRs of an author outside `TRUSTED_AUTHOR_ROLES`.
        self.strangers: set[int] = set()
        #: The body of a PR, where a test sets it. Otherwise a PR has an empty body.
        self.bodies: dict[int, str] = {}
        self.comments: list[tuple[int, str]] = []
        #: The dated comments of each issue's or PR's conversation, where a test sets them.
        self.conversation: dict[int, list[Comment]] = {}
        #: The dated comments on each PR's diff, where a test sets them.
        self.on_diff: dict[int, list[DiffComment]] = {}
        #: The reviews of each PR that hold a text, where a test sets them.
        self.reviews: dict[int, list[PullRequestReview]] = {}
        self.writes_fail = False
        self.head_sha = "abc"
        self.merge_base = "abc"
        self.compared: list[tuple[str, str]] = []
        #: The paths that the comparison of two commits lists.
        self.compared_paths: tuple[str, ...] = ()
        self.commit_messages: tuple[str, ...] = ()
        #: The title of each PR whose title is not `PR <number>`.
        self.titles: dict[int, str] = {}
        #: Whether every branch exists on GitHub. Otherwise only the branches of a PR exist.
        self.every_branch_pushed = True
        #: When an issue opened, where a test sets it. Otherwise issue `n` opened `n` minutes after
        #: `FIRST_ISSUE_OPENED`.
        self.created: dict[int, datetime] = {}
        #: When an issue or a PR closed, where a test sets it. Otherwise a closed issue or PR closed when it opened.
        self.closed_at: dict[int, datetime] = {}
        self.changed_files: dict[int, list[str]] = {}
        #: The GitHub status of each changed path in every PR, where a test sets it. Otherwise a changed path is modified.
        self.file_statuses: dict[str, str] = {}
        #: The repositories whose open PRs GitHub cannot list.
        self.unreachable: set[str] = set()
        #: The head of each PR, where a test sets it. Otherwise a PR has the head `head_sha`.
        self.heads: dict[int, str] = {}
        #: The newest run of each check at each commit, where a test sets them. Otherwise a commit has no run.
        self.check_runs_at: dict[str, list[CheckRun]] = {}
        #: The clone whose `origin` holds GitHub's repository, where a test sets it. `compare` then
        #: answers the merge base in that clone, and `merge` merges from that clone.
        self.origin_clone: Path | None = None
        self.merge_answer: MergeAnswer = "ok"
        #: The PRs that `merge` merged, in order.
        self.merged: list[int] = []
        #: The merge commit of each PR that `merge` merged. Otherwise a merged PR merged as `def`.
        self.merge_shas: dict[int, str] = {}
        #: The parent issue of each issue that a test filed with a parent.
        self.parents: dict[int, int] = {}
        #: The parent of each issue whose parent lies in another repository, where a test sets it.
        self.outside_parents: dict[int, IssueReference] = {}
        #: The repository of each issue that lies in another repository than the one a list of
        #: issues asks for, where a test sets it. A comment or a close of the issue in another
        #: repository fails.
        self.repositories: dict[int, str] = {}
        #: How many of the next lists of each label's issues answer empty, as GitHub sometimes does.
        self.empty_label_lists: dict[str, int] = {}
        #: How many of the next lists of each label's issues answer the first page empty, so that
        #: only the oldest issue stays, as GitHub did on 2026-10-22.
        self.missing_first_pages: dict[str, int] = {}
        #: The spelling GitHub gives a repository, where a test sets it. Otherwise GitHub keeps the
        #: spelling it was asked for.
        self.spellings: dict[str, str] = {}
        self.unreadable_repositories: set[str] = set()
        #: The labels of each repository, by name.
        self.repository_labels: dict[str, dict[str, Label]] = {}

    def repository_name(self, repo: str, timeout: float) -> str:
        if repo in self.unreadable_repositories:
            raise YesMergeError(f"`gh repo view {repo}` exited 1: Could not resolve to a Repository")
        return self.spellings.get(repo, repo)

    def repository_is_private(self, repo: str, timeout: float) -> bool:
        if repo in self.unreadable_repositories:
            raise YesMergeError(f"`gh api repos/{repo}` exited 1: HTTP 404")
        return repo not in self.public_repositories

    def labels_of(self, repo: str, timeout: float) -> list[Label]:
        return list(self.repository_labels.get(repo, {}).values())

    def create_label(self, repo: str, label: Label, timeout: float) -> None:
        self._write()
        self.repository_labels.setdefault(repo, {})[label.name] = label

    def edit_label(self, repo: str, name: str, label: Label, timeout: float) -> None:  # noqa: PLR0913
        self._write()
        del self.repository_labels[repo][name]
        self.repository_labels[repo][label.name] = label

    def add(  # noqa: PLR0913
        self,
        number: int,
        branch: str,
        state: PullRequestState,
        opened: datetime | None = None,
        labels: Sequence[str] = (),
    ) -> None:
        """A PR, opened at `now` unless `opened` says otherwise."""
        self.pull_requests[number] = (branch, state, opened or self.now)
        self.labels[number] = list(labels)

    def put_issue(self, issue: BacklogIssue | ListedIssue) -> None:
        """Hold the issue with its title, body, labels, opening, parent and, for a listed issue, its
        closing. The count of the issue's sub-issues comes from `parents`, not from `issue`."""
        self.issues[issue.number] = (issue.title, issue.body)
        self.labels[issue.number] = list(issue.labels)
        self.created[issue.number] = issue.created_at
        if issue.parent is not None:
            self.parents[issue.number] = issue.parent
        if not isinstance(issue, ListedIssue) or issue.closing is None:
            return
        if issue.closing not in ISSUE_CLOSINGS:
            raise ValueError(f"an issue cannot close as {issue.closing!r}")
        self.closed[issue.number] = ISSUE_CLOSINGS[issue.closing]
        if issue.closed_at is not None:
            self.closed_at[issue.number] = issue.closed_at

    def add_label(self, repo: str, number: int, label: str, timeout: float) -> None:  # noqa: PLR0913
        self._write()
        self.labels[number].append(label)

    def remove_label(self, repo: str, number: int, label: str, timeout: float) -> None:  # noqa: PLR0913
        self._write()
        self.labels[number].remove(label)

    def add_comment(self, repo: str, number: int, body: str, timeout: float) -> str:  # noqa: PLR0913
        self._write_in(repo, number)
        self.comments.append((number, body))
        return f"https://github.com/{repo}/issues/{number}#issuecomment-{len(self.comments)}"

    def add_comment_as_posted(self, repo: str, number: int, body: str, timeout: float) -> PostedComment:  # noqa: PLR0913 -- fewer parameters would break the signature of `add_comment_as_posted`, which the fake replaces
        self._write_in(repo, number)
        self.comments.append((number, body))
        return PostedComment(id=len(self.comments), body=body)

    def conversation_comments(self, repo: str, number: int, timeout: float) -> list[Comment]:
        return self.conversation.get(number, [])

    def comments_by_marker(self, repo: str, number: int, marker: str, timeout: float) -> list[Comment]:  # noqa: PLR0913
        return [comment for comment in self.conversation.get(number, []) if comment.body.startswith(marker)]

    def edit_comment(self, repo: str, comment_id: int, body: str, timeout: float) -> None:  # noqa: PLR0913
        self._write()
        comments, index = self._dated_comment(comment_id)
        comments[index] = comments[index].model_copy(update={"body": body})

    def delete_comment(self, repo: str, comment_id: int, timeout: float) -> None:
        self._write()
        comments, index = self._dated_comment(comment_id)
        del comments[index]

    def _dated_comment(self, comment_id: int) -> tuple[list[Comment], int]:
        """The conversation that holds the dated comment `comment_id`, and the comment's place in it."""
        for comments in self.conversation.values():
            for index, comment in enumerate(comments):
                if comment.id == comment_id:
                    return comments, index
        raise AssertionError(f"no dated comment {comment_id}")

    def pull_request_comments(self, repo: str, number: int, timeout: float) -> PullRequestComments:
        return PullRequestComments(
            on_diff=tuple(self.on_diff.get(number, [])),
            conversation=tuple(self.conversation_comments(repo, number, timeout)),
        )

    def pull_request_reviews(self, repo: str, number: int, timeout: float) -> list[PullRequestReview]:
        return self.reviews.get(number, [])

    def create_issue(self, repo: str, new: NewIssue, timeout: float) -> FiledIssue:
        self._write()
        number = max([*self.labels, 0]) + 1
        self.issues[number] = (new.title, new.body)
        self.labels[number] = list(new.labels)
        return FiledIssue(number=number, author="acme", author_role="OWNER")

    def make_sub_issue(self, repo: str, number: int, parent: int, timeout: float) -> None:  # noqa: PLR0913
        self._write()
        self.parents[number] = parent

    def issue(self, repo: str, number: int, timeout: float) -> Issue:
        if number in self.unknown:
            raise github.IssueGoneError(f"`gh api repos/{repo}/issues/{number}` exited 1: HTTP 404")
        return Issue(
            title=self.issues[number][0] if number in self.issues else f"Issue {number}",
            body=self.issues[number][1] if number in self.issues else "",
            created_at=self._created(number),
            labels=tuple(self.labels.get(number, ())),
            state="open" if self._closing(number) is None else "closed",
            pull_request=number in self.pull_requests,
            closing=self._closing(number),
            closed_at=None if number not in self.closed else self.closed_at.get(number, self._created(number)),
            parent=self.parents.get(number),
            outside_parent=self.outside_parents.get(number),
            sub_issues=self._sub_issue_count(number),
            author="acme",
            author_role="OWNER",
        )

    def _sub_issue_count(self, number: int) -> SubIssueCount:
        """The count of the issues that name `number` as their parent, and of the closed ones."""
        children = [child for child, parent in self.parents.items() if parent == number]
        return SubIssueCount(total=len(children), closed=sum(child in self.closed for child in children))

    def sub_issues(self, repo: str, number: int, timeout: float) -> list[ListedIssue]:
        """The issues that name `number` in `parents`, and the issues whose parent in `outside_parents`
        is issue `number` of `repo`."""
        outside = IssueReference(repo=repo, number=number)
        children = {child for child, parent in self.parents.items() if parent == number}
        children |= {child for child, parent in self.outside_parents.items() if parent == outside}
        return [self._listed(repo, child) for child in sorted(children)]

    def _closing(self, number: int) -> Closing | None:
        if number in self.pull_requests:
            state = self.pull_requests[number][1]
            return None if state == "OPEN" else "merged" if state == "MERGED" else "closed without a merge"
        reason = self.closed.get(number)
        if reason is None:
            return None
        return next(closing for closing, held in ISSUE_CLOSINGS.items() if held == reason)

    def _created(self, number: int) -> datetime:
        return self.created.get(number, FIRST_ISSUE_OPENED + timedelta(minutes=number))

    def _listed(self, repo: str, number: int) -> ListedIssue:
        title, body = self.issues[number]
        closed = None if number not in self.closed else self.closed_at.get(number, self._created(number))
        return ListedIssue(
            number=number,
            title=title,
            body=body,
            labels=tuple(self.labels.get(number, ())),
            created_at=self._created(number),
            repo=self.repositories.get(number, repo),
            closed_at=closed,
            closing=self._closing(number),
            parent=self.parents.get(number),
            sub_issues=self._sub_issue_count(number),
            author="acme",
            author_role="OWNER",
        )

    def issues_changed_since(self, repo: str, since: datetime, timeout: float) -> list[ListedIssue]:
        listed = [self._listed(repo, number) for number in self.issues]
        return [issue for issue in listed if max(issue.created_at, issue.closed_at or issue.created_at) >= since]

    def label_list(self, repo: str, label: str, state: IssueState, timeout: float) -> LabelList:  # noqa: PLR0913
        if self.empty_label_lists.get(label, 0):
            self.empty_label_lists[label] -= 1
            return LabelList(issues=(), whole=True)
        listed = [self._listed(repo, number) for number in self.issues if label in self.labels.get(number, ())]
        matching = [issue for issue in listed if state == "all" or (issue.closed_at is None) == (state == "open")]
        if self.missing_first_pages.get(label, 0):
            self.missing_first_pages[label] -= 1
            # GitHub lists the newest issue first, so the last page holds the oldest issue.
            oldest = min(matching, key=lambda issue: issue.number)
            return LabelList(issues=(oldest,), whole=False)
        return LabelList(issues=tuple(matching), whole=True)

    def open_items(self, repo: str, timeout: float) -> list[OpenItem]:
        return [
            OpenItem(
                number=number,
                title=self.issues[number][0] if number in self.issues else f"Item {number}",
                labels=tuple(self.labels.get(number, ())),
                pull_request=number in self.pull_requests,
                sub_issues=None if number in self.pull_requests else self._sub_issue_count(number),
                author="acme",
                author_role="NONE" if number in self.strangers else "OWNER",
                trusted=number not in self.strangers,
            )
            for number in sorted({*self.issues, *self.pull_requests})
            if self._closing(number) is None
        ]

    def named_item(self, repo: str, number: int, timeout: float) -> Issue | None:
        if number in self.unknown or (number not in self.issues and number not in self.pull_requests):
            return None
        return self.issue(repo, number, timeout)

    def named_item_state(self, repo: str, number: int, timeout: float) -> NamedItemState:
        if number not in self.issues and number not in self.pull_requests:
            return "not on GitHub"
        return self._closing(number) or "open"

    def edit_issue_body(self, repo: str, number: int, body: str, timeout: float) -> None:  # noqa: PLR0913
        self._write()
        self.issues[number] = (self.issues[number][0], body)

    def close_issue(self, repo: str, number: int, reason: IssueCloseReason, timeout: float) -> None:  # noqa: PLR0913
        self._write_in(repo, number)
        self.closed[number] = reason

    def open_backlog_issues(self, repo: str, timeout: float) -> list[BacklogIssue]:
        return [
            BacklogIssue(
                number=number,
                title=title,
                body=body,
                labels=tuple(self.labels[number]),
                created_at=self._created(number),
                parent=self.parents.get(number),
                sub_issues=self._sub_issue_count(number),
                author="acme",
                author_role="OWNER",
            )
            for number, (title, body) in self.issues.items()
            if number not in self.closed and BACKLOG_LABEL in self.labels[number]
        ]

    def mergeability(self, repo: str, number: int, timeout: float) -> PullRequest:
        return self.pull_request(repo, number, timeout)

    def files(self, repo: str, number: int, timeout: float) -> list[ChangedFile]:
        return [
            ChangedFile(
                path=path,
                additions=1,
                deletions=0,
                status=self.file_statuses.get(path, MODIFIED_STATUS),
                previous_path=None,
            )
            for path in self.changed_files.get(number, [])
        ]

    def diff(self, repo: str, number: int, timeout: float) -> str:
        if self.diff_too_large:
            raise github.DiffTooLargeError("`gh pr diff` exited 1: HTTP 406")
        return ""

    def review_threads(self, repo: str, number: int, timeout: float) -> list[ReviewThread]:
        return []

    def check_runs(self, repo: str, commit: str, timeout: float) -> list[CheckRun]:
        return self.check_runs_at.get(commit, [])

    def compare(self, repo: str, base: str, head: str, timeout: float) -> Comparison:  # noqa: PLR0913
        self.compared.append((base, head))
        clone = self.origin_clone
        merge_base = self.merge_base if clone is None else git(clone, "merge-base", base, head)
        return Comparison(merge_base=merge_base, paths=self.compared_paths, messages=self.commit_messages)

    def merge(self, repo: str, number: int, expected_head: str, timeout: float) -> str:  # noqa: PLR0913
        branch, _, opened = self.pull_requests[number]
        assert self.origin_clone is not None
        assert self._head(number) == expected_head
        if self.merge_answer in ("refused", "unreachable"):
            if self.merge_answer == "unreachable":
                self.failing_pull_requests.add(number)
            raise YesMergeError(MERGE_ERROR)
        clone = self.origin_clone
        git(clone, "fetch", "--quiet", "origin")
        git(clone, "checkout", "--quiet", "--detach", "origin/main")
        git(clone, "merge", "--quiet", "--no-ff", "--message", f"Merge #{number}", f"origin/{branch}")
        git(clone, "push", "--quiet", "origin", "HEAD:main")
        self.merge_shas[number] = git(clone, "rev-parse", "HEAD")
        self.closed_at[number] = datetime.now(UTC)
        self.pull_requests[number] = (branch, "MERGED", opened)
        self.merged.append(number)
        if self.merge_answer == "lost":
            raise YesMergeError(MERGE_ERROR)
        return self.merge_shas[number]

    def _head(self, number: int) -> str:
        return self.heads.get(number, self.head_sha)

    def _write(self) -> None:
        if self.writes_fail:
            raise YesMergeError("`gh api` exited 1: HTTP 502")

    def _write_in(self, repo: str, number: int) -> None:
        """A write to issue `number` of `repo`, which fails for an issue of another repository."""
        if self.repositories.get(number, repo) != repo:
            raise AssertionError(f"#{number} lies in {self.repositories[number]}, not in {repo}")
        self._write()

    def open_pull_requests(self, repo: str, timeout: float) -> OpenPullRequests:
        if repo in self.unreachable:
            raise YesMergeError("`gh api graphql` exited 1: error connecting to api.github.com")
        return OpenPullRequests(
            default_branch="main",
            pull_requests=tuple(
                OpenPullRequest(
                    number=number,
                    title=self.titles.get(number, f"PR {number}"),
                    head_branch=branch,
                    head_sha=self._head(number),
                    draft=number in self.drafts,
                    labels=tuple(self.labels[number]),
                    created_at=opened,
                    updated_at=opened,
                    author="acme",
                    author_role="OWNER",
                )
                for number, (branch, state, opened) in self.pull_requests.items()
                if state == "OPEN"
            ),
        )

    def pull_request(self, repo: str, number: int, timeout: float) -> PullRequest:
        if number in self.failing_pull_requests:
            raise YesMergeError(f"`gh pr view {number}` exited 1: HTTP 502")
        if number in self.gone_pull_requests:
            raise github.PullRequestGoneError(
                f"`gh api graphql` exited 1: gh: Could not resolve to a PullRequest with the number of {number}."
            )
        branch, state, opened = self.pull_requests[number]
        merged = state == "MERGED"
        return PullRequest(
            number=number,
            title=self.titles.get(number, f"PR {number}"),
            body=self.bodies.get(number, ""),
            state=state,
            draft=number in self.drafts,
            head_branch=branch,
            head_sha=self._head(number),
            base_branch="main",
            labels=tuple(self.labels[number]),
            mergeable=self.mergeable,
            merge_state=self.merge_state,
            merge_sha=self.merge_shas.get(number, "def") if merged else None,
            merged_at=self.closed_at.get(number, opened) if merged else None,
            author="acme",
            author_role="OWNER",
        )

    def branches(self, repo: str, names: Sequence[str], timeout: float) -> dict[str, Branch]:
        return {name: self._branch(name) for name in names}

    def _branch(self, name: str) -> Branch:
        pulls = tuple(
            BranchPullRequest(
                number=number,
                title=self.titles.get(number, f"PR {number}"),
                draft=number in self.drafts,
                created_at=opened,
                closed_at=None if state == "OPEN" else self.closed_at.get(number, opened),
                merged_at=self.closed_at.get(number, opened) if state == "MERGED" else None,
                author="acme",
                author_role="OWNER",
            )
            for number, (branch, state, opened) in self.pull_requests.items()
            if branch == name
        )
        return Branch(exists=self.every_branch_pushed or bool(pulls), pull_requests=pulls)


def add_a_plan_of_two_tasks(fake: FakeGithub) -> None:
    """Issue 4 becomes the parent of the backlog issues 5 and 6."""
    fake.issues |= {4: ("a plan", ""), 5: ("a task", ""), 6: ("another task", "")}
    fake.labels |= {4: [], 5: ["backlog"], 6: ["backlog"]}
    fake.parents |= {5: 4, 6: 4}


#: The functions of `origins/github.py` that the fixture `fake_github` replaces with the methods of
#: `FakeGithub` of the same names.
FAKED_GITHUB_FUNCTIONS = (
    "repository_is_private",
    "open_pull_requests",
    "pull_request",
    "branches",
    "add_label",
    "remove_label",
    "add_comment",
    "add_comment_as_posted",
    "conversation_comments",
    "comments_by_marker",
    "edit_comment",
    "delete_comment",
    "pull_request_comments",
    "pull_request_reviews",
    "create_issue",
    "make_sub_issue",
    "issue",
    "edit_issue_body",
    "close_issue",
    "open_backlog_issues",
    "issues_changed_since",
    "label_list",
    "open_items",
    "sub_issues",
    "named_item",
    "named_item_state",
    "mergeability",
    "files",
    "diff",
    "review_threads",
    "check_runs",
    "compare",
    "merge",
    "repository_name",
    "create_label",
    "edit_label",
)


@pytest.fixture
def fake_github(monkeypatch: pytest.MonkeyPatch, secret_watch: SecretWatch) -> FakeGithub:
    fake = FakeGithub()
    for name in FAKED_GITHUB_FUNCTIONS:
        monkeypatch.setattr(github, name, _logged(fake, name, secret_watch))
    # The issue labels hold the name `labels`, so the fake answers a repository's labels as `labels_of`,
    # and `calls` names the call `labels_of`.
    monkeypatch.setattr(github, "labels", _logged(fake, "labels_of", secret_watch))
    return fake


def _logged(fake: FakeGithub, name: str, watch: SecretWatch) -> Callable[..., object]:
    """The fake's function `name`, which first appends `name` to the fake's calls, and fails while
    `failing` names it. The watch of the leak check reads the arguments of each call."""
    function = getattr(fake, name)

    @functools.wraps(function)
    def call(*arguments: object, **keywords: object) -> object:
        fake.calls.append(name)
        if arguments and isinstance(arguments[0], str) and "/" in arguments[0]:
            fake.repository_calls.append((name, arguments[0]))
        watch.saw(f"the GitHub call {name}", repr((arguments, keywords)))
        if name in fake.failing:
            raise YesMergeError(f"`gh {name}` exited 1: HTTP 502")
        return function(*arguments, **keywords)

    return call


#: The full sample `[guard]` table of `guard_rules.toml`.
GUARD_RULES = load_toml_model(Path(__file__).parent / "guard_rules.toml", ProjectConfig).guard
#: The default of `[usage] worker_environment_file`, in the test session's home folder.
WORKER_ENVIRONMENT_FILE = Path.home() / ".config" / "yesmerge" / "worker.env"


@dataclass(frozen=True)
class KnownGit:
    """The git facts of a checkout, fixed by the test."""

    top: Path
    current_branch: str | None
    push: str | None = None
    default: str = "master"
    #: The other checkouts of registered projects that `checkout_at` finds.
    others: tuple[KnownGit, ...] = ()

    def top_folder(self) -> Path:
        return self.top

    def branch(self) -> str | None:
        return self.current_branch

    def push_target(self) -> str | None:
        return self.push

    def default_branch(self) -> str:
        return self.default

    def checkout_at(self, folder: Path) -> KnownGit | None:
        return next((git for git in (self, *self.others) if folder.is_relative_to(git.top)), None)


@pytest.fixture
def repo_root(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "apps" / "shop_web").mkdir(parents=True)
    (root / ".agent" / "shared").mkdir(parents=True)
    return root


@pytest.fixture
def guard_context(repo_root: Path) -> GuardContext:
    """A session on its own feature branch, in a worktree of a primary checkout elsewhere."""
    return GuardContext(
        rules=GUARD_RULES,
        cwd=repo_root,
        primary_checkout=repo_root.parent / "primary",
        git=KnownGit(repo_root, "feature-x", "feature-x"),
        environment={},
        worker_environment_file=WORKER_ENVIRONMENT_FILE,
    )


@pytest.fixture
def master_context(guard_context: GuardContext) -> GuardContext:
    """A worktree on the default branch."""
    return replace(guard_context, git=KnownGit(guard_context.cwd, "master", "master"))


@pytest.fixture
def primary_context(guard_context: GuardContext) -> GuardContext:
    """The primary checkout on the default branch."""
    root = guard_context.cwd
    return replace(guard_context, primary_checkout=root, git=KnownGit(root, "master", "master"))


#: The shell command of `guard_a_write`, which writes one file in its folder.
GUARDED_WRITE = "touch resumed.md"


def guard_a_write(monkeypatch: pytest.MonkeyPatch, session_id: str, folder: Path) -> int:
    """Run `yesmerge hook guard` on the session's shell command that writes one file in `folder`, as
    Claude Code runs the hook before the call, and return the guard's exit status."""
    call = {"session_id": session_id, "cwd": str(folder), "tool_name": "Bash", "tool_input": {"command": GUARDED_WRITE}}
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(call).encode()), encoding="ascii"))
    return main(["hook", "guard"])


def an_open_issue(title: str, parent: int | None = None, outside_parent: IssueReference | None = None) -> Issue:
    """An open issue without labels and body, with the parent `parent` in its own repository or the
    parent `outside_parent` in another."""
    return Issue(
        title=title,
        body="",
        created_at=FIRST_ISSUE_OPENED,
        labels=(),
        state="open",
        pull_request=False,
        closing=None,
        closed_at=None,
        parent=parent,
        outside_parent=outside_parent,
        author="acme",
        author_role="OWNER",
    )


def an_open_pull_request(title: str) -> BranchPullRequest:
    """An open PR, number 7, that the owner `acme` opened."""
    return BranchPullRequest(
        number=7,
        title=title,
        draft=False,
        created_at=FIRST_ISSUE_OPENED,
        closed_at=None,
        merged_at=None,
        author="acme",
        author_role="OWNER",
    )


def unfilled_slots(text_file: Path, folder: Path) -> set[str]:
    """The slots of the prompt text `text_file`, and of the shared texts that it names at any depth,
    that no shared text of `folder` fills."""
    files = {
        slot: shared_file(slot, folder) for slot in Template(text_file.read_text(encoding="utf-8")).get_identifiers()
    }
    return {slot for slot, file in files.items() if file is None} | {
        slot for file in files.values() if file for slot in unfilled_slots(file, folder)
    }


def slot_lock_file() -> Path:
    """The lock file of the machine's test slot of `yesmerge.cli.test_slots`, under the test's database."""
    return database_path().parent / SLOTS_FOLDER_NAME / SLOT_FILE_NAME


@contextmanager
def held_test_slot() -> Generator[Callable[[], None]]:
    """Hold the machine's test slot of `yesmerge.cli.test_slots`, as another run of the machine holds
    it, and yield the call that frees it."""
    path = slot_lock_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as lock:
        take_lock(lock, 0)
        # The close of a lock file frees its lock on every platform.
        yield lock.close


#: When `stored_answer` says the challenger answered.
ANSWERED_AT = datetime(2026, 9, 25, 12, tzinfo=UTC)


def stored_answer(signal: Signal, event_key: str) -> Challenge:
    """A stored `change` of the challenger with the id 5 at `signal`, which answered the event `event_key`."""
    return Challenge(
        id=5,
        project_id=1,
        kind="pr",
        work_item_id=1,
        signal=signal,
        path=None,
        issue=None,
        model="a model",
        session_id=None,
        answer="change",
        cause=None,
        outside_path=None,
        report="the report",
        started_at=ANSWERED_AT,
        ended_at=ANSWERED_AT,
        recorded_at=ANSWERED_AT,
        event_key=event_key,
    )
