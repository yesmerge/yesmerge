"""The systemd scheduler of Linux and WSL2, and `yesmerge service install` and `uninstall` on Linux. A
fake `systemctl` stands in for systemd, and the unit folder is the test's own, from the autouse
fixture `no_launchd`."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import MakeRepository
from platform_marks import only_on_posix

from yesmerge.cli import doctor, main, service
from yesmerge.cli.job_check import job_reports
from yesmerge.models import YesMergeError, scheduled_jobs
from yesmerge.models.scheduled_jobs import JOB_NAME_VARIABLE, JobSettings, LoadedJob, ScheduledJob
from yesmerge.origins import systemd
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project

TOOL_COMMAND = "/home/me/.local/bin/yesmerge"
PROGRAMS = {
    # The install looks the tool up by its path in the form of this platform.
    str(Path(TOOL_COMMAND)): TOOL_COMMAND,
    "git": "/usr/bin/git",
    "gh": "/usr/bin/gh",
    "claude": TOOL_COMMAND,
    "uv": TOOL_COMMAND,
}
SHELL_PATH = "/home/me/bin:/usr/bin:/bin"
JOB_PATH = "/home/me/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
UNITS = {
    "yesmerge-backup.service",
    "yesmerge-backup.timer",
    "yesmerge-dashboard.service",
    "yesmerge-runner.service",
    "yesmerge-runner.timer",
}


class FakeSystemctl:
    """systemd as the tests see it: the enabled units, the active units, and the last exit of each
    service by its `ExecMainCode` and `ExecMainStatus`."""

    def __init__(self) -> None:
        self.enabled: set[str] = set()
        self.active: set[str] = set()
        self.exits: dict[str, tuple[int, int]] = {}
        #: `loginctl` refuses `enable-linger`, as polkit refuses a user in a login session.
        self.enable_refused = False
        #: The user has no login session, so `loginctl` refuses both calls.
        self.without_session = False
        #: systemd does not run as the first process, so `loginctl` fails on every call.
        self.without_systemd = False
        self.lingers = False
        #: A restart leaves its unit inactive, as a unit that fails at once does.
        self.restart_fails = False
        #: Each command without `systemctl --user`, and without the properties of `show`.
        self.commands: list[str] = []

    def run(self, command: Sequence[str], timeout: float) -> str:
        if command[0] == "loginctl":
            return self._loginctl(command[1:])
        match list(command):
            case ["systemctl", "--user", "show", _properties, *units]:
                self.commands.append("show")
                return "\n\n".join(self._properties(unit) for unit in units) + "\n"
            case ["systemctl", "--user", "disable", "--now", *units]:
                self.commands.append(f"disable --now {' '.join(units)}")
                self.enabled -= set(units)
                self.active -= set(units)
            case ["systemctl", "--user", "enable", unit]:
                self.commands.append(f"enable {unit}")
                self.enabled.add(unit)
            case ["systemctl", "--user", "restart", unit]:
                self.commands.append(f"restart {unit}")
                if not self.restart_fails:
                    self.active.add(unit)
            case ["systemctl", "--user", "daemon-reload"]:
                self.commands.append("daemon-reload")
            case _:
                raise AssertionError(f"the fake systemctl got {command}")
        return ""

    def _file_state(self, unit: str) -> str:
        """`enabled` or `disabled` for a unit whose file stands in the unit folder, and nothing for a
        unit that systemd does not find."""
        if not (systemd.definition_folder() / unit).exists():
            return ""
        return "enabled" if unit in self.enabled else "disabled"

    def _loginctl(self, arguments: Sequence[str]) -> str:
        """`loginctl` with `arguments`, which refuses as `enable_refused` and `without_session` say."""
        self.commands.append(arguments[0])
        if self.without_systemd:
            raise YesMergeError(f"`loginctl {arguments[0]}` exited 1: System has not been booted with systemd")
        if self.without_session:
            raise YesMergeError(
                f"`loginctl {arguments[0]}` exited 1: Failed to get user: User ID 1001 is not logged in or lingering"
            )
        if self.enable_refused and arguments[0] == "enable-linger":
            raise YesMergeError(f"`loginctl {arguments[0]}` exited 1: Access denied")
        match list(arguments):
            case ["show-user", _user, "--property=Linger", "--value"]:
                return "yes" if self.lingers else "no"
            case ["enable-linger"]:
                return ""
            case _:
                raise AssertionError(f"the fake loginctl got {arguments}")

    def _properties(self, unit: str) -> str:
        """The properties in the order of systemd 255, those of the main process only for a service."""
        code, status = self.exits.get(unit, (0, 0))
        process = [f"ExecMainCode={code}", f"ExecMainStatus={status}"] if unit.endswith(".service") else []
        return "\n".join(
            [
                *process,
                f"Id={unit}",
                f"ActiveState={'active' if unit in self.active else 'inactive'}",
                f"UnitFileState={self._file_state(unit)}",
            ]
        )


@pytest.fixture
def systemctl(monkeypatch: pytest.MonkeyPatch) -> FakeSystemctl:
    fake = FakeSystemctl()
    monkeypatch.setattr(systemd, "run", fake.run)
    monkeypatch.setattr(service, "current_platform", lambda: "linux")
    return fake


@pytest.fixture
def programs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The programs the fake `program_on_path` finds. The PATH of this process stays, so that the test's
    git runs."""
    monkeypatch.setattr(service, "program_on_path", PROGRAMS.get)
    monkeypatch.setattr(service, "TOOL_COMMAND", Path(TOOL_COMMAND))


