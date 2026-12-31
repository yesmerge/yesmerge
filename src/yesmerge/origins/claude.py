"""The Claude CLI origin: the session list from `claude agents --json`, the command line of a
headless `claude -p` session and the lines that it prints, the start of a background session with `claude --bg` and a settings
file that carries the worker's variables, `claude stop`,
the stop of the CLI's background host, and when a background session last made progress, from its
job timeline, because no command prints that time. The Remote Control id of a running session comes
from its session file. The rows of the plugin `yesmerge@yesmerge` come from `claude plugin list
--json`, the plugin's install from `claude plugin marketplace add` and `claude plugin install`, and
its removal from `claude plugin marketplace remove`."""

import json
import re
import tempfile
import time
from collections import deque
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter, ValidationError

from yesmerge.models import (
    HEADLESS_PERMISSION_MODE,
    ClaudeSession,
    FrozenModel,
    YesMergeError,
    validation_problems,
)
from yesmerge.names import MARKETPLACE, PLUGIN_ID, TOOL_NAME
from yesmerge.origins import processes, transcripts
from yesmerge.origins.child_processes import shown_command
from yesmerge.origins.command import CommandTimedOutError, run, run_until, unreadable
from yesmerge.origins.jsonl import read_records

SESSION_LIST = ("claude", "agents", "--json")
#: Stops the CLI's background host, `claude daemon run`, also a host that the first `claude --bg`
#: started, and leaves the host's sessions running. The next host adopts them.
HOST_STOP = ("claude", "daemon", "stop", "--any", "--keep-workers")
#: The first line that `claude --bg` prints, such as `backgrounded · e579a083 · feature`.
_BACKGROUNDED = re.compile(r"^backgrounded \N{MIDDLE DOT} (?P<short_id>\S+) \N{MIDDLE DOT} ", re.MULTILINE)
#: `<short id>/timeline.jsonl` under this folder gains one line each time that background session
#: makes progress.
JOBS_ROOT = Path.home() / ".claude" / "jobs"

#: The shortest time limit of `claude --bg`, which starts a whole session. On 2026-10-31 one start took
#: more than the call timeout of 30 s while several workers ran.
_START_TIMEOUT_SECONDS = 120.0
#: How an error of `start_background` names the worker's prompt. The prompt holds the issue's title,
#: and the health monitor would read the error of each issue as a signature of its own.
_PROMPT_SHOWN = "<the worker's prompt>"

#: The line that starts the prompt of a session without tools. Without the line, 49 of 491 such sessions
#: from 2026-10-31 to 2026-11-06 wrote tool calls as text until they reached the output limit.
NO_TOOLS_LINE = (
    "You have no tools in this session. Answer from the text of this prompt alone, and write your whole "
    "answer as text, with no tool call.\n\n"
)
#: The variable of the environment that caps the output tokens of each response of a session. When a
#: response reaches the cap, Claude Code asks the session to resume, one turn each time, and prints only
#: the last response. At the fourth response that reaches the cap, Claude Code prints an error and exits 1.
MAX_OUTPUT_TOKENS_VARIABLE = "CLAUDE_CODE_MAX_OUTPUT_TOKENS"

#: The options with which `claude -p` prints each message of its session as one JSON line. Only this
#: output format prints the `rate_limit_event` line that `claude_limits` reads: on 2026-12-11, with Claude
#: Code 2.1.345, a turn of the text format and a turn of the JSON format printed none.
STREAM_OPTIONS = ("--output-format", "stream-json", "--verbose")
#: The type of the last line of such a session, which holds the text that the text format prints.
RESULT_TYPE = "result"

#: The answer with which `claude -p` exits 1 when it finds no connection to the API, such as `API Error:
#: Can't reach the API server — check your internet or DNS (ENOTFOUND)` of a run of the challenger on
#: 2026-12-06. A transcript of 2026-09-24 writes `Cannot reach the API server`
#: with no tail. The pattern spans the whole answer in each known form.
NO_API_CONNECTION = re.compile(
    r"API Error: (?:Can't|Cannot) reach the API server(?: — check your internet or DNS \([A-Z_]+\))?"
)

