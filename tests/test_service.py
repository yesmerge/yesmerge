"""`yesmerge service install` and `yesmerge service uninstall`. A fake `launchctl` stands in for
launchd, and the LaunchAgents folder is the test's own, from the autouse fixture `no_launchd`."""

import plistlib
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path

import pytest
from conftest import MakeRepository
from platform_marks import only_on_posix

from yesmerge.cli import main, service
from yesmerge.config import paths
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import LoadedJob, ScheduledJob
from yesmerge.origins import launchd
from yesmerge.store.connection import open_database, take_lock
from yesmerge.store.projects import add_project

#: The launchd domain of the jobs, which `launchd.gui_domain` reads from the user id. The tests run
#: launchd's code on every platform, and Windows has no user id.
GUI_DOMAIN = "gui/501"
LABELS = {"com.yesmerge.backup", "com.yesmerge.dashboard", "com.yesmerge.runner"}
#: The tool's command, which the jobs run.
TOOL_COMMAND = "/Users/me/.local/bin/yesmerge"
#: Where the fake `program_on_path` finds each program.
PROGRAMS = {
    # The install looks the tool up by its path in the form of this platform.
    str(Path(TOOL_COMMAND)): TOOL_COMMAND,
    "git": "/opt/homebrew/bin/git",
    "gh": "/opt/homebrew/bin/gh",
    "claude": "/Users/me/.local/bin/claude",
    "uv": "/Users/me/.local/bin/uv",
}
JOB_PATH = "/Users/me/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
#: The PATH of the shell that runs the install, without the folder of the tool's command.
SHELL_PATH = "/opt/homebrew/opt/postgresql@18/bin:/opt/homebrew/bin:/usr/bin:/bin"
#: The runner's PATH: the folder of the tool's command, then the PATH of the shell, for its workers.
RUNNER_PATH = f"/Users/me/.local/bin:{SHELL_PATH}"


class FakeLaunchctl:
    """launchd as the tests see it. A job it boots out stays listed for `exit_lists` more lists, as a
    job whose process takes time to exit does, and a bootstrap of a listed label fails as launchd's
    does."""

    def __init__(self) -> None:
        self.loaded: set[str] = set()
        self.exiting: dict[str, int] = {}
        self.exit_lists = 0
        #: Each command without `launchctl` and without the domain.
        self.commands: list[str] = []

    def run(self, command: Sequence[str], timeout: float) -> str:
        match list(command):
            case ["launchctl", "list"]:
                self.commands.append("list")
                return self._list()
            case ["launchctl", "bootstrap", domain, path] if domain.startswith("gui/"):
                self.commands.append(f"bootstrap {path}")
                label = plistlib.loads(Path(path).read_bytes())["Label"]
                if label in self.loaded:
                    raise YesMergeError(f"`launchctl bootstrap` exited 5: Bootstrap failed: 5: {label} is loaded")
                self.loaded.add(label)
                return ""
            case ["launchctl", "bootout", target] if target.startswith("gui/"):
                label = target.rpartition("/")[2]
                self.commands.append(f"bootout {label}")
                self.exiting[label] = self.exit_lists
                return ""
            case _:
                raise AssertionError(f"the fake launchctl got {command}")

    def _list(self) -> str:
        for label, lists_left in list(self.exiting.items()):
            if lists_left == 0:
                self.loaded.discard(label)
                del self.exiting[label]
            else:
                self.exiting[label] = lists_left - 1
        return "\n".join(["PID\tStatus\tLabel", *(f"-\t0\t{label}" for label in sorted(self.loaded))])


@pytest.fixture
def launchctl(monkeypatch: pytest.MonkeyPatch) -> FakeLaunchctl:
    fake = FakeLaunchctl()
    monkeypatch.setattr(launchd, "run", fake.run)
    monkeypatch.setattr(launchd, "gui_domain", lambda: GUI_DOMAIN)
    monkeypatch.setattr(service, "current_platform", lambda: "macos")
    return fake