@pytest.fixture
def project(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A registered repository with an empty `yesmerge.toml`."""
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / "yesmerge.toml").write_text("", encoding="utf-8")
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
    return checkout


@dataclass(frozen=True)
class Places:
    """The places that a job's service names: the project's checkout and the database."""

    project: Path
    database: Path

    def service_text(self, name: str, arguments: str, path: str = JOB_PATH) -> str:
        logs = self.database.parent / "logs"
        return "\n".join(
            [
                "[Unit]",
                f"Description=yesmerge {arguments}",
                "",
                "[Service]",
                f'ExecStart=:"{TOOL_COMMAND}" {" ".join(f'"{word}"' for word in arguments.split())}',
                f"WorkingDirectory={self.project}",
                f'Environment="PATH={path}"',
                f'Environment="YESMERGE_DB={self.database}"',
                f'Environment="YESMERGE_JOB={name}"',
                f"StandardOutput=append:{logs / f'{name}.out.log'}",
                f"StandardError=append:{logs / f'{name}.err.log'}",
                "KillMode=process",
                "",
            ]
        )


@only_on_posix  # A unit's PATH holds the POSIX folders of the shell's PATH, and systemd exists only on Linux.
@pytest.mark.usefixtures("programs")
def test_install_writes_the_units_of_every_job_enables_and_starts_them(  # noqa: PLR0913 - pytest gives each fixture as its own parameter
    tmp_path: Path,
    project: Path,
    systemctl: FakeSystemctl,
    temporary_state: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", SHELL_PATH)
    assert main(["service", "install", str(project)]) == 0
    units = tmp_path / "systemd-user"
    places = Places(project, temporary_state)
    assert {path.name for path in units.iterdir()} == UNITS
    assert (units / "yesmerge-runner.service").read_text(encoding="utf-8") == places.service_text(
        "runner", "runner pass", f"/home/me/.local/bin:{SHELL_PATH}"
    )
    assert (units / "yesmerge-runner.timer").read_text(encoding="utf-8") == (
        "[Unit]\nDescription=yesmerge every 300 seconds\n\n[Timer]\nOnActiveSec=300\nOnUnitActiveSec=300\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    assert "[Timer]\nOnCalendar=*-*-* 03:00:00\nPersistent=true\n" in (units / "yesmerge-backup.timer").read_text(
        encoding="utf-8"
    )
    assert (units / "yesmerge-dashboard.service").read_text(encoding="utf-8") == (
        places.service_text("dashboard", "dashboard serve")
        + "Restart=always\nRestartSec=10\n\n[Install]\nWantedBy=default.target\n"
    )
    assert (
        systemctl.enabled
        == systemctl.active
        == {
            "yesmerge-backup.timer",
            "yesmerge-dashboard.service",
            "yesmerge-runner.timer",
        }
    )
    assert systemctl.commands[:6] == [
        "show-user",
        "enable-linger",
        "daemon-reload",
        "enable yesmerge-backup.timer",
        "restart yesmerge-backup.timer",
        "show",
    ]
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == [
        f"wrote {units / 'yesmerge-backup.service'}: yesmerge backup, every day at 03:00",
        f"wrote {units / 'yesmerge-backup.timer'}: yesmerge backup, every day at 03:00",
        "loaded yesmerge-backup",
    ]
    assert out[-1] == "loaded yesmerge-runner"


@pytest.mark.usefixtures("programs")
def test_install_names_the_command_that_lets_the_jobs_run_before_a_login(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    project: Path, systemctl: FakeSystemctl, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl.enable_refused = True
    monkeypatch.setattr("getpass.getuser", lambda: "me")
    assert main(["service", "install", str(project)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == (
        "systemd runs the jobs only while you are logged in; run `sudo loginctl enable-linger me` to run them "
        "after a restart"
    )


@pytest.mark.usefixtures("programs")
def test_install_leaves_lingering_that_is_on_as_it_is(
    project: Path, systemctl: FakeSystemctl, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl.lingers = True
    assert main(["service", "install", str(project)]) == 0
    assert systemctl.commands[:2] == ["show-user", "daemon-reload"]
    assert "enable-linger" not in systemctl.commands
    assert capsys.readouterr().out.splitlines()[-1] == "loaded yesmerge-runner"


@pytest.mark.usefixtures("programs")
def test_install_names_the_sudo_command_and_loads_nothing_for_a_user_without_a_login_session(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    project: Path, systemctl: FakeSystemctl, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The case of WSL2, where a later `wsl.exe` call has no login session: `systemctl --user` would
    fail with `Failed to connect to bus`."""
    systemctl.without_session = True
    monkeypatch.setattr("getpass.getuser", lambda: "me")
    assert main(["service", "install", str(project)]) == 1
    assert systemctl.commands == ["show-user"]
    assert capsys.readouterr().err == (
        "yesmerge: systemd runs no user manager for me, because me has no login session and lingering is off; "
        "run `sudo loginctl enable-linger me`, then run this command again\n"
    )


@pytest.mark.usefixtures("programs")
def test_install_stops_with_the_error_of_loginctl_where_systemd_does_not_run(
    project: Path, systemctl: FakeSystemctl, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl.without_systemd = True
    assert main(["service", "install", str(project)]) == 1
    assert systemctl.commands == ["show-user"]
    assert (
        capsys.readouterr().err == "yesmerge: `loginctl show-user` exited 1: System has not been booted with systemd\n"
    )


@pytest.mark.usefixtures("programs")
def test_install_stops_when_systemd_has_not_loaded_a_job(
    project: Path, systemctl: FakeSystemctl, capsys: pytest.CaptureFixture[str]
) -> None:
    systemctl.restart_fails = True
    assert main(["service", "install", str(project)]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: `systemctl --user restart yesmerge-backup.timer` returned, and systemd has not loaded the job\n"
    )


@pytest.mark.usefixtures("programs")
def test_uninstall_stops_and_disables_each_job_and_removes_its_units_and_its_timer_stamp(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    tmp_path: Path,
    project: Path,
    systemctl: FakeSystemctl,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = tmp_path / "timer-stamps"
    stamps.mkdir()
    (stamps / "stamp-yesmerge-backup.timer").touch()
    (stamps / "own.timer").touch()
    monkeypatch.setattr("yesmerge.config.paths.SYSTEMD_USER_TIMER_STAMPS", stamps)
    main(["service", "install", str(project)])
    systemctl.commands.clear()
    capsys.readouterr()
    assert main(["service", "uninstall"]) == 0
    units = tmp_path / "systemd-user"
    assert list(units.iterdir()) == []
    assert systemctl.enabled == systemctl.active == set()
    assert systemctl.commands[:2] == [
        "disable --now yesmerge-backup.service yesmerge-backup.timer",
        "daemon-reload",
    ]
    assert list(stamps.iterdir()) == [stamps / "own.timer"]
    assert len(capsys.readouterr().out.splitlines()) == len(UNITS)
    assert main(["service", "uninstall"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.usefixtures("programs")
def test_with_a_folder_install_and_uninstall_write_and_remove_the_units_there_and_load_nothing(
    tmp_path: Path, project: Path, systemctl: FakeSystemctl
) -> None:
    folder = tmp_path / "preview"
    assert main(["service", "install", str(project), "--folder", str(folder)]) == 0
    assert {path.name for path in folder.iterdir()} == UNITS
    assert main(["service", "uninstall", "--folder", str(folder)]) == 0
    assert list(folder.iterdir()) == []
    assert systemctl.commands == []


def write_units(folder: Path) -> None:
    settings = JobSettings(
        program=Path(TOOL_COMMAND),
        working_folder=folder,
        environment={"PATH": "/usr/bin"},
        logs=folder,
        definitions=systemd.definition_folder(),
    )
    systemd.definition_folder().mkdir(parents=True)
    for job in service.JOBS:
        systemd.write(job, settings)


def test_the_jobs_that_systemd_wrote_count_as_installed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The always-on dashboard job has no timer, and the jobs still count as installed."""
    monkeypatch.setattr("yesmerge.cli.service.current_platform", lambda: "linux")
    write_units(tmp_path)
    assert service.jobs_installed()


@pytest.mark.parametrize(
    ("enabled", "active", "exits", "loaded"),
    [
        pytest.param(
            {"yesmerge-runner.timer", "yesmerge-backup.timer", "yesmerge-dashboard.service"},
            {"yesmerge-runner.timer", "yesmerge-runner.service", "yesmerge-backup.timer", "yesmerge-dashboard.service"},
            {"yesmerge-backup.service": (1, 3)},
            {
                "runner": LoadedJob(running=True, last_exit_status=None),
                "backup": LoadedJob(running=False, last_exit_status=3),
                "dashboard": LoadedJob(running=True, last_exit_status=None),
            },
            id="every job loaded, a pass running, a failed backup",
        ),
        pytest.param(
            {"yesmerge-backup.timer", "yesmerge-dashboard.service"},
            {"yesmerge-runner.timer", "yesmerge-dashboard.service"},
            {"yesmerge-runner.service": (2, 9)},
            {"dashboard": LoadedJob(running=True, last_exit_status=None)},
            id="a timer started by hand and not enabled, and an enabled timer that is not active",
        ),
        pytest.param(
            {"yesmerge-runner.timer", "yesmerge-dashboard.service"},
            {"yesmerge-runner.timer"},
            {"yesmerge-runner.service": (2, 9)},
            {"runner": LoadedJob(running=False, last_exit_status=-9)},
            id="a killed pass, and a stopped dashboard",
        ),
    ],
)
def test_a_job_is_loaded_when_its_schedule_can_start_it_again(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    tmp_path: Path,
    systemctl: FakeSystemctl,
    enabled: set[str],
    active: set[str],
    exits: dict[str, tuple[int, int]],
    loaded: dict[str, LoadedJob],
) -> None:
    write_units(tmp_path)
    systemctl.enabled, systemctl.active, systemctl.exits = enabled, active, exits
    assert systemd.loaded_jobs(1.0) == loaded


def test_a_dashboard_that_waits_for_its_restart_is_loaded_and_runs_no_process(
    tmp_path: Path, systemctl: FakeSystemctl, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_units(tmp_path)
    show = systemctl.run

    def activating(command: Sequence[str], timeout: float) -> str:
        return show(command, timeout).replace(
            "Id=yesmerge-dashboard.service\nActiveState=inactive",
            "Id=yesmerge-dashboard.service\nActiveState=activating",
        )

    systemctl.enabled = {"yesmerge-dashboard.service"}
    systemctl.exits = {"yesmerge-dashboard.service": (1, 1)}
    monkeypatch.setattr(systemd, "run", activating)
    assert systemd.loaded_jobs(1.0) == {"dashboard": LoadedJob(running=False, last_exit_status=1)}


@pytest.mark.usefixtures("systemctl")
def test_no_unit_in_the_folder_means_no_loaded_job() -> None:
    assert systemd.loaded_jobs(1.0) == {}


@pytest.mark.parametrize(
    "block",
    [
        "Id=yesmerge-runner.service\nActiveState=active\nUnitFileState=static",
        "Id=yesmerge-runner.timer\nActiveState=active",
    ],
    ids=["a service without its main process", "a timer without its file state"],
)
def test_a_block_of_systemctl_show_without_the_read_properties_raises(block: str) -> None:
    command = ("systemctl", "--user", "show")
    with pytest.raises(YesMergeError, match=re.escape("`systemctl --user show` printed")):
        systemd.parse_unit_states(block, command)


@only_on_posix  # A unit names POSIX paths, and systemd exists only on Linux.
def test_a_unit_quotes_each_word_and_escapes_what_systemd_would_read_as_a_specifier(tmp_path: Path) -> None:
    folder = tmp_path / "100% $HOME"
    folder.mkdir()
    settings = JobSettings(
        program=folder / "yes merge",
        working_folder=folder,
        environment={"PATH": '/a"b\\c$d'},
        logs=folder,
        definitions=folder,
    )
    systemd.write(ScheduledJob(name="dashboard", arguments=("serve",), always_on=True), settings)
    text = (folder / "yesmerge-dashboard.service").read_text(encoding="utf-8")
    assert f'ExecStart=:"{tmp_path}/100%% $HOME/yes merge" "serve"' in text
    assert f"WorkingDirectory={tmp_path}/100%% $HOME\n" in text
    assert 'Environment="PATH=/a\\"b\\\\c$d"' in text


@pytest.mark.parametrize(("job", "expected"), [("runner", "runner"), (None, None)])
def test_the_job_of_this_process_is_the_variable_that_its_unit_sets(
    monkeypatch: pytest.MonkeyPatch, job: str | None, expected: str | None
) -> None:
    if job is None:
        monkeypatch.delenv(JOB_NAME_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(JOB_NAME_VARIABLE, job)
    assert systemd.job_name_of_this_process() == expected


def test_a_restart_restarts_the_service_of_the_job(systemctl: FakeSystemctl) -> None:
    systemd.restart("runner", 1.0)
    assert systemctl.commands == ["restart yesmerge-runner.service"]


@pytest.mark.parametrize(
    ("platform", "booted", "failed"),
    [("wsl", False, True), ("wsl", True, False), ("linux", False, False), ("macos", False, False)],
)
def test_the_doctor_fails_on_wsl_without_systemd_and_names_the_line_to_add(  # noqa: PLR0913 - pytest gives each case as its own parameter
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], platform: str, booted: bool, failed: bool
) -> None:
    monkeypatch.setattr(doctor, "current_platform", lambda: platform)
    monkeypatch.setattr(systemd, "runs", lambda: booted)
    doctor.doctor()
    assert (doctor.NO_SYSTEMD_LINE in capsys.readouterr().out.splitlines()) is failed


@pytest.mark.parametrize(
    ("platform", "scheduler"),
    [("macos", "launchd"), ("linux", "systemd"), ("wsl", "systemd"), ("windows", "task_scheduler")],
)
def test_the_scheduler_of_a_platform(monkeypatch: pytest.MonkeyPatch, platform: str, scheduler: str) -> None:
    monkeypatch.setattr(service, "current_platform", lambda: platform)
    assert getattr(service.scheduler(), "__name__", "") == f"yesmerge.origins.{scheduler}"


def test_the_job_check_names_a_job_by_its_systemd_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "current_platform", lambda: "linux")
    loaded = {
        "runner": LoadedJob(running=True, last_exit_status=0),
        "backup": LoadedJob(running=False, last_exit_status=0),
    }
    assert job_reports(loaded, None, datetime.now(UTC)) == [
        ("ERROR", "systemd has not loaded the job yesmerge-dashboard, so the runner's watchdog does not run either")
    ]


#: The jobs of `yesmerge service install` by their names.
JOBS = {job.name: job for job in service.JOBS}


class PausingSystemctl(FakeSystemctl):
    """systemd with the commands of a pause too: the stop and the start of a unit, and the read of the
    state of one service."""

    def __init__(self) -> None:
        super().__init__()
        #: The reads of the state of an active service that still show it active, as a running process
        #: of a timed job that the stop of its timer leaves running.
        self.active_reads = 0

    def run(self, command: Sequence[str], timeout: float) -> str:
        match list(command):
            case ["systemctl", "--user", "show", "--property=ActiveState", "--value", unit]:
                self.commands.append(f"state {unit}")
                if unit in self.active and self.active_reads:
                    self.active_reads -= 1
                    return "active\n"
                self.active.discard(unit)
                return "inactive\n"
            case ["systemctl", "--user", ("stop" | "start") as action, unit]:
                self.commands.append(f"{action} {unit}")
                return ""
            case _:
                return super().run(command, timeout)


@pytest.fixture
def pausing_systemctl(monkeypatch: pytest.MonkeyPatch) -> PausingSystemctl:
    fake = PausingSystemctl()
    monkeypatch.setattr(systemd, "run", fake.run)
    monkeypatch.setattr(scheduled_jobs, "_POLL_SECONDS", 0.0)
    return fake


@pytest.mark.parametrize(
    ("job_name", "active_reads", "expected"),
    [
        (
            "runner",
            2,
            [
                "stop yesmerge-runner.timer",
                *["state yesmerge-runner.service"] * 3,
                "paused",
                "start yesmerge-runner.timer",
            ],
        ),
        (
            "dashboard",
            0,
            [
                "stop yesmerge-dashboard.service",
                "state yesmerge-dashboard.service",
                "paused",
                "start yesmerge-dashboard.service",
            ],
        ),
    ],
    ids=["timed-job-whose-service-runs", "always-on-dashboard"],
)
def test_a_paused_job_stops_its_schedule_until_its_service_ends_and_starts_it_again(  # noqa: PLR0913 -- the fixture and the case
    pausing_systemctl: PausingSystemctl, job_name: str, active_reads: int, expected: list[str]
) -> None:
    systemctl = pausing_systemctl
    systemctl.active.add(f"yesmerge-{job_name}.service")
    systemctl.active_reads = active_reads
    with systemd.paused(JOBS[job_name], 10.0, 1.0):
        systemctl.commands.append("paused")
    assert systemctl.commands == expected


def test_a_service_that_outlasts_the_wait_starts_its_timer_again(pausing_systemctl: PausingSystemctl) -> None:
    systemctl = pausing_systemctl
    systemctl.active.add("yesmerge-runner.service")
    systemctl.active_reads = 1
    with (
        pytest.raises(YesMergeError, match="the end of yesmerge-runner.service did not come within 0 seconds"),
        systemd.paused(JOBS["runner"], 0.0, 1.0),
    ):
        pytest.fail("the pause held")
    assert systemctl.commands[-1] == "start yesmerge-runner.timer"
