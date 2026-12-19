"""The runner's error log, `runner-errors-<year>-<month>.jsonl`, which the health monitor reads. The
log holds each failure of the runner's work, whether a scheduled job, the dashboard or a command
ran the work. Each line holds one failure, with its level from the section *Log levels* of the
coding standard. During one pass of the runner, every failure that says GitHub cannot be reached is
one cause, and the pass logs that cause in one line with a fixed message and no project, at level
WARNING. The cause is the machine's connection to GitHub and not a project, so the health monitor
reads the line of every pass as one signature, whichever project's step failed first. The next pass
tries GitHub again and repairs the failure once the connection comes back, with no change by a
person, so the section *Log levels* gives the failure the level WARNING. A gh command that GitHub's
rate limit refused is one more cause of the same kind, with its own fixed message at level WARNING,
because the limit resets without a person. A gh read that GitHub answered with the status of a server
failure, such as HTTP 503, on every try of the read is one more cause, with its own fixed message at
level WARNING, because the next pass reads again. A gh write that got such a status stays an ERROR,
because GitHub may have made the write, so the code cannot tell whether a later run repairs the
failure. A gh command that GitHub refused for a missing or expired sign-in is one more cause, with
its own fixed message at level CRITICAL, because only the human repairs the sign-in, and the pass
sends the human a notice of it. GitHub sometimes refuses a valid sign-in for a few seconds. So a gh
read of `yesmerge.origins.github` asks again first, and only a refusal on every try of the read
reaches this line. The supervisor log logs a failure of each of these four causes at level WARNING,
and keeps the failure's subject and text in its line. During one pass, every failure of the Claude
CLI's session list is one cause too, and the pass logs only the first such failure, at level ERROR.
A worker that failed on its sign-in token gets one line with a fixed message and no project, at
level CRITICAL, because only the human renews the token, and every worker of every project fails
until then. The pass logs the line when it opens the launch block of the cause, so one stretch of
failed sign-ins logs one line."""

import re
from dataclasses import dataclass, field

from yesmerge.domain.runner import WORKER_SIGNED_OUT
from yesmerge.origins.claude import SESSION_LIST
from yesmerge.origins.command import shown_command
from yesmerge.origins.github import SERVER_FAILURE_STATUS
from yesmerge.store.logs import LogLevel
from yesmerge.store.runner_errors import RunnerErrorLine, append_runner_error_line, log_runner_error

#: The message of the one line of a pass whose git or gh commands cannot reach GitHub. The message
#: carries no error text, so that the health monitor reads every such line as one signature.
GITHUB_UNREACHABLE = "GitHub cannot be reached"
#: A failed command as `yesmerge.origins.command` names it: the command in backquotes, then how it
#: failed. The command may stand inside a longer message.
_FAILED_COMMAND = re.compile(r"`(?P<command>[^`]+)` (?P<failure>.+)", re.DOTALL)
#: The commands that talk to GitHub: every gh command, and the git commands that reach a remote. The
#: path after `-C` may hold a space, since the command's name does not quote it.
_GITHUB_COMMAND = re.compile(r"^(?:gh |git (?:-C .+? )?(?:fetch|ls-remote|push|pull)\b)")
#: The gh commands, the only commands that print gh's rate limit and gh's sign-in failures.
_GH_COMMAND = re.compile(r"^gh ")
#: The gh reads of `yesmerge.origins.github`, which ask again after a server failure. A command of any
#: other form, such as a write, matches nothing here.
_GH_READ = re.compile(r"^gh (?:api (?:repos/|--method GET |graphql --paginate )|pr diff |repo view )")
#: The failures of a command that found no connection to GitHub, or lost the connection before the
#: answer ended, as git, ssh and gh print them, and the timeout of `yesmerge.origins.command`. gh
#: prints a lost connection as the quoted URL, then `: unexpected EOF`. The quote keeps out the
#: `unexpected EOF` that gh prints for an incomplete `--jq` expression. A captive portal answers in
#: place of GitHub with a certificate of another host. gh then prints `x509: certificate is valid for`
#: that host, as behind the Wi-Fi of a hotel on 2026-12-06. An expired or untrusted certificate stays
#: an ERROR, because a repair of the machine's setup can be due.
_NO_CONNECTION = re.compile(
    r"did not finish within|ssh: connect to host|ssh: Could not resolve hostname|Could not resolve host"
    r"|error connecting to|TLS handshake timeout|x509: certificate is valid for|i/o timeout"
    r'|connection reset|connection refused|connection timed out|operation timed out|no such host|": unexpected EOF',
    re.IGNORECASE,
)
#: The message of the one line of a pass whose gh commands GitHub's rate limit refused.
GITHUB_RATE_LIMITED = "GitHub's rate limit refuses the gh commands"
#: How gh prints a refusal of the primary or the secondary rate limit, over REST and over GraphQL. gh
#: prints the status before the message, such as `HTTP 403: ...`, or after it, such as
#: `gh: ... (HTTP 403)` of `gh api`.
_RATE_LIMITED = re.compile(
    r"\bHTTP (?:403|429)\b.*rate limit|rate limit.*\(HTTP (?:403|429)\)|API rate limit exceeded",
    re.IGNORECASE | re.DOTALL,
)
#: The message of the one line of a pass whose gh reads GitHub answered with a server failure.
GITHUB_SERVER_FAILURE = "GitHub answers the gh reads with a server failure"
#: The message of the one line of a pass whose gh commands GitHub refused for the sign-in.
GITHUB_SIGNED_OUT = "gh is not signed in to GitHub, and only the human can sign in again with `gh auth login`"
#: How gh prints a missing or expired sign-in: the status 401, or its advice to sign in.
_SIGNED_OUT = re.compile(r"\bHTTP 401\b|gh auth login")

