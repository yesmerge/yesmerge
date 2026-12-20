"""The wedge verdict: whether a background session cannot make progress on its own."""

import os
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path

from yesmerge.domain.turn_end import WAITING_PREFIX
from yesmerge.models import ClaudeSession, ProcessRow
from yesmerge.models.board import WorkerActivity

#: A background session with no job running is wedged once its job timeline has been silent this
#: long. The longest silent gap of a working session over every timeline on the machine on
#: 2026-09-23 was 55.7 minutes, and a false wedge stops a working session. A holder whose last turn
#: ended at `GATE: waiting` this long ago, with no turn since, gets the notice of the supervisor's row
#: "long wait".
STALL = timedelta(minutes=90)
#: The part of the command line of the shell of each call of the Bash tool, a call in the background
#: too.
BASH_CALL_MARKER = "shell-snapshots"
#: Parts of a command line that mean the command only launches another command.
LAUNCHER_MARKERS = ("uv run", BASH_CALL_MARKER)
#: Parts of a command line that mean a session waits on a job it started. The MCP servers under
#: every session do not count.
JOB_COMMAND_MARKERS = ("codex exec", "claude -p", "pytest", "pre-commit", *LAUNCHER_MARKERS)
#: The start of a setting of a git hook in the command line of a git call, such as
#: `-c hook.pre-commit.enabled=false`. The Claude app runs `git fsmonitor--daemon` with this setting under
#: each of its sessions for hours, and the name of the hook in the setting starts no job.
_GIT_HOOK_SETTING = "hook.pre-commit."
#: The session list's words for a process between turns and a finished background session.
_IDLE = "idle"
_DONE = "done"


def wedge_verdict(  # noqa: PLR0913
    session: ClaudeSession,
    last_progress_at: datetime | None,
    processes: Sequence[ProcessRow],
    now: datetime,
    *,
    project_markers: Sequence[str],
) -> str | None:
    """Why a background session in the middle of a turn cannot make progress, or None when it
    can, when it is between turns, or when it is not a background session. `last_progress_at` is
    the last line of its job timeline, and a missing timeline is no evidence of silence. A worker
    starts in `dontAsk`, which denies a permission prompt, so a session that waits on a prompt
    meets the same rule. A running job counts as progress, and `project_markers` are the markers
    of the session's project."""
    if session.kind != "background" or session.pid is None or not in_turn(session):
        return None
    if all(row.pid != session.pid for row in processes) or last_progress_at is None:
        return None
    silence = now - last_progress_at
    if silence < STALL or runs_a_job(session.pid, session.cwd, processes, project_markers):
        return None
    return f"no progress for {silence // timedelta(minutes=1)} minutes"


def in_turn(session: ClaudeSession) -> bool:
    """Whether the session is in a turn. The status decides when the CLI prints one, because a
    finished session can still read `blocked`. Without a status, the state decides: a session is
    in a turn until its state reads `done`."""
    return session.status != _IDLE if session.status is not None else session.state != _DONE


def at_rest(session: ClaudeSession, processes: Sequence[ProcessRow], project_markers: Sequence[str]) -> bool:
    """Whether a live session is outside a turn and runs no job. The runner, the guard and
    `yesmerge takeover` read a holder by this one rule."""
    return (
        session.pid is not None
        and not in_turn(session)
        and not runs_a_job(session.pid, session.cwd, processes, project_markers)
    )


def worker_activity(
    session: ClaudeSession | None, processes: Sequence[ProcessRow], project_markers: Sequence[str]
) -> WorkerActivity | None:
    """What the live process of a background session does, or None for a session that the session
    list lacks, an interactive session, and a background session whose process has exited. The Claude
    desktop app cannot resume a session while this process lives. A process lives when `processes`
    lists its pid, the rule of `runs_as_a_worker`, so that this rule reads only its arguments and
    sends no signal."""
    if session is None or session.kind != "background" or all(row.pid != session.pid for row in processes):
        return None
    return "resting" if at_rest(session, processes, project_markers) else "working"