#: How long `stop_and_wait` sleeps between two reads of the session list.
_STOP_POLL_SECONDS = 0.2
#: Claude Code writes one file per running session in this folder, `<the process id>.json`. The file
#: of a session that Remote Control reaches, such as a session of the Claude app, names the session's
#: Remote Control id. Claude Code documents neither the folder nor the field, as the
#: dated report `2026-11-21-remote-control-link.md` in the maintainer's private repository found.
SESSIONS_ROOT = Path.home() / ".claude" / "sessions"

_SESSIONS = TypeAdapter(list[ClaudeSession])

#: The command of Claude Code that installs and lists its plugins and marketplaces.
_PLUGIN_COMMAND = ("claude", "plugin")
#: Lists each plugin of the plugin cache, with whether it loads in a session of the folder of the run.
PLUGIN_LIST = (*_PLUGIN_COMMAND, "list", "--json")
#: The time limit of a `claude plugin` command that may clone the marketplace's repository from GitHub.
_PLUGIN_INSTALL_TIMEOUT_SECONDS = 300.0


class PluginRow(FrozenModel):
    """One row of `claude plugin list --json`, with the fields that the plugin check reads. Pydantic
    ignores the others."""

    id: str
    #: Whether the plugin loads in a session of the folder of the run: the folder's settings enable it.
    enabled: bool
    #: The scope of the install, such as `project`, whose settings file enables the plugin.
    scope: str
    #: The project folder of an install of the scope `project` or `local`, and None for the scope `user`.
    project_path: Path | None = Field(default=None, validation_alias="projectPath")
    #: The folder of the installed version in the plugin cache, such as
    #: `~/.claude/plugins/cache/yesmerge/yesmerge/<version>`, which holds `hooks/hooks.json`.
    install_path: Path | None = Field(default=None, validation_alias="installPath")


class Marketplace(FrozenModel):
    """One row of `claude plugin marketplace list --json`. Pydantic ignores the other fields."""

    name: str
    #: The repository of a marketplace from GitHub, such as `yesmerge/yesmerge`.
    repo: str | None = None
    #: The address of a marketplace from another git host or from a folder.
    url: str | None = None
    #: The branch or the tag after `#` in the source of `claude plugin marketplace add`.
    ref: str | None = None

    def source(self) -> str:
        """The source as `claude plugin marketplace add` reads it, such as `yesmerge/yesmerge#v0.1220.1`."""
        address = self.repo or self.url or self.name
        return address if self.ref is None else f"{address}#{self.ref}"


_PLUGIN_ROWS = TypeAdapter(list[PluginRow])
_MARKETPLACES = TypeAdapter(list[Marketplace])
#: Lists each marketplace that Claude Code knows.
_MARKETPLACE_LIST = (*_PLUGIN_COMMAND, "marketplace", "list", "--json")


class _TimelineLine(FrozenModel):
    """One line of a job timeline: the time at which the background session made progress."""

    at: AwareDatetime


class _SessionFile(FrozenModel):
    """The fields of a file under `SESSIONS_ROOT` that the Remote Control read needs. Pydantic ignores
    the others."""

    session_id: str = Field(validation_alias="sessionId")
    #: The id of the session on claude.ai, such as `session_018giL1…`. A worker has none.
    bridge_session_id: str | None = Field(default=None, validation_alias="bridgeSessionId")


def remote_control_id(session_id: str) -> str | None:
    """The Remote Control id of the running session, from its file under `SESSIONS_ROOT`. None when
    no file names the session, or when its file names no Remote Control id, as the file of a worker
    does. The read parses only a file whose text holds `session_id`, so that a file of another session
    that Claude Code is writing at that moment cannot fail the read. A file that is gone by the read,
    because its session ended, holds no session."""
    for path in SESSIONS_ROOT.glob("*.json"):
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        if session_id not in text:
            continue
        try:
            session_file = _SessionFile.model_validate_json(text)
        except ValidationError as error:
            problems = validation_problems(error)
            raise YesMergeError(f"{path} is no session file that YesMerge can read: {problems}") from error
        if session_file.session_id == session_id:
            return session_file.bridge_session_id
    return None


