"""`yesmerge attention`: the items that wait for the human. Each command acts on the project whose
repository holds the current folder, and names its item by its key, or a decision by the session
that waits at it."""

from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.models import YesMergeError
from yesmerge.models.notice_clocks import stop_item_key
from yesmerge.models.notices import Notice, NoticeClass, NoticeLink
from yesmerge.notices import send_notice
from yesmerge.store.notice_clocks import decision_key


def notify(  # noqa: PLR0913 -- a bundle of the five arguments would serve only this one command
    key: str | None, session_id: str | None, text: str, notice_class: NoticeClass | None, link: str | None
) -> int:
    """Send the item's notice, once per item. Each notice starts with the project's repository, because
    every project shares the Slack channels and the banner. The item of a decision is one stop of the named
    session, named by the text, so a new text sends a new notice. The notice of a decision ends with
    the key the session resolves to, which names the branch of its newest lease, and has the class
    Needs you. The notice of a key has the class Report, because the prompts that name a key send
    the weekly reports. A given class replaces either default, so that the human can hear the sound
    of each class. A link, which only a notice of a key takes, opens the report: Slack shows the
    button "Open the report", and a tap on the ntfy message opens the link. Exits 1 when a send
    failed."""
    if link is not None and session_id is not None:
        raise YesMergeError("--link names the report of a key, so a notice of --session takes no --link")
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        project_text = f"{project.repo}: {text}"
        if session_id is not None:
            waits_for = decision_key(connection, project.id, session_id)
            item_key = stop_item_key(waits_for, text)
            notice = Notice(
                item_key=item_key,
                text=f"{project_text} ({waits_for})",
                notice_class=notice_class or NoticeClass.NEEDS_YOU,
            )
        elif key is not None:
            notice = Notice(
                item_key=key,
                text=project_text,
                notice_class=notice_class or NoticeClass.REPORT,
                link=None if link is None else NoticeLink(name="the report", url=link),
            )
        else:
            raise AssertionError("argparse let a command through with neither a key nor a session")
        return 0 if send_notice(connection, project, notice, timeout) else 1
