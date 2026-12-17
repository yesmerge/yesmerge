"""The kind of a work item, which the history shows: the plan and the backlog issue of its branch,
the backlog issue of its branch, or ad hoc."""

import re

from yesmerge.models.work import BACKLOG_BRANCH_PREFIX

_BACKLOG_BRANCH = re.compile(rf"{BACKLOG_BRANCH_PREFIX}(?P<issue>\d+)")
_AD_HOC = "ad hoc"


def backlog_branch(issue: int) -> str:
    """The branch of the work on backlog issue `issue`."""
    return f"{BACKLOG_BRANCH_PREFIX}{issue}"


def issue_plan_name(parent: int, title: str | None) -> str:
    """The name of the plan that parent issue `parent` groups, `#<parent> <title>`, or `#<parent>` when
    the title is unknown."""
    return f"#{parent}" if title is None else f"#{parent} {title}"


def backlog_issue(branch: str) -> int | None:
    """The issue of a backlog branch, `backlog/<n>`, or None for any other branch."""
    match = _BACKLOG_BRANCH.fullmatch(branch)
    return None if match is None else int(match["issue"])


def kind_of(branch: str, plan: str | None) -> str:
    """The kind of the work item on `branch`. `plan` is `#<parent> <title>` of the parent of the
    branch's backlog issue, or None. The kind is `<plan>/#<n>` for a branch `backlog/<n>` with a plan,
    `issue #<n>` for a branch `backlog/<n>` without one, and ad hoc for every other branch."""
    issue = backlog_issue(branch)
    if issue is None:
        return _AD_HOC
    return f"issue #{issue}" if plan is None else f"{plan}/#{issue}"
