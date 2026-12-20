"""`yesmerge hook stop`, the Stop hook. It judges the turn-end line and the links of the last
message, refuses the end with exit 2 once per turn, and logs the turn end. A turn that waits for
the human's yes or decision sends the stop notice, once per stop. A `GATE: waiting` turn whose Bash
call waits on its standard input is refused, and its log line names each such process. A
`GATE: approval #<pr>` turn whose PR already holds the human's yes at the session's commit is
refused, so that the session delivers the PR. A `GATE: done` turn whose branch has an undelivered
PR with such a yes is refused for the same reason. That refusal comes once per turn too, also after
a refusal for another reason earlier in the turn, which the stop log shows. A turn that ends at
`GATE: done` ends the session's open lease, unless the hook refuses the end. The run of the
plugin's hook exits 0 at once while the session's user settings file holds the `Stop` entry, as
`yesmerge.domain.session_hooks` says.

Only the verdict decides the exit status. A later step that fails goes to the hook log."""

import os
import sys
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, NamedTuple

from pydantic import BaseModel, JsonValue, ValidationError

from yesmerge.config import load_machine_config
from yesmerge.domain import turn_end
from yesmerge.domain.approvals import standing_yes
from yesmerge.domain.leases import GATE_DONE
from yesmerge.domain.message_links import DeadLink, dead_links
from yesmerge.domain.session_hooks import user_entry_runs
from yesmerge.domain.stop_notices import approval_notice, decision_notice, session_link, session_name
from yesmerge.domain.wedge import BASH_CALL_MARKER, runs_a_job
from yesmerge.hooks.session_end import end_open_lease, logged_failure
from yesmerge.models import ProcessRow, Project, validation_problems
from yesmerge.models.notice_clocks import pr_item_key, session_decision_key, stop_item_key
from yesmerge.models.notices import Notice, NoticeClass, NoticeLink
from yesmerge.models.work import WorkItem
from yesmerge.notices import send_notice
from yesmerge.origins import claude, git, processes, transcripts
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.store.approvals import approvals_of
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.deliveries import deliveries_of_project
from yesmerge.store.logs import LoggedLine, append_log_line, parsed_between
from yesmerge.store.projects import project_at_checkout
from yesmerge.store.work import (
    find_open_work_item,
    find_work_item_of_pr,
    has_held_a_lease,
    newest_lease_of_session,
    newest_work_item_of_session,
)

