"""What `origins.github` reads from GitHub and writes there: pull requests, branches, issues, labels
and comments."""

import re
from collections.abc import Sequence
from datetime import UTC
from typing import Annotated, Literal, Protocol, Self, cast

from pydantic import AliasPath, AwareDatetime, BeforeValidator, ConfigDict, Field, PositiveInt, model_validator

from yesmerge.models import FrozenModel

#: A tier label is this prefix and the tier's name, such as `tier:auto`.
TIER_LABEL_PREFIX = "tier:"
#: The mark, the label that makes an open issue a backlog issue.
BACKLOG_LABEL = "backlog"


def pull_url(repo: str, number: int) -> str:
    """The page of PR `number` of `repo` on GitHub."""
    return f"https://github.com/{repo}/pull/{number}"


#: A PR as a command or a plan names it: a number, or `<owner>/<repo>#<number>` for a PR of another
#: repository.
PULL_REFERENCE_FORM = "a number or <owner>/<repo>#<number>"
_PULL_REFERENCE = re.compile(r"(?:(?P<repo>[\w.-]+/[\w.-]+)#)?(?P<number>\d+)")


#: The role of the author of an issue, a PR, a comment or a review, by GitHub's field
#: `author_association`.
AuthorRole = Literal[
    "OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "FIRST_TIMER", "MANNEQUIN", "NONE"
]
#: The login under which GitHub shows the text of a deleted account.
GHOST_LOGIN = "ghost"


class _GithubAnswer(FrozenModel):
    """A model whose aliases name GitHub's keys. The model reads a field by its own name too, the
    name under which the GitHub cache stores the field."""

    model_config = ConfigDict(validate_by_name=True)


class _GithubLabel(FrozenModel):
    """A label as GitHub's answer holds it, of which YesMerge reads the name."""

    name: str


def _label_names(labels: object) -> object:
    """The names of GitHub's label objects. The names alone, as the GitHub cache stores them, pass as they are."""
    if not isinstance(labels, list | tuple):
        return labels
    return [
        label if isinstance(label, str) else _GithubLabel.model_validate(label).name
        for label in cast(Sequence[object], labels)
    ]


#: The names of a PR's or an issue's labels, from GitHub's label objects or from the names.
type LabelNames = Annotated[tuple[str, ...], BeforeValidator(_label_names)]


class PullReference(FrozenModel):
    """A PR as a command or a plan names it. `repo` names the repository that holds the PR, or None
    for the repository at hand: the plan's own, or the one that holds the current folder."""

    repo: str | None = None
    number: PositiveInt

    @model_validator(mode="before")
    @classmethod
    def _from_text(cls, value: object) -> object:
        """The fields of the text a plan or a command gives."""
        if not isinstance(value, str):
            return value
        match = _PULL_REFERENCE.fullmatch(value)
        if match is None:
            raise ValueError(f"a PR is {PULL_REFERENCE_FORM}, not {value}")
        return match.groupdict()


class IssueReference(FrozenModel):
    """An issue of any repository, by the repository's `owner/name` and the number."""

    repo: str
    number: PositiveInt

    def __str__(self) -> str:
        return f"{self.repo}#{self.number}"

    def name_in(self, repo: str) -> str:
        """The issue as a text of `repo` links it: `#<n>` for an issue of `repo`, and `<owner>/<name>#<n>`
        for an issue of another repository, since its bare number would link to the issue of that number
        in `repo`."""
        return f"#{self.number}" if same_repository(self.repo, repo) else str(self)


def same_repository(first: str, second: str) -> bool:
    """Whether the two `owner/name` names name one repository. GitHub reads the names without case."""
    return first.casefold() == second.casefold()


def issue_url(repo: str, number: int) -> str:
    """The page of issue `number` of `repo` on GitHub."""
    return f"https://github.com/{repo}/issues/{number}"


PullRequestState = Literal["OPEN", "CLOSED", "MERGED"]
#: GitHub computes `MERGEABLE` or `CONFLICTING` lazily. `UNKNOWN` means it has not finished, and
#: it stays `UNKNOWN` for a PR that is closed or merged.
Mergeable = Literal["MERGEABLE", "CONFLICTING", "UNKNOWN"]
#: GitHub's `mergeStateStatus`, which also reads the rules of the base branch, such as the required
#: checks of a ruleset. `BLOCKED` means that a rule blocks the merge, and `BEHIND` means that a rule
#: needs the branch up to date with its base.
MergeState = Literal["BEHIND", "BLOCKED", "CLEAN", "DIRTY", "DRAFT", "HAS_HOOKS", "UNKNOWN", "UNSTABLE"]


