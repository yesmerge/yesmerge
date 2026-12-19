"""The `projects` table: one row per registered repository."""

import sqlite3
from pathlib import Path

from yesmerge.models import Project, ProjectSettings, ProjectSettingsChange, YesMergeError
from yesmerge.store.transaction import write_transaction


def add_project(connection: sqlite3.Connection, repo: str, primary_checkout: Path) -> tuple[Project, bool]:
    """The project's row, and whether this call wrote it. A new row holds the defaults of
    `ProjectSettings`, whatever the project's `yesmerge.toml` says. A second call with the same repository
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
        defaults = ProjectSettings()
        (project_id,) = connection.execute(
            "INSERT INTO projects (repo, primary_checkout, runner_enabled, backlog_auto_start, daily_cap) "
            "VALUES (?, ?, ?, ?, ?) RETURNING id",
            (repo, str(primary_checkout), defaults.runner_enabled, defaults.backlog_auto_start, defaults.daily_cap),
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


def project_settings(connection: sqlite3.Connection, project_id: int) -> ProjectSettings | None:
    """The values of the project on this machine, or None while its row holds none yet: a row that the
    migration of the settings found and that no read carried the values of its `yesmerge.toml` into."""
    row = connection.execute(
        "SELECT runner_enabled, backlog_auto_start, daily_cap FROM projects WHERE id = ?", (project_id,)
    ).fetchone()
    if row is None:
        raise YesMergeError(f"no project has the id {project_id}")
    runner_enabled, backlog_auto_start, daily_cap = row
    if runner_enabled is None:
        return None
    return ProjectSettings(runner_enabled=runner_enabled, backlog_auto_start=backlog_auto_start, daily_cap=daily_cap)


def carry_project_settings(connection: sqlite3.Connection, project_id: int, carried: ProjectSettings) -> None:
    """Write `carried` into a row that holds no values yet. A cap that the human chose on the dashboard
    before the migration stays. A row that holds its values already, such as after a carry by another
    process, keeps them."""
    with write_transaction(connection):
        connection.execute(
            "UPDATE projects SET runner_enabled = ?, backlog_auto_start = ?, daily_cap = COALESCE(daily_cap, ?) "
            "WHERE id = ? AND runner_enabled IS NULL",
            (carried.runner_enabled, carried.backlog_auto_start, carried.daily_cap, project_id),
        )


def change_project_settings(
    connection: sqlite3.Connection, project_id: int, change: ProjectSettingsChange
) -> ProjectSettings:
    """Keep the values that `change` names, and answer every value of the project on this machine. One
    transaction reads and writes the row, so a second change waits for the first. A row that holds no
    values yet is refused, because only the carry of `settings_of` fills such a row."""
    with write_transaction(connection):
        current = project_settings(connection, project_id)
        if current is None:
            raise YesMergeError(f"the project with the id {project_id} holds no settings yet; a read carries them")
        changed = ProjectSettings.model_validate(current.model_dump() | change)
        connection.execute(
            "UPDATE projects SET runner_enabled = ?, backlog_auto_start = ?, daily_cap = ? WHERE id = ?",
            (changed.runner_enabled, changed.backlog_auto_start, changed.daily_cap, project_id),
        )
    return changed


def _project(row: tuple[int, str, str]) -> Project:
    project_id, repo, primary_checkout = row
    return Project(id=project_id, repo=repo, primary_checkout=Path(primary_checkout))