def session_list(timeout: float) -> list[ClaudeSession]:
    """Every session the CLI lists: each interactive session that runs, and each background session
    that nobody stopped, also one whose process has exited."""
    return parse_session_list(run(SESSION_LIST, timeout))


def plugin_row(folder: Path, environment: Mapping[str, str] | None, timeout: float) -> PluginRow | None:
    """The row of `PLUGIN_ID` that `claude plugin list --json` prints in `folder`, run with
    `environment`, or None when the plugin is not in the plugin cache. A missing `claude`, a non-zero
    exit and output that is no JSON list of rows each raise `YesMergeError`."""
    return next(iter(plugin_rows(folder, environment, timeout)), None)


def plugin_rows(folder: Path, environment: Mapping[str, str] | None, timeout: float) -> list[PluginRow]:
    """Each row of `PLUGIN_ID` that `claude plugin list --json` prints in `folder`, run with
    `environment`: one row per scope and project that installed the plugin. A missing `claude`, a
    non-zero exit and output that is no JSON list of rows each raise `YesMergeError`."""
    printed = run(PLUGIN_LIST, timeout, environment=environment, folder=folder)
    try:
        rows = _PLUGIN_ROWS.validate_json(printed)
    except ValidationError as error:
        raise unreadable(PLUGIN_LIST, str(error)) from error
    return [row for row in rows if row.id == PLUGIN_ID]


def has_marketplace(timeout: float) -> bool:
    """Whether Claude Code knows the marketplace `MARKETPLACE`, as `marketplace` reads it."""
    return marketplace(timeout) is not None


def marketplace(timeout: float) -> Marketplace | None:
    """The row of the marketplace `MARKETPLACE`, or None when Claude Code does not know it. A missing
    `claude`, a non-zero exit and output that is no JSON list of marketplaces each raise
    `YesMergeError`."""
    printed = run(_MARKETPLACE_LIST, timeout)
    try:
        marketplaces = _MARKETPLACES.validate_json(printed)
    except ValidationError as error:
        raise unreadable(_MARKETPLACE_LIST, str(error)) from error
    return next((row for row in marketplaces if row.name == MARKETPLACE), None)


def remove_marketplace(folder: Path | None = None) -> None:
    """Remove the marketplace `MARKETPLACE`, which uninstalls its plugin from every scope. Claude Code
    drops the plugin's key only from the settings files of the folder in which the removal runs,
    `folder` or the current folder. The plugin cache keeps the plugin's folder. A non-zero exit raises
    `YesMergeError`."""
    run((*_PLUGIN_COMMAND, "marketplace", "remove", MARKETPLACE), _PLUGIN_INSTALL_TIMEOUT_SECONDS, folder=folder)


def add_marketplace(marketplace_source: str, folder: Path) -> None:
    """Add the marketplace from `marketplace_source`, such as `owner/repo#v0.1220.1` on GitHub, in
    `folder`. A second add of the same source changes nothing and exits 0. A non-zero exit raises
    `YesMergeError` with what the command printed on standard error."""
    run((*_PLUGIN_COMMAND, "marketplace", "add", marketplace_source), _PLUGIN_INSTALL_TIMEOUT_SECONDS, folder=folder)


def install_plugin_at(scope: str, folder: Path) -> None:
    """Install the plugin at `scope`, such as `project`, in `folder`. An install at the scope `project`
    writes the plugin's key into the folder's `.claude/settings.json`. A second install changes nothing
    and exits 0. A non-zero exit raises `YesMergeError` with what the command printed on standard
    error."""
    run((*_PLUGIN_COMMAND, "install", PLUGIN_ID, "--scope", scope), _PLUGIN_INSTALL_TIMEOUT_SECONDS, folder=folder)


def install_plugin(marketplace_source: str, folder: Path) -> None:
    """Add the marketplace from `marketplace_source`, such as `owner/repo#v0.1220.1` on GitHub, when
    Claude Code knows no marketplace `MARKETPLACE` yet. Then install the plugin at project scope in
    `folder`. A known marketplace keeps its source, such as the marketplace of `main` on the
    maintainer's machine."""
    if not has_marketplace(_PLUGIN_INSTALL_TIMEOUT_SECONDS):
        add_marketplace(marketplace_source, folder)
    install_plugin_at("project", folder)