class OpenPullRequest(FrozenModel):
    """One open PR, with what a later read compares to see that it changed."""

    number: int
    title: str
    head_branch: str
    head_sha: str
    draft: bool
    labels: tuple[str, ...]
    created_at: AwareDatetime
    updated_at: AwareDatetime
    #: The login and the role of the account that opened the PR.
    author: str
    author_role: AuthorRole


class OpenPullRequests(FrozenModel):
    """Every open PR of a repository, and the name of its default branch."""

    default_branch: str
    pull_requests: tuple[OpenPullRequest, ...]


class PullRequest(_GithubAnswer):
    """One PR in any state. `merge_sha` and `merged_at` are None until the PR merges."""

    number: int
    title: str
    #: The first line is the intake line.
    body: str
    state: PullRequestState
    draft: bool = Field(validation_alias="isDraft")
    head_branch: str = Field(validation_alias="headRefName")
    head_sha: str = Field(validation_alias="headRefOid")
    #: The branch the PR merges into.
    base_branch: str = Field(validation_alias="baseRefName")
    labels: LabelNames
    mergeable: Mergeable
    merge_state: MergeState = Field(validation_alias="mergeStateStatus")
    #: GitHub gives `mergeCommit` as null before the merge.
    merge_sha: str | None = Field(default=None, validation_alias=AliasPath("mergeCommit", "oid"))
    merged_at: AwareDatetime | None = Field(validation_alias="mergedAt")
    #: The login of the account that opened the PR.
    author: str
    author_role: AuthorRole = Field(validation_alias="authorAssociation")

    @model_validator(mode="after")
    def _merged_with_a_merge_commit(self) -> Self:
        """A merged PR without a merge commit raises, because a guessed commit would send a
        delivery to verify the wrong deploy."""
        if self.state == "MERGED" and self.merge_sha is None:
            raise ValueError(f"GitHub reports PR #{self.number} merged and gives no merge commit")
        return self


class ClosedPullRequestTitle(_GithubAnswer):
    """A PR that merged or closed without a merge, with the title the history tab shows."""

    number: int
    title: str
    head_branch: str = Field(validation_alias="headRefName")
    #: None for a PR closed without a merge.
    merged_at: AwareDatetime | None = Field(validation_alias="mergedAt")
    closed_at: AwareDatetime = Field(validation_alias="closedAt")
    #: The login and the role of the account that opened the PR.
    author: str
    author_role: AuthorRole = Field(validation_alias="authorAssociation")


#: The status GitHub gives a file that a pull request deletes.
REMOVED_STATUS = "removed"
#: The status GitHub gives a file that a pull request changes in place, neither added, removed nor renamed.
MODIFIED_STATUS = "modified"
#: The status GitHub gives a file that a pull request adds.
ADDED_STATUS = "added"


#: The part of a page's URL that marks the summary of a PR's review.
REVIEW_MARK = "#pullrequestreview"


class PostedText(_GithubAnswer):
    """One text that an account posted to a repository: an issue or a PR with its title and its body,
    or a comment or the summary of a review with its body. `place` is the text's page on GitHub, and
    `route` is the URL of GitHub's REST API that edits the text."""

    place: str = Field(validation_alias="html_url")
    route: str = Field(validation_alias="url")
    author: str = Field(validation_alias=AliasPath("user", "login"))
    title: str | None = None
    body: str | None = None

    @property
    def texts(self) -> tuple[str, ...]:
        """The title and the body that the text holds, without a missing one."""
        return tuple(text for text in (self.title, self.body) if text)

    @property
    def kind(self) -> str:
        """What the text is, as its page's URL shows it."""
        marks = (
            ("#issuecomment", "comment"),
            ("#discussion_r", "review comment"),
            (REVIEW_MARK, "review summary"),
            ("/pull/", "PR"),
        )
        return next((kind for mark, kind in marks if mark in self.place), "issue")


class ChangedFile(_GithubAnswer):
    path: str = Field(validation_alias="filename")
    additions: int
    deletions: int
    status: str
    #: The path before a rename. A rename out of a folder changes that folder too. GitHub gives
    #: `previous_filename` only for a rename.
    previous_path: str | None = Field(default=None, validation_alias="previous_filename")


