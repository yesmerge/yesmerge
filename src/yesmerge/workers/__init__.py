"""What the tool carries for its workers: the settings file of every worker and of a Claude
reviewer, and the prompts of a backlog issue, a resumed PR and a direction issue, filled from the
templates of `yesmerge.prompts`. A backlog issue's prompt adds the paragraph of a production-check
issue or of the checkup issue when the title marks one, the issue's parent issue, and the items that
its `after` line names. A resume puts before the prompt the comments that arrived since the resumed session's last
prompt. A launch without a prompt of its own, on the branch of a PR that holds the human's yes, puts
the paragraph of the yes before the prompt. The three task prompts end with the rules that every
worker follows. The templates name no path of a project."""

from collections.abc import Mapping, Sequence
from pathlib import Path

from yesmerge.domain.backlog import CHECKUP_TITLE, UNDONE_STATES
from yesmerge.domain.deliveries import is_production_check_title
from yesmerge.domain.markdown import markdown_quote
from yesmerge.models.github import (
    BranchPullRequest,
    Comment,
    DiffComment,
    HumanMarks,
    Issue,
    NamedItemState,
    PullRequestReview,
    author_and_time,
    writer,
)
from yesmerge.prompts import filled_prompt

_FOLDER = Path(__file__).parent
#: The settings file that every worker starts with.
SETTINGS_FILE = _FOLDER / "settings.json"
#: The settings file of a Claude reviewer of the `independent-review` skill.
REVIEWER_SETTINGS_FILE = _FOLDER / "reviewer_settings.json"
#: The settings file of a Claude run of the direction check: the reads of a reviewer, and no edit
#: and no filing. Both files allow the reads of every agent run: the logs, the database, the source
#: with its git history, and the web.
CHALLENGER_SETTINGS_FILE = _FOLDER / "challenger_settings.json"


def backlog_issue_prompt(number: int, issue: Issue, branch: str, named: Mapping[int, NamedItemState]) -> str:  # noqa: PLR0913
    """The prompt of backlog issue `number`, read as `issue`, with the issue's title and writer, the
    paragraph of a production-check issue or of the checkup issue when its title marks one, the issue's
    parent issue when the issue has one, and one line for each item that its `after` line names, which says how the item
    closed."""
    paragraphs = [_filled("backlog_issue", number=number, title=issue.title, writer=writer(issue), branch=branch)]
    if is_production_check_title(issue.title):
        paragraphs.append(_filled("production_check", number=number))
    if issue.title == CHECKUP_TITLE:
        paragraphs.append(_filled("checkup_issue", number=number))
    parent = _parent_name(issue)
    if parent is not None:
        paragraphs.append(_filled("parent_line", number=number, parent=parent))
    if named:
        lines = "\n".join(f"- #{item} {_named_item_words(state)}" for item, state in named.items())
        paragraphs.append(_filled("after_line", lines=lines))
    return _task_prompt(*paragraphs)


def _named_item_words(state: NamedItemState) -> str:
    """The words of a prompt line for an item of an `after` line in `state`: `still open` for an open
    item, `undone: <state>` for a state of `UNDONE_STATES`, and the state itself otherwise."""
    if state == "open":
        return "still open"
    return f"undone: {state}" if state in UNDONE_STATES else state


def _parent_name(issue: Issue) -> str | None:
    """The parent issue of `issue`, as `#<n>` in the same repository or as `<owner>/<name>#<n>` in
    another, or None without a parent."""
    if issue.outside_parent is not None:
        return str(issue.outside_parent)
    return None if issue.parent is None else f"#{issue.parent}"


def resumed_pull_request_prompt(pull: BranchPullRequest, branch: str) -> str:
    """The prompt of the open PR `pull` of `branch`, with the PR's title and writer."""
    return _task_prompt(
        _filled("resumed_pull_request", number=pull.number, title=pull.title, writer=writer(pull), branch=branch)
    )


def direction_issue_prompt(number: int, issue: Issue, branch: str) -> str:
    """The prompt of direction issue `number`, read as `issue`, which a signal on one file filed, with the
    issue's title and writer."""
    return _task_prompt(
        _filled("direction_issue", number=number, title=issue.title, writer=writer(issue), branch=branch)
    )


def standing_yes_paragraph(number: int, issue_name: str | None) -> str:
    """The paragraph that a launch puts before the prompt when PR `number` holds the human's yes. The
    paragraph names the issue `issue_name`, such as `#40`, as the place of the yes, or the PR itself
    when `issue_name` is None."""
    given_on = "the pull request" if issue_name is None else f"issue {issue_name}"
    return _filled("standing_yes", number=number, given_on=given_on)


def after_the_new_comments(
    comments: Mapping[int, Sequence[Comment | DiffComment]], prompt: str, marks: HumanMarks
) -> str:
    """The prompt after the comments that arrived since a resumed session's last prompt, by the issue or
    the PR they are on, each quoted as `quoted_comment` quotes it. No comments leave the prompt as it is."""
    if not comments:
        return prompt
    quoted = [quoted_comment(number, comment, marks) for number, on_item in comments.items() for comment in on_item]
    return "\n\n".join((_filled("new_comments"), *quoted, prompt))


def quoted_comment(number: int, comment: Comment | DiffComment | PullRequestReview, marks: HumanMarks) -> str:
    """A comment or a review on issue or PR `number`, quoted whole with its author, its time and its
    link, and a diff comment with its file and line. A reply on a review thread needs the id that ends
    the link. A comment of the human's words in `marks` carries the mark of `comment_writer`."""
    kind = "Review" if isinstance(comment, PullRequestReview) else "Comment"
    writer_and_time = author_and_time(comment, marks)
    return f"{kind} on #{number}{_place(comment)} {writer_and_time}, {comment.url}\n\n{markdown_quote(comment.body)}"


def _place(comment: Comment | DiffComment | PullRequestReview) -> str:
    """Where on the PR's diff a diff comment sits, or nothing for a comment of a conversation or a review."""
    if not isinstance(comment, DiffComment):
        return ""
    line = comment.line if comment.line is not None else comment.original_line
    return f" at {comment.path}" if line is None else f" at {comment.path}:{line}"


def _task_prompt(*paragraphs: str) -> str:
    """The paragraphs, then the rules that every worker follows."""
    return "\n\n".join((*paragraphs, _filled("headless_rules")))


def _filled(template_name: str, **values: object) -> str:
    return filled_prompt(f"worker/{template_name}.md", **values).strip()
