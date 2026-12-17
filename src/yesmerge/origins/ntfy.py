"""The ntfy origin: one message published to an ntfy topic, and the topic's URL from the environment.
The topic's name is a secret, because anyone who knows it can read and publish its messages."""

import os
from dataclasses import dataclass

from yesmerge.origins.webhooks import WebhookPost, post

#: The environment variable that holds the topic's URL, such as `https://ntfy.sh/<the topic>`. It
#: wins over a project's dotenv file.
TOPIC_URL_VARIABLE = "YESMERGE_NTFY_TOPIC_URL"
#: The host of the public ntfy server.
_SERVER_HOST = "ntfy.sh"


@dataclass(frozen=True)
class NtfyMessage:
    """What the phone shows: the title, the line, and the priority from 1 to 5, which picks the
    sound. A tap on the message opens `click`, when the message has a link."""

    title: str
    line: str
    priority: int
    click: str | None = None


def topic_url() -> str | None:
    """The URL of the environment variable. None when the variable is unset or empty."""
    return os.environ.get(TOPIC_URL_VARIABLE) or None


def publish(url: str, message: NtfyMessage, timeout: float) -> None:
    """Publish the message to the topic, as `yesmerge.origins.webhooks.post` posts. The title goes in
    a header, so it must be ASCII text. So does the link, in the header `Click`."""
    headers = {
        "Content-Type": "text/plain; charset=utf-8",
        "Title": message.title,
        "Priority": str(message.priority),
    }
    if message.click is not None:
        headers["Click"] = message.click
    post(WebhookPost("the ntfy topic", _SERVER_HOST, url, message.line.encode(), headers), timeout)
