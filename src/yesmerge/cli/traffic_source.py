"""`yesmerge health repository-traffic --since <time>`, a `command` source of the `[health]` section of
YesMerge's own `yesmerge.toml`. The health monitor runs the command on every pass, in the project's
primary checkout. Once a week, the command copies the GitHub traffic of the repository of the current
folder, because GitHub keeps the traffic for 14 days.

A copy is one line of the log `repository-traffic-<year>-<month>.jsonl` of `store.logs`. The line holds
GitHub's four answers as they came: the views and the clones per day, the sites that sent the visitors,
and the pages that they read. Two copies overlap by a week, so that one missed copy loses no day. A day
that two copies hold is whole only in the later one. The sites and the pages are sums over the 14 days
before the copy. The log stays on the machine, because GitHub shows the traffic only to people who can push.

The log decides when the next copy is due, in place of `--since`, so that the first pass makes the first
copy.

The command asks for a token of its own, for this repository and with the one permission
`administration: read`. The token lives in this process only, and the agents' tokens stay without the
permission.

A copy prints nothing. A failed one prints one line for the health monitor, and the next pass tries
again. The line is at WARNING when GitHub gave no answer, failed on its own side or refused the request by
its rate limit. Every other failure, such as an App without the permission, is at ERROR, so that the
monitor files an issue."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import JsonValue

from yesmerge.config import load_machine_config
from yesmerge.config.github_apps import app_folder
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.github import same_repository
from yesmerge.origins import git, github_app
from yesmerge.origins.github_app import AppKey, TokenScope
from yesmerge.origins.log_sources import CommandLine
from yesmerge.origins.webhooks import RetryLaterError
from yesmerge.store.logs import LoggedLine, append_log_line, logged_between

#: The log of the copies, and the service of a failure's line.
TRAFFIC_LOG = "repository-traffic"
_TRAFFIC_PERMISSIONS = {"administration": "read"}
#: Half of the 14 days that GitHub keeps.
_COPY_INTERVAL = timedelta(days=7)


class TrafficCopy(FrozenModel):
    """One line of `TRAFFIC_LOG`: the repository, and GitHub's answers to the four reads of its traffic."""

    repo: str
    views: JsonValue
    clones: JsonValue
    referrers: JsonValue
    paths: JsonValue


class _LoggedCopy(LoggedLine):
    repo: str


def traffic_lines() -> int:
    """Copy the traffic when a copy is due, and print the line of a failed copy."""
    now = datetime.now(UTC)
    try:
        save_traffic(now)
    except (YesMergeError, OSError) as error:
        level = "WARNING" if isinstance(error, RetryLaterError) else "ERROR"
        message = f"the copy of the GitHub traffic failed: {error}"
        print(CommandLine(at=now, level=level, message=message, service=TRAFFIC_LOG, text=message).model_dump_json())
    return 0


def save_traffic(now: datetime) -> None:
    """Add a copy of the traffic of the current folder's repository to the log, unless the log holds one
    of the last `_COPY_INTERVAL`."""
    timeout = load_machine_config().call_timeout_seconds
    repo = git.origin_repository(Path.cwd(), timeout)
    recent = logged_between(TRAFFIC_LOG, _LoggedCopy, now - _COPY_INTERVAL, now)
    if not any(same_repository(copy.repo, repo) for copy in recent):
        append_log_line(TRAFFIC_LOG, now, "INFO", _traffic(repo, timeout))


def _traffic(repo: str, timeout: float) -> TrafficCopy:
    owner, _, name = repo.partition("/")
    folder = app_folder(owner)
    app = folder.app()
    if app is None:
        raise YesMergeError(f"this machine registered no GitHub App of {owner}, so the traffic has no token")
    credentials = AppKey(app_id=app.app_id, key=folder.key(app.app_id))
    scope = TokenScope(installation_id=app.installation_id, permissions=_TRAFFIC_PERMISSIONS, repositories=[name])
    token = github_app.scoped_token(credentials, scope, timeout).token

    def answer(part: str) -> JsonValue:
        return github_app.read(f"/repos/{repo}/traffic/{part}", token, timeout)

    return TrafficCopy(
        repo=repo,
        views=answer("views"),
        clones=answer("clones"),
        referrers=answer("popular/referrers"),
        paths=answer("popular/paths"),
    )