#: The conclusion of a check run that ended green.
GREEN_CONCLUSION = "success"


class CheckRun(_GithubAnswer):
    """The newest run of one check of one check suite at a commit, such as one job of a GitHub Actions
    workflow. A job of a matrix runs once per value of the matrix, under a name such as
    `tests (ubuntu-latest)`. A push and a pull request each start a check suite, so one commit can hold
    two runs of one name."""

    name: str
    status: str
    #: None while the run has not ended.
    conclusion: str | None


class Comparison(FrozenModel):
    """Two commits as GitHub compares them: their merge base, the paths that differ between the merge
    base and the second commit, and the message of each commit that only the second commit contains."""

    merge_base: str
    paths: tuple[str, ...]
    messages: tuple[str, ...]


class ReviewThread(FrozenModel):
    id: str
    resolved: bool
    #: Empty when the thread's first comment was deleted.
    first_comment: str
    #: The id of the first comment, which ends the URL of a comment on the diff. None when the first comment was deleted.
    first_comment_id: int | None
    #: The login and the role of the author of the first comment. None when the first comment was deleted.
    first_comment_author: str | None
    first_comment_author_role: AuthorRole | None
    #: The comments of the thread by a trusted author, the first comment and each reply, among the
    #: first 100 comments of the thread.
    trusted_comment_count: int


class BranchPullRequest(FrozenModel):
    """A PR of any state whose head is a given branch."""

    number: int
    title: str
    draft: bool
    created_at: AwareDatetime
    closed_at: AwareDatetime | None
    merged_at: AwareDatetime | None
    #: The login and the role of the account that opened the PR.
    author: str
    author_role: AuthorRole


class Branch(FrozenModel):
    """Whether a branch exists on GitHub, and the PRs whose head it is."""

    exists: bool
    pull_requests: tuple[BranchPullRequest, ...]


class SubIssueCount(FrozenModel):
    """GitHub's count of an issue's sub-issues: all of them, and the closed ones, whether done or not."""

    total: int
    closed: int

    @property
    def open(self) -> int:
        return self.total - self.closed

    @property
    def closed_of_total(self) -> str:
        """The closed sub-issues of all, such as `2 of 5`."""
        return f"{self.closed} of {self.total}"


#: The count of an issue without sub-issues, and of a PR, which has none.
NO_SUB_ISSUES = SubIssueCount(total=0, closed=0)


class IssueSummary(FrozenModel):
    """An issue as a list of issues reads it."""

    number: int
    title: str
    body: str
    labels: tuple[str, ...]
    created_at: AwareDatetime
    #: The number of the issue's parent issue, of which the issue is a sub-issue. None without a parent.
    #: Required, so that a cached backlog that an older YesMerge wrote without the parent counts as missing.
    parent: int | None
    #: GitHub's count of the issue's sub-issues. Required for the same reason as `parent`.
    sub_issues: SubIssueCount
    #: The login and the role of the account that opened the issue. Required for the same reason as `parent`.
    author: str
    author_role: AuthorRole


class BacklogIssue(IssueSummary):
    """An open issue that carries the label `backlog`: an item of the backlog."""


class OpenItem(FrozenModel):
    """An open issue or an open PR, as the list of the open items reads it."""

    number: int
    title: str
    labels: tuple[str, ...]
    pull_request: bool
    #: The count of the issue's sub-issues. None for a PR.
    sub_issues: SubIssueCount | None = None
    #: The login and the role of the account that opened the issue or the PR.
    author: str
    author_role: AuthorRole
    #: Whether `trusted_author` of `origins.github` trusts the author. A stranger's item
    #: has `STRANGER_TEXT` as its title.
    trusted: bool = True


#: How a closed issue or PR closed, in the words of a worker's prompt.
Closing = Literal["merged", "closed without a merge", "closed as completed", "closed as not planned"]


#: The state of an issue or a PR that an `after` line names: open, how it closed, or gone from GitHub.
NamedItemState = Closing | Literal["open", "not on GitHub"]


#: Why an issue closed, as GitHub's `state_reason` reads it.
IssueCloseReason = Literal["not_planned", "completed"]


#: The issues of a list, by their state.
IssueState = Literal["open", "closed", "all"]


