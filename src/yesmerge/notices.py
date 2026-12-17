"""The notices: one desktop banner on macOS and Windows, one Slack line and one ntfy message about an
item that waits for the human, once per item. The deletion of the item's row lets a later return of
the item send again. The class of a notice sets the ntfy priority, and so the sound that the
human's phone plays. A send that failed gives the claim back, so the next run sends every channel
again, the banner included.
The commands and the Stop hook send their notices through this module, so that no hook imports a
command module."""

import shlex
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from yesmerge import config
from yesmerge.config.files import first_dotenv_value
from yesmerge.domain.display import cut_text
from yesmerge.models import Project, YesMergeError
from yesmerge.models.notice_clocks import NoticeClaim
from yesmerge.models.notices import (
    NTFY_PRIORITIES,
    NTFY_TOPIC_VARIABLE,
    SLACK_CHANNEL_VARIABLES,
    Notice,
    NoticeClass,
)
from yesmerge.origins import desktop, ntfy, slack
from yesmerge.origins.webhooks import RetryLaterError
from yesmerge.project import AttentionSection, load_project_config
from yesmerge.store.connection import Connection
from yesmerge.store.logs import LogLevel, append_log_line
from yesmerge.store.notice_clocks import claim_notice_once, release_notice_claim

#: The log of every send that failed, `notices-<year>-<month>.jsonl`.
NOTICES_LOG = "notices"
#: The longest line of an ntfy message, so that the phone shows the line whole. Slack and the banner
#: get the full text.
NTFY_LINE_CHARACTERS = 200

Channel = Literal["banner", "Slack line", "ntfy message"]


class _FailedSend(BaseModel):
    repo: str
    item_key: str
    channel: Channel
    error: str


def send_notice(  # noqa: PLR0913 -- a bundle of the connection, the project and the timeout would serve this one sender alone
    connection: Connection, project: Project, notice: Notice, timeout: float
) -> bool:
    """When no notice of the item went out yet, claim the item, show the banner on macOS and
    Windows, post the Slack line and the ntfy message when their URLs are set, and print what went
    out. When a send failed, give the claim back. A later notice of the item goes only after the
    deletion of the item's row. Return False when a send failed, and without a claim when the notice
    has no channel, such as on Linux without a Slack webhook and an ntfy topic. A missing Slack
    webhook beside another channel is no failed send. Print a line about it on standard error, so
    that the caller, such as the worker of a weekly report, learns that no Slack channel got it."""
    sends = _sends(project, notice, timeout)
    claim = claim_notice_once(connection, project.id, notice.item_key, datetime.now(UTC))
    if claim is None:
        print(f"{notice.item_key}: its notice went out already")
        return True
    if not sends:
        print(
            f"{notice.item_key}: this platform shows no banner, and found no Slack webhook and no ntfy topic, so the"
            f" notice reaches no channel; `{_doctor_command(project)}` shows each variable that it finds",
            file=sys.stderr,
        )
        release_notice_claim(connection, claim)
        return False
    if "Slack line" not in sends:
        print(
            f"{notice.item_key}: found no Slack webhook in {SLACK_CHANNEL_VARIABLES[notice.notice_class]}, so the"
            f" notice reaches no Slack channel; `{_doctor_command(project)}` shows each Slack variable that it finds",
            file=sys.stderr,
        )
    return _send_claimed(connection, project, claim, sends)


def _doctor_command(project: Project) -> str:
    """The doctor command of the project's primary checkout. A runner pass sends the notices of every
    project from one folder, so the command names the checkout in place of `.`."""
    return f"yesmerge doctor --project {shlex.quote(str(project.primary_checkout))}"


def _sends(project: Project, notice: Notice, timeout: float) -> dict[Channel, Callable[[], None]]:
    """The banner when the platform shows one, the Slack line when a webhook is set, and the ntfy
    message when a topic is set. The lookups share one read of `yesmerge.toml` and one read of the
    machine config."""
    files = notice_files(project.primary_checkout, load_project_config(project.primary_checkout).attention)
    sends: dict[Channel, Callable[[], None]] = {}
    if desktop.has_banner():
        sends["banner"] = partial(desktop.show_banner, notice.text, timeout)
    if (url := webhook_url(files, notice.notice_class)) is not None:
        sends["Slack line"] = partial(slack.post_line, url, notice, timeout)
    if (topic := ntfy_topic_url(files)) is not None:
        sends["ntfy message"] = partial(ntfy.publish, topic, ntfy_message(project, notice), timeout)
    return sends


def ntfy_message(project: Project, notice: Notice) -> ntfy.NtfyMessage:
    """The class and the repository as the title, the first line of the text cut to
    `NTFY_LINE_CHARACTERS`, the priority of the class, and the page that a tap opens: the session
    link, so that the phone opens the session in the Claude app, else the notice's link."""
    first_line = notice.text.strip().split("\n", 1)[0]
    tapped = notice.session_link or notice.link
    return ntfy.NtfyMessage(
        title=f"{notice.notice_class}: {project.repo}",
        line=cut_text(first_line, NTFY_LINE_CHARACTERS),
        priority=NTFY_PRIORITIES[notice.notice_class],
        click=None if tapped is None else tapped.url,
    )


