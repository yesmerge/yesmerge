"""The runner watchdog of the supervisor. A pass of the scheduled runner job writes
the heartbeat `runner-pass.stamp` beside the database when the pass ends, with the pass's end time and
duration. A thread of the dashboard service reads the
heartbeat every 5 minutes. A heartbeat is stale after the longest time that a pass may wait and run,
which `stale_after` derives from the pass's launch budget and the projects' `[setup]`. For each heartbeat time that it finds stale, the thread restarts the runner
job once, writes one line to the runner's error log, ERROR for a restart and CRITICAL for a failed
restart, and sends one notice through the project that `notice_project` picks. A failed check writes an ERROR line. `watchdog.json` beside the database keeps
that heartbeat time, so a restarted dashboard acts on it no second time. When no pass has written the
heartbeat once a restarted pass should have ended, the thread sends a second notice, which says that the
restart did not help and quotes the exception line of the newest traceback of the runner job's error
log."""

import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, ValidationError

from yesmerge.cli.service import RUNNER_JOB_NAME, job_name_of_this_process, scheduler
from yesmerge.config import MachineConfig, load_machine_config
from yesmerge.domain.display import local_time
from yesmerge.domain.runner import PASS_INTERVAL, PASS_LAUNCH_BUDGET, PASS_TAIL
from yesmerge.models import YesMergeError
from yesmerge.models.notices import Notice, NoticeClass
from yesmerge.models.scheduled_jobs import error_log_path
from yesmerge.notices import send_notice
from yesmerge.origins.log_sources import text_errors
from yesmerge.project import load_project_config
from yesmerge.project.settings import settings_of
from yesmerge.store.connection import DatabaseError, database_path, open_database
from yesmerge.store.logs import log_folder
from yesmerge.store.projects import list_projects, notice_project
from yesmerge.store.runner_errors import log_runner_error

HEARTBEAT_FILE_NAME = "runner-pass.stamp"
STATE_FILE_NAME = "watchdog.json"
CHECK_INTERVAL = timedelta(minutes=5)
#: The start of the item key of a stale heartbeat time's one notice. The time, or `missing`, ends the key.
NOTICE_ITEM_KEY = "watchdog:runner"
#: The end of the item key of a stale heartbeat time's second notice, after the item key of the first.
RESTART_DID_NOT_HELP_KEY = "restart-did-not-help"


class WatchdogState(BaseModel):
    """`watchdog.json`: the heartbeat time that the watchdog last found stale, None for a missing
    heartbeat, whether the restart of the job succeeded, and whether every send of the notice for that
    time went out. A later check sends the notice again while `notified` is false. `restarted_at` holds
    the time of a restart that succeeded, and `after_restart_notified` whether every send of the second
    notice went out. A file that an earlier watchdog wrote holds neither field, and draws no second
    notice."""

    heartbeat: AwareDatetime | None
    restarted: bool
    notified: bool
    restarted_at: AwareDatetime | None = None
    after_restart_notified: bool = False


def write_heartbeat(ended: datetime, duration: timedelta) -> None:
    """Write the pass's end time to the first line of the heartbeat and the pass's duration to the
    second line, only in a pass of the scheduled runner job."""
    if job_name_of_this_process() == RUNNER_JOB_NAME:
        _heartbeat_path().write_text(
            f"{ended.isoformat()}\nthe pass took {duration.total_seconds():.1f} s\n", encoding="utf-8"
        )


def start_watchdog() -> None:
    """Start the daemon thread that checks the heartbeat now and every `CHECK_INTERVAL`."""
    started = datetime.now(UTC)
    threading.Thread(target=_watch, args=(started,), name="the runner watchdog", daemon=True).start()


def _watch(dashboard_started: datetime) -> None:
    """Check the heartbeat until the process ends. A failed check is printed and logged, and the next
    check runs."""
    while True:
        try:
            check_heartbeat(dashboard_started, datetime.now(UTC))
        except (YesMergeError, OSError, DatabaseError) as error:
            print(f"yesmerge: the runner watchdog failed: {error}", file=sys.stderr, flush=True)
            log_runner_error(None, f"the runner watchdog failed: {error}")
        time.sleep(CHECK_INTERVAL.total_seconds())


