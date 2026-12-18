"""`yesmerge comments <number>`: an issue or a PR with the text of the repository's owner, members
and collaborators only. It prints the title and the body of such an author, and the comments and
the reviews of such authors. `gh` prints the comments and the reviews of every author, and on a public
repository any stranger can comment, so the guard sends a session's `gh` reads of comments and
reviews to this command. A comment of the human's own GitHub login, `human_github_login` of the
machine config, carries the mark `the human`: only such a comment is the human's words. The command
prints each private name in place of its alias, as `config.private_text` says."""

from yesmerge import workers
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.config.private_text import with_private_names
from yesmerge.models.github import HUMAN_MARK, Comment, DiffComment, Issue, IssueReference, PullRequestReview, writer
from yesmerge.origins import github


def show(number: int, repo: str | None) -> int:
    """Print issue or PR `number` of `repo`, or of the current folder's project when `repo` is None:
    its title, its state, its writer, its labels, the human's login and its body, then each comment of
    a trusted author, oldest first, with its writer. A stranger's issue or PR shows
    `github.STRANGER_TEXT` as its title and its body. A PR's comments include the comments on its diff
    and the text of each review."""
    if repo is None:
        with project_database() as (_, project):
            repo = project.repo
    machine = load_machine_config()
    timeout = machine.call_timeout_seconds
    human_login = machine.human_github_login
    found = github.issue(repo, number, timeout)
    comments: list[Comment | DiffComment | PullRequestReview] = (
        _pull_request_texts(repo, number, timeout)
        if found.pull_request
        else [*github.conversation_comments(repo, number, timeout)]
    )
    texts = (
        _heading(IssueReference(repo=repo, number=number), found, human_login),
        *(workers.quoted_comment(number, comment, human_login) for comment in comments),
    )
    print(with_private_names("\n\n".join(texts)))
    return 0


def _pull_request_texts(repo: str, number: int, timeout: float) -> list[Comment | DiffComment | PullRequestReview]:
    """The comments of PR `number` on its diff and in its conversation, and its reviews that hold a
    text, oldest first."""
    texts = [
        *github.pull_request_comments(repo, number, timeout).oldest_first(),
        *github.pull_request_reviews(repo, number, timeout),
    ]
    return sorted(texts, key=lambda text: text.created_at)


def _heading(reference: IssueReference, found: Issue, human_login: str | None) -> str:
    """The lines before the comments: the item, its state or how it closed, its writer, its title, its
    labels, which authors the comments come from, whose comments are the human's words, and its body."""
    kind = "PR" if found.pull_request else "issue"
    labels = ", ".join(found.labels) or "none"
    return (
        f"{reference}, {kind}, {found.closing or found.state}, by {writer(found, human_login)}: {found.title}\n"
        f"labels: {labels}\n"
        "comments: only those of the repository's owner, members and collaborators\n"
        f"{_human_line(human_login)}\n\n"
        f"{found.body}"
    )


def _human_line(human_login: str | None) -> str:
    """The line that says whose comments are the human's words: those of `human_login`, or none
    while the machine config names no login."""
    if human_login is None:
        return "the human's words: no comment, because the machine config names no human_github_login"
    return f"the human's words: only the comments of {human_login}, marked {HUMAN_MARK!r}"
