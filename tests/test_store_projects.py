import sqlite3
from pathlib import Path

import pytest
from conftest import RegisteredCheckout

from yesmerge.models import Project, YesMergeError
from yesmerge.store.connection import open_database
from yesmerge.store.projects import (
    add_project,
    find_notice_project,
    notice_project,
    project_at_checkout,
    registered_project,
)


def test_a_registered_checkout_gives_its_project(registered_checkout: RegisteredCheckout) -> None:
    folder = registered_checkout.folder
    expected = Project(id=1, repo="acme/widget", primary_checkout=folder)
    assert project_at_checkout(registered_checkout.connection, folder) == expected
    assert registered_project(registered_checkout.connection, folder) == expected


def test_an_unregistered_checkout_gives_no_project_and_is_refused(database: sqlite3.Connection, tmp_path: Path) -> None:
    other = tmp_path / "gadget"
    assert project_at_checkout(database, other) is None
    with pytest.raises(
        YesMergeError, match="no project is registered at .*gadget; `yesmerge project add` registers it"
    ):
        registered_project(database, other)


@pytest.mark.parametrize(
    ("added", "home", "expected"),
    [("acme/home", "ACME/Home", "acme/home"), ("acme/apple", "acme/home", "acme/widget")],
    ids=["the-home-repository", "the-project-registered-first"],
)
def test_a_notice_of_the_machine_goes_through_the_home_project_else_the_project_registered_first(  # noqa: PLR0913 -- two fixtures and three parameters, which one model would only rename
    database: sqlite3.Connection, tmp_path: Path, added: str, home: str, expected: str
) -> None:
    """The fixture registers `acme/widget` first. `acme/apple` sorts before it, but comes later."""
    add_project(database, added, tmp_path / added)
    project = notice_project(database, home)
    assert project.repo == expected
    assert find_notice_project(database, home) == project


@pytest.mark.usefixtures("temporary_state")
def test_a_notice_of_the_machine_without_a_registered_project_is_refused() -> None:
    with open_database() as connection:
        assert find_notice_project(connection, "acme/home") is None
        with pytest.raises(YesMergeError, match="no project is registered to send the notice through"):
            notice_project(connection, "acme/home")
