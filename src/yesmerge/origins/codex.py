"""The Codex origin: the command line of a `codex exec` run, the session id that its log names, and
the tokens a Codex session used, which no `codex` command prints once the session has ended. Codex
writes each session to one rollout,
`~/.codex/sessions/<year>/<month>/<day>/rollout-<start>-<session id>.jsonl`, one JSON record per
line."""

import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, JsonValue

from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.usage import TokenCounts, UsageByModel
from yesmerge.origins.jsonl import read_records

SESSIONS_ROOT = Path.home() / ".codex" / "sessions"
_SESSION_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
#: The sandbox of every command of a Codex run, so that a reviewer or an inventor cannot edit,
#: commit or push in the worktree. Codex itself writes the `codex exec -o` file, outside the sandbox.
#: A test run of 2026-12-23 read the logs in `~/.local/state/yesmerge/logs/` in this sandbox. Its
#: `yesmerge sql --readonly` failed with `unable to open database file`. The likely cause: SQLite
#: opens the shared-memory file of the WAL for writing, also on a read-only connection.
SANDBOX = "read-only"
#: The `web_search` mode of every Codex run. Codex runs the search itself, outside the sandbox, so the
#: run can read documentation on the web while its commands reach no network.
WEB_SEARCH = "live"
#: The seconds within which a working `codex exec` writes its first output, the header with its
#: version, which it writes at its start. Each reviewer log of 2026-11-14 whose `codex exec` hung at
#: its start held 0 bytes after 3600 s.
FIRST_OUTPUT_SECONDS = 60
#: The start of the last line of a log, before a token count, when Codex stopped at the usage limit of
#: the subscription.
_USAGE_LIMIT_LINE = "ERROR: You’ve hit your usage limit"
#: The line by which Codex announces the token count of a run on the next line, such as `107,903`. A finished
#: run prints its answer after the count. A run that used tokens before it stopped at the usage limit ends its
#: log with the count, as the log of a Codex run showed on 2026-11-19.
_TOKEN_COUNT_LINE = "tokens used"


class ExecRun(FrozenModel):
    """A `codex exec` run to start: its model, its effort, None for the CLI's default, and the file
    that Codex writes the run's last message to, None for no file."""

    model: str
    effort: str | None
    last_message: Path | None


def exec_command(run: ExecRun, prompt: str) -> list[str]:
    """The command line that starts the run on `prompt`. Codex runs every command of the run in the
    read-only sandbox, which refuses each write and each network call, and searches the web with the
    search tool of Codex."""
    effort = [] if run.effort is None else ["-c", f"model_reasoning_effort={run.effort}"]
    output = [] if run.last_message is None else ["-o", str(run.last_message)]
    sandbox = ["-s", SANDBOX, "-c", f'web_search="{WEB_SEARCH}"']
    return ["codex", "exec", "-m", run.model, *effort, *sandbox, *output, prompt]


def session_id_of_log(log: str) -> str | None:
    """The session id on the first line of a Codex log that names one, or None when Codex failed
    before it printed the id. `codex exec` has no option that sets the id."""
    line = next((line for line in log.splitlines() if "session id" in line), None)
    found = None if line is None else _SESSION_ID.search(line)
    return None if found is None else found.group()


def at_usage_limit(log: str) -> bool:
    """Whether the text of a run's log says that the run stopped at the usage limit of the
    subscription. The log also holds the text that the run read, such as a diff, so only the last line
    before the token count can say it."""
    return _last_line_before_token_count(log).startswith(_USAGE_LIMIT_LINE)


def _last_line_before_token_count(log: str) -> str:
    """The last line of `log` that holds more than white space, or the empty string. A token count that
    ends the log, the line `_TOKEN_COUNT_LINE` and the count, does not count as a line."""
    lines = [line for line in log.splitlines() if line.strip()]
    if lines[-2:-1] == [_TOKEN_COUNT_LINE] and lines[-1].replace(",", "").isdigit():
        lines = lines[:-2]
    return lines[-1] if lines else ""


class _Totals(BaseModel):
    input_tokens: int
    cached_input_tokens: int
    #: Codex 0.144 and older leave it out.
    cache_write_input_tokens: int = 0
    output_tokens: int


class _Info(BaseModel):
    total_token_usage: _Totals


class _Payload(BaseModel):
    type: str | None = None
    #: Only a `turn_context` record names the model.
    model: str | None = None
    #: None on a `token_count` record that carries only rate limits.
    info: _Info | None = None
    #: The limits of the subscription, on a `token_count` record. Any JSON value parses, so a
    #: change of its format fails the check of `codex_sessions`, never the read of the line.
    rate_limits: JsonValue = None


class RolloutLine(BaseModel):
    """What this module reads from one rollout line. Pydantic ignores every other field."""

    timestamp: AwareDatetime
    type: str
    payload: _Payload


def all_rollouts(sessions_root: Path = SESSIONS_ROOT) -> Iterator[Path]:
    """Every rollout under the sessions root."""
    return sessions_root.glob("*/*/*/rollout-*.jsonl")


def rollouts(session_id: str, sessions_root: Path = SESSIONS_ROOT) -> list[Path]:
    """The rollouts whose name carries the session id."""
    return sorted(sessions_root.glob(f"*/*/*/rollout-*-{session_id}.jsonl"))


def usage_by_model(session_id: str, sessions_root: Path = SESSIONS_ROOT) -> UsageByModel:
    """The tokens by model of the Codex session. Raises unless exactly one rollout carries the id."""
    found = rollouts(session_id, sessions_root=sessions_root)
    if len(found) != 1:
        raise YesMergeError(f"{len(found)} Codex rollouts under {sessions_root} carry the session id {session_id}")
    return parse_usage(read_records(found[0], RolloutLine.model_validate_json))


def parse_usage(lines: Iterable[RolloutLine]) -> UsageByModel:
    """The tokens by model. A `token_count` record carries the session's running total, and each
    rise of the total belongs to the model of the turn that caused it. Codex repeats a total when
    only its rate limits changed."""
    usage: UsageByModel = {}
    model: str | None = None
    counted = TokenCounts()
    for line in lines:
        if line.type == "turn_context":
            model = line.payload.model
        elif line.payload.type == "token_count" and line.payload.info is not None:
            total = _counts(line.payload.info.total_token_usage)
            if total == counted:
                continue
            if model is None:
                raise YesMergeError("a Codex rollout counts tokens before any turn names its model")
            usage[model] = usage.get(model, TokenCounts()) + _rise(counted, total)
            counted = total
    return usage


def _rise(counted: TokenCounts, total: TokenCounts) -> TokenCounts:
    """What the running total gained since the counted total. A total never falls."""
    rise = total - counted
    if min(rise.model_dump().values()) < 0:
        raise YesMergeError(f"a Codex token total fell from {counted} to {total}")
    return rise


def _counts(total: _Totals) -> TokenCounts:
    """Codex counts every cached token inside `input_tokens`, as `total_tokens = input_tokens +
    output_tokens` shows, and the reasoning inside `output_tokens`."""
    return TokenCounts(
        input=total.input_tokens - total.cached_input_tokens - total.cache_write_input_tokens,
        output=total.output_tokens,
        cache_write=total.cache_write_input_tokens,
        cache_read=total.cached_input_tokens,
    )
