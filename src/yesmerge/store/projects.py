"""The `projects` table: one row per registered repository."""

import sqlite3
from pathlib import Path

from yesmerge.models import Project, YesMergeError
from yesmerge.store.transaction import write_transaction


def add_project(connection: sqlite3.Connection, repo: str, primary_checkout: Path) -> tuple[Project, bool]:
    """The project's row, and whether this call wrote it. A second call with the same repository
    and checkout writes nothing. The call refuses a repository registered at another checkout,
    and a checkout registered for another repository."""
    with write_transaction(connection):
        registered = [
            _project(row)
            for row in connection.execute(
                "SELECT id, repo, primary_checkout FROM projects WHERE repo = ? OR primary_checkout = ? ORDER BY repo",
                (repo, str(primary_checkout)),
            ).fetchall()
        ]
        if [(project.repo, project.primary_checkout) for project in registered] == [(repo, primary_checkout)]:
            return registered[0], False
        if registered:
            conflicts = "; ".join(f"{project.repo} at {project.primary_checkout}" for project in registered)
            raise YesMergeError(f"{repo} at {primary_checkout} conflicts with the registered {conflicts}")
        (project_id,) = connection.execute(
            "INSERT INTO projects (repo, primary_checkout) VALUES (?, ?) RETURNING id", (repo, str(primary_checkout))
        ).fetchone()
        return Project(id=project_id, repo=repo, primary_checkout=primary_checkout), True


def list_projects(connection: sqlite3.Connection) -> list[Project]:
    rows = connection.execute("SELECT id, repo, primary_checkout FROM projects ORDER BY repo").fetchall()
    return [_project(row) for row in rows]


def registered_project(connection: sqlite3.Connection, primary_checkout: Path) -> Project:
    """The project registered at this primary checkout. An unregistered checkout is refused."""
    project = project_at_checkout(connection, primary_checkout)
    if project is None:
        raise YesMergeError(f"no project is registered at {primary_checkout}; `yesmerge project add` registers it")
    return project


def project_at_checkout(connection: sqlite3.Connection, primary_checkout: Path) -> Project | None:
    """The project registered at this primary checkout, or None for an unregistered checkout."""
    row = connection.execute(
        "SELECT id, repo, primary_checkout FROM projects WHERE primary_checkout = ?", (str(primary_checkout),)
    ).fetchone()
    return None if row is None else _project(row)


def project_of_repo(connection: sqlite3.Connection, repo: str) -> Project:
    """The project registered for the repository, as `find_project_of_repo` finds it. An unregistered
    repository is refused."""
    project = find_project_of_repo(connection, repo)
    if project is None:
        raise YesMergeError(f"no project is registered for {repo}; `yesmerge project add` registers it")
    return project


def find_project_of_repo(connection: sqlite3.Connection, repo: str) -> Project | None:
    """The project registered for the repository, such as `msoikis/devcycle`, in any case, as GitHub
    reads it, or None for an unregistered repository."""
    row = connection.execute(
        "SELECT id, repo, primary_checkout FROM projects WHERE repo = ? COLLATE NOCASE", (repo,)
    ).fetchone()
    return None if row is None else _project(row)


def notice_project(connection: sqlite3.Connection, home_repository: str) -> Project:
    """The project through which a notice of the whole machine goes, as `find_notice_project` finds
    it. A machine with no registered project is refused."""
    project = find_notice_project(connection, home_repository)
    if project is None:
        raise YesMergeError("no project is registered to send the notice through; `yesmerge project add` registers one")
    return project


def find_notice_project(connection: sqlite3.Connection, home_repository: str) -> Project | None:
    """The project through which a notice of the whole machine goes, such as the watchdog's notice:
    the project of the home repository, else the project registered first. A machine that never
    registered the home repository still sends the notice. None when no project is registered."""
    project = find_project_of_repo(connection, home_repository)
    if project is not None:
        return project
    row = connection.execute("SELECT id, repo, primary_checkout FROM projects ORDER BY id LIMIT 1").fetchone()
    return None if row is None else _project(row)


def project_of_id(connection: sqlite3.Connection, project_id: int) -> Project:
    row = connection.execute("SELECT id, repo, primary_checkout FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise YesMergeError(f"no project has the id {project_id}")
    return _project(row)


def chosen_daily_cap(connection: sqlite3.Connection, project_id: int) -> int | None:
    """The daily start cap that the human chose on the dashboard, or None while the project follows its
    `yesmerge.toml`."""
    row = connection.execute("SELECT chosen_daily_cap FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise YesMergeError(f"no project has the id {project_id}")
    return row[0]


def set_chosen_daily_cap(connection: sqlite3.Connection, project_id: int, cap: int | None) -> None:
    """Keep `cap` as the project's daily start cap. None makes the project follow its `yesmerge.toml`."""
    with write_transaction(connection):
        connection.execute("UPDATE projects SET chosen_daily_cap = ? WHERE id = ?", (cap, project_id))


def _project(row: tuple[int, str, str]) -> Project:
    project_id, repo, primary_checkout = row
    return Project(id=project_id, repo=repo, primary_checkout=Path(primary_checkout))
