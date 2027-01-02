"""Copy the GitHub traffic of `yesmerge/yesmerge` once a week, because GitHub keeps it for 14 days.

The script is the `command` source `repository-traffic` of the `[health]` section of this repository's
`yesmerge.toml`, so the health monitor runs it on every pass, on the maintainer's machine. It adds one
line to the log `repository-traffic-<year>-<month>.jsonl` of `store.logs` when the log holds no copy of
the last week. The line holds GitHub's four answers as they came: the views and the clones per day, the
sites that sent the visitors, and the pages that they read. Two copies overlap by a week, so that one
missed copy loses no day. A day that two copies hold is whole only in the later one. The sites and the
pages are sums over the 14 days before the copy.

The log stays on the machine, because GitHub shows the traffic only to people who can push.

The script asks for a token of its own, for this repository and with the one permission
`administration: read`. The token lives in this process only, and the agents' tokens stay without
the permission.

A copy prints nothing. A failed one prints one line for the health monitor, and the next pass tries
again. The line is at WARNING when GitHub gave no answer or its rate limit refused the request, and at
ERROR for every other failure, such as an App without the permission, so that the monitor files an issue."""

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from pydantic import JsonValue

from yesmerge.config import load_machine_config
from yesmerge.config.github_apps import app_folder
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import github_app
from yesmerge.origins.github_app import AppKey, TokenScope
from yesmerge.origins.log_sources import CommandLine
from yesmerge.origins.webhooks import RetryLaterError
from yesmerge.store.logs import LoggedLine, append_log_line, logged_between

OWNER = "yesmerge"
REPOSITORY = "yesmerge"
#: The log of the copies, and the service of a failure's line.
TRAFFIC_LOG = "repository-traffic"
TRAFFIC_PERMISSIONS = {"administration": "read"}
#: Half of the 14 days that GitHub keeps.
COPY_INTERVAL = timedelta(days=7)


class TrafficCopy(FrozenModel):
    """One line of `TRAFFIC_LOG`: GitHub's answers to the four reads of the traffic."""

    repo: str
    views: JsonValue
    clones: JsonValue
    referrers: JsonValue
    paths: JsonValue


def save_traffic(now: datetime) -> None:
    """Add a copy of the traffic to the log, unless the log holds one of the last `COPY_INTERVAL`."""
    if logged_between(TRAFFIC_LOG, LoggedLine, now - COPY_INTERVAL, now):
        return
    append_log_line(TRAFFIC_LOG, now, "INFO", _traffic(load_machine_config().call_timeout_seconds))


def _traffic(timeout: float) -> TrafficCopy:
    folder = app_folder(OWNER)
    app = folder.app()
    if app is None:
        raise YesMergeError(f"this machine registered no GitHub App of {OWNER}, so the traffic has no token")
    credentials = AppKey(app_id=app.app_id, key=folder.key(app.app_id))
    scope = TokenScope(installation_id=app.installation_id, permissions=TRAFFIC_PERMISSIONS, repositories=[REPOSITORY])
    token = github_app.scoped_token(credentials, scope, timeout).token
    repo = f"{OWNER}/{REPOSITORY}"

    def answer(name: str) -> JsonValue:
        return github_app.read(f"/repos/{repo}/traffic/{name}", token, timeout)

    return TrafficCopy(
        repo=repo,
        views=answer("views"),
        clones=answer("clones"),
        referrers=answer("popular/referrers"),
        paths=answer("popular/paths"),
    )


def main(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Copy the GitHub traffic of yesmerge/yesmerge once a week.")
    parser.add_argument(
        "--since", help="the cursor that the health monitor gives each source; the log of the copies decides instead"
    )
    parser.parse_args(arguments)
    now = datetime.now(UTC)
    try:
        save_traffic(now)
    except YesMergeError as error:
        level = "WARNING" if isinstance(error, RetryLaterError) else "ERROR"
        message = f"the copy of the GitHub traffic failed: {error}"
        print(CommandLine(at=now, level=level, message=message, service=TRAFFIC_LOG, text=message).model_dump_json())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