_HOOK = "stop"
#: The log of every turn end, `stop-<year>-<month>.jsonl`.
STOP_LOG = "stop"
#: Overrides the machine config's `stop_hook_mode` for one launch.
MODE_VARIABLE = "YESMERGE_STOP_HOOK_MODE"
#: The hook entry gives the hook 12 seconds. A turn that sends the notice reads git twice, waits for
#: the banner at most `desktop.BANNER_TIMEOUT_SECONDS` and posts the Slack line: 1 + 1 + 2 + 5, which
#: leaves 3 seconds for the start of the process and the database reads. A PR whose newest approval
#: row is a yes costs a third git read, which leaves 2 seconds.
_READ_TIMEOUT_SECONDS = 1.0
#: How long `claude agents --json` gets at a waiting turn. The CLI answers in 0.1 seconds at rest and
#: took over a second under load. A waiting turn sends no notice. It reads git twice, the session list
#: and the process table, whose `ps` and `lsof` get 1 second each: 1 + 1 + 5 + 2. It then runs the
#: stdin check, 1 + 1, before the verdict, which leaves 1 second of the 12.
_SESSION_LIST_TIMEOUT_SECONDS = 5.0
#: How long the `sample` runs of the stdin check get. A run took 0.1 to 0.5 seconds on a loaded
#: machine, and the runs run at the same time.
_SAMPLE_TIMEOUT_SECONDS = 1.0
#: The top frame of a process that waits in a read, as `sample` names the system call.
_READ_FRAME = "read"
#: How far back the hook reads the stop log for the earlier ends of a turn that went on after a
#: refusal. Such a turn goes on for minutes, and a day reads at most two files of the log.
_TURN_LOOKBACK = timedelta(days=1)
#: How long the Slack line of the stop notice gets.
_NOTICE_TIMEOUT_SECONDS = 5.0
_REFUSALS = {
    turn_end.BARE_STOP_REASON: "The turn declares {turn_end_line} and writes nothing else, so the human would decide with "
    "nothing to read. Write the brief above the turn-end line in this same turn, then end the turn with the "
    "turn-end line.",
    turn_end.STALLED_WAIT_REASON: "The turn declares {turn_end_line}, but no job runs under this session's process, "
    "and the session holds no background task and no cron. The check cannot see a detached job, such as a "
    "`claude --bg` worker or a scheduled wake-up. If you wait on such a job, keep working. To wait for a run of "
    "GitHub Actions, run `gh run watch <run> --exit-status` as a long job of the cycle standard. If you are stopping, "
    "end the turn with the turn-end line that fits.",
    turn_end.NO_TURN_END_LINE_REASON: 'The turn ends with no turn-end line. "Continuing…" and a status report are no '
    "turn-end line. Keep working, or end the turn with the turn-end line that says why you stop.",
    turn_end.STDIN_READER_REASON: "The turn declares {turn_end_line}, but each process below runs in a Bash call of this "
    "session and waits in a read of its standard input. Claude Code sends nothing on that input, so the call never "
    "ends. Read each process with `ps -o command= -p <pid>`, and end it with `kill <pid>`. Then run the command again "
    "with its input from a file or a heredoc, such as `cat > body.md <<'EOF'`, and end the turn with the turn-end "
    "line that fits.",
    turn_end.YES_ARRIVED_REASON: "The turn declares {turn_end_line}, but the human's yes on the PR is already "
    "recorded at the commit of this session's folder, and no session delivered the PR. Run `yesmerge gate check` "
    "on the PR, and deliver it as stage G of the cycle standard says. When the yes does not cover the PR, or "
    "`yesmerge deliver` leaves the delivery to another session, end the turn again with the same turn-end line.",
    turn_end.DEAD_LINK_REASON: "The last message holds links that lead nowhere in the Claude app, which opens a link "
    "to a file from the primary checkout. Write each link below again, then end the turn again with the same "
    "turn-end line.",
}
_DECLARATION_WIDTH = max(len(declaration) for declaration, _ in turn_end.TURN_END_TABLE)
_TURN_END_FORMS_TEXT = "\n".join(
    f"  {declaration:<{_DECLARATION_WIDTH}}   {meaning}" for declaration, meaning in turn_end.TURN_END_TABLE
)


class _StopInput(BaseModel):
    """The fields of the Stop hook input that this hook reads. Pydantic ignores the others."""

    session_id: str
    #: The text of the model's final response of the turn.
    last_assistant_message: str
    cwd: Path
    #: The session's transcript, whose `custom-title` record gives the session's title.
    transcript_path: Path | None = None
    stop_hook_active: bool | None = None
    #: The session's background tasks and crons. The stop log records their counts, and a non-empty
    #: list is a live job to the stalled-wait check. Claude Code documents neither field, so the stop
    #: log counts only a list, and the check counts a present value of another shape as a live job.
    background_tasks: JsonValue = None
    session_crons: JsonValue = None


class _Site(NamedTuple):
    """The registered project of the session's folder, and its `yesmerge.toml`."""

    project: Project
    config: ProjectConfig


class _SessionProcesses(NamedTuple):
    """The process of the session and the process table, read at a `GATE: waiting` turn."""

    pid: int
    table: list[ProcessRow]


class _TurnEnd(BaseModel):
    """One line of the stop log. `fail-open` allows the stop of a hook input without a message."""

    session_id: str | None = None
    cwd: Path | None = None
    branch: str | None = None
    turn_end_line: str | None = None
    verdict: turn_end.Verdict | Literal["fail-open"]
    mode: turn_end.StopMode
    reason: str
    stop_hook_active: bool | None = None
    #: How many items the hook input's `background_tasks` and `session_crons` hold. None when the
    #: input's field is no list.
    background_tasks: int | None = None
    session_crons: int | None = None
    #: Each process of a Bash call of the session that waits on its standard input, as
    #: `_stdin_readers` names it. None when the check did not run, such as at a turn other than
    #: `GATE: waiting`.
    stdin_readers: list[str] | None = None


