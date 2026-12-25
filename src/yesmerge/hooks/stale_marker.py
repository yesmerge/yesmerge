"""The report of a stale install marker: the install marker of `yesmerge.entry`, written
`INSTALL_MARKER_SECONDS` or more ago. A deploy that runs longer fails its step at its timeout, so such
a marker shows an install that a signal killed or that hangs. The guard's run writes one ERROR line per
marker to the hook log, and the runner's health step files the line as an issue for a worker."""

from datetime import UTC, datetime

from pydantic import BaseModel

from yesmerge.entry import INSTALL_MARKER_SECONDS, install_marker
from yesmerge.store.logs import HOOK_LOG, LoggedLine, append_log_line, parsed_between
from yesmerge.store.tool_runs import TOOL_RUNS_LOG
from yesmerge.store.upgrade_state import claimed

#: The purpose of the line of the log of tool runs that a deploy step of `[deliver]` writes at its end.
DEPLOY_PURPOSE = "the step deploy"


class _ToolRun(LoggedLine):
    """A line of the log of tool runs as the report reads it: its purpose and its message, such as
    "`bash` for the step deploy of PR #449 exited 0 after 17 s"."""

    purpose: str | None
    message: str


class StaleMarkerLine(BaseModel):
    """The log line of a stale install marker, in the fields of a hook's failure: the marker's path,
    its age, and the text that names the age and the newest deploy step."""

    hook: str = "guard"
    marker: str
    age_s: int
    error: str


def report_stale_marker(at: datetime) -> None:
    """Write the ERROR line of the install marker, at `at`, unless an earlier run wrote the line of the
    marker's last write. The claim of that write lets one run write the line. A marker that an install
    removed or wrote again since the caller's check gets no line."""
    marker = install_marker()
    try:
        written = datetime.fromtimestamp(marker.stat().st_mtime, UTC)
    except FileNotFoundError:
        return
    age = round((at - written).total_seconds())
    if age < INSTALL_MARKER_SECONDS or not claimed("stale-marker", f"{written.timestamp():.0f}"):
        return
    error = (
        f"the install marker {marker} stood for {age} s, longer than its life of {INSTALL_MARKER_SECONDS} s; "
        f"{_newest_deploy(written, at)}"
    )
    append_log_line(HOOK_LOG, at, "ERROR", StaleMarkerLine(marker=str(marker), age_s=age, error=error))


def _newest_deploy(written: datetime, at: datetime) -> str:
    """The newest deploy step that the log of tool runs holds from the marker's last write `written` to
    `at`. A line that does not parse is left out, because the health step files it on its own."""
    runs, _unparsed = parsed_between(TOOL_RUNS_LOG, _ToolRun, written, at)
    deploys = [run for run in runs if run.purpose == DEPLOY_PURPOSE]
    if not deploys:
        return "no deploy step ended after the marker's last write, so a signal killed the install, or it still runs"
    newest = deploys[-1]
    return f"the newest deploy step ended at {newest.at:%Y-%m-%d %H:%M:%S %Z}: {newest.message}"
