"""The text and the link of the notice of a stop for the human. The text names the repository, what
the stop waits on and the session, so that the human finds the session in the Claude app. The link
opens the PR or the issue of the stop on GitHub. The session link opens the session in the Claude
app."""

from typing import NamedTuple

from yesmerge.domain.display import cut_text
from yesmerge.domain.kinds import backlog_issue
from yesmerge.models.github import issue_url, pull_url
from yesmerge.models.notices import NoticeLink
from yesmerge.models.work import WorkItem

#: The longest session title that a notice shows, so that the line of the notice stays short.
SESSION_TITLE_CHARACTERS = 80
#: The page of a session that Remote Control reaches. The page opens the session in the Claude app,
#: on the phone and on the desktop.
REMOTE_CONTROL_URL = "https://claude.ai/code/{remote_control_id}"


class StopNotice(NamedTuple):
    """The text of a stop's notice, and the page that the notice opens, when the stop has one."""

    text: str
    link: NoticeLink | None


def session_name(session_id: str, title: str | None) -> str:
    """The session as a notice names it: its title in quotation marks, cut to
    `SESSION_TITLE_CHARACTERS`, or its id when the session has no title."""
    return session_id if title is None else f'"{cut_text(title, SESSION_TITLE_CHARACTERS)}"'


def session_link(remote_control_id: str) -> NoticeLink:
    """The link that opens the session with this Remote Control id in the Claude app."""
    return NoticeLink(name="the session", url=REMOTE_CONTROL_URL.format(remote_control_id=remote_control_id))


def approval_notice(repo: str, pr: int, session: str) -> StopNotice:
    """The notice of a stop that waits for the human's yes on PR `pr`, with the PR as its link."""
    link = _pr_link(repo, pr)
    return StopNotice(f"{repo}: {link.name} waits for your yes, in the session {session}", link)


def decision_notice(repo: str, work_item: WorkItem | None, session: str) -> StopNotice:
    """The notice of a stop that waits for the human's decision. `work_item` is the work item of the
    session's newest lease, or None for a session with no lease. The text names the work item's PR,
    else the backlog issue of its branch, else its branch, and the PR or the issue is the link."""
    if work_item is None:
        return StopNotice(f"{repo}: a decision waits for you, in the session {session}", None)
    link = _work_item_link(repo, work_item)
    subject = f"the branch {work_item.branch}" if link is None else link.name
    return StopNotice(f"{repo}: a decision on {subject} waits for you, in the session {session}", link)


def _work_item_link(repo: str, work_item: WorkItem) -> NoticeLink | None:
    """The PR of the work item, else the backlog issue of its branch. None for a branch of another
    kind without a PR."""
    if work_item.pr_number is not None:
        return _pr_link(repo, work_item.pr_number)
    if (issue := backlog_issue(work_item.branch)) is not None:
        return NoticeLink(name=f"issue #{issue}", url=issue_url(repo, issue))
    return None


def _pr_link(repo: str, pr: int) -> NoticeLink:
    return NoticeLink(name=f"PR #{pr}", url=pull_url(repo, pr))