def check_heartbeat(dashboard_started: datetime, now: datetime) -> None:
    """Clear `watchdog.json` when the heartbeat time moved. On the first check that finds a heartbeat
    time stale, create `watchdog.json` for that time, then restart the job once. Send the time's notice
    until one send of it went out. Then send the second notice once the restarted pass should have ended,
    until one send of it went out. Of two dashboards that find the same time stale, only the one that
    creates the file acts."""
    heartbeat = read_heartbeat()
    state = _read_state()
    if state is not None and state.heartbeat != heartbeat:
        _state_path().unlink()
        state = None
    machine = load_machine_config()
    if state is None:
        if not is_stale(heartbeat, dashboard_started, now):
            return
        state = _claim(heartbeat)
        if state is None:
            return
        state = _restart(state, now, machine.call_timeout_seconds)
    if not state.notified:
        _notify(state, machine)
    elif _restart_did_not_help(state, now):
        _notify_restart_did_not_help(state, machine)


def _claim(heartbeat: datetime | None) -> WatchdogState | None:
    """Create `watchdog.json` for the stale time. None when another dashboard created the file first."""
    claimed = WatchdogState(heartbeat=heartbeat, restarted=False, notified=False)
    try:
        with _state_path().open("x", encoding="utf-8") as file:
            file.write(claimed.model_dump_json())
    except FileExistsError:
        return None
    return claimed


def _restart(state: WatchdogState, now: datetime, timeout: float) -> WatchdogState:
    """Restart the runner job, record a restart that succeeded and its time, and log one line that names the stale
    heartbeat and the restart's outcome, ERROR for a restart and CRITICAL for a failed restart. A failed
    restart is printed too."""
    stale = f"the heartbeat of the runner job {_runner_label()} {_last_pass_text(state.heartbeat)}"
    try:
        scheduler().restart(RUNNER_JOB_NAME, timeout)
    except YesMergeError as error:
        print(
            f"yesmerge: the runner watchdog could not restart {_runner_label()}: {error}", file=sys.stderr, flush=True
        )
        log_runner_error(None, f"{stale}, and the watchdog could not restart the job: {error}", "CRITICAL")
        return state
    # Log at ERROR, because a restart repairs a pass that hung, and no restart repairs a pass that crashes each run.
    log_runner_error(None, f"{stale}, so the watchdog restarted the job", "ERROR")
    return _write_state(state.model_copy(update={"restarted": True, "restarted_at": now}))


def _notify(state: WatchdogState, machine: MachineConfig) -> None:
    """Send the stale time's one notice through the project that `notice_project` picks, and record
    whether every send went out."""
    heartbeat = state.heartbeat
    last_pass = _last_pass_text(heartbeat)
    restart = (
        "so the watchdog restarted the job"
        if state.restarted
        else "and the watchdog's restart of the job failed, as the dashboard's log says"
    )
    text = f"The heartbeat of the runner job {_runner_label()} {last_pass}, {restart}"
    notified = _send(_item_key(heartbeat), text, machine)
    _write_state(state.model_copy(update={"notified": notified}))


def _restart_did_not_help(state: WatchdogState, now: datetime) -> bool:
    """Whether the second notice is due: the restart succeeded, its second notice did not go out yet, and
    the restarted pass, which starts at once, has had the longest time that a pass may run. A pass that
    writes the heartbeat clears the state before this check."""
    restarted_at = state.restarted_at
    if restarted_at is None or state.after_restart_notified:
        return False
    return now - restarted_at >= stale_after() - PASS_INTERVAL


def _notify_restart_did_not_help(state: WatchdogState, machine: MachineConfig) -> None:
    """Send the stale time's second notice, which says that the restart did not help and quotes the
    exception line of the newest traceback of the runner job's error log, and record whether every send
    went out."""
    assert state.restarted_at is not None, "only a restart that succeeded draws the second notice"
    error_log = error_log_path(log_folder(), RUNNER_JOB_NAME)
    exception = newest_exception_line(error_log)
    traceback = (
        f"{error_log} holds no traceback"
        if exception is None
        else f"The newest traceback of {error_log} ends with: {exception}"
    )
    text = (
        f"The watchdog's restart of the runner job {_runner_label()} at {local_time(state.restarted_at)} did not "
        f"help: no pass has written the heartbeat since, and the heartbeat {_last_pass_text(state.heartbeat)}. "
        f"{traceback}"
    )
    notified = _send(f"{_item_key(state.heartbeat)}:{RESTART_DID_NOT_HELP_KEY}", text, machine)
    _write_state(state.model_copy(update={"after_restart_notified": notified}))


