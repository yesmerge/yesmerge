"""The desktop origin: a banner, through `osascript` on macOS and a PowerShell toast on Windows, a
path shown in the file manager, a folder opened in the editor, the addresses that open a session and
start a new one in the Claude desktop app, and the archive mark that keeps a session out of the app's sidebar. Linux and
WSL2 show no banner."""

import base64
import json
import os
import tempfile
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from pydantic import BaseModel, ValidationError

from yesmerge.models import YesMergeError
from yesmerge.origins.command import run, run_allowing_exits, run_or_leave_running
from yesmerge.platform import current_platform, long_path

BANNER_TITLE = "Claude Code"
BANNER_SOUND = "Funk"
#: The longest a notice waits for the banner's program to exit, so that the notice sees a failed
#: banner. `osascript` shows a banner in well under a second, but slower on a loaded machine. A
#: banner still running after the wait keeps running and shows late.
BANNER_TIMEOUT_SECONDS = 2.0
#: A fixed handler that reads the text from its arguments, so that no text is ever part of the
#: script source.
_BANNER_SCRIPT = (
    "-e",
    "on run argv",
    "-e",
    f'display notification (item 1 of argv) with title "{BANNER_TITLE}" sound name "{BANNER_SOUND}"',
    "-e",
    "end run",
)
#: The app id of Windows PowerShell, under which Windows shows a toast of a script.
_POWERSHELL_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
#: The toast script after its first line, which sets `$text` to the banner's text.
_TOAST_SCRIPT = f"""$ErrorActionPreference = 'Stop'
$manager = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$template = $manager::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$lines = $template.GetElementsByTagName('text')
$lines.Item(0).AppendChild($template.CreateTextNode('{BANNER_TITLE}')) | Out-Null
$lines.Item(1).AppendChild($template.CreateTextNode($text)) | Out-Null
$manager::CreateToastNotifier('{_POWERSHELL_APP_ID}').Show([Windows.UI.Notifications.ToastNotification]::new($template))
"""
#: The exit status of `explorer`, which ends with 1 also after it showed the path.
_EXPLORER_EXITS = (0, 1)
#: The file that says whether a session is archived, in a folder named by the session id beside each
#: copy of the session's transcript. The Claude Agent SDK in the Claude app 19.39161.1 writes the file
#: in its function `setSessionArchived`. The app's sidebar leaves out a terminal session whose mark
#: says archived at a time no earlier than the last change of the transcript.
_ARCHIVE_MARK = "archived.json"
#: How far ahead of now YesMerge dates a mark, so that the mark also holds while the session goes on
#: to write its transcript. Once the human opens the session in the app, the app 19.39161.1 replaces
#: the mark, and it ignores a mark with a time in the future on a session that it already holds.
_MARK_LASTS = timedelta(days=3650)
#: The mode with which the SDK makes the folder of the mark. The mark itself has the mode 0600.
_MARK_FOLDER_MODE = 0o700
#: The writer that the SDK names in the mark it writes.
_MARK_WRITER = "sdk"
#: The file of a session's title, in the folder of the archive mark. The Claude app writes it when the
#: human opens the session in the app or renames it there. On 2026-12-18, 209 of 747 finished workers
#: had the file, and the transcripts of exactly those 209 held turns of the entrypoint `claude-desktop`.
_TITLE_FILE = "custom-title.json"


class _Mark(BaseModel):
    """The field of an archive mark that says whether the session is archived."""

    archived: bool


def resume_url(session_id: str) -> str:
    """The address at which the Claude desktop app imports the session's transcript and opens the
    session. The app cannot resume a session while a background process of the session lives."""
    return f"claude://resume?session={quote(session_id, safe='')}"


def new_session_url(prompt: str, folder: Path) -> str:
    """The address at which the Claude desktop app opens a new session in `folder`, with `prompt` in its
    message box. The app asks the human to confirm the folder, and the human sends the prompt."""
    return f"claude://code/new?q={quote(prompt, safe='')}&folder={quote(str(folder), safe='')}"


def open_new_session(prompt: str, folder: Path, timeout: float) -> None:
    """Open a new session in the Claude desktop app, at the address of `new_session_url`. A page of the
    dashboard cannot open the address itself, because the browser pane of the app drops an address that
    starts with `claude://`."""
    _open_address(new_session_url(prompt, folder), timeout)


def open_in_app(session_id: str, timeout: float) -> None:
    """Open the session in the Claude desktop app, at the address of `resume_url`. The CLI's own
    `claude --desktop --resume` refuses without a terminal, such as in a command of a Claude session, and
    without a sign-in of the CLI. A machine without the app raises `YesMergeError`."""
    _open_address(resume_url(session_id), timeout)