def _send_claimed(  # noqa: PLR0913
    connection: Connection, project: Project, claim: NoticeClaim, sends: dict[Channel, Callable[[], None]]
) -> bool:
    """Run each send of the claimed item and print what went out. When a send failed, give the claim
    back, so that the next run sends every channel again. Return False when a send failed."""
    item_key = claim.item_key
    sent = [channel for channel, send in sends.items() if _send_and_log_failure(project, item_key, channel, send)]
    if sent:
        print(f"{item_key}: sent the {' and the '.join(sent)}")
    if len(sent) == len(sends):
        return True
    release_notice_claim(connection, claim)
    print(f"{item_key}: {'a send failed' if sent else 'nothing went out'}, so the next run tries again")
    return False


@dataclass(frozen=True)
class NoticeFiles:
    """The dotenv files where a project's notices find their URLs: the file of the project's
    `[attention]`, which overrides, and the machine's `[notices] environment_file`, which every
    project shares."""

    attention: AttentionSection
    project_file: Path | None
    machine_file: Path


def notice_files(primary_checkout: Path, attention: AttentionSection) -> NoticeFiles:
    """The project's file, which `[attention] webhook_env_file` names relative to the primary
    checkout, and the machine's file, read from the machine config when the call runs."""
    project_file = None if attention.webhook_env_file is None else primary_checkout / attention.webhook_env_file
    return NoticeFiles(attention, project_file, config.load_machine_config().notices.environment_file)


def webhook_url(files: NoticeFiles, notice_class: NoticeClass) -> str | None:
    """The webhook of the Slack channel of the class, as `channel_webhook_url` finds it."""
    return channel_webhook_url(files, SLACK_CHANNEL_VARIABLES[notice_class])


def channel_webhook_url(files: NoticeFiles, channel_variable: str) -> str | None:
    """The URL of the environment variable `YESMERGE_SLACK_WEBHOOK_URL`, else of the variable of the
    Slack channel, such as `SLACK_YESMERGE_WEBHOOK_URL`, in the project's file, then in the machine's
    file. Else the URL of the first variable of `[attention] webhook_variables` that the project's
    file sets. None when none gives one. The machine's channel wins over `webhook_variables`, because
    a project's own alert webhook may sit in that list."""
    return (
        slack.webhook_url()
        or _project_value(files, [channel_variable])
        or first_dotenv_value(files.machine_file, [channel_variable])
        or _project_value(files, files.attention.webhook_variables)
    )


def ntfy_topic_url(files: NoticeFiles) -> str | None:
    """The URL of the environment variable `YESMERGE_NTFY_TOPIC_URL`, else of the first variable of `[attention] ntfy_variables` that the project's file sets, else of
    `NTFY_TOPIC_URL` of the machine's file. None when none gives one."""
    return (
        ntfy.topic_url()
        or _project_value(files, files.attention.ntfy_variables)
        or first_dotenv_value(files.machine_file, [NTFY_TOPIC_VARIABLE])
    )


def missing_notice_variables(files: NoticeFiles) -> list[str]:
    """The variable of each Slack channel that finds no webhook, and `NTFY_TOPIC_URL` when no ntfy
    topic is found. An empty list when every notice reaches its Slack channel and the ntfy app."""
    missing = [
        variable
        for variable in sorted(set(SLACK_CHANNEL_VARIABLES.values()))
        if channel_webhook_url(files, variable) is None
    ]
    if ntfy_topic_url(files) is None:
        missing.append(NTFY_TOPIC_VARIABLE)
    return missing


def _project_value(files: NoticeFiles, variables: Sequence[str]) -> str | None:
    """The value of the first of the variables that the project's file sets. None when the project
    names no such file."""
    if files.project_file is None:
        return None
    return first_dotenv_value(files.project_file, variables)


def _send_and_log_failure(project: Project, item_key: str, channel: Channel, send: Callable[[], None]) -> bool:  # noqa: PLR0913
    """Whether the send went out. A failed send goes to the notices log and to standard error. The
    next run sends again, so a failed Slack line or ntfy message that a later send can repair goes to
    the log at level WARNING, and every other failure at level ERROR."""
    try:
        send()
    except YesMergeError as error:
        failure = _FailedSend(repo=project.repo, item_key=item_key, channel=channel, error=str(error))
        level: LogLevel = "WARNING" if isinstance(error, RetryLaterError) else "ERROR"
        append_log_line(NOTICES_LOG, datetime.now(UTC), level, failure)
        print(f"{item_key}: the {channel} failed: {error}", file=sys.stderr)
        return False
    return True
