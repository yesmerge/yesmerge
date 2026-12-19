"""`yesmerge answer <number> --quote`: give a worker the human's answer to its decision brief. An
agent posts each comment of a session, as a GitHub App or under the human's sign-in, so a comment
alone cannot prove the human's words. The command checks the quote against the transcripts as
`yesmerge approve` checks it, posts the human's whole message on the worker's issue or PR, and records
the comment in `human_answers`.
`yesmerge comments` and the prompt of a resumed worker mark such a comment as the human's words."""

from collections.abc import Iterable
from datetime import UTC, datetime

from yesmerge.cli.approvals import quoted_message_of_project
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.domain.answers import answer_text
from yesmerge.domain.approvals import Quote
from yesmerge.models.answers import NewHumanAnswer
from yesmerge.models.github import Comment, DiffComment, HumanAccount, HumanMarks, PullRequestReview
from yesmerge.origins import github
from yesmerge.store.connection import Connection
from yesmerge.store.human_answers import add_answer, answers_of_comments


def answer(number: int, quote: Quote) -> int:
    """Post the human's message that the quote names on issue or PR `number` of the current folder's
    project, and record the comment as the human's answer. A quote that names no message of the human
    refuses, as `yesmerge approve` refuses, and posts nothing."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        message = quoted_message_of_project(project, quote)
        posted = github.add_comment_as_posted(project.repo, number, answer_text(message.at, message.words), timeout)
        add_answer(
            connection,
            NewHumanAnswer(
                project_id=project.id,
                number=number,
                comment_id=posted.id,
                said_at=message.at,
                words=message.words,
                said_in_session=message.session_id,
                body=posted.body,
                recorded_at=datetime.now(UTC),
            ),
        )
    print(f"posted your message at {message.at.astimezone():%H:%M} as your answer: comment {posted.id} of #{number}")
    return 0


def read_human_marks(
    connection: Connection, human: HumanAccount | None, comments: Iterable[Comment | DiffComment | PullRequestReview]
) -> HumanMarks:
    """The marks of the human's words among `comments`: the human's account `human`, and each
    comment of a conversation that `yesmerge answer` posted."""
    ids = {comment.id for comment in comments if isinstance(comment, Comment)}
    answers = answers_of_comments(connection, ids) if ids else []
    return HumanMarks(human=human, answers={answer.comment_id: answer.body for answer in answers})
