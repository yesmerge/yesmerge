"""The Slack origin: one line posted to a Slack incoming webhook, and the webhook's URL from the
environment."""

import json
import os

from yesmerge.models.notices import Notice, NoticeLink
from yesmerge.origins.webhooks import WebhookPost, post

#: The environment variable that holds the webhook's URL. It wins over a project's dotenv file.
WEBHOOK_URL_VARIABLE = "YESMERGE_SLACK_WEBHOOK_URL"
#: The host of every Slack webhook.
_WEBHOOK_HOST = "hooks.slack.com"
#: The longest text of a Block Kit section. Slack refuses a longer one, and then the line with it.
_SECTION_TEXT_CHARACTERS = 3000


def webhook_url() -> str | None:
    """The URL of the environment variable. None when the variable is unset or empty."""
    return os.environ.get(WEBHOOK_URL_VARIABLE) or None


def post_line(url: str, notice: Notice, timeout: float) -> None:
    """Post the notice's text as one line, as `yesmerge.origins.webhooks.post` posts. A notice with a
    link or a session link also gets a button for each, which opens the page. The text then stays as
    the line that Slack's push notification shows."""
    payload: dict[str, object] = {"text": notice.text}
    links = [link for link in (notice.link, notice.session_link) if link is not None]
    if links:
        payload["blocks"] = _blocks(notice.text, links)
    headers = {"Content-Type": "application/json"}
    post(WebhookPost("the Slack webhook", _WEBHOOK_HOST, url, json.dumps(payload).encode(), headers), timeout)


def _blocks(text: str, links: list[NoticeLink]) -> list[dict[str, object]]:
    """The Block Kit blocks of a line with links: the text, cut to the longest text of a section,
    then one button per link, which opens the link."""
    section: dict[str, object] = {
        "type": "section",
        "text": {"type": "plain_text", "text": text[:_SECTION_TEXT_CHARACTERS]},
    }
    buttons = [
        {"type": "button", "text": {"type": "plain_text", "text": f"Open {link.name}"}, "url": link.url}
        for link in links
    ]
    return [section, {"type": "actions", "elements": buttons}]
