"""A notice to the human: the item it is about, its text, and its class, which sets the ntfy
priority and so the sound that the human's phone plays."""

from enum import StrEnum

from yesmerge.models import FrozenModel


class NoticeClass(StrEnum):
    """How soon the human should act on a notice. The value opens the title of the ntfy message,
    before the repository."""

    #: Production or the runner is down, such as a CRITICAL log line or a signed-out gh.
    URGENT = "Urgent"
    #: Work waits for the human, such as a PR that waits for the yes or a capped branch.
    NEEDS_YOU = "Needs you"
    #: A failure ended, such as a production check that passes again.
    GOOD_NEWS = "Good news"
    #: A state that may need the human later, such as a stalled PR or a failed health source.
    WATCH = "Watch"
    #: A periodic report, such as the weekly health report.
    REPORT = "Report"


#: The ntfy priority of each class, from 5, the loudest, to 1. The human picks the sound of each
#: priority in the ntfy app. ntfy plays no sound at priorities 1 and 2, so only Watch is silent. A
#: report plays a sound, because its Slack channel stays muted.
NTFY_PRIORITIES: dict[NoticeClass, int] = {
    NoticeClass.URGENT: 5,
    NoticeClass.NEEDS_YOU: 4,
    NoticeClass.GOOD_NEWS: 3,
    NoticeClass.WATCH: 2,
    NoticeClass.REPORT: 3,
}

#: The dotenv variable that holds the webhook of the main Slack channel, such as `#yesmerge`.
YESMERGE_CHANNEL_VARIABLE = "SLACK_YESMERGE_WEBHOOK_URL"
#: The dotenv variable that holds the webhook of the reports channel, such as `#yesmerge-reports`.
REPORTS_CHANNEL_VARIABLE = "SLACK_YESMERGE_REPORTS_WEBHOOK_URL"
#: The dotenv variable that holds the URL of the ntfy topic, such as `https://ntfy.sh/<the topic>`.
NTFY_TOPIC_VARIABLE = "NTFY_TOPIC_URL"

#: The dotenv variable that holds the webhook of each class's Slack channel. Report goes to the
#: reports channel, and every other class to the main channel, so that a failure and its recovery
#: stand together. Every project shares the channels, because each line names its project.
SLACK_CHANNEL_VARIABLES: dict[NoticeClass, str] = {
    NoticeClass.URGENT: YESMERGE_CHANNEL_VARIABLE,
    NoticeClass.NEEDS_YOU: YESMERGE_CHANNEL_VARIABLE,
    NoticeClass.GOOD_NEWS: YESMERGE_CHANNEL_VARIABLE,
    NoticeClass.WATCH: YESMERGE_CHANNEL_VARIABLE,
    NoticeClass.REPORT: REPORTS_CHANNEL_VARIABLE,
}


class NoticeLink(FrozenModel):
    """The page that a notice opens, such as a PR on GitHub, and the name of the page, such as
    `PR #641`, which the Slack button shows."""

    name: str
    url: str


class Notice(FrozenModel):
    """One notice: the key of its item, such as `pr:641`, the full text that the banner and Slack
    show, its class, and the page that the notice opens, when it has one. The session link opens the
    session that waits for the human in the Claude app, when the app can open the session."""

    item_key: str
    text: str
    notice_class: NoticeClass
    link: NoticeLink | None = None
    session_link: NoticeLink | None = None
