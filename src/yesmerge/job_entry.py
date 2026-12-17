"""The program `yesmerge-job`, which runs a scheduled job of the Task Scheduler on Windows:
`yesmerge-job <the job's name> <the job's arguments>`. uv installs the program as a GUI program, so
a run opens no console window. Such a program has no standard output, so the run writes its output
and its errors into the job's two log files."""

import os
import sys

from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import JOB_NAME_VARIABLE, error_log_path, output_log_path
from yesmerge.names import TOOL_NAME
from yesmerge.origins.task_scheduler import TaskLaunch, read_launch
from yesmerge.store.logs import log_folder


def main() -> int:
    """Take the job's environment from its launch file, name the job in `JOB_NAME_VARIABLE`, send the
    output into the job's log files, and run `yesmerge` with the job's arguments."""
    if len(sys.argv) < 2:  # noqa: PLR2004 -- the program and the job's name
        raise YesMergeError(f"usage: {TOOL_NAME}-job <the job's name> <the job's arguments>")
    job_name, *arguments = sys.argv[1:]
    launch = _launch(job_name)
    os.environ.update(launch.environment)
    os.environ[JOB_NAME_VARIABLE] = job_name
    # The files stay open until the process ends, so that a traceback of the run lands in them too.
    sys.stdout = output_log_path(launch.logs, job_name).open("a", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.stderr = error_log_path(launch.logs, job_name).open("a", encoding="utf-8", buffering=1)  # noqa: SIM115
    sys.argv = [TOOL_NAME, *arguments]
    from yesmerge.entry import main as run_tool  # loads after the job's environment is in place

    return run_tool()


def _launch(job_name: str) -> TaskLaunch:
    """The launch file of the job. A launch file that cannot be read leaves its error in the job's error
    log of the default log folder, because a GUI program has no standard error."""
    try:
        return read_launch(job_name)
    except YesMergeError as error:
        log = error_log_path(log_folder(), job_name)
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            print(f"{TOOL_NAME}-job: {error}", file=handle)
        raise
