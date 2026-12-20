"""`yesmerge comments <number>`: an issue or a PR with the text of the repository's owner, members
and collaborators only. It prints the title and the body of such an author, and the comments and
the reviews of such authors. `gh` prints the comments and the reviews of every author, and on a public
repository any stranger can comment, so the guard sends a session's `gh` reads of comments and
reviews to this command. A comment of the human's own GitHub login, `human_github_login` of the
machine config, carries the mark `the human`, and so does a comment that `yesmerge answer` posted
and recorded: only such a comment is the human's words. The command prints each private name in
place of its alias, as `config.private_text` says."""

from yesmerge import workers
from yesmerge.cli.answers import read_human_marks
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.config.private_text import with_private_names
from yesmerge.models.github import (
    ANSWER_MARK,
    HUMAN_MARK,
    Comment,
    DiffComment,
    HumanAccount,
    Issue,
    IssueReference,
    PullRequestReview,
    marked_writer,
)
from yesmerge.origins import github
from yesmerge.store.connection import open_database


def show(number: int, repo: str | None) -> int:
    """Print issue or PR `number` of `repo`, or of the current folder's project when `repo` is None:
    its title, its state, its writer, its labels, the human's login and its body, then each comment of
    a trusted author, oldest first, with its writer and its link. A stranger's issue or PR shows
    `github.STRANGER_TEXT` as its title and its body. A PR's comments include the comments on its diff
    and the text of each review."""
    if repo is None:
        with project_database() as (_, project):
            repo = project.repo
    print(text_with_comments(IssueReference(repo=repo, number=number), load_machine_config().call_timeout_seconds))
    return 0


def text_with_comments(reference: IssueReference, timeout: float) -> str:
    """The text that `show` prints for the issue or the PR `reference`. Each read of GitHub may take
    `timeout` seconds."""
    human = load_machine_config().human_account()
    repo, number = reference.repo, reference.number
    found = github.issue(repo, number, timeout)
    comments: list[Comment | DiffComment | PullRequestReview] = (
        _pull_request_texts(repo, number, timeout)
        if found.pull_request
        else [*github.conversation_comments(repo, number, timeout)]
    )
    with open_database() as connection:
        marks = read_human_marks(connection, human, comments)
    texts = (
        _heading(reference, found, human),
        *(workers.quoted_comment(number, comment, marks) for comment in comments),
    )
    return with_private_names("\n\n".join(texts))


def _pull_request_texts(repo: str, number: int, timeout: float) -> list[Comment | DiffComment | PullRequestReview]:
    """The comments of PR `number` on its diff and in its conversation, and its reviews that hold a
    text, oldest first."""
    texts = [
        *github.pull_request_comments(repo, number, timeout).oldest_first(),
        *github.pull_request_reviews(repo, number, timeout),
    ]
    return sorted(texts, key=lambda text: text.created_at)


def _heading(reference: IssueReference, found: Issue, human: HumanAccount | None) -> str:
    """The lines before the comments: the item, its state or how it closed, its writer, its title, its
    labels, which authors the comments come from, whose comments are the human's words, and its body."""
    kind = "PR" if found.pull_request else "issue"
    labels = ", ".join(found.labels) or "none"
    return (
        f"{reference}, {kind}, {found.closing or found.state}, by {marked_writer(found, human)}: {found.title}\n"
        f"labels: {labels}\n"
        "comments: only those of the repository's owner, members and collaborators\n"
        f"{_human_line(human)}\n\n"
        f"{found.body}"
    )


def _human_line(human: HumanAccount | None) -> str:
    """The line that says whose comments are the human's words: those of `human` and the
    answers of `yesmerge answer`, or only those answers while the machine config names no login."""
    answers = f"the answers marked {HUMAN_MARK + ', ' + ANSWER_MARK!r}"
    if human is None:
        return f"the human's words: only {answers}, because the machine config names no human_github_login"
    return f"the human's words: only the comments of {human.login}{human.since_words()}, marked {HUMAN_MARK!r}, and {answers}"
