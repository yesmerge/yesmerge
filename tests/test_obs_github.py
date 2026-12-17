"""`prune_observations`: the removal of the cached copies that no reader reads any more."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest

from yesmerge.models.obs_github import GithubObservation
from yesmerge.store.obs_github import find_observation, prune_observations, put_observation

CUTOFF = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
KEPT_KIND = "files"


@pytest.mark.parametrize("kind", [KEPT_KIND, "diff"])
def test_a_prune_removes_only_the_older_copies_of_a_kind_read_while_young(
    connection: sqlite3.Connection, kind: str
) -> None:
    older = GithubObservation(
        project_id=1, kind=kind, key="old", payload="old", observed_at=CUTOFF - timedelta(microseconds=1)
    )
    at_the_cutoff = GithubObservation(project_id=1, kind=kind, key="new", payload="new", observed_at=CUTOFF)
    put_observation(connection, older)
    put_observation(connection, at_the_cutoff)
    kept_at_any_age = kind == KEPT_KIND
    assert prune_observations(connection, CUTOFF, [KEPT_KIND]) == (0 if kept_at_any_age else 1)
    assert find_observation(connection, 1, kind, "old") == (older if kept_at_any_age else None)
    assert find_observation(connection, 1, kind, "new") == at_the_cutoff