def is_alive(session_id: str, timeout: float) -> bool:
    """Whether the session is in the session list and its process answers signal 0."""
    return session_id in running_session_ids(session_list(timeout))


def running_session_ids(sessions: Sequence[ClaudeSession]) -> set[str]:
    """The ids of the listed sessions whose process answers signal 0."""
    return {session.session_id for session in sessions if has_live_process(session)}


def has_live_process(session: ClaudeSession) -> bool:
    """Whether the process of a listed session answers signal 0."""
    return session.pid is not None and processes.runs(session.pid)


class BackgroundWorker(FrozenModel):
    """A background session to start: its name, its first prompt, the session it resumes, if any,
    its folder, the whole environment of the `claude --bg` call, its settings file, the variables
    that the session's settings carry under `env`, the file into which the start writes the settings
    with the variables, its model and its effort. The session reads `session_settings` after `claude --bg` returns, and
    again at each respawn by the host, so the file must last as long as the session."""

    name: str
    prompt: str
    resume: str | None
    folder: Path
    environment: dict[str, str]
    settings: Path
    variables: dict[str, str]
    session_settings: Path
    model: str
    effort: str


@contextmanager
def settings_with_variables(settings: Path, variables: Mapping[str, str]) -> Generator[Path]:
    """A new settings file of `write_settings_with_variables` in a temporary folder, removed on exit.
    Only a command that has read the file by its exit may use it, such as a `claude -p` run."""
    with tempfile.TemporaryDirectory(prefix=f"{TOOL_NAME}-settings-") as folder:
        path = Path(folder) / settings.name
        write_settings_with_variables(settings, variables, path)
        yield path


def write_settings_with_variables(settings: Path, variables: Mapping[str, str], path: Path) -> None:
    """Write to `path` the file `settings` with `variables` over the variables of its `env`. A
    session of a running background host takes the `env` of its settings, and no variable of the
    environment of its `claude --bg` call. The file has mode 0600, because a variable can
    be a secret, such as a sign-in token."""
    merged = json.loads(settings.read_text(encoding="utf-8"))
    merged["env"] = merged.get("env", {}) | dict(variables)
    path.unlink(missing_ok=True)
    path.touch(mode=0o600)
    path.write_text(json.dumps(merged), encoding="utf-8")


class HeadlessSession(FrozenModel):
    """A `claude -p` session to start: its session id, its model, its effort, None for the CLI's
    default, and its settings file. A session with a settings file runs in the headless permission
    mode and denies whatever the file does not allow. A session without one reads the project
    settings of its folder alone and has no tools, its prompt starts with `NO_TOOLS_LINE`, and its
    result line holds its `ToolLessResult`. A session with a `plugin_folder` loads the plugin of that
    folder, also in a folder for which Claude Code has no install of the plugin."""

    session_id: str
    model: str
    effort: str | None
    settings: Path | None
    plugin_folder: Path | None = None


class ToolLessResult(FrozenModel):
    """The result line of a session without tools: the text of its last response, and the count of its turns.
    The session has no tool call to take a turn, so each turn after the first is a resume after a
    response reached the output cap, such as the cap that `MAX_OUTPUT_TOKENS_VARIABLE` sets in the
    session's environment."""

    result: str
    num_turns: int


def headless_command(session: HeadlessSession, prompt: str) -> list[str]:
    """The command line that starts the session on `prompt`, with `STREAM_OPTIONS`. The prompt
    follows `--`, so that the CLI reads a prompt that starts with `-` as the prompt, and so that
    `--tools`, which reads every word after it as a tool's name, stops before the prompt. The prompt
    of a session without tools starts with `NO_TOOLS_LINE`."""
    effort = [] if session.effort is None else ["--effort", session.effort]
    plugin = [] if session.plugin_folder is None else ["--plugin-dir", str(session.plugin_folder)]
    if session.settings is None:
        access = ["--setting-sources", "project", "--tools", ""]
        prompt = NO_TOOLS_LINE + prompt
    else:
        access = ["--settings", str(session.settings), "--permission-mode", HEADLESS_PERMISSION_MODE]
    return [
        "claude",
        "-p",
        "--session-id",
        session.session_id,
        "--model",
        session.model,
        *effort,
        *STREAM_OPTIONS,
        *plugin,
        *access,
        "--",
        prompt,
    ]