def newest_exception_line(error_log: Path) -> str | None:
    """The exception line of the newest finished traceback of `error_log`, which names the exception and
    its message. None when the log is missing or holds no finished traceback."""
    if not error_log.exists():
        return None
    tracebacks = text_errors(error_log.read_text(encoding="utf-8", errors="replace"), None)
    return tracebacks[-1][0] if tracebacks else None


def _send(item_key: str, text: str, machine: MachineConfig) -> bool:
    """Print the notice and send it once through the project that `notice_project` picks. Return False
    when a send failed."""
    print(text, flush=True)
    with open_database() as connection:
        project = notice_project(connection, machine.supervisor.home_repository)
        notice = Notice(item_key=item_key, text=text, notice_class=NoticeClass.URGENT)
        return send_notice(connection, project, notice, machine.call_timeout_seconds)


def _runner_label() -> str:
    """The runner job as its scheduler names it, such as `com.yesmerge.runner` under launchd."""
    return scheduler().label(RUNNER_JOB_NAME)


def _item_key(heartbeat: datetime | None) -> str:
    return f"{NOTICE_ITEM_KEY}:{'missing' if heartbeat is None else heartbeat.isoformat()}"


def _last_pass_text(heartbeat: datetime | None) -> str:
    return "is missing" if heartbeat is None else f"was last written at {local_time(heartbeat)}"


def is_stale(heartbeat: datetime | None, dashboard_started: datetime, now: datetime) -> bool:
    """A heartbeat `stale_after()` old or older is stale. A missing heartbeat is stale once the dashboard
    has run for `stale_after()`."""
    return now - (dashboard_started if heartbeat is None else heartbeat) >= stale_after()


def stale_after() -> timedelta:
    """The longest wait between two scheduled passes, plus the launch budget of a pass, plus the longest
    `[setup]` of a project whose runner is on, which a launch that starts at the end of the budget runs
    in full, plus `PASS_TAIL` for the rest of the pass."""
    return PASS_INTERVAL + PASS_LAUNCH_BUDGET + _longest_setup() + PASS_TAIL


def _longest_setup() -> timedelta:
    """The longest sum of the `[setup]` step timeouts of a registered project whose runner is on. A
    project whose `yesmerge.toml` cannot be read counts for nothing, because its pass fails before any
    launch."""
    setups = [timedelta()]
    with open_database() as connection:
        for project in list_projects(connection):
            try:
                if settings_of(connection, project).runner_enabled:
                    steps = load_project_config(project.primary_checkout).setup.steps
                    setups.append(sum((step.timeout for step in steps), timedelta()))
            except YesMergeError, OSError:
                continue
    return max(setups)


def read_heartbeat() -> datetime | None:
    """The time of the heartbeat's first line, or None when no scheduled pass wrote the heartbeat yet."""
    path = _heartbeat_path()
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8").partition("\n")[0].strip()
    try:
        heartbeat = datetime.fromisoformat(text)
    except ValueError as error:
        raise YesMergeError(f"{path} holds `{text}`, which is no time: {error}") from error
    if heartbeat.tzinfo is None:
        raise YesMergeError(f"{path} holds `{text}`, which carries no time zone")
    return heartbeat


def _read_state() -> WatchdogState | None:
    """The kept state, or None when no heartbeat time is stale."""
    path = _state_path()
    if not path.exists():
        return None
    try:
        return WatchdogState.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as error:
        raise YesMergeError(f"{path} is no watchdog state: {error}") from error


def _write_state(state: WatchdogState) -> WatchdogState:
    _state_path().write_text(state.model_dump_json(), encoding="utf-8")
    return state


def _heartbeat_path() -> Path:
    return database_path().parent / HEARTBEAT_FILE_NAME


def _state_path() -> Path:
    return database_path().parent / STATE_FILE_NAME