class ListedIssue(IssueSummary):
    """An issue in any state, with or without the label `backlog`. `closed_at` and `closing` are None while
    the issue is open."""

    #: The repository of the issue, such as `msoikis/devcycle`. A sub-issue may lie in another
    #: repository than its parent. Required for the same reason as `parent`.
    repo: str
    closed_at: AwareDatetime | None
    closing: Closing | None


class LabelList(FrozenModel):
    """The issues of one list of a label's issues, and whether every page of the answer came whole."""

    issues: tuple[ListedIssue, ...]
    #: False when GitHub left out a page of the answer, as `parse_label_list` decides.
    whole: bool


class Issue(FrozenModel):
    """One issue in any state. GitHub numbers issues and PRs alike, and reads a PR as an issue too."""

    title: str
    body: str
    created_at: AwareDatetime
    labels: tuple[str, ...]
    state: Literal["open", "closed"]
    pull_request: bool
    #: None while the issue or PR is open.
    closing: Closing | None
    #: When the issue or PR closed, or None while it is open.
    closed_at: AwareDatetime | None
    #: The number of the issue's parent issue. None without a parent, and for a PR.
    parent: int | None = None
    #: The parent issue when it lies in another repository. None without a parent, for a parent in the
    #: same repository, and for a PR.
    outside_parent: IssueReference | None = None
    #: GitHub's count of the issue's sub-issues.
    sub_issues: SubIssueCount = NO_SUB_ISSUES
    #: The login and the role of the account that opened the issue or the PR.
    author: str
    author_role: AuthorRole

    def parent_reference(self, repo: str) -> IssueReference | None:
        """The parent issue of this issue of `repo`, in `repo` or in another repository, or None without
        a parent."""
        if self.outside_parent is not None:
            return self.outside_parent
        return None if self.parent is None else IssueReference(repo=repo, number=self.parent)


class FiledIssue(FrozenModel):
    """An issue that YesMerge just opened: its number, and the login and the role of its author, the
    account that opened it."""

    number: int
    author: str
    author_role: AuthorRole


class PostedComment(FrozenModel):
    """A comment that YesMerge just posted: its id, and its text as GitHub holds it."""

    id: int
    body: str


class NewIssue(FrozenModel):
    title: str
    body: str
    labels: tuple[str, ...]
    #: The number of the issue that the new issue becomes a sub-issue of. None for no parent.
    parent: int | None = None


class Comment(_GithubAnswer):
    """A comment of a PR's or an issue's conversation, as against a review comment on a PR's diff."""

    id: int
    #: The comment's page on GitHub, a link that ends with `id`.
    url: str = Field(validation_alias="html_url")
    body: str
    author: str = Field(validation_alias=AliasPath("user", "login"))
    author_role: AuthorRole = Field(validation_alias="author_association")
    created_at: AwareDatetime


class DiffComment(_GithubAnswer):
    """A review comment on a PR's diff. A reply names the comment that starts its thread. GitHub
    leaves `in_reply_to_id` out of a comment that starts a thread, gives no `line` to a comment on a
    line the PR no longer changes, and gives no `original_line` to a comment on a file."""

    id: int
    #: The comment's page on GitHub, a link that ends with `id`.
    url: str = Field(validation_alias="html_url")
    in_reply_to_id: int | None = None
    path: str
    line: int | None
    #: The line at the commit the comment was posted on, which stays when a later commit changes the line.
    original_line: int | None = None
    body: str
    author: str = Field(validation_alias=AliasPath("user", "login"))
    author_role: AuthorRole = Field(validation_alias="author_association")
    created_at: AwareDatetime


class PullRequestReview(_GithubAnswer):
    """A submitted review of a PR, with the text that its reviewer wrote beside the review's comments
    on the diff. GitHub names the time of the submission `submitted_at`."""

    id: int
    #: The review's page on GitHub, a link that ends with `id`.
    url: str = Field(validation_alias="html_url")
    body: str
    author: str = Field(validation_alias=AliasPath("user", "login"))
    author_role: AuthorRole = Field(validation_alias="author_association")
    created_at: AwareDatetime = Field(validation_alias="submitted_at")


class DroppedItem(FrozenModel):
    """An item that a read left out because its author has an untrusted role, and the author's login and
    role. `id` is the number of an issue or a PR, the id of a comment or a review, or the id of the
    first comment of a review thread."""

    id: int
    author: str
    author_role: AuthorRole


