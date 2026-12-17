"""The desktop origin: a banner, through `osascript` on macOS and a PowerShell toast on Windows, a
path shown in the file manager, a folder opened in the editor, and the address that opens a session
in the Claude desktop app. Linux and WSL2 show no banner."""

import base64
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

from yesmerge.origins.command import run, run_allowing_exits, run_or_leave_running
from yesmerge.platform import current_platform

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


def resume_url(session_id: str) -> str:
    """The address at which the Claude desktop app imports the session's transcript and opens the
    session. The app cannot resume a session while a background process of the session lives."""
    return f"claude://resume?session={quote(session_id, safe='')}"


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
