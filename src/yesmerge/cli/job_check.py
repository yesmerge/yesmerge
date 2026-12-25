"""The job check of the runner pass: each job of `yesmerge service install` that the scheduler has
not loaded, each job without a running process whose last process failed, an always-on job without a
running process, such as a dashboard that waits for its restart, and a backup job that
wrote no copy in time. The check logs each report to the runner's error log, ERROR for a job that no
later run repairs and WARNING for a failed run that the next run retries. It runs only in a pass of
the scheduled runner job, because on macOS only that pass reads the GUI domain that holds the jobs. A
pass over SSH reads another domain, in which no job of YesMerge stands. While a release installs, the
check reports nothing, because the install pauses the jobs and loads them again at its end."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from yesmerge.cli.backup import newest_copy_time
from yesmerge.cli.service import (
    BACKUP_JOB_NAME,
    DASHBOARD_JOB_NAME,
    JOBS,
    RUNNER_JOB_NAME,
    Scheduler,
    job_name_of_this_process,
    scheduler,
)
from yesmerge.domain.display import local_time
from yesmerge.entry import installing
from yesmerge.models.scheduled_jobs import LoadedJob
from yesmerge.store.runner_errors import ErrorLevel, log_runner_error

#: How long the backup job may write no copy before the check reports the job. The job runs once a
#: day, and the scheduler runs a missed run when the machine wakes, so two days let one missed run pass.
BACKUP_LATE_AFTER = timedelta(days=2)
#: What an unloaded job also stops, by the job's name.
_UNLOADED_EFFECT = {DASHBOARD_JOB_NAME: ", so the runner's watchdog does not run either"}
#: The line that `check_the_jobs` returns in place of its reports while a release installs.
SKIPPED_FOR_AN_INSTALL = "skipped: a release installs, and its pause of the jobs ends with the install"


def check_the_jobs(now: datetime, timeout: float) -> str:
    """Log each report of `job_reports` to the runner's error log, and return one line per report.
    Return no line outside a pass of the scheduled runner job. While the install marker stands, log
    nothing and return `SKIPPED_FOR_AN_INSTALL`. The check reads the marker before and after it reads
    the scheduler, because an install can start or end during that read."""
    if job_name_of_this_process() != RUNNER_JOB_NAME:
        return ""
    if installing(now):
        return SKIPPED_FOR_AN_INSTALL
    reports = current_reports(now, timeout)
    if installing(now):
        return SKIPPED_FOR_AN_INSTALL
    for level, report in reports:
        log_runner_error(None, report, level)
    return "\n".join(report for _level, report in reports)


def current_reports(now: datetime, timeout: float) -> list[tuple[ErrorLevel, str]]:
    """The reports of `job_reports` over the jobs that the scheduler of this platform has loaded now."""
    jobs = scheduler()
    loaded = jobs.loaded_jobs(timeout)
    return job_reports(loaded, _backup_since(jobs) if BACKUP_JOB_NAME in loaded else None, now)


def job_reports(
    loaded: Mapping[str, LoadedJob], backup_since: datetime | None, now: datetime
) -> list[tuple[ErrorLevel, str]]:
    """The level and the text of each job of `JOBS` that does not run. `backup_since` is the time from
    which the loaded backup job has written no copy, and None when the scheduler has not loaded the
    job. A report names each job as the scheduler names it, such as `com.yesmerge.runner` under
    launchd."""
    jobs = scheduler()
    reports: list[tuple[ErrorLevel, str]] = []
    for job in JOBS:
        state = loaded.get(job.name)
        if state is None:
            effect = _UNLOADED_EFFECT.get(job.name, "")
            reports.append(("ERROR", f"{jobs.NAME} has not loaded the job {jobs.label(job.name)}{effect}"))
        elif not state.running and (job.always_on or state.last_exit_status not in (None, 0)):
            reports.append(
                (
                    "WARNING",
                    f"the job {jobs.label(job.name)} runs no process, and its last run exited {state.last_exit_status}",
                )
            )
    if backup_since is not None and now - backup_since >= BACKUP_LATE_AFTER:
        backup = jobs.label(BACKUP_JOB_NAME)
        reports.append(("ERROR", f"the job {backup} has written no copy since {local_time(backup_since)}"))
    return reports


def _backup_since(jobs: Scheduler) -> datetime:
    """The later of the newest copy and the install of the backup job, the time of its definition
    file. A job that the human installed today has had no time to write its first copy."""
    installed = jobs.definition_files(BACKUP_JOB_NAME, jobs.definition_folder())[0].stat().st_mtime
    installed_at = datetime.fromtimestamp(installed, UTC)
    newest = newest_copy_time()
    return installed_at if newest is None else max(newest, installed_at)
