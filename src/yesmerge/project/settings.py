"""The values of a registered project on this machine: the runner switch, the backlog switch and the
daily start cap. The project's row in the database holds them. `yesmerge project set` changes each of
them, and the dashboard changes the cap."""

from yesmerge.models import Project, ProjectSettings, ProjectSettingsChange
from yesmerge.project import load_project_config
from yesmerge.store.connection import Connection
from yesmerge.store.projects import carry_project_settings, change_project_settings, project_settings


def settings_of(connection: Connection, project: Project) -> ProjectSettings:
    """The values of `project` on this machine. A row that the migration of the settings found holds no
    values yet, so the first read carries the values of the project's `yesmerge.toml` into the row.
    Nothing reads the values from the file after the carry."""
    settings = project_settings(connection, project.id)
    if settings is not None:
        return settings
    config = load_project_config(project.primary_checkout)
    carry_project_settings(
        connection,
        project.id,
        ProjectSettings(
            runner_enabled=config.runner.enabled,
            backlog_auto_start=config.runner.backlog_auto_start,
            daily_cap=config.tiers.auto_daily_cap,
        ),
    )
    carried = project_settings(connection, project.id)
    if carried is None:
        raise AssertionError(f"the carry of the settings of {project.repo} left its row without values")
    return carried


def change_settings_of(connection: Connection, project: Project, change: ProjectSettingsChange) -> ProjectSettings:
    """Keep the values of `project` that `change` names, and answer every value of the project. A row
    from before the migration of the settings gets the values of its file first, so that the change has
    every other value to keep."""
    settings_of(connection, project)
    return change_project_settings(connection, project.id, change)
