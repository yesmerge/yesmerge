"""The replacement of a stuck issue by a new issue. A stuck issue is an open backlog issue whose PR
merged and that nothing else holds back, such as an issue that a worker opened again after the merge.
The runner starts no worker on its branch, so a runner pass files a new issue in its place."""

from datetime import UTC, datetime

from yesmerge.cli.backlog import IssueClose, close_backlog_issue
from yesmerge.cli.gate import GateRun
from yesmerge.domain.backlog import (
    after_with_replacements,
    merged_pull_request_text,
    parse_body,
    with_after,
    with_replaces,
)
from yesmerge.models import FrozenModel
from yesmerge.models.approvals import HumanWords, NewIssueDecision
from yesmerge.models.github import NewIssue
from yesmerge.origins import github
from yesmerge.store.approvals import add_issue_decisions, newest_issue_row


class StuckIssue(FrozenModel):
    """A stuck issue, and its newest merged PR."""

    number: int
    merged_pr: int


def replace_the_stuck_issue(run: GateRun, stuck: StuckIssue) -> str:
    """File a new issue with the title, the body, the labels and the parent of the stuck issue, copy the
    human's newest yes or hold to it, name it in each `after` line of the open backlog that names the
    stuck issue, then close the stuck issue, and say so. The new issue waits for the stuck issue, and the
    close comes last, so no worker starts on a new issue that is not whole. The function goes on with an
    open issue that already replaces the stuck issue, so the next pass finishes a replacement that failed
    halfway. The function reads the backlog live, because the replacement of another stuck issue can have
    changed an `after` line. It leaves an issue as it is that closed since the pass read the backlog. It
    leaves also a sub-issue of a parent in another repository, because the GitHub App of one owner cannot
    write to the repository of another."""
    repo, timeout = run.project.repo, run.timeout
    issue = github.issue(repo, stuck.number, timeout)
    if issue.state == "closed":
        return f"#{stuck.number} closed meanwhile, so nothing replaces it"
    if issue.outside_parent is not None:
        return f"not replaced, a sub-issue of {issue.outside_parent}: {merged_pull_request_text(stuck.number, stuck.merged_pr)}"
    backlog = github.open_backlog_issues(repo, timeout)
    filed = next((other for other in backlog if parse_body(other.body).replaces == stuck.number), None)
    if filed is None:
        body = with_replaces(issue.body, stuck.number, stuck.merged_pr)
        new = github.create_issue(repo, NewIssue(title=issue.title, body=body, labels=issue.labels), timeout).number
    else:
        new = filed.number
    _copy_the_decision(run, stuck.number, new)
    if issue.parent is not None and (filed is None or filed.parent != issue.parent):
        github.make_sub_issue(repo, new, issue.parent, timeout)
    for other in backlog:
        after = parse_body(other.body).after
        if stuck.number in after and other.number != new:
            moved = after_with_replacements(after, stuck.number, (new,))
            github.edit_issue_body(repo, other.number, with_after(other.body, moved), timeout)
    close = IssueClose(
        reason="completed",
        comment=f"Closed: #{stuck.merged_pr} merged, and no worker starts on the branch of a merged PR. "
        f"#{new} replaces this issue for the steps that are left.",
        verb="replaced",
        text=f"#{new} takes the steps that #{stuck.merged_pr} left",
    )
    return close_backlog_issue(repo, timeout, stuck.number, close)


def _copy_the_decision(run: GateRun, stuck: int, new: int) -> None:
    """Copy the human's newest yes or hold on the stuck issue to the new issue, with its words, its
    time and its items, so that the human answers once. The new issue keeps a decision that the human
    said no earlier, such as the copy of an earlier pass or a hold on the new issue itself."""
    newest = newest_issue_row(run.connection, run.project.id, stuck)
    kept = newest_issue_row(run.connection, run.project.id, new)
    if newest is None or (kept is not None and kept.said_at >= newest.said_at):
        return
    copied = NewIssueDecision(
        message=HumanWords(said_at=newest.said_at, words=newest.words, said_in_session=newest.said_in_session),
        project_id=run.project.id,
        issue_numbers=(new,),
        decision=newest.decision,
        items=newest.items,
        source=newest.source,
        recorded_at=datetime.now(UTC),
    )
    add_issue_decisions(run.connection, [copied])