def _open_address(address: str, timeout: float) -> None:
    """Open `address` with the program of the platform that opens an address."""
    match current_platform():
        case "macos":
            run(("open", address), timeout)
        case "windows":
            run_allowing_exits(("explorer", address), timeout, Path.home(), _EXPLORER_EXITS)
        case "linux" | "wsl":
            run(("xdg-open", address), timeout)


def has_banner() -> bool:
    """Whether the platform shows a banner. A scheduled job on Linux or WSL2 can run before any
    desktop session exists, so a banner there would fail at each pass."""
    return current_platform() in ("macos", "windows")


def show_banner(text: str, timeout: float) -> None:
    """Show the banner, and wait for a failure within `timeout` and at most `BANNER_TIMEOUT_SECONDS`."""
    run_or_leave_running(_banner_command(text), min(timeout, BANNER_TIMEOUT_SECONDS))


def _banner_command(text: str) -> tuple[str, ...]:
    """The banner's command of the platform. Raises on a platform that `has_banner` excludes."""
    match current_platform():
        case "macos":
            return ("osascript", *_BANNER_SCRIPT, "--", text)
        case "windows":
            return ("powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", _toast_script(text))
        case platform:
            raise ValueError(f"the platform {platform} shows no banner")


def _toast_script(text: str) -> str:
    """The toast script with `text`, in the base64 of UTF-16 that `-EncodedCommand` reads. The
    script's first line reads the text from base64, whose letters cannot end the quoted string, so
    that no text is ever part of the script's code."""
    encoded_text = base64.b64encode(text.encode()).decode()
    text_line = f"$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{encoded_text}'))"
    return base64.b64encode(f"{text_line}\n{_TOAST_SCRIPT}".encode("utf-16-le")).decode()


def reveal_path(path: Path, timeout: float) -> None:
    """Show the path selected in the file manager. On Linux and WSL2, open its parent folder."""
    match current_platform():
        case "macos":
            run(("open", "-R", str(path)), timeout)
        case "windows":
            run_allowing_exits(("explorer", "/select,", str(path)), timeout, path.parent, _EXPLORER_EXITS)
        case "linux" | "wsl":
            run(("xdg-open", str(path.parent)), timeout)


def open_in_editor(path: Path, editor_command: Sequence[str], timeout: float) -> None:
    """Open the folder at `path` in the editor that `editor_command` starts."""
    run((*editor_command, str(path)), timeout)


def archive_state(transcript: Path) -> bool | None:
    """Whether the mark beside `transcript` says that its session is archived, or None without a mark.
    The app writes a mark that says not archived when the human unarchives the session. A mark in
    another form counts as not archived, so that the caller leaves the session as it is. A failed
    read raises `YesMergeError`."""
    mark = _archive_mark(transcript)
    try:
        return _Mark.model_validate_json(mark.read_bytes()).archived
    except FileNotFoundError:
        return None
    except ValidationError:
        return False
    except OSError as error:
        raise YesMergeError(f"the archive mark {mark} could not be read: {error}") from error


def opened_in_app(transcript: Path) -> bool:
    """Whether the human opened or renamed the session of `transcript` in the Claude app, as the title
    file beside the transcript shows."""
    return (_session_folder(transcript) / _TITLE_FILE).exists()


def mark_archived(transcript: Path, at: datetime) -> bool:
    """Write beside `transcript` a mark that its session is archived until `_MARK_LASTS` after `at`, in
    the form in which the SDK writes a mark. A mark that exists stays as it is, also a mark of the human's unarchive. The mark goes into
    place by a hard link, which the system refuses when a mark exists. So a mark that another program
    writes at the same moment is never overwritten. Returns whether the mark was written. A failed
    write raises `YesMergeError`."""
    mark = _archive_mark(transcript)
    text = json.dumps({"archived": True, "at": (at + _MARK_LASTS).isoformat(), "by": _MARK_WRITER})
    try:
        mark.parent.mkdir(mode=_MARK_FOLDER_MODE, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=mark.parent, delete=False) as draft:
            draft.write(text)
        try:
            os.link(draft.name, mark)
        except FileExistsError:
            return False
        finally:
            Path(draft.name).unlink()
    except OSError as error:
        raise YesMergeError(f"the archive mark {mark} could not be written: {error}") from error
    return True


def _archive_mark(transcript: Path) -> Path:
    return _session_folder(transcript) / _ARCHIVE_MARK


def _session_folder(transcript: Path) -> Path:
    """The folder of the archive mark and the title file of the session of `transcript`, in the long-path
    form of Windows. The name of the folder of the transcript holds the whole path of the session's
    project folder, so the path of the mark can pass 260 characters."""
    return long_path(transcript.parent / transcript.stem)