#: The options of a first turn in the background. The turn gets no tools, because it runs without the
#: hooks, and so without the guard. The hooks at the start and the end of a session, and the start of the
#: MCP servers, took more than 10 s on 2026-12-20, in #132. The options hold for this process alone: the
#: process that goes on with the session has its tools, its hooks and its MCP servers.
_FIRST_TURN_OPTIONS = ("--tools", "", "--strict-mcp-config", "--settings", json.dumps({"disableAllHooks": True}))


class FirstTurn(FrozenModel):
    """The first turn of a new session that runs before the human opens the session: the session's id,
    its prompt, its folder and the environment of its process."""

    session_id: str
    prompt: str
    folder: Path
    environment: dict[str, str]


def run_first_turn(turn: FirstTurn, timeout: float) -> None:
    """Run the turn with `claude -p` until the transcript holds Claude's answer, and then end the process,
    because the Claude app opens no session whose process lives. A turn without an answer within `timeout`
    seconds raises `YesMergeError`, as `run_until` says."""
    run_until(
        ("claude", "-p", "--session-id", turn.session_id, *_FIRST_TURN_OPTIONS),
        lambda: transcripts.has_answer(turn.session_id),
        timeout,
        stdin=turn.prompt,
        folder=turn.folder,
        environment=turn.environment,
    )


class _StreamLine(BaseModel):
    """The field of a line of `STREAM_OPTIONS` that names its type."""

    type: str | None = None


class _ResultText(BaseModel):
    """The text of a result line. A result line of a session that failed can lack it."""

    result: str | None = None


def lines_of_type(printed: str, line_type: str) -> list[str]:
    """The lines of `printed` that are JSON objects of the type `line_type`, oldest first."""
    return [
        line for line in printed.splitlines() if (read := _stream_line(line)) is not None and read.type == line_type
    ]


def result_line(printed: str) -> str | None:
    """The newest result line of `printed`, or None, such as for a session that YesMerge killed."""
    lines = lines_of_type(printed, RESULT_TYPE)
    return lines[-1] if lines else None


def printed_text(printed: str) -> str:
    """What a session that printed `printed` with `STREAM_OPTIONS` prints in the text format: each
    line that is no JSON object, such as a line of standard error in the same log, then the text of
    the result line, each with a line end."""
    kept = [line for line in printed.splitlines() if _stream_line(line) is None]
    line = result_line(printed)
    text = None if line is None else _ResultText.model_validate_json(line).result
    return "".join(f"{kept_line}\n" for kept_line in (kept if text is None else [*kept, text]))


def _stream_line(line: str) -> _StreamLine | None:
    """The type field of `line`, or None for a line that is no JSON object."""
    try:
        return _StreamLine.model_validate_json(line)
    except ValidationError:
        return None


class StartOutcomeUnknownError(YesMergeError):
    """A `claude --bg` call after which the worker may run: the call timed out, or printed no short id."""


def start_background(worker: BackgroundWorker, timeout: float) -> str:
    """Start the background session in the headless permission mode, with the worker's settings and
    variables written into `worker.session_settings`, and return the short id that `claude --bg`
    prints. The call returns before the session reads the file, so the start leaves the file in place.
    The start may take `timeout` or `_START_TIMEOUT_SECONDS`, whichever is longer. An error
    shows the prompt as `_PROMPT_SHOWN`, and the settings as `worker.settings`, because the written
    file has a path of its own for each branch. A timeout and output without a short id raise
    `StartOutcomeUnknownError`."""
    shown = _background_command(worker, worker.settings, _PROMPT_SHOWN)
    limit = max(timeout, _START_TIMEOUT_SECONDS)
    write_settings_with_variables(worker.settings, worker.variables, worker.session_settings)
    command = _background_command(worker, worker.session_settings, worker.prompt)
    try:
        printed = run(command, limit, environment=worker.environment, folder=worker.folder)
    except YesMergeError as error:
        kind = StartOutcomeUnknownError if isinstance(error, CommandTimedOutError) else YesMergeError
        raise kind(str(error).replace(shown_command(command), shown_command(shown), 1)) from error
    match = _BACKGROUNDED.search(printed)
    if match is None:
        raise StartOutcomeUnknownError(str(unreadable(shown, printed)))
    return match["short_id"]


