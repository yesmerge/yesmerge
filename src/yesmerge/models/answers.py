"""The rows of `human_answers`: the human's answers that `yesmerge answer` posted for a worker."""

from pydantic import AwareDatetime

from yesmerge.models import FrozenModel


class NewHumanAnswer(FrozenModel):
    """One answer of the human, as it is written: the issue or the PR `number` of the project, the
    id of the comment that carries the answer, and the human's whole message, which the command
    found in the transcript of an interactive session, and the comment's text as GitHub held it after
    the post."""

    project_id: int
    number: int
    comment_id: int
    said_at: AwareDatetime
    words: str
    said_in_session: str
    body: str
    recorded_at: AwareDatetime


class HumanAnswer(NewHumanAnswer):
    """One stored answer. No row changes after it is written."""

    id: int
