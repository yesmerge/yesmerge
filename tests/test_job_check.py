"""The reports of the job check of the runner pass, from the jobs that the scheduler has loaded and the
time from which the backup job has written no copy."""

import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
from runner_error_lines import runner_errors

from yesmerge.cli.backup import COPY_NAME, backup_folder
from yesmerge.cli.job_check import BACKUP_LATE_AFTER, SKIPPED_FOR_AN_INSTALL, check_the_jobs, job_reports
from yesmerge.cli.service import BACKUP_JOB_NAME, DASHBOARD_JOB_NAME, RUNNER_JOB_NAME
from yesmerge.domain.display import local_time
from yesmerge.entry import INSTALL_MARKER_SECONDS, install_marker
from yesmerge.models.scheduled_jobs import LoadedJob
from yesmerge.origins import launchd
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE
from yesmerge.store.runner_errors import ErrorLevel

NOW = datetime(2026, 11, 14, 12, tzinfo=UTC)
RUNNING = LoadedJob(running=True, last_exit_status=0)
WAITING = LoadedJob(running=False, last_exit_status=0)
ALL_RUN = {RUNNER_JOB_NAME: RUNNING, DASHBOARD_JOB_NAME: RUNNING, BACKUP_JOB_NAME: WAITING}
RECENT = NOW - timedelta(hours=9)


@pytest.mark.parametrize(
    ("loaded", "backup_since", "reports"),
    [
        pytest.param(ALL_RUN, RECENT, [], id="every job runs"),
        pytest.param(
            {RUNNER_JOB_NAME: RUNNING, BACKUP_JOB_NAME: WAITING},
            RECENT,
            [
                (
                    "ERROR",
                    f"launchd has not loaded the job {launchd.label(DASHBOARD_JOB_NAME)}, so the runner's watchdog does not run either",
                )
            ],
            id="the dashboard is not loaded",
        ),
        pytest.param(
            {RUNNER_JOB_NAME: RUNNING, DASHBOARD_JOB_NAME: RUNNING},
            None,
            [("ERROR", f"launchd has not loaded the job {launchd.label(BACKUP_JOB_NAME)}")],
            id="the backup is not loaded",
        ),
        pytest.param(
            ALL_RUN | {DASHBOARD_JOB_NAME: LoadedJob(running=False, last_exit_status=1)},
            RECENT,
            [("WARNING", f"the job {launchd.label(DASHBOARD_JOB_NAME)} runs no process, and its last run exited 1")],
            id="the dashboard waits for its restart after a failed run",
        ),
        pytest.param(
            ALL_RUN | {DASHBOARD_JOB_NAME: WAITING},
            RECENT,
            [("WARNING", f"the job {launchd.label(DASHBOARD_JOB_NAME)} runs no process, and its last run exited 0")],
            id="the dashboard waits for its restart after a clean exit",
        ),
        pytest.param(
            ALL_RUN | {DASHBOARD_JOB_NAME: LoadedJob(running=True, last_exit_status=-15)},
            RECENT,
            [],
            id="a running job whose earlier process launchd stopped",
        ),
        pytest.param(
            ALL_RUN | {BACKUP_JOB_NAME: LoadedJob(running=False, last_exit_status=-9)},
            RECENT,
            [("WARNING", f"the job {launchd.label(BACKUP_JOB_NAME)} runs no process, and its last run exited -9")],
            id="the last backup was killed",
        ),
        pytest.param(
            ALL_RUN | {BACKUP_JOB_NAME: LoadedJob(running=False, last_exit_status=None)},
            RECENT,
            [],
            id="a status that launchd does not know",
        ),
        pytest.param(ALL_RUN, NOW - BACKUP_LATE_AFTER + timedelta(seconds=1), [], id="a backup one second in time"),
        pytest.param(
            ALL_RUN,
            NOW - BACKUP_LATE_AFTER,
            [
                (
                    "ERROR",
                    f"the job {launchd.label(BACKUP_JOB_NAME)} has written no copy since {local_time(NOW - BACKUP_LATE_AFTER)}",
                )
            ],
            id="a backup two days late",
        ),
    ],
)
def test_the_check_reports_each_job_that_does_not_run(
    loaded: dict[str, LoadedJob], backup_since: datetime | None, reports: list[tuple[ErrorLevel, str]]
) -> None:
    assert job_reports(loaded, backup_since, NOW) == reports


