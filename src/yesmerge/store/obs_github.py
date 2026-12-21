"""The `obs_github` table: the cached GitHub answers. Only `cached`, `put_copy` and `copies_in_background`
of `services/github_cache.py` write a copy, the runner pass removes the old copies, and the table can be
deleted at any time."""

import json
import sqlite3
from collections.abc import Collection
from datetime import datetime

from yesmerge.models.obs_github import GithubObservation
from yesmerge.store.rows import fetch_one
from yesmerge.store.transaction import write_transaction


def put_observation(connection: sqlite3.Connection, observation: GithubObservation, *, only_copy: bool = False) -> None:
    """Store a GitHub answer in place of the older copy of the same kind and key. A copy observed
    later stays, so an answer that a slow call asked for first never replaces a newer one. As the
    `only_copy` of its kind, the answer also replaces the project's copies of the kind under every
    other key."""
    with write_transaction(connection):
        if only_copy:
            connection.execute(
                'DELETE FROM obs_github WHERE project_id = ? AND kind = ? AND "key" <> ?',
                (observation.project_id, observation.kind, observation.key),
            )
        connection.execute(
            'INSERT INTO obs_github (project_id, kind, "key", payload, observed_at) VALUES (?, ?, ?, ?, ?) '
            'ON CONFLICT (project_id, kind, "key") DO UPDATE '
            "SET payload = excluded.payload, observed_at = excluded.observed_at "
            "WHERE excluded.observed_at >= obs_github.observed_at",
            (
                observation.project_id,
                observation.kind,
                observation.key,
                json.dumps(observation.payload),
                observation.observed_at,
            ),
        )


def prune_observations(connection: sqlite3.Connection, observed_before: datetime, kept_kinds: Collection[str]) -> int:
    """Remove the copies observed before `observed_before`, except the copies of `kept_kinds`. Return
    the count of copies removed."""
    with write_transaction(connection):
        removed = connection.execute(
            f"DELETE FROM obs_github WHERE kind NOT IN ({', '.join('?' for _ in kept_kinds)}) AND observed_at < ?",
            (*kept_kinds, observed_before),
        )
    return removed.rowcount


def find_observation(connection: sqlite3.Connection, project_id: int, kind: str, key: str) -> GithubObservation | None:  # noqa: PLR0913
    return fetch_one(
        connection,
        GithubObservation,
        'SELECT * FROM obs_github WHERE project_id = ? AND kind = ? AND "key" = ?',
        (project_id, kind, key),
    )
