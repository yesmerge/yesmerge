import re
from collections.abc import Sequence
from pathlib import Path

import pytest
from platform_marks import only_on_macos

from yesmerge.cli import service
from yesmerge.models import YesMergeError, scheduled_jobs
from yesmerge.models.scheduled_jobs import LoadedJob
from yesmerge.origins import command, launchd
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE, parse_loaded_jobs

LISTED = "PID\tStatus\tLabel\n-\t0\tcom.apple.progressd\n91370\t-9\tcom.yesmerge.backup\n-\t-\tcom.apple.xpc"


def test_each_line_of_launchctl_list_gives_whether_its_label_runs_and_its_last_exit_status() -> None:
    assert parse_loaded_jobs(LISTED) == {
        "com.apple.progressd": LoadedJob(running=False, last_exit_status=0),
        "com.yesmerge.backup": LoadedJob(running=True, last_exit_status=-9),
        "com.apple.xpc": LoadedJob(running=False, last_exit_status=None),
    }


def test_the_loaded_jobs_are_the_jobs_of_yesmerge_by_their_names(monkeypatch: pytest.MonkeyPatch) -> None:
    def launchctl(command: Sequence[str], timeout: float) -> str:
        return LISTED

    monkeypatch.setattr(launchd, "run", launchctl)
    assert launchd.loaded_jobs(1.0) == {"backup": LoadedJob(running=True, last_exit_status=-9)}


@pytest.mark.parametrize(
    ("service_name", "job_name"),
    [("com.yesmerge.runner", "runner"), ("com.apple.Terminal", None), ("0", None), (None, None)],
)
def test_the_job_of_this_process_is_the_end_of_a_label_of_yesmerge(
    monkeypatch: pytest.MonkeyPatch, service_name: str | None, job_name: str | None
) -> None:
    if service_name is None:
        monkeypatch.delenv(SERVICE_NAME_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(SERVICE_NAME_VARIABLE, service_name)
    assert launchd.job_name_of_this_process() == job_name


@pytest.mark.parametrize(
    "output",
    [
        "Label\n-\t0\tcom.yesmerge.backup",
        "PID\tStatus\tLabel\n-\tcom.yesmerge.backup",
        "PID\tStatus\tLabel\n-\tSIGKILL\tcom.yesmerge.backup",
    ],
)
def test_an_unreadable_launchctl_list_raises_an_error_that_names_the_command(output: str) -> None:
    with pytest.raises(YesMergeError, match=re.escape("`launchctl list` printed")):
        parse_loaded_jobs(output)


@pytest.mark.contract
@only_on_macos
def test_the_loaded_labels_include_launchd_s_own_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launchd, "run", command.run)
    assert any(label.startswith("com.apple.") for label in launchd.loaded_labels(30.0))


#: The jobs of `yesmerge service install` by their names.
JOBS = {job.name: job for job in service.JOBS}


class PausedLaunchctl:
    """launchd with one loaded job of YesMerge, `job_label`, for the tests of `paused`. Each list shows the
    next of `pids` in the PID column of the job, the last one from then on."""

    def __init__(self, job_label: str, pids: list[str]) -> None:
        self.job_label = job_label
        self.pids = pids
        self.loaded = True
        #: `list`, `bootout` and `bootstrap <the file>` of each command, in order.
        self.commands: list[str] = []

    def run(self, command: Sequence[str], timeout: float) -> str:
        match list(command):
            case ["launchctl", "list"]:
                self.commands.append("list")
                pid = self.pids.pop(0) if len(self.pids) > 1 else self.pids[0]
                return "\n".join(["PID\tStatus\tLabel", *([f"{pid}\t0\t{self.job_label}"] if self.loaded else [])])
            case ["launchctl", "bootout", target]:
                assert target == f"gui/501/{self.job_label}"
                self.commands.append("bootout")
                self.loaded = False
            case ["launchctl", "bootstrap", "gui/501", path]:
                self.commands.append(f"bootstrap {Path(path).name}")
                self.loaded = True
            case _:
                raise AssertionError(f"the fake launchctl got {command}")
        return ""


@pytest.fixture
def no_poll_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launchd, "gui_domain", lambda: "gui/501")
    monkeypatch.setattr(scheduled_jobs, "_POLL_SECONDS", 0.0)


def pause(fake: PausedLaunchctl, job_name: str, wait_seconds: float) -> None:
    """Pause the job, and record `paused` among the commands while the pause holds."""
    with launchd.paused(JOBS[job_name], wait_seconds, 1.0):
        fake.commands.append("paused")


@pytest.mark.usefixtures("no_poll_pause")
def test_a_paused_job_unloads_after_its_running_process_ends_and_loads_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = PausedLaunchctl("com.yesmerge.runner", ["91370", "91370", "-"])
    monkeypatch.setattr(launchd, "run", fake.run)
    pause(fake, "runner", 10.0)
    assert fake.commands[: fake.commands.index("bootout")] == ["list"] * 4
    assert [line for line in fake.commands if line != "list"] == [
        "bootout",
        "paused",
        "bootstrap com.yesmerge.runner.plist",
    ]


@pytest.mark.usefixtures("no_poll_pause")
def test_the_always_on_dashboard_unloads_without_a_wait_for_its_process(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = PausedLaunchctl("com.yesmerge.dashboard", ["91370"])
    monkeypatch.setattr(launchd, "run", fake.run)
    pause(fake, "dashboard", 0.0)
    assert [line for line in fake.commands if line != "list"] == [
        "bootout",
        "paused",
        "bootstrap com.yesmerge.dashboard.plist",
    ]


@pytest.mark.usefixtures("no_poll_pause")
def test_a_process_that_outlasts_the_wait_stops_the_pause_and_keeps_the_job_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = PausedLaunchctl("com.yesmerge.runner", ["91370"])
    monkeypatch.setattr(launchd, "run", fake.run)
    with pytest.raises(YesMergeError, match="the end of the process of com.yesmerge.runner did not come within 0"):
        pause(fake, "runner", 0.0)
    assert set(fake.commands) == {"list"}
