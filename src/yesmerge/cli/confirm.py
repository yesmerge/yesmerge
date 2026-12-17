"""`yesmerge confirm`: the session's reason for a call that the guard warned on. The guard then lets
the same call of the same session run once. No session confirms a refusal, since only the human
runs a refused command. `yesmerge confirmations` lists the confirmed warnings of the last days."""

from datetime import UTC, datetime, timedelta

from yesmerge.cli.lease import caller_session_id
from yesmerge.domain.display import local_time
from yesmerge.models import YesMergeError
from yesmerge.models.guard import ListedConfirmation, NewConfirmation
from yesmerge.store.connection import open_database
from yesmerge.store.guard_confirmations import confirm as confirm_call
from yesmerge.store.guard_confirmations import confirmations_between
from yesmerge.store.projects import list_projects

#: How many days back `yesmerge confirmations` lists without `--days`.
DEFAULT_DAYS = 7


def confirm(code: str, reason: str) -> int:
    """Record the reason on the warning of `code`, which the calling session's call drew."""
    confirmation = NewConfirmation(
        code=code.upper(), session_id=caller_session_id(), reason=reason, at=datetime.now(UTC)
    )
    with open_database() as connection:
        row = confirm_call(connection, confirmation)
    print(f"confirmed {row.code}: the same call passes once until {local_time(row.passes_until())}")
    return 0


def confirmations(days: int, project: str | None) -> int:
    """Print each guard confirmation of the last `days`, of the project of the repository `project` or of
    every project, the newest first. Refuse a repository that no project has."""
    now = datetime.now(UTC)
    with open_database() as connection:
        if project is not None and project not in {one.repo for one in list_projects(connection)}:
            raise YesMergeError(f"no project of {project} is registered")
        rows = confirmations_between(connection, now - timedelta(days=days), now)
    shown = [row for row in rows if project in (None, row.repo)]
    if not shown:
        print(f"no guard confirmation in the last {days} days")
    for row in shown:
        print("\n".join(_lines(row)))
    return 0


def _lines(row: ListedConfirmation) -> list[str]:
    """The confirmation's time, project, branch, session and rules, then its call and its reason, each on
    one line. The line breaks of the call and of the reason join as `; `."""
    branch = row.branch or "no lease"
    return [
        f"{local_time(row.confirmed_at)}  {row.repo}  {branch}  session {row.session_id}  {row.rules}",
        f"  call: {'; '.join(row.excerpt.splitlines())}",
        f"  reason: {'; '.join(row.reason.splitlines())}",
    ]
