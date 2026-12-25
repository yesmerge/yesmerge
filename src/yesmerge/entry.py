"""The `yesmerge` program. `yesmerge hook guard` runs before every tool call of every Claude session,
so the program runs it before any command module loads.

A failure of the guard that the program catches allows the call and logs the rule `guard-error`. A
failure that ends the program with a status other than 0 and 2, such as a failed import of this
module, refuses the call of the plugin's hook, which sets `onFailure: "block"`. Claude Code still
runs such a call of the guard's entry in the user settings. The guard logs a failure while it judges
a call itself. The program logs a failure to import the guard or to finish its run,
with the standard library alone, since the YesMerge modules may be what failed to import. A failure
while a release installs takes the rule `guard-error-during-install` and the level WARNING, which
the health monitor only counts. During the install, the release installed before may refuse the
`yesmerge.toml` that the deploy fast-forwarded, and `uv tool install --force` rewrites the files
that the guard imports. Every other failure takes the level ERROR."""

import json
import os
import re
import sys
from datetime import UTC, datetime
from io import TextIOWrapper
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, cast

if TYPE_CHECKING:
    from yesmerge.hooks.guard import GuardRun

#: The arguments of `yesmerge hook guard`, by the run each one asks for. Claude Code starts the run
#: `guard` from the guard's entry in the user settings file, and the run `plugin` from the hook of the
#: plugin `yesmerge`.
GUARD_RUNS: dict[tuple[str, ...], GuardRun] = {
    ("hook", "guard"): "guard",
    ("hook", "guard", "--dry-run"): "dry-run",
    ("hook", "guard", "--plugin"): "plugin",
}
#: The arguments of `yesmerge hook message-display`, which Claude Code starts on every streamed batch
#: of a message, each with whether it asks for the run of the plugin's hook.
MESSAGE_DISPLAY_RUNS: dict[tuple[str, ...], bool] = {
    ("hook", "message-display"): False,
    ("hook", "message-display", "--plugin"): True,
}
#: The runs that judge a call before Claude Code runs it, so that a failure allows the call.
_GUARDED_RUNS: frozenset[GuardRun] = frozenset({"guard", "plugin"})
#: Copies of the constants of `yesmerge.store.connection`, `yesmerge.store.logs` and `yesmerge.hooks.guard`
#: and of the fields of `GuardLogLine`, which a test holds equal to the originals.
DATABASE_PATH_VARIABLE = "YESMERGE_DB"
DEFAULT_DATABASE_PATH = Path.home() / ".local" / "state" / "yesmerge" / "yesmerge.db"
GUARD_LOG = "guard"
HOME_MARK = "~"
GUARD_ERROR_RULE = "guard-error"
GUARD_INSTALL_ERROR_RULE = "guard-error-during-install"
#: The file beside the database that an install of the program holds until its probes and any roll
#: back have run: the deploy of `scripts/release.py`, from the fetch of the merge commit, and
#: `yesmerge upgrade <version>`. The launcher of the plugin's hooks holds each guard call while
#: the file stands. A file that a process killed by a signal left counts no more after
#: `INSTALL_MARKER_SECONDS`, the timeout of the deploy step in `[deliver]` of `yesmerge.toml`, which
#: ends a live install sooner.
INSTALL_MARKER = "installing"
INSTALL_MARKER_SECONDS = 600
#: The fields of a `guard-error` line of a call that the guard could not read, before its reason. A
#: failure while a release installs replaces the rule.
_ERROR_LINE_FIELDS = {
    "session_id": "",
    "tool_use_id": "",
    "tool": "",
    "folder": "",
    "rule": GUARD_ERROR_RULE,
    "decision": "allow",
    "mode": None,
    "refused": False,
    "excerpt": "",
}


def main() -> int:
    _write_utf_8()
    plugin = MESSAGE_DISPLAY_RUNS.get(tuple(sys.argv[1:]))
    if plugin is not None:
        from yesmerge.hooks.message_display import message_display

        return message_display(plugin=plugin)
    run = GUARD_RUNS.get(tuple(sys.argv[1:]))
    if run in _GUARDED_RUNS:
        return _guarded_run(run)
    if run is not None:
        from yesmerge.hooks.guard import guard

        return guard(run)
    from yesmerge.cli import main as run_command  # the command modules load only for the other commands
    from yesmerge.output import keep_running_without_a_reader

    keep_running_without_a_reader()
    return run_command()


