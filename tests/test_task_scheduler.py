"""The Task Scheduler of Windows, `yesmerge service install` and `uninstall` on Windows, and the program
`yesmerge-job` that runs each task. A fake `schtasks` and a fake PowerShell stand in for the Task
Scheduler, and the task folder is the test's own, from the autouse fixture `no_launchd`."""

import json
import os
import re
import sys
import tomllib
import xml.etree.ElementTree as ElementTree
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from conftest import MakeRepository
from test_systemd import PROGRAMS as SYSTEMD_PROGRAMS
from test_systemd import TOOL_COMMAND as SYSTEMD_TOOL_COMMAND
from test_systemd import UNITS as SYSTEMD_UNITS
from test_systemd import FakeSystemctl

from yesmerge import entry, job_entry
from yesmerge.cli import main, service
from yesmerge.cli.job_check import job_reports
from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import JOB_NAME_VARIABLE, JobSettings, LoadedJob, ScheduledJob
from yesmerge.origins import systemd, task_scheduler
from yesmerge.store.connection import open_database
from yesmerge.store.logs import log_folder
from yesmerge.store.projects import add_project

#: The WSL2 distribution of the tests that run inside WSL2.
DISTRIBUTION = "Ubuntu-24.04"
#: The end of the processes of the keeper task, which `schtasks /End` leaves running.
KEEPER_END = f"end wsl.exe --distribution {DISTRIBUTION} --exec sleep infinity"
NAMESPACE = {"task": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
#: The last results of a task that has not yet run, that runs now, and that `schtasks /End` ended.
NOT_YET_RUN = 0x41303
RUNNING_NOW = 0x41301
ENDED_BY_USER = 0x41306
FILES = {
    "backup.xml",
    "backup.launch.json",
    "dashboard.xml",
    "dashboard.launch.json",
    "runner.xml",
    "runner.launch.json",
}


class FakeTaskScheduler:
    """The Task Scheduler as the tests see it: the state and the last result of each task of the
    folder `\\YesMerge\\`, by the task's name."""

    def __init__(self) -> None:
        self.states: dict[str, str] = {}
        self.results: dict[str, int] = {}
        #: A registration leaves the task disabled, as a task that a policy disables.
        self.create_disables = False
        #: The end of the processes of a keeper task fails, as when Windows refuses to end them.
        self.end_fails = False
        #: Each command of `schtasks` without the program, `read` for each read of the tasks, `user` for
        #: each read of the Windows user, `wslpath <the path>` for each path that WSL2 turns into a path
        #: of Windows, and `end <the command line>` for each end of the processes of a keeper task.
        self.commands: list[str] = []

    def run(self, command: Sequence[str], timeout: float) -> str:
        if command[0] == "wslpath":
            self.commands.append(f"wslpath {Path(command[-1]).name}")
            return f"\\\\wsl.localhost\\{DISTRIBUTION}\\{Path(command[-1]).name}"
        if command[0] == "powershell.exe" and "WindowsIdentity" in command[-1]:
            self.commands.append("user")
            return "DESKTOP-1\\me"
        if command[0] == "powershell.exe" and "Stop-Process" in command[-1]:
            if self.end_fails:
                raise YesMergeError("powershell.exe exited 1: a process of the keeper task still runs")
            ended = re.search(r"-eq '([^']*)'", command[-1])
            assert ended is not None
            self.commands.append(f"end {ended[1]}")
            return ""
        if command[0] == "powershell.exe":
            self.commands.append("read")
            return json.dumps(
                [
                    {"Name": name, "State": state, "LastTaskResult": self.results[name]}
                    for name, state in self.states.items()
                ]
            )
        match list(command):
            case ["schtasks.exe", "/Create", "/XML", _path, "/TN", task, "/F"]:
                self.commands.append(f"create {task}")
                self.states[_name(task)] = "Disabled" if self.create_disables else "Ready"
                self.results[_name(task)] = NOT_YET_RUN
            case ["schtasks.exe", "/Run", "/TN", task]:
                self.commands.append(f"run {task}")
                self.states[_name(task)] = "Running"
                self.results[_name(task)] = RUNNING_NOW
            case ["schtasks.exe", "/End", "/TN", task]:
                self.commands.append(f"end {task}")
                self.states[_name(task)] = "Ready"
                self.results[_name(task)] = ENDED_BY_USER
            case ["schtasks.exe", "/Delete", "/TN", task, "/F"]:
                self.commands.append(f"delete {task}")
                del self.states[_name(task)], self.results[_name(task)]
            case _:
                raise AssertionError(f"the fake Task Scheduler got {command}")
        return ""


def _name(task: str) -> str:
    folder, _, name = task.rpartition("\\")
    assert folder == "\\YesMerge"
    return name


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> FakeTaskScheduler:
    fake = FakeTaskScheduler()
    monkeypatch.setattr(task_scheduler, "run", fake.run)
    monkeypatch.setattr(service, "current_platform", lambda: "windows")
    return fake


@pytest.fixture
def tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The installed tool's command, with `yesmerge-job.exe` beside it, and a PATH that finds every
    program of the tool. The PATH of this process stays, so that the test's git runs."""
    command = tmp_path / ".local" / "bin" / "yesmerge.exe"
    command.parent.mkdir(parents=True)
    command.touch()
    command.with_name("yesmerge-job.exe").touch()
    programs = {str(command): str(command), "git": "/git/cmd/git.exe", "gh": "/gh/gh.exe"}
    programs |= {"claude": str(command), "uv": str(command)}
    monkeypatch.setattr(service, "program_on_path", programs.get)
    monkeypatch.setattr(service, "TOOL_COMMAND", command)
    monkeypatch.setenv("SYSTEMROOT", "/windows")
    monkeypatch.setattr(task_scheduler, "_user_id", lambda: "DESKTOP-1\\me")
    return command


@pytest.fixture
def project(tmp_path: Path, make_repository: MakeRepository) -> Path:
    """A registered repository with an empty `yesmerge.toml`."""
    checkout = make_repository(tmp_path / "widget", None)
    (checkout / "yesmerge.toml").write_text("", encoding="utf-8")
    with open_database() as connection:
        add_project(connection, "acme/widget", checkout)
    return checkout


def read_task(path: Path) -> ElementTree.Element:
    assert path.read_bytes().startswith(b"\xff\xfe")  # `schtasks /Create /XML` reads UTF-16
    return ElementTree.fromstring(path.read_text(encoding="utf-16"))


def text_of(task: ElementTree.Element, path: str) -> str | None:
    found = task.find(path, NAMESPACE)
    assert found is not None, path
    return found.text


def start_of(task: ElementTree.Element, trigger: str) -> datetime:
    return datetime.fromisoformat(text_of(task, f"task:Triggers/task:{trigger}/task:StartBoundary") or "")


@pytest.mark.usefixtures("tool")
def test_install_registers_a_task_per_job_that_runs_only_while_the_user_is_signed_in(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    tmp_path: Path,
    project: Path,
    scheduler: FakeTaskScheduler,
    temporary_state: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = datetime.now().replace(microsecond=0)  # noqa: DTZ005 -- a trigger's start is local time
    assert main(["service", "install", str(project)]) == 0
    after = datetime.now()  # noqa: DTZ005 -- a trigger's start is local time
    folder = tmp_path / "scheduled-tasks"
    assert {path.name for path in folder.iterdir()} == FILES
    runner = read_task(folder / "runner.xml")
    assert text_of(runner, "task:RegistrationInfo/task:URI") == "\\YesMerge\\runner"
    assert text_of(runner, "task:Principals/task:Principal/task:UserId") == "DESKTOP-1\\me"
    assert text_of(runner, "task:Principals/task:Principal/task:LogonType") == "InteractiveToken"
    assert runner.find(".//task:Password", NAMESPACE) is None
    assert text_of(runner, "task:Settings/task:MultipleInstancesPolicy") == "IgnoreNew"
    assert text_of(runner, "task:Settings/task:ExecutionTimeLimit") == "PT0S"
    assert text_of(runner, "task:Actions/task:Exec/task:Command") == str(tmp_path / ".local/bin/yesmerge-job.exe")
    assert text_of(runner, "task:Actions/task:Exec/task:Arguments") == "runner runner pass"
    assert text_of(runner, "task:Actions/task:Exec/task:WorkingDirectory") == str(project)
    assert text_of(runner, "task:Triggers/task:TimeTrigger/task:Repetition/task:Interval") == "PT5M"
    interval = timedelta(seconds=300)
    assert before + interval <= start_of(runner, "TimeTrigger") <= after + interval
    backup = read_task(folder / "backup.xml")
    assert start_of(backup, "CalendarTrigger").time().isoformat() == "03:00:00"
    assert text_of(backup, "task:Triggers/task:CalendarTrigger/task:ScheduleByDay/task:DaysInterval") == "1"
    assert text_of(backup, "task:Settings/task:StartWhenAvailable") == "true"
    dashboard = read_task(folder / "dashboard.xml")
    assert text_of(dashboard, "task:Triggers/task:LogonTrigger/task:UserId") == "DESKTOP-1\\me"
    assert text_of(dashboard, "task:Triggers/task:TimeTrigger/task:Repetition/task:Interval") == "PT5M"
    assert text_of(dashboard, "task:Actions/task:Exec/task:Arguments") == "dashboard dashboard serve"
    launch = task_scheduler.TaskLaunch.model_validate_json((folder / "runner.launch.json").read_text(encoding="utf-8"))
    tools = str(tmp_path / ".local/bin")
    shell_path = os.pathsep.join(dict.fromkeys([tools, *os.environ["PATH"].split(os.pathsep)]))
    assert launch.environment == {"PATH": shell_path, "YESMERGE_DB": str(temporary_state)}
    assert launch.logs == temporary_state.parent / "logs"
    windows = ["/windows/System32", "/windows", "/windows/System32/Wbem", "/windows/System32/WindowsPowerShell/v1.0"]
    # Each folder of the PATH has the form of a path of this platform.
    assert task_scheduler.read_launch("backup").environment["PATH"] == os.pathsep.join(
        str(Path(folder)) for folder in [tools, "/git/cmd", "/gh", *windows]
    )
    assert scheduler.states == {"backup": "Ready", "dashboard": "Running", "runner": "Ready"}
    assert scheduler.commands[:3] == ["read", "create \\YesMerge\\backup", "read"]
    assert scheduler.commands[4:7] == ["create \\YesMerge\\dashboard", "run \\YesMerge\\dashboard", "read"]
    out = capsys.readouterr().out.splitlines()
    assert out[:3] == [
        f"wrote {folder / 'backup.xml'}: yesmerge backup, every day at 03:00",
        f"wrote {folder / 'backup.launch.json'}: yesmerge backup, every day at 03:00",
        "loaded \\YesMerge\\backup",
    ]


@pytest.mark.usefixtures("tool")
def test_install_ends_the_running_dashboard_before_it_registers_the_new_task(
    project: Path, scheduler: FakeTaskScheduler
) -> None:
    scheduler.states, scheduler.results = {"dashboard": "Running"}, {"dashboard": RUNNING_NOW}
    assert main(["service", "install", str(project)]) == 0
    assert scheduler.commands[3:7] == [
        "read",
        "end \\YesMerge\\dashboard",
        "create \\YesMerge\\dashboard",
        "run \\YesMerge\\dashboard",
    ]


def test_install_stops_when_the_tool_has_no_job_program(  # noqa: PLR0913 -- pytest gives each fixture and case as its own parameter
    tool: Path, project: Path, scheduler: FakeTaskScheduler, capsys: pytest.CaptureFixture[str]
) -> None:
    tool.with_name("yesmerge-job.exe").unlink()
    assert main(["service", "install", str(project)]) == 1
    assert capsys.readouterr().err == (
        f"yesmerge: the tasks run {tool.with_name('yesmerge-job.exe')}, which does not exist; install the tool "
        "again with uv\n"
    )
    assert scheduler.commands == []


@pytest.mark.usefixtures("tool")
def test_install_stops_when_the_task_scheduler_has_not_loaded_a_job(
    project: Path, scheduler: FakeTaskScheduler, capsys: pytest.CaptureFixture[str]
) -> None:
    scheduler.create_disables = True
    assert main(["service", "install", str(project)]) == 1
    assert capsys.readouterr().err == (
        "yesmerge: `schtasks /Create` of "
        f"{task_scheduler.definition_folder() / 'backup.xml'} returned, and the Task Scheduler has not loaded the job\n"
    )


@pytest.mark.usefixtures("tool")
def test_uninstall_ends_and_deletes_each_task_and_removes_its_files(  # noqa: PLR0913 -- pytest gives each fixture and case as its own parameter
    tmp_path: Path, project: Path, scheduler: FakeTaskScheduler, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["service", "install", str(project)])
    scheduler.commands.clear()
    capsys.readouterr()
    assert main(["service", "uninstall"]) == 0
    assert list((tmp_path / "scheduled-tasks").iterdir()) == []
    assert scheduler.states == {}
    assert scheduler.commands == [
        "read",
        "delete \\YesMerge\\backup",
        "read",
        "end \\YesMerge\\dashboard",
        "delete \\YesMerge\\dashboard",
        "read",
        "delete \\YesMerge\\runner",
    ]
    assert len(capsys.readouterr().out.splitlines()) == len(FILES)
    assert main(["service", "uninstall"]) == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("state", "result", "loaded"),
    [
        ("Ready", 0, LoadedJob(running=False, last_exit_status=0)),
        ("Ready", 3, LoadedJob(running=False, last_exit_status=3)),
        ("Ready", NOT_YET_RUN, LoadedJob(running=False, last_exit_status=None)),
        ("Running", RUNNING_NOW, LoadedJob(running=True, last_exit_status=None)),
        ("Queued", 0, LoadedJob(running=False, last_exit_status=0)),
        ("Disabled", 0, None),
    ],
)
def test_a_job_is_loaded_when_its_task_is_registered_and_not_disabled(  # noqa: PLR0913 -- pytest gives each fixture and case as its own parameter
    scheduler: FakeTaskScheduler, state: str, result: int, loaded: LoadedJob | None
) -> None:
    scheduler.states, scheduler.results = {"runner": state}, {"runner": result}
    assert task_scheduler.loaded_jobs(5) == ({} if loaded is None else {"runner": loaded})


def test_the_loaded_jobs_leave_out_the_keeper_task_of_a_wsl2_install(scheduler: FakeTaskScheduler) -> None:
    keeper = f"wsl-{DISTRIBUTION}"
    scheduler.states, scheduler.results = {keeper: "Running", "runner": "Ready"}, {keeper: RUNNING_NOW, "runner": 0}
    assert task_scheduler.loaded_jobs(5) == {"runner": LoadedJob(running=False, last_exit_status=0)}


@pytest.mark.parametrize(
    ("job", "message"),
    [
        (ScheduledJob(name="odd", arguments=("backup",)), "the job odd has no schedule"),
        (
            ScheduledJob(name="odd", arguments=("backup",), interval_seconds=90),
            "the Task Scheduler repeats a task in whole minutes, not every 90 s",
        ),
    ],
)
def test_a_job_without_a_schedule_of_the_task_scheduler_raises(  # noqa: PLR0913 -- pytest gives each fixture and case as its own parameter
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: ScheduledJob, message: str
) -> None:
    monkeypatch.setattr(task_scheduler, "_user_id", lambda: "DESKTOP-1\\me")
    settings = JobSettings(
        program=tmp_path / "yesmerge.exe", working_folder=tmp_path, environment={}, logs=tmp_path, definitions=tmp_path
    )
    with pytest.raises(YesMergeError, match=f"^{message}$"):
        task_scheduler.write(job, settings)


@pytest.mark.parametrize(
    "output",
    ['{"Name": "runner", "State": "Ready", "LastTaskResult": 0}', '[{"Name": "runner"}]', "Get-ScheduledTask: no"],
)
def test_an_unreadable_task_list_raises(output: str) -> None:
    with pytest.raises(YesMergeError, match="printed what this YesMerge cannot read"):
        task_scheduler.parse_task_states(output, ("powershell.exe",))


@pytest.mark.parametrize(
    ("state", "commands"),
    [
        ("Running", ["read", "end \\YesMerge\\runner", "run \\YesMerge\\runner"]),
        ("Ready", ["read", "run \\YesMerge\\runner"]),
    ],
)
def test_restart_ends_a_running_task_and_runs_it_again(
    scheduler: FakeTaskScheduler, state: str, commands: list[str]
) -> None:
    scheduler.states, scheduler.results = {"runner": state}, {"runner": 0}
    task_scheduler.restart("runner", 5)
    assert scheduler.commands == commands


@pytest.mark.usefixtures("scheduler")
def test_the_job_check_names_each_job_by_its_task(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(JOB_NAME_VARIABLE, "runner")
    assert service.job_name_of_this_process() == "runner"
    reports = job_reports({"runner": LoadedJob(running=False, last_exit_status=1)}, None, datetime.now())  # noqa: DTZ005
    assert reports == [
        ("ERROR", "Task Scheduler has not loaded the job \\YesMerge\\backup"),
        (
            "ERROR",
            "Task Scheduler has not loaded the job \\YesMerge\\dashboard, so the runner's watchdog does not run either",
        ),
        ("WARNING", "the job \\YesMerge\\runner runs no process, and its last run exited 1"),
    ]


def test_the_job_program_runs_the_tool_with_the_jobs_environment_into_its_log_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    logs = tmp_path / "logs"
    logs.mkdir()
    task_scheduler.definition_folder().mkdir()
    launch = task_scheduler.TaskLaunch(environment={"PATH": "C:/tools", "YESMERGE_DB": "C:/state/db"}, logs=logs)
    (task_scheduler.definition_folder() / "runner.launch.json").write_text(launch.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr(os, "environ", dict(os.environ))
    monkeypatch.setattr(sys, "stdout", sys.stdout)
    monkeypatch.setattr(sys, "stderr", sys.stderr)
    monkeypatch.setattr(sys, "argv", ["yesmerge-job.exe", "runner", "runner", "pass"])

    def run_tool() -> int:
        print(f"argv {sys.argv[1:]}, PATH {os.environ['PATH']}, job {os.environ[JOB_NAME_VARIABLE]}")
        print("a failure", file=sys.stderr)
        return 3

    monkeypatch.setattr(entry, "main", run_tool)
    assert job_entry.main() == 3
    assert (logs / "runner.out.log").read_text(
        encoding="utf-8"
    ) == "argv ['runner', 'pass'], PATH C:/tools, job runner\n"
    assert (logs / "runner.err.log").read_text(encoding="utf-8") == "a failure\n"
    assert os.environ["YESMERGE_DB"] == "C:/state/db"


@pytest.mark.parametrize(
    ("content", "reason"),
    [(None, "No such file or directory"), ('{"environment": "C:/secret-path"}', "ValidationError")],
)
@pytest.mark.usefixtures("temporary_state")
def test_the_job_program_stops_without_a_readable_launch_file_and_logs_why(
    monkeypatch: pytest.MonkeyPatch, content: str | None, reason: str
) -> None:
    if content is not None:
        task_scheduler.definition_folder().mkdir()
        (task_scheduler.definition_folder() / "runner.launch.json").write_text(content, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["yesmerge-job.exe", "runner", "runner", "pass"])
    with pytest.raises(
        YesMergeError, match=f"cannot read the launch file .*runner.launch.json of the job runner: {reason}$"
    ):
        job_entry.main()
    logged = (log_folder() / "runner.err.log").read_text(encoding="utf-8")
    assert logged.startswith("yesmerge-job: cannot read the launch file ")
    assert "secret-path" not in logged


def test_the_package_installs_the_job_program_that_each_task_runs() -> None:
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["gui-scripts"] == {task_scheduler.JOB_PROGRAM.removesuffix(".exe"): "yesmerge.job_entry:main"}


@pytest.fixture
def wsl(scheduler: FakeTaskScheduler, monkeypatch: pytest.MonkeyPatch) -> FakeSystemctl:
    """Inside the WSL2 distribution `DISTRIBUTION`: systemd runs the jobs, and the fake Task Scheduler of
    Windows the task that keeps the distribution running."""
    systemctl = FakeSystemctl()
    systemctl.lingers = True
    monkeypatch.setattr(systemd, "run", systemctl.run)
    monkeypatch.setattr(service, "current_platform", lambda: "wsl")
    monkeypatch.setenv("WSL_DISTRO_NAME", DISTRIBUTION)
    monkeypatch.setattr(service, "program_on_path", SYSTEMD_PROGRAMS.get)
    monkeypatch.setattr(service, "TOOL_COMMAND", Path(SYSTEMD_TOOL_COMMAND))
    return systemctl


def test_install_in_wsl_registers_and_runs_a_hidden_task_that_keeps_the_distribution_running(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    tmp_path: Path,
    project: Path,
    scheduler: FakeTaskScheduler,
    wsl: FakeSystemctl,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["service", "install", str(project)]) == 0
    assert wsl.enabled == {"yesmerge-backup.timer", "yesmerge-dashboard.service", "yesmerge-runner.timer"}
    folder = tmp_path / "scheduled-tasks"
    assert [path.name for path in folder.iterdir()] == [f"wsl-{DISTRIBUTION}.xml"]
    keeper = read_task(folder / f"wsl-{DISTRIBUTION}.xml")
    assert text_of(keeper, "task:RegistrationInfo/task:URI") == f"\\YesMerge\\wsl-{DISTRIBUTION}"
    assert text_of(keeper, "task:Principals/task:Principal/task:UserId") == "DESKTOP-1\\me"
    assert text_of(keeper, "task:Principals/task:Principal/task:LogonType") == "InteractiveToken"
    assert text_of(keeper, "task:Triggers/task:LogonTrigger/task:UserId") == "DESKTOP-1\\me"
    assert text_of(keeper, "task:Triggers/task:TimeTrigger/task:Repetition/task:Interval") == "PT5M"
    assert text_of(keeper, "task:Settings/task:MultipleInstancesPolicy") == "IgnoreNew"
    assert text_of(keeper, "task:Settings/task:ExecutionTimeLimit") == "PT0S"
    assert text_of(keeper, "task:Actions/task:Exec/task:Command") == "%SystemRoot%\\System32\\conhost.exe"
    assert text_of(keeper, "task:Actions/task:Exec/task:Arguments") == (
        f"--headless wsl.exe --distribution {DISTRIBUTION} --exec sleep infinity"
    )
    assert keeper.find("task:Actions/task:Exec/task:WorkingDirectory", NAMESPACE) is None
    assert scheduler.commands == [
        "user",
        KEEPER_END,
        f"wslpath wsl-{DISTRIBUTION}.xml",
        "read",
        f"create \\YesMerge\\wsl-{DISTRIBUTION}",
        f"run \\YesMerge\\wsl-{DISTRIBUTION}",
        "read",
    ]
    assert scheduler.states == {f"wsl-{DISTRIBUTION}": "Running"}
    assert capsys.readouterr().out.splitlines()[-3:] == [
        "loaded yesmerge-runner",
        f"wrote {folder / f'wsl-{DISTRIBUTION}.xml'}: wsl.exe keeps {DISTRIBUTION} running while you are signed in "
        "to Windows",
        f"loaded \\YesMerge\\wsl-{DISTRIBUTION}",
    ]


@pytest.mark.usefixtures("wsl")
def test_install_in_wsl_ends_the_running_keeper_before_it_registers_the_new_task(
    project: Path, scheduler: FakeTaskScheduler
) -> None:
    keeper = f"wsl-{DISTRIBUTION}"
    scheduler.states, scheduler.results = {keeper: "Running"}, {keeper: RUNNING_NOW}
    assert main(["service", "install", str(project)]) == 0
    assert scheduler.commands[1:7] == [
        KEEPER_END,
        f"wslpath {keeper}.xml",
        "read",
        f"end \\YesMerge\\{keeper}",
        f"create \\YesMerge\\{keeper}",
        f"run \\YesMerge\\{keeper}",
    ]


@pytest.mark.usefixtures("wsl")
def test_uninstall_in_wsl_ends_and_deletes_the_keeper_after_the_jobs(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    tmp_path: Path, project: Path, scheduler: FakeTaskScheduler, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["service", "install", str(project)])
    scheduler.commands.clear()
    capsys.readouterr()
    assert main(["service", "uninstall"]) == 0
    assert list((tmp_path / "scheduled-tasks").iterdir()) == []
    assert list((tmp_path / "systemd-user").iterdir()) == []
    assert scheduler.states == {}
    assert scheduler.commands == [
        "read",
        f"end \\YesMerge\\wsl-{DISTRIBUTION}",
        f"delete \\YesMerge\\wsl-{DISTRIBUTION}",
        KEEPER_END,
    ]
    assert (
        capsys.readouterr().out.splitlines()[-1]
        == f"removed {tmp_path / 'scheduled-tasks' / f'wsl-{DISTRIBUTION}.xml'}"
    )


@pytest.mark.usefixtures("wsl")
def test_install_in_wsl_stops_when_no_variable_names_the_distribution(  # noqa: PLR0913 -- pytest gives each fixture as its own parameter
    project: Path, scheduler: FakeTaskScheduler, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("WSL_DISTRO_NAME")
    assert main(["service", "install", str(project)]) == 1
    assert capsys.readouterr().err == "yesmerge: the variable WSL_DISTRO_NAME does not name this WSL2 distribution\n"
    assert scheduler.commands == []
    assert not task_scheduler.definition_folder().exists()
    assert list(systemd.definition_folder().iterdir()) == []


@pytest.mark.usefixtures("wsl", "scheduler")
def test_the_installed_files_in_wsl_hold_the_task_xml_of_the_keeper(tmp_path: Path, project: Path) -> None:
    main(["service", "install", str(project)])
    for unit in SYSTEMD_UNITS:
        (tmp_path / "systemd-user" / unit).unlink()
    assert service.installed_files() == [tmp_path / "scheduled-tasks" / f"wsl-{DISTRIBUTION}.xml"]


@pytest.mark.usefixtures("wsl")
def test_a_failed_end_of_the_keeper_leaves_its_task_xml_for_a_second_removal(
    tmp_path: Path, project: Path, scheduler: FakeTaskScheduler
) -> None:
    main(["service", "install", str(project)])
    scheduler.end_fails = True
    assert main(["service", "uninstall"]) == 1
    assert service.installed_files() == [tmp_path / "scheduled-tasks" / f"wsl-{DISTRIBUTION}.xml"]
    scheduler.end_fails = False
    assert main(["service", "uninstall"]) == 0
    assert service.installed_files() == []


class PausingTaskScheduler(FakeTaskScheduler):
    """The Task Scheduler with the disable and the enable of a task too."""

    def run(self, command: Sequence[str], timeout: float) -> str:
        match list(command):
            case ["schtasks.exe", "/Change", "/TN", task, ("/DISABLE" | "/ENABLE") as switch]:
                self.commands.append(f"{switch.lower().removeprefix('/')} {task}")
                self.states[_name(task)] = "Disabled" if switch == "/DISABLE" else "Ready"
                return ""
            case _:
                return super().run(command, timeout)


def test_a_paused_job_disables_its_task_ends_its_process_and_enables_the_task_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scheduler = PausingTaskScheduler()
    monkeypatch.setattr(task_scheduler, "run", scheduler.run)
    runner = next(job for job in service.JOBS if job.name == "runner")
    scheduler.states["runner"], scheduler.results["runner"] = "Running", RUNNING_NOW
    with task_scheduler.paused(runner, 300.0, 1.0):
        scheduler.commands.append("paused")
    task = "\\YesMerge\\runner"
    assert scheduler.commands == ["read", f"disable {task}", f"end {task}", "paused", f"enable {task}"]


class XmlKeepingTaskScheduler(FakeTaskScheduler):
    """The Task Scheduler that keeps the task XML of each registration, by the task's name, because the
    upgrade task's XML lies in a temporary folder that the registration removes."""

    def __init__(self) -> None:
        super().__init__()
        self.tasks: dict[str, ElementTree.Element] = {}

    def run(self, command: Sequence[str], timeout: float) -> str:
        if list(command[:3]) == ["schtasks.exe", "/Create", "/XML"]:
            self.tasks[_name(command[5])] = read_task(Path(command[3]))
        return super().run(command, timeout)


def test_the_upgrade_task_runs_its_command_once_at_the_next_logon_without_a_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = XmlKeepingTaskScheduler()
    monkeypatch.setattr(task_scheduler, "run", fake.run)
    monkeypatch.setattr(task_scheduler, "_user_id", lambda: "DESKTOP-1\\me")
    command = ("C:\\uv\\uv.exe", "tool", "run", "--from", "yesmerge==0.1250.0", "yesmerge", "upgrade", "0.1250.0")
    task_scheduler.install_upgrade_task(command, 5)
    task = fake.tasks["upgrade"]
    triggers = task.find("task:Triggers", NAMESPACE)
    assert triggers is not None
    (trigger,) = list(triggers)
    assert trigger.tag.endswith("LogonTrigger")
    assert text_of(task, "task:Triggers/task:LogonTrigger/task:UserId") == "DESKTOP-1\\me"
    assert text_of(task, "task:Actions/task:Exec/task:Command") == "%SystemRoot%\\System32\\conhost.exe"
    assert text_of(task, "task:Actions/task:Exec/task:Arguments") == "--headless " + " ".join(command)
    assert fake.commands == ["read", "create \\YesMerge\\upgrade", "read"]
    assert (task_scheduler.upgrade_task_state(5), task_scheduler.loaded_jobs(5)) == ("Ready", {})
    task_scheduler.start_upgrade_task(5)
    assert task_scheduler.upgrade_task_state(5) == task_scheduler.RUNNING
    task_scheduler.delete_upgrade_task(5)
    assert task_scheduler.upgrade_task_state(5) is None


@pytest.mark.skipif(sys.platform != "win32", reason="UAC and the registry exist only on Windows")
@pytest.mark.parametrize(("switch", "on"), [(1, True), (0, False), (None, True)])
def test_uac_runs_unless_its_switch_in_the_registry_is_0(
    switch: int | None, on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows runs UAC when the value is missing."""
    assert sys.platform == "win32"
    import winreg  # noqa: PLC0415 -- the module exists only on Windows

    def query_value(key: object, name: str) -> tuple[int, int]:
        if switch is None:
            raise FileNotFoundError(name)
        return switch, winreg.REG_DWORD

    monkeypatch.setattr(winreg, "QueryValueEx", query_value)

    assert task_scheduler.uac_on() is on


@pytest.mark.skipif(sys.platform != "win32", reason="UAC exists only on Windows")
def test_an_administrator_without_uac_counts_as_not_elevated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without UAC, the upgrade task runs with the token that registered it, and deletes itself."""
    monkeypatch.setattr(task_scheduler, "uac_on", lambda: False)

    assert not task_scheduler.elevated()