class Authored(Protocol):
    """A GitHub item that names the login and the role of its author, such as an issue or a comment."""

    @property
    def author(self) -> str: ...

    @property
    def author_role(self) -> AuthorRole: ...


class DatedAuthored(Authored, Protocol):
    """A GitHub item that also names the time of its creation."""

    @property
    def created_at(self) -> AwareDatetime: ...


#: The mark of the writer that `HumanAccount.wrote` names, the only writer whose comments are the human's words.
HUMAN_MARK = "the human"


class HumanAccount(FrozenModel):
    """The human's own GitHub login, and the time from which only the human writes under it. Before
    `since`, the agents wrote under the same login. None means that they never did."""

    login: str
    since: AwareDatetime | None = None

    def wrote(self, item: DatedAuthored) -> bool:
        """Whether `item` is the human's own: its author is `login`, and it is not older than `since`.
        GitHub reads a login in any case, such as `Alice` for `alice`."""
        in_time = self.since is None or item.created_at >= self.since
        return in_time and item.author.casefold() == self.login.casefold()

    def since_words(self) -> str:
        """The time `since` as the words ` since <YYYY-MM-DD HH:MM:SS> UTC` after a noun, or nothing for None."""
        return "" if self.since is None else f" since {self.since.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"


def writer(item: Authored) -> str:
    """The writer of `item`'s text, as an agent reads it: `<login> (<role>)`, such as `alice (CONTRIBUTOR)`."""
    return f"{item.author} ({item.author_role})"


def marked_writer(item: DatedAuthored, human: HumanAccount | None) -> str:
    """The writer of `item`'s text, as `writer` gives it. The writer of an item that `human` wrote reads
    `<login> (<role>, the human)`."""
    if human is not None and human.wrote(item):
        return f"{item.author} ({item.author_role}, {HUMAN_MARK})"
    return writer(item)


#: The words beside `HUMAN_MARK` on a comment that `yesmerge answer` posted under the agents' login.
ANSWER_MARK = "checked by yesmerge answer"


class HumanMarks(FrozenModel):
    """What marks a comment as the human's words: the account `human` of the human, and each
    comment that `yesmerge answer` posted, by its id, with its text as GitHub held it after the post."""

    human: HumanAccount | None
    answers: dict[int, str]


def comment_writer(comment: Comment | DiffComment | PullRequestReview, marks: HumanMarks) -> str:
    """The writer of a comment, as `marked_writer` gives it for `marks.human`. A comment of a conversation
    that still holds the text of an answer of `marks` reads `<login> (<role>, the human, checked by
    yesmerge answer)`."""
    if isinstance(comment, Comment) and marks.answers.get(comment.id) == comment.body:
        return f"{comment.author} ({comment.author_role}, {HUMAN_MARK}, {ANSWER_MARK})"
    return marked_writer(comment, marks.human)


def author_and_time(comment: Comment | DiffComment | PullRequestReview, marks: HumanMarks | None = None) -> str:
    """The writer and the time of a comment, as an agent reads them:
    `by <login> (<role>) at <YYYY-MM-DD HH:MM> UTC`, with the mark of `comment_writer` for `marks`."""
    who = writer(comment) if marks is None else comment_writer(comment, marks)
    return f"by {who} at {comment.created_at.astimezone(UTC):%Y-%m-%d %H:%M} UTC"


class PullRequestComments(FrozenModel):
    """The comments of one PR: on its diff, and in its conversation."""

    on_diff: tuple[DiffComment, ...]
    conversation: tuple[Comment, ...]

    def oldest_first(self) -> list[Comment | DiffComment]:
        """The comments on the diff and in the conversation in one list, oldest first."""
        return sorted((*self.conversation, *self.on_diff), key=lambda comment: comment.created_at)


class LineComment(FrozenModel):
    """A review comment on one line of the new side of a PR's diff."""

    path: str
    line: int
    #: The commit of the PR whose version of the file the comment is about.
    commit: str
    body: str


class Label(_GithubAnswer):
    """GitHub spells a color in lowercase and an empty description as null."""

    name: str
    #: Six hexadecimal digits, without `#`, in uppercase.
    color: Annotated[str, BeforeValidator(lambda color: color.upper() if isinstance(color, str) else color)]
    description: Annotated[str, BeforeValidator(lambda description: "" if description is None else description)]