class _LoggedTurnEnd(LoggedLine):
    """A line of the stop log as the check for an earlier refusal by an arrived yes reads it."""

    session_id: str | None = None
    verdict: str
    reason: str
    stop_hook_active: bool | None = None


def stop(*, plugin: bool) -> int:
    """Judge the end of the turn on standard input, record it, and return the exit status. Exit 2
    refuses the end, and Claude Code hands the text on standard error to the model. A session whose
    folder is in no repository, or is removed, as the worktree of a delivered branch is, has no
    project, no branch and no primary checkout, so the hook reads neither and checks no link. A
    folder of an unregistered repository has no project, and the hook reads only its branch and its
    links. A read of the folder's primary checkout that fails logs one line, and the hook then reads
    neither the project nor the branch, whose git call would fail for the same cause, and checks no
    link. The run of the plugin's hook, `plugin`, exits 0 at once while the user settings file runs
    the hook. A turn end that one hook judged twice would be refused twice. The hook judges
    no session that `_works_with_yesmerge` leaves out, and logs about such a session only a failed read."""
    hook_input = sys.stdin.buffer.read()
    stepped_aside = False
    with logged_failure(_HOOK):
        stepped_aside = plugin and user_entry_runs("Stop")
    if stepped_aside:
        return 0
    mode: turn_end.StopMode = "off"
    with logged_failure(_HOOK):
        mode = stop_hook_mode()
    try:
        turn = _StopInput.model_validate_json(hook_input)
    except ValidationError as error:
        if mode != "off":
            _log_turn_end(_TurnEnd(verdict="fail-open", mode=mode, reason=validation_problems(error)))
        return 0
    if mode == "off":
        _end_lease_on_gate_done(turn)
        return 0
    site = branch = None
    checkout: Path | None = None
    if turn.cwd.is_dir() and git.nearest_top_folder(turn.cwd) is not None:
        with logged_failure(_HOOK):
            checkout = git.primary_checkout(turn.cwd, _READ_TIMEOUT_SECONDS)
    if not _works_with_yesmerge(turn.session_id, checkout):
        return 0
    if checkout is not None:
        with logged_failure(_HOOK):
            site = _site(checkout)
        with logged_failure(_HOOK):
            branch = _branch(turn, site)
    refused_once = turn.stop_hook_active is True
    found = _dead_links(turn.last_assistant_message, checkout)
    session = _waiting_session(turn)
    stdin_readers = _stdin_readers(session)
    yes_arrived = _yes_at_the_head(turn, site, branch)
    verdict = turn_end.stop_verdict(
        turn.last_assistant_message,
        mode,
        stalled_wait=_stalled_wait(turn, site, session),
        stdin_reader=bool(stdin_readers),
        dead_link=bool(found),
        yes_arrived=yes_arrived,
        refused_once=refused_once,
        refused_for_the_yes=refused_once and yes_arrived and _refused_for_the_yes(turn.session_id),
    )
    _record(turn, verdict, mode, site, branch, stdin_readers)
    if verdict.verdict != "block":
        _end_lease_on_gate_done(turn)
        return 0
    print(_refusal_text(verdict, found, stdin_readers or []), file=sys.stderr)
    return 2


def _works_with_yesmerge(session_id: str, checkout: Path | None) -> bool:
    """Whether the session's primary checkout `checkout` is a registered project, or the session holds or
    held a lease. The `Stop` entry of the user settings file runs the hook in every session of the
    machine. A session that is neither, such as a chat about another repository, knows no turn-end line.
    False when the read fails, which goes to the hook log."""
    with logged_failure(_HOOK), open_database() as connection:
        registered = checkout is not None and project_at_checkout(connection, checkout) is not None
        return registered or has_held_a_lease(connection, session_id)
    return False