def activity_at_open(  # noqa: PLR0913 -- the arguments of `worker_activity` and the turn-end line; one model would serve only the two callers
    session: ClaudeSession | None,
    processes: Sequence[ProcessRow],
    project_markers: Sequence[str],
    turn_end_line: str | None,
) -> WorkerActivity | None:
    """What a stop of the worker interrupts when the human opens the worker's session. `turn_end_line` is
    the turn-end line of the session's last response, or None.

    The rule is the rule of `worker_activity`, with one exception. A session rests when `turn_end_line`
    is a turn-end line other than `GATE: waiting`, a server runs under the session, and no job does.
    The CLI reads such a session as busy because of the server, such as the stage-D server that stage F
    keeps for the human. A busy session without a server may run a background subagent, which adds no
    process, so it stays working. The runner keeps `worker_activity`, because the takeover still
    refuses such a holder."""
    activity = worker_activity(session, processes, project_markers)
    if activity != "working" or session is None or session.pid is None:
        return activity
    if turn_end_line is None or turn_end_line.startswith(WAITING_PREFIX):
        return activity
    if runs_a_job(session.pid, session.cwd, processes, project_markers):
        return activity
    return "resting" if any(row.listens for row in _descendants(session.pid, processes)) else activity


def runs_a_job(pid: int, folder: Path, processes: Sequence[ProcessRow], project_markers: Sequence[str]) -> bool:  # noqa: PLR0913
    """Whether a job command runs under the process `pid` or names a path inside `folder`, such as
    a test run of the folder's `.venv` interpreter. The path counts with the separator of this
    platform, such as the backslash of Windows, and with slashes, as Git Bash writes a path. A job
    command holds one of the markers. A project's markers count beside the tool's own. A server is
    no job, even when its command holds a marker, such as `uv run` of a server."""
    markers = (*JOB_COMMAND_MARKERS, *project_markers)
    serving = _serving_pids(processes, markers)
    jobs = [row for row in processes if row.pid not in serving and _holds_a_marker(row.command, markers)]
    insides = {f"{folder}{os.sep}", f"{folder.as_posix()}/"}
    if any(inside in row.command for row in jobs for inside in insides):
        return True
    job_pids = {row.pid for row in jobs}
    return any(row.pid in job_pids for row in _descendants(pid, processes))


def _holds_a_marker(command: str, markers: Sequence[str]) -> bool:
    """Whether a command line holds one of the markers outside a setting of a git hook."""
    command = command.replace(_GIT_HOOK_SETTING, "")
    return any(marker in command for marker in markers)


def _descendants(pid: int, processes: Sequence[ProcessRow]) -> list[ProcessRow]:
    """The processes under the process `pid`, at any depth."""
    children: defaultdict[int, list[ProcessRow]] = defaultdict(list)
    for row in processes:
        children[row.parent_pid].append(row)
    found: list[ProcessRow] = []
    unvisited = list(children[pid])
    while unvisited:
        row = unvisited.pop()
        found.append(row)
        unvisited.extend(children[row.pid])
    return found


def _serving_pids(processes: Sequence[ProcessRow], markers: Sequence[str]) -> set[int]:
    """The processes that listen on a TCP port, and above each one the processes that only
    launched it, by the launcher markers. A process whose command holds one of the other markers,
    such as a test run that opens a socket, is no server. While processes exit, `ps` can list a
    parent that is its own descendant, so each pid counts once."""
    rows = {row.pid: row for row in processes}
    task_markers = [marker for marker in markers if marker not in LAUNCHER_MARKERS]
    serving: set[int] = set()
    unvisited = [row for row in processes if row.listens]
    while unvisited:
        row = unvisited.pop()
        if row.pid in serving or any(marker in row.command for marker in task_markers):
            continue
        serving.add(row.pid)
        parent = rows.get(row.parent_pid)
        if parent is not None and any(marker in parent.command for marker in LAUNCHER_MARKERS):
            unvisited.append(parent)
    return serving