@pytest.mark.parametrize(
    ("installed_days_ago", "copy_days_ago", "late_since_days_ago"),
    [
        pytest.param(1, None, None, id="a job installed yesterday, with no backup folder"),
        pytest.param(3, None, 3, id="a job installed three days ago, with no backup folder"),
        pytest.param(3, "empty", 3, id="a job installed three days ago, with a folder without a copy"),
        pytest.param(1, 5, None, id="a copy older than the job, which a reinstall replaced yesterday"),
        pytest.param(9, 2, 2, id="a copy two days old of a job installed long ago"),
    ],
)
@pytest.mark.usefixtures("temporary_state")
def test_the_backup_is_late_from_the_later_of_its_newest_copy_and_its_install(  # noqa: PLR0913 - one tuple of the three cases would hide their names
    monkeypatch: pytest.MonkeyPatch,
    installed_days_ago: int,
    copy_days_ago: int | str | None,
    late_since_days_ago: int | None,
) -> None:
    monkeypatch.setenv(SERVICE_NAME_VARIABLE, launchd.label(RUNNER_JOB_NAME))
    labels = [launchd.label(name) for name in (RUNNER_JOB_NAME, DASHBOARD_JOB_NAME, BACKUP_JOB_NAME)]
    listed = f"PID\tStatus\tLabel\n1\t0\t{labels[0]}\n1\t0\t{labels[1]}\n-\t0\t{labels[2]}\n"

    def launchctl(command: Sequence[str], timeout: float) -> str:
        return listed

    monkeypatch.setattr(launchd, "run", launchctl)
    now = datetime.now(UTC).replace(microsecond=0)
    property_list = launchd.definition_files(BACKUP_JOB_NAME, launchd.definition_folder())[0]
    property_list.parent.mkdir(parents=True)
    property_list.write_text("")
    installed = (now - timedelta(days=installed_days_ago)).timestamp()
    os.utime(property_list, (installed, installed))
    if copy_days_ago is not None:
        backup_folder().mkdir(parents=True)
    if isinstance(copy_days_ago, int):
        (backup_folder() / (now - timedelta(days=copy_days_ago)).strftime(COPY_NAME)).write_text("")
    late = (
        []
        if late_since_days_ago is None
        else [
            f"the job {launchd.label(BACKUP_JOB_NAME)} has written no copy since {local_time(now - timedelta(days=late_since_days_ago))}"
        ]
    )
    assert check_the_jobs(now, 1.0).splitlines() == late


#: The age of the install marker in a case where the stand-in launchctl writes the marker, as an
#: install that starts during the read of the jobs writes it.
WRITTEN_BY_THE_READ = 0


@pytest.mark.parametrize(
    ("marker_age_seconds", "skipped"),
    [
        pytest.param(None, False, id="no install"),
        pytest.param(60, True, id="an install that paused the backup and the dashboard"),
        pytest.param(WRITTEN_BY_THE_READ, True, id="an install that starts during the read of the jobs"),
        pytest.param(INSTALL_MARKER_SECONDS + 1, False, id="a marker that a killed install left"),
    ],
)
@pytest.mark.usefixtures("temporary_state")
def test_the_check_reports_nothing_while_a_release_installs(
    monkeypatch: pytest.MonkeyPatch, marker_age_seconds: int | None, skipped: bool
) -> None:
    monkeypatch.setenv(SERVICE_NAME_VARIABLE, launchd.label(RUNNER_JOB_NAME))
    listed = f"PID\tStatus\tLabel\n1\t0\t{launchd.label(RUNNER_JOB_NAME)}\n"
    now = datetime.now(UTC)
    install_marker().parent.mkdir(parents=True, exist_ok=True)

    def launchctl(command: Sequence[str], timeout: float) -> str:
        if marker_age_seconds == WRITTEN_BY_THE_READ:
            install_marker().touch()
        return listed

    monkeypatch.setattr(launchd, "run", launchctl)
    if marker_age_seconds not in (None, WRITTEN_BY_THE_READ):
        install_marker().touch()
        written = now.timestamp() - marker_age_seconds
        os.utime(install_marker(), (written, written))
    unloaded = [
        f"launchd has not loaded the job {launchd.label(BACKUP_JOB_NAME)}",
        f"launchd has not loaded the job {launchd.label(DASHBOARD_JOB_NAME)}, so the runner's watchdog does not run either",
    ]
    reported = check_the_jobs(now, 1.0)
    assert (reported, runner_errors()) == (
        (SKIPPED_FOR_AN_INSTALL, [])
        if skipped
        else ("\n".join(unloaded), [(None, report, "ERROR") for report in unloaded])
    )