def _refusal_text(verdict: turn_end.StopVerdict, found: tuple[DeadLink, ...], stdin_readers: list[str]) -> str:
    """The refusal that the model reads: the reason, then each dead link of the message for a refusal
    by a dead link, each process that reads its standard input for a refusal by a stdin reader, else
    the forms of a turn-end line."""
    refusal = _REFUSALS[verdict.reason].format(turn_end_line=verdict.turn_end_line)
    if verdict.reason == turn_end.DEAD_LINK_REASON:
        detail = "\n".join(f"  line {dead.text()}" for dead in found)
    elif verdict.reason == turn_end.STDIN_READER_REASON:
        detail = "\n".join(f"  {reader}" for reader in stdin_readers)
    else:
        detail = _TURN_END_FORMS_TEXT
    return f"The Stop hook refused the end of this turn. {refusal}\n\n{detail}"


def _dead_links(message: str, checkout: Path | None) -> tuple[DeadLink, ...]:
    """Each link of `message` that leads nowhere in the Claude app, which resolves a link to a file
    against the primary checkout `checkout`. No link for a session whose folder is in no repository,
    and no link when the check fails, which goes to the hook log."""
    if checkout is not None:
        with logged_failure(_HOOK):
            return dead_links(message, checkout)
    return ()


def _end_lease_on_gate_done(turn: _StopInput) -> None:
    """End the session's open lease with `gate-done` when the last line is `GATE: done`. A failure goes
    to the hook log. A refused `GATE: done` keeps the lease, because the session goes on with its
    branch, such as to deliver its approved PR."""
    with logged_failure(_HOOK):
        if turn_end.turn_end_line(turn.last_assistant_message) == turn_end.DONE_TURN_END_LINE:
            end_open_lease(turn.session_id, GATE_DONE)


def stop_hook_mode() -> turn_end.StopMode:
    """`YESMERGE_STOP_HOOK_MODE`, else the machine config's `stop_hook_mode`. An unknown value
    means off."""
    match os.environ.get(MODE_VARIABLE) or load_machine_config().stop_hook_mode:
        case "advisory" | "blocking" as mode:
            return mode
        case _:
            return "off"


def _site(checkout: Path) -> _Site | None:
    """The project registered at the primary checkout `checkout`, with its `yesmerge.toml`. An
    unregistered checkout, such as the scratch clone of a stage-D check, has no site, whether or not
    it holds a `yesmerge.toml`."""
    with open_database() as connection:
        project = project_at_checkout(connection, checkout)
    return None if project is None else _Site(project, load_project_config(checkout))


def _yes_at_the_head(turn: _StopInput, site: _Site | None, branch: str | None) -> bool:
    """Whether the turn ends while the PR of the turn already holds the human's yes: the newest
    approval row of the PR's work item is a yes at the commit of the session's folder. The PR of a
    `GATE: approval #<pr>` turn is the PR of the line. Such a yes arrived after the session last read
    the PR, such as while the session wrote its approval request. The PR of a `GATE: done` turn is the
    PR of the open work item of the session's branch `branch`. Such a session gives up an approved PR
    that no session delivered, such as a worker that leaves the delivery to the session of the yes.
    False for another turn, without a site, and when a read fails, which goes to the hook log."""
    line = turn_end.turn_end_line(turn.last_assistant_message)
    if line is None or site is None or not turn_end.leaves_a_yes_undelivered(line):
        return False
    with logged_failure(_HOOK):
        with open_database() as connection:
            pr = turn_end.approval_pr(line)
            item = (
                _undelivered_item_of_branch(connection, site.project.id, branch)
                if pr is None
                else find_work_item_of_pr(connection, site.project.id, pr)
            )
            yes = None if item is None else standing_yes(approvals_of(connection, item.id))
        return yes is not None and yes.head_sha == git.head_commit(turn.cwd, _READ_TIMEOUT_SECONDS)
    return False


def _undelivered_item_of_branch(connection: Connection, project_id: int, branch: str | None) -> WorkItem | None:
    """The open work item of `branch` while it has a PR and no open or merged delivery. None when no
    such work item exists. A work item with such a delivery is left to that delivery, such as one
    that waits for its production check. A delivery that closed before its merge counts as none."""
    item = None if branch is None else find_open_work_item(connection, project_id, branch)
    if item is None or item.pr_number is None:
        return None
    delivered = any(
        delivery.work_item_id == item.id and (delivery.closed_at is None or delivery.merged_at is not None)
        for delivery in deliveries_of_project(connection, project_id)
    )
    return None if delivered else item


