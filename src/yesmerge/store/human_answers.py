"""The table `human_answers`: the human's answers that `yesmerge answer` posted for a worker."""

import sqlite3
from collections.abc import Collection

from yesmerge.models.answers import HumanAnswer, NewHumanAnswer
from yesmerge.store.rows import fetch_all, insert_returning

_INSERT_ANSWER = (
    "INSERT INTO human_answers (project_id, number, comment_id, said_at, words, said_in_session, body, recorded_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING *"
)


def add_answer(connection: sqlite3.Connection, answer: NewHumanAnswer) -> HumanAnswer:
    """Write the answer, and return the row written."""
    values = (
        answer.project_id,
        answer.number,
        answer.comment_id,
        answer.said_at,
        answer.words,
        answer.said_in_session,
        answer.body,
        answer.recorded_at,
    )
    return insert_returning(connection, HumanAnswer, _INSERT_ANSWER, values)


def answers_of_comments(connection: sqlite3.Connection, comment_ids: Collection[int]) -> list[HumanAnswer]:
    """The answers whose comment is one of `comment_ids`."""
    marks = ", ".join("?" * len(comment_ids))
    return fetch_all(
        connection, HumanAnswer, f"SELECT * FROM human_answers WHERE comment_id IN ({marks})", tuple(comment_ids)
    )