@pytest.fixture
def programs(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The programs the fake `program_on_path` finds. A test removes one to make it missing. The PATH of
    this process stays, so that the test's git runs."""
    found = dict(PROGRAMS)
    monkeypatch.setattr(service, "program_on_path", found.get)
    monkeypatch.setattr(service, "TOOL_COMMAND", Path(TOOL_COMMAND))
    return found


@pytest.fixture
def shell_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """The PATH of the shell that runs the install, which the runner's PATH ends with."""
    monkeypatch.setenv("PATH", SHELL_PATH)


@pytest.fixture
def project(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A registered repository with an empty `yesmerge.toml`."""
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / "yesmerge.toml").write_text("", encoding="utf-8")
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
    return checkout


def property_lists(folder: Path) -> dict[str, dict[str, object]]:
    return {path.name: plistlib.loads(path.read_bytes()) for path in sorted(folder.glob("*.plist"))}


@only_on_posix  # A launchd job's PATH holds the POSIX folders of the shell's PATH, and launchd exists only on macOS.
@pytest.mark.usefixtures("programs", "shell_path")
def test_install_writes_every_job_and_loads_it(  # noqa: PLR0913
    tmp_path: Path, project: Path, launchctl: FakeLaunchctl, temporary_state: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "src").mkdir()
    assert main(["service", "install", str(project / "src")]) == 0
    logs = temporary_state.parent / "logs"
    assert logs.is_dir()

    def job(name: str, arguments: list[str], launch_keys: dict[str, object], path: str = JOB_PATH) -> dict[str, object]:  # noqa: PLR0913
        return {
            "Label": f"com.yesmerge.{name}",
            "ProgramArguments": [TOOL_COMMAND, *arguments],
            "WorkingDirectory": str(project),
            "EnvironmentVariables": {"PATH": path, "YESMERGE_DB": str(temporary_state)},
            **launch_keys,
            "StandardOutPath": str(logs / f"{name}.out.log"),
            "StandardErrorPath": str(logs / f"{name}.err.log"),
        }

    def daily(hour: int) -> dict[str, object]:
        return {"StartCalendarInterval": {"Hour": hour, "Minute": 0}, "RunAtLoad": False}

    launch_agents = tmp_path / "LaunchAgents"
    assert property_lists(launch_agents) == {
        "com.yesmerge.backup.plist": job("backup", ["backup"], daily(3)),
        "com.yesmerge.dashboard.plist": job(
            "dashboard", ["dashboard", "serve"], {"RunAtLoad": True, "KeepAlive": True}
        ),
        "com.yesmerge.runner.plist": job(
            "runner", ["runner", "pass"], {"StartInterval": 300, "RunAtLoad": False}, RUNNER_PATH
        ),
    }
    assert launchctl.loaded == LABELS
    assert capsys.readouterr().out.splitlines() == [
        f"wrote {launch_agents / 'com.yesmerge.backup.plist'}: yesmerge backup, every day at 03:00",
        "loaded com.yesmerge.backup",
        f"wrote {launch_agents / 'com.yesmerge.dashboard.plist'}: yesmerge dashboard serve, always",
        "loaded com.yesmerge.dashboard",
        f"wrote {launch_agents / 'com.yesmerge.runner.plist'}: yesmerge runner pass, every 300 seconds",
        "loaded com.yesmerge.runner",
    ]


@pytest.mark.usefixtures("programs")
def test_a_loaded_job_is_loaded_again_only_once_launchd_dropped_its_label(
    tmp_path: Path, project: Path, launchctl: FakeLaunchctl
) -> None:
    launchctl.loaded = set(LABELS)
    launchctl.exit_lists = 2
    assert main(["service", "install", str(project)]) == 0
    backup_plist = tmp_path / "LaunchAgents" / "com.yesmerge.backup.plist"
    assert launchctl.commands[:6] == [
        "list",
        "bootout com.yesmerge.backup",
        "list",
        "list",
        "list",
        f"bootstrap {backup_plist}",
    ]
    assert launchctl.loaded == LABELS


@pytest.mark.usefixtures("programs")
def test_a_label_launchd_keeps_stops_the_install(  # noqa: PLR0913
    project: Path, launchctl: FakeLaunchctl, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(launchd, "_UNLOAD_WAIT_SECONDS", 0.2)
    launchctl.loaded = {"com.yesmerge.backup"}
    launchctl.exit_lists = 10**6
    assert main(["service", "install", str(project)]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: launchd still holds com.yesmerge.backup 0.2 s after `launchctl bootout`\n"
    )


@pytest.mark.usefixtures("programs")
def test_with_a_folder_install_writes_there_and_loads_nothing(
    tmp_path: Path, project: Path, launchctl: FakeLaunchctl
) -> None:
    folder = tmp_path / "preview"
    assert main(["service", "install", str(project), "--folder", str(folder)]) == 0
    assert set(property_lists(folder)) == {f"{label}.plist" for label in LABELS}
    assert launchctl.commands == []
    assert not (tmp_path / "LaunchAgents").exists()


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ("no-gh-and-claude", "the jobs run gh, claude, which the PATH does not find"),
        ("unregistered", "no project is registered at"),
    ],
)
def test_install_refuses_a_job_that_could_not_run_and_writes_nothing(  # noqa: PLR0913
    project: Path, programs: dict[str, str], capsys: pytest.CaptureFixture[str], change: str, refusal: str
) -> None:
    """The autouse fixture `no_launchd` fails the test if the install runs `launchctl`."""
    match change:
        case "no-gh-and-claude":
            del programs["gh"], programs["claude"]
        case _:
            with open_database() as connection:
                connection.execute("DELETE FROM projects")
    assert main(["service", "install", str(project)]) == 1
    assert refusal in capsys.readouterr().err
    assert not paths.LAUNCH_AGENTS.exists()


@pytest.mark.usefixtures("programs")
def test_uninstall_unloads_each_job_and_removes_its_property_list(  # noqa: PLR0913
    tmp_path: Path, project: Path, launchctl: FakeLaunchctl, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["service", "install", str(project)])
    launchctl.exit_lists = 1
    capsys.readouterr()
    assert main(["service", "uninstall"]) == 0
    launch_agents = tmp_path / "LaunchAgents"
    assert capsys.readouterr().out.splitlines() == [
        f"removed {launch_agents / 'com.yesmerge.backup.plist'}",
        f"removed {launch_agents / 'com.yesmerge.dashboard.plist'}",
        f"removed {launch_agents / 'com.yesmerge.runner.plist'}",
    ]
    assert launchctl.loaded == set()
    assert property_lists(launch_agents) == {}


@pytest.mark.usefixtures("programs")
def test_with_a_folder_uninstall_removes_the_property_lists_there_and_unloads_nothing(
    tmp_path: Path, project: Path, launchctl: FakeLaunchctl
) -> None:
    folder = tmp_path / "preview"
    main(["service", "install", str(project), "--folder", str(folder)])
    assert main(["service", "uninstall", "--folder", str(folder)]) == 0
    assert property_lists(folder) == {}
    assert launchctl.commands == []


@pytest.mark.usefixtures("programs")
def test_install_waits_for_the_lock_of_the_move_and_then_stops(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    tmp_path: Path, project: Path, launchctl: FakeLaunchctl, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "config.toml").write_text("call_timeout_seconds = 0.3\n", encoding="utf-8")
    launchctl.loaded = set(LABELS)
    with service.MOVE_LOCK.open("a", encoding="utf-8") as handle:
        take_lock(handle, 0)
        assert main(["service", "install", str(project)]) == 1
        assert main(["service", "uninstall"]) == 1
    assert f"another run holds {service.MOVE_LOCK} after 0.3 s" in capsys.readouterr().err
    assert launchctl.loaded == LABELS
    assert not any(command.startswith(("bootout", "bootstrap")) for command in launchctl.commands)


@pytest.mark.parametrize(
    ("written_jobs", "installed"),
    [
        ((), False),
        ((service.RUNNER_JOB_NAME, service.DASHBOARD_JOB_NAME), False),
        ((service.RUNNER_JOB_NAME, service.DASHBOARD_JOB_NAME, service.BACKUP_JOB_NAME), True),
    ],
    ids=["no job", "the backup job missing", "every job"],
)
def test_the_jobs_count_as_installed_only_when_each_definition_file_exists(
    written_jobs: Sequence[str], installed: bool
) -> None:
    write_definition_files(written_jobs)
    assert service.jobs_installed() == installed


def write_definition_files(job_names: Sequence[str]) -> None:
    """Write an empty first definition file of each named job into the scheduler's folder of the
    test, the one file that each scheduler writes for every job."""
    jobs = service.scheduler()
    for name in job_names:
        path = jobs.definition_files(name, jobs.definition_folder())[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()


class PausingScheduler:
    """A scheduler that has loaded the jobs `loaded`, and records each pause, its wait, and its end."""

    def __init__(self, loaded: set[str]) -> None:
        self.loaded = loaded
        self.steps: list[str] = []

    def loaded_jobs(self, timeout: float) -> dict[str, LoadedJob]:
        return {name: LoadedJob(running=False, last_exit_status=0) for name in self.loaded}

    @contextmanager
    def paused(self, job: ScheduledJob, wait_seconds: float, timeout: float) -> Generator[None]:
        assert 0 < wait_seconds <= service.PAUSE_WAIT_SECONDS
        self.steps.append(f"pause {job.name}")
        try:
            yield
        finally:
            self.steps.append(f"resume {job.name}")


def test_the_pause_of_the_jobs_pauses_each_loaded_job_and_resumes_them_in_the_reverse_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = PausingScheduler({"runner", "dashboard"})
    monkeypatch.setattr(service, "scheduler", lambda: fake)
    with pytest.raises(RuntimeError, match="the install failed"), service.jobs_paused():
        fake.steps.append("install")
        raise RuntimeError("the install failed")
    assert fake.steps == ["pause dashboard", "pause runner", "install", "resume runner", "resume dashboard"]