def _refused_for_the_yes(session_id: str) -> bool:
    """Whether an earlier end of the session's current turn got the refusal by an arrived yes. The
    earlier ends are the session's newest lines of the stop log, back to the line of the turn's first
    end, whose `stop_hook_active` is not true. True when the read fails, which goes to the hook log,
    so that a failed read cannot refuse the turn again and again."""
    now = datetime.now(UTC)
    with logged_failure(_HOOK):
        lines, _unparsed = parsed_between(STOP_LOG, _LoggedTurnEnd, now - _TURN_LOOKBACK, now)
        for line in reversed([line for line in lines if line.session_id == session_id]):
            if line.verdict == "block" and line.reason == turn_end.YES_ARRIVED_REASON:
                return True
            if line.stop_hook_active is not True:
                return False
        return False
    return True


def _waiting_session(turn: _StopInput) -> _SessionProcesses | None:
    """The session's process and the process table at a `GATE: waiting` turn. None for another
    turn, and when the session list gives the session no process or a read fails, which goes to the
    hook log, so that the checks of a waiting turn cannot see."""
    line = turn_end.turn_end_line(turn.last_assistant_message)
    if line is None or not line.startswith(turn_end.WAITING_PREFIX):
        return None
    with logged_failure(_HOOK):
        sessions = claude.session_list(_SESSION_LIST_TIMEOUT_SECONDS)
        pids = (session.pid for session in sessions if session.session_id == turn.session_id and session.pid)
        if (pid := next(pids, None)) is not None:
            return _SessionProcesses(pid, processes.process_table(_READ_TIMEOUT_SECONDS))
    return None


def _stalled_wait(turn: _StopInput, site: _Site | None, session: _SessionProcesses | None) -> bool:
    """Whether a `GATE: waiting` turn has no job under the session's process, by the wedge rule's
    job with the project's `[runner] job_command_markers`. False without the session's process, as
    `_waiting_session` says, and for a turn whose hook input lists a background task or a session
    cron, such as a running subagent."""
    if session is None or _holds_a_job(turn.background_tasks) or _holds_a_job(turn.session_crons):
        return False
    markers = [] if site is None else site.config.runner.job_command_markers
    return not runs_a_job(session.pid, turn.cwd, session.table, markers)


def _stdin_readers(session: _SessionProcesses | None) -> list[str] | None:
    """Each process of a Bash call of the session that waits on its standard input, by its pid and
    its program, such as `4243 cat`. Such a process waits in a read of a socket from which Claude
    Code sends nothing, so its call never ends. The verdict refuses a turn whose list is not empty,
    and the stop log records the list. None without the session's process, as `_waiting_session`
    says, and when a read fails, which goes to the hook log. A read that timed out logs at WARNING, because the next waiting turn runs the check again."""
    if session is None:
        return None
    with logged_failure(_HOOK, timeout_level="WARNING"):
        on_a_socket = processes.socket_inputs(_READ_TIMEOUT_SECONDS)
        leaves = [leaf for leaf in _bash_call_leaves(session) if leaf.pid in on_a_socket]
        tops = processes.stack_tops([leaf.pid for leaf in leaves], _SAMPLE_TIMEOUT_SECONDS)
        return [f"{leaf.pid} {_program(leaf.command)}" for leaf in leaves if tops.get(leaf.pid) == _READ_FRAME]
    return None


def _bash_call_leaves(session: _SessionProcesses) -> list[ProcessRow]:
    """Each process under the session's process that runs inside a call of the Bash tool and has no
    child, such as the `cat` of `cat > body.md`. A shell waits for its child, so only a leaf can wait
    on its own input."""
    rows = {row.pid: row for row in session.table}
    shells = [pid for pid in processes.tree(session.pid, session.table) if BASH_CALL_MARKER in rows[pid].command]
    inside = set[int]().union(*(processes.tree(shell, session.table) for shell in shells))
    parents = {row.parent_pid for row in session.table}
    return [rows[pid] for pid in sorted(inside - parents)]


def _program(command: str) -> str:
    """The file name of the program of a command line, without its arguments, which can hold a
    secret."""
    return Path(command.split(maxsplit=1)[0]).name


