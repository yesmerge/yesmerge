"""`yesmerge comments <number>`: an issue or a PR with the text of the repository's owner, members
and collaborators only. It prints the title and the body of such an author, and the comments and
the reviews of such authors. `gh` prints the comments and the reviews of every author, and on a public
repository any stranger can comment, so the guard sends a session's `gh` reads of comments and
reviews to this command."""

from yesmerge import workers
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.models.github import Comment, DiffComment, Issue, PullRequestReview, writer
from yesmerge.origins import github


def show(number: int, repo: str | None) -> int:
    """Print issue or PR `number` of `repo`, or of the current folder's project when `repo` is None:
    its title, its state, its writer, its labels and its body, then each comment of a trusted author,
    oldest first, with its writer. A stranger's issue or PR shows `github.STRANGER_TEXT` as its title
    and its body. A PR's comments include the comments on its diff and the text of each review."""
    if repo is None:
        with project_database() as (_, project):
            repo = project.repo
    timeout = load_machine_config().call_timeout_seconds
    found = github.issue(repo, number, timeout)
    comments: list[Comment | DiffComment | PullRequestReview] = (
        _pull_request_texts(repo, number, timeout)
        if found.pull_request
        else [*github.conversation_comments(repo, number, timeout)]
    )
    print(
        "\n\n".join((_heading(repo, number, found), *(workers.quoted_comment(number, comment) for comment in comments)))
    )
    return 0


def _pull_request_texts(repo: str, number: int, timeout: float) -> list[Comment | DiffComment | PullRequestReview]:
    """The comments of PR `number` on its diff and in its conversation, and its reviews that hold a
    text, oldest first."""
    texts = [
        *github.pull_request_comments(repo, number, timeout).oldest_first(),
        *github.pull_request_reviews(repo, number, timeout),
    ]
    return sorted(texts, key=lambda text: text.created_at)


def _heading(repo: str, number: int, found: Issue) -> str:
    """The lines before the comments: the item, its state or how it closed, its writer, its title, its
    labels, which authors the comments come from, and its body."""
    kind = "PR" if found.pull_request else "issue"
    labels = ", ".join(found.labels) or "none"
    return (
        f"{repo}#{number}, {kind}, {found.closing or found.state}, by {writer(found)}: {found.title}\n"
        f"labels: {labels}\n"
        "comments: only those of the repository's owner, members and collaborators\n\n"
        f"{found.body}"
    )