def _write_utf_8() -> None:
    """Write standard output and standard error in UTF-8. On Windows, Python encodes the output into a
    pipe, such as the one of Claude Code's Bash tool, in the machine's code page. The code page cp1252
    lacks an emoji of a PR body, and the print then raises `UnicodeEncodeError`. Each stream keeps its
    error handler, which `reconfigure` would otherwise set to `strict`."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, TextIOWrapper):
            cast("TextIOWrapper[BinaryIO]", stream).reconfigure(encoding="utf-8", errors=stream.errors)


def _guarded_run(run: GuardRun) -> int:
    """Report a stale install marker, and run the guard's run `run`. A failure to import the guard or
    to finish its run is logged, printed as the context that Claude Code shows the session and on
    standard error, and exits 0 so that the call runs, as `_answer` of `yesmerge.hooks.guard` prints a
    failure that the guard caught. A failure to write the log line joins the printed failure."""
    _report_a_stale_marker()
    try:
        from yesmerge.hooks.guard import guard

        return guard(run)
    except Exception as error:  # noqa: BLE001 - any failure allows the call
        failure = f"yesmerge hook guard failed and allowed the call: {_logged_failure(_error_text(error))}"
        print(failure, file=sys.stderr)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": failure}}))
        return 0


def _report_a_stale_marker() -> None:
    """Log a stale install marker, as `report_stale_marker` of `yesmerge.hooks.stale_marker` says. A
    failure of the check or of the report is logged and printed on standard error, and leaves the
    guard to judge the call."""
    try:
        if not stale_install_marker(datetime.now(UTC)):
            return
        from yesmerge.hooks.stale_marker import report_stale_marker

        report_stale_marker(datetime.now(UTC))
    except Exception as error:  # noqa: BLE001 - the guard still judges the call
        reason = f"the report of a stale install marker failed: {_error_text(error)}"
        print(f"yesmerge: {_logged_failure(reason)}", file=sys.stderr)


def _logged_failure(reason: str) -> str:
    """`reason` after its write to the guard log, with the failure of the write when the write failed."""
    try:
        append_guard_error(datetime.now(UTC), reason)
    except Exception as log_error:  # noqa: BLE001 - the session still learns both failures
        return f"{reason}; the guard log was not written: {_error_text(log_error)}"
    return reason


def _error_text(error: Exception) -> str:
    return f"{type(error).__name__}: {error}"


def append_guard_error(at: datetime, reason: str) -> None:
    """Append a guard failure line to the guard log for the month of `at`, as `append_log_line` of
    `yesmerge.store.logs` writes a `GuardLogLine` of a call that the guard could not read. The line
    takes the rule `guard-error-during-install` and the level WARNING while a release installs, and
    `guard-error` and the level ERROR otherwise. The reason holds `~` in place of the home folder, as
    the writer of `yesmerge.store.logs` stores it."""
    at = at.astimezone(UTC)
    path = _database_path().parent / "logs" / f"{GUARD_LOG}-{at:%Y-%m}.jsonl"
    rule, level = (GUARD_INSTALL_ERROR_RULE, "WARNING") if installing(at) else (GUARD_ERROR_RULE, "ERROR")
    head = {"at": at.isoformat(timespec="microseconds"), "level": level}
    line = head | _ERROR_LINE_FIELDS | {"rule": rule, "reason": home_shortened(reason)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(f"{json.dumps(line)}\n")


def home_shortened(text: str) -> str:
    """A copy of `home_shortened` of `yesmerge.store.logs`, which a test holds equal to the original:
    `text` with `~` in place of the home folder, where the folder's name ends."""
    home = Path.home()
    forms = "|".join(re.escape(form) for form in dict.fromkeys((str(home), home.as_posix())))
    return re.sub(rf"(?:{forms})(?![\w-]|\.\w)", HOME_MARK, text, flags=re.IGNORECASE)


def install_marker() -> Path:
    """The file that a deploy holds beside the database while it installs a release. The deploy runs
    from a checkout, so the path skips the refusal of `_database_path`."""
    return _chosen_database_path().parent / INSTALL_MARKER


def installing(at: datetime) -> bool:
    """Whether the install marker stands, written less than `INSTALL_MARKER_SECONDS` before `at`."""
    age = _marker_age(at)
    return age is not None and age < INSTALL_MARKER_SECONDS


def stale_install_marker(at: datetime) -> bool:
    """Whether the install marker stands, written `INSTALL_MARKER_SECONDS` or more before `at`."""
    age = _marker_age(at)
    return age is not None and age >= INSTALL_MARKER_SECONDS


def _marker_age(at: datetime) -> float | None:
    """The seconds from the last write of the install marker to `at`, or None without a marker."""
    try:
        written = install_marker().stat().st_mtime
    except FileNotFoundError:
        return None
    return at.timestamp() - written


def _database_path() -> Path:
    """`YESMERGE_DB` when set, otherwise the real database, which only a program installed in a
    `site-packages` folder may write beside. `database_path` of `yesmerge.store.connection` reads
    the install record instead, which a failed release install may lack."""
    if not os.environ.get(DATABASE_PATH_VARIABLE) and "site-packages" not in Path(__file__).parts:
        raise RuntimeError(f"yesmerge runs from a checkout, so it may not write beside {DEFAULT_DATABASE_PATH}")
    return _chosen_database_path()


def _chosen_database_path() -> Path:
    """`YESMERGE_DB` when set, otherwise the real database."""
    return Path(os.environ.get(DATABASE_PATH_VARIABLE) or DEFAULT_DATABASE_PATH)