def _background_command(worker: BackgroundWorker, settings: Path, prompt: str) -> list[str]:
    """The `claude --bg` call that starts the worker with the settings file `settings` and `prompt`."""
    resume = [] if worker.resume is None else ["--resume", worker.resume]
    command = ["claude", "--bg", "--brief", "--name", worker.name, "--settings", str(settings)]
    command += ["--permission-mode", HEADLESS_PERMISSION_MODE, "--model", worker.model, "--effort", worker.effort]
    return [*command, *resume, prompt]


def stop_host(timeout: float) -> None:
    """Stop the CLI's background host, and leave its sessions running. A session that `claude --bg`
    starts runs in the environment of the host, not of the call, with the `env` of its settings over
    it. The next `claude --bg` starts a new host in the environment of that call, such as with a
    sign-in token that changed. `claude agents` and `claude stop` start no host. A host that does not
    run is no failure."""
    run(HOST_STOP, timeout)


def stop(short_id: str, timeout: float) -> None:
    """Stop the background session with this short id."""
    run(("claude", "stop", short_id), timeout)


def stop_session(session: ClaudeSession, timeout: float) -> None:
    """Stop the background session by the short id that the session list gives it."""
    if session.short_id is None:
        raise YesMergeError(f"the session list gives the session {session.session_id} no short id")
    stop(session.short_id, timeout)


def stop_and_wait(session: ClaudeSession, timeout: float) -> None:
    """Stop the background session, and return once the session list shows no live process of it.
    The wait reads the session list and not the pid alone, because the list is where the CLI itself
    reports a background session as running, and a resume right after the list dropped the session
    was seen to work. Raises when the process still lives `timeout` seconds after the stop."""
    stop_session(session, timeout)
    deadline = time.monotonic() + timeout
    while is_alive(session.session_id, timeout):
        if time.monotonic() >= deadline:
            raise YesMergeError(
                f"the process of session {session.session_id} still runs {timeout:g} s after `claude stop`"
            )
        time.sleep(_STOP_POLL_SECONDS)


def last_progress_at(short_id: str, jobs_root: Path = JOBS_ROOT) -> datetime | None:
    """When the background session with this short id last made progress, or None when its job
    timeline is missing or holds no complete line that is not blank."""
    timeline = jobs_root / short_id / "timeline.jsonl"
    try:
        moments = read_records(timeline, _progress_time)
        last = deque((moment for moment in moments if moment is not None), maxlen=1)
    except FileNotFoundError:
        return None
    return last[0] if last else None


def _progress_time(line: bytes) -> datetime | None:
    """The time of one line of a job timeline, or None for a blank line."""
    return _TimelineLine.model_validate_json(line).at if line.strip() else None


def last_progress_of(session: ClaudeSession) -> datetime | None:
    """The last line of the job timeline of a background session that the session list gives a pid.
    Only a background session has a short id and a timeline. The session list gives no pid to a
    background session whose process has exited, and the many such sessions need no read."""
    if session.short_id is None or session.pid is None:
        return None
    return last_progress_at(session.short_id)


def last_activity(session: ClaudeSession, lookup: transcripts.TranscriptLookup = transcripts) -> datetime | None:
    """When the session last acted: the last record of its transcript in `lookup`, which each tool call,
    tool result and model message writes, or its last job progress when that came later. None when
    neither is recorded."""
    moments = (lookup.last_record_at(session.session_id), last_progress_of(session))
    return max((moment for moment in moments if moment is not None), default=None)


def parse_session_list(output: str) -> list[ClaudeSession]:
    try:
        return _SESSIONS.validate_json(output)
    except ValidationError as error:
        raise unreadable(SESSION_LIST, str(error)) from error