def _record(  # noqa: PLR0913 -- one model of the six would serve only this one call
    turn: _StopInput,
    verdict: turn_end.StopVerdict,
    mode: turn_end.StopMode,
    site: _Site | None,
    branch: str | None,
    stdin_readers: list[str] | None,
) -> None:
    """Log the turn end. With a site, also send the stop notice. A step that fails leaves the others
    to run."""
    fields = turn.model_dump(exclude={"last_assistant_message", "background_tasks", "session_crons"})
    counts = {"background_tasks": _count(turn.background_tasks), "session_crons": _count(turn.session_crons)}
    found = {"branch": branch, "mode": mode, "stdin_readers": stdin_readers}
    entry = _TurnEnd.model_validate(fields | verdict.model_dump() | counts | found)
    _log_turn_end(entry)
    line = verdict.turn_end_line
    if site is None or verdict.verdict == "block" or not turn_end.asks_for_a_brief(line):
        return
    with logged_failure(_HOOK):
        _send_stop_notice(site.project, turn, line)


def _count(items: JsonValue) -> int | None:
    """The number of items of a list, or None for a field that the hook input leaves out or gives
    another shape."""
    return len(items) if isinstance(items, list) else None


def _holds_a_job(items: JsonValue) -> bool:
    """Whether a field of the hook input holds a live job to the stalled-wait check: a non-empty
    list, or a present value of another shape, so that a change of the undocumented field fails
    open."""
    return items not in (None, [])


def _branch(turn: _StopInput, site: _Site | None) -> str | None:
    """The branch of the session's newest lease on the project, open or ended, else the branch of
    the session's folder."""
    if site is not None:
        with open_database() as connection:
            lease = newest_lease_of_session(connection, site.project.id, turn.session_id)
        if lease is not None:
            return lease.branch
    return git.current_branch(turn.cwd, _READ_TIMEOUT_SECONDS)


def _log_turn_end(entry: _TurnEnd) -> None:
    """Append the turn end to the stop log."""
    with logged_failure(_HOOK):
        append_log_line(STOP_LOG, datetime.now(UTC), "INFO", entry)


def _send_stop_notice(project: Project, turn: _StopInput, line: str) -> None:
    """Send the notice of a turn that waits for the human's yes or decision, once per stop. The
    notice names the repository, the PR or the issue, and the session by the title of its transcript.
    The notice links the PR or the issue, and the session when the Claude app can open the session.
    The key names the stop by the PR or by the session's decision key, and by the turn's last message.
    A failed read of the title goes to the hook log, and the notice then names the session by its id.
    What `send_notice` prints goes to standard error, because Claude Code reads a hook's standard
    output."""
    title = None
    if turn.transcript_path is not None:
        with logged_failure(_HOOK):
            title = transcripts.session_title(turn.transcript_path)
    session = session_name(turn.session_id, title)
    opens_the_session = _session_link(turn.session_id)
    with open_database() as connection:
        if (pr := turn_end.approval_pr(line)) is not None:
            waits_for, stop_notice = pr_item_key(pr), approval_notice(project.repo, pr, session)
        else:
            work_item = newest_work_item_of_session(connection, project.id, turn.session_id)
            waits_for = session_decision_key(turn.session_id, work_item)
            stop_notice = decision_notice(project.repo, work_item, session)
        key = stop_item_key(waits_for, turn.last_assistant_message)
        notice = Notice(
            item_key=key,
            text=stop_notice.text,
            notice_class=NoticeClass.NEEDS_YOU,
            link=stop_notice.link,
            session_link=opens_the_session,
        )
        with redirect_stdout(sys.stderr):
            send_notice(connection, project, notice, _NOTICE_TIMEOUT_SECONDS)


def _session_link(session_id: str) -> NoticeLink | None:
    """The link that opens the session in the Claude app, for a session that Remote Control reaches,
    such as a session of the Claude app. None for another session, such as a worker, and when the read
    fails, which goes to the hook log, so that the notice still goes out."""
    with logged_failure(_HOOK):
        if (remote_control_id := claude.remote_control_id(session_id)) is not None:
            return session_link(remote_control_id)
    return None