#: How an error names a failure of the Claude CLI's session list, which several steps of a pass read.
_SESSION_LIST_FAILURE = f"`{shown_command(SESSION_LIST)}` "


@dataclass(frozen=True)
class _GithubCause:
    """A cause that fails the commands of a pass that talk to GitHub: the fixed message and the level
    of its one line, the commands that the cause fails, and how a failed command prints the cause."""

    message: str
    level: LogLevel
    commands: re.Pattern[str]
    failure: re.Pattern[str]


_GITHUB_CAUSES = (
    _GithubCause(GITHUB_SIGNED_OUT, "CRITICAL", _GH_COMMAND, _SIGNED_OUT),
    _GithubCause(GITHUB_RATE_LIMITED, "WARNING", _GH_COMMAND, _RATE_LIMITED),
    _GithubCause(GITHUB_SERVER_FAILURE, "WARNING", _GH_READ, SERVER_FAILURE_STATUS),
    _GithubCause(GITHUB_UNREACHABLE, "WARNING", _GITHUB_COMMAND, _NO_CONNECTION),
)


class _GithubCauseLine(RunnerErrorLine):
    """The line of a `_GithubCause`, with no project, and with the first command of the pass that
    failed of the cause and what that command printed."""

    command: str
    command_error: str


@dataclass
class PassErrors:
    """The runner's error log during one pass. The first failure of the pass of each `_GithubCause`
    goes to the log as the cause's line. The first failure of the pass's session list goes to the log
    as it is. The later such failures of the pass log nothing."""

    github_causes_logged: set[str] = field(default_factory=set)
    session_list_failure_logged: bool = False

    @property
    def signed_out(self) -> bool:
        """Whether the pass logged the line of `GITHUB_SIGNED_OUT`."""
        return GITHUB_SIGNED_OUT in self.github_causes_logged

    def log(self, project: str | None, error: str) -> None:
        """Append the failure at level ERROR, or as the line of its `_GithubCause`. Append nothing when
        the pass logged already a failure of the same cause, a `_GithubCause` or a failed session list."""
        if _SESSION_LIST_FAILURE in error:
            if not self.session_list_failure_logged:
                self.session_list_failure_logged = True
                log_runner_error(project, error)
            return
        found = _github_cause(error)
        if found is None:
            log_runner_error(project, error)
            return
        cause, command = found
        if cause.message in self.github_causes_logged:
            return
        self.github_causes_logged.add(cause.message)
        line = _GithubCauseLine(
            project=None, error=cause.message, command=command["command"], command_error=command["failure"]
        )
        append_runner_error_line(line, cause.level)


class _SignedOutWorkerLine(RunnerErrorLine):
    """The line of a worker that failed on its sign-in token, with no project, and with the branch and
    the session of the worker."""

    branch: str
    session_id: str


def log_signed_out_worker(branch: str, session_id: str) -> None:
    """Append the line of `WORKER_SIGNED_OUT` for the worker of `session_id` on `branch`, at level
    CRITICAL."""
    line = _SignedOutWorkerLine(project=None, error=WORKER_SIGNED_OUT, branch=branch, session_id=session_id)
    append_runner_error_line(line, "CRITICAL")


def has_github_cause(error: str) -> bool:
    """Whether `error` names a command that talks to GitHub and failed for one of the `_GithubCause`
    causes, which the pass logs in the one line of the cause."""
    return _github_cause(error) is not None


def _github_cause(error: str) -> tuple[_GithubCause, re.Match[str]] | None:
    """The `_GithubCause` of the failed command that `error` names, and the command with its groups
    `command` and `failure`, when the cause fails the command. None for every other error."""
    found = _FAILED_COMMAND.search(error)
    if found is None:
        return None
    command, failure = found["command"], found["failure"]
    causes = (cause for cause in _GITHUB_CAUSES if cause.commands.match(command) and cause.failure.search(failure))
    cause = next(causes, None)
    return None if cause is None else (cause, found)
