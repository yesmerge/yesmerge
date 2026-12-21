"""`yesmerge project add`, which also installs the Claude Code plugin, `yesmerge project list` and
`yesmerge project set`."""

from pathlib import Path

from yesmerge.cli import plugin_check, project_instructions
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import DIRECTION_LABEL
from yesmerge.domain.escapes import ESCAPE_LABEL
from yesmerge.domain.tiers import tier_label
from yesmerge.models import ProjectSettings, ProjectSettingsChange, YesMergeError
from yesmerge.models.github import BACKLOG_LABEL, Label
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import git, github
from yesmerge.project import strict_project_config
from yesmerge.project.settings import change_settings_of, settings_of
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project, list_projects, project_of_repo

#: The color of each tier's label, and the tier's name in the development-cycle standard.
_TIER_LABEL_STYLES: dict[Tier, tuple[str, str]] = {
    "auto": ("1F7A4D", "Autonomous"),
    "human": ("B3322E", "Human approves the merge"),
}
TIER_LABELS = tuple(
    Label(name=tier_label(tier), color=color, description=description)
    for tier, (color, description) in _TIER_LABEL_STYLES.items()
)
#: The label of a direction issue, which asks a worker to check one file.
DIRECTION_ISSUE_LABEL = Label(
    name=DIRECTION_LABEL, color="1D76DB", description="A worker checks the direction of one file"
)
#: The label of a backlog issue.
BACKLOG_ISSUE_LABEL = Label(name=BACKLOG_LABEL, color="5319E7", description="A backlog issue, which a worker may start")
#: The label of a backlog issue that reports a defect of a merged PR.
ESCAPE_ISSUE_LABEL = Label(name=ESCAPE_LABEL, color="006B75", description="A defect that a merged PR brought")
#: The labels that `yesmerge project add` creates and keeps in their color and description.
PROJECT_LABELS = (*TIER_LABELS, BACKLOG_ISSUE_LABEL, DIRECTION_ISSUE_LABEL, ESCAPE_ISSUE_LABEL)


def add(folder: Path) -> int:
    """Register the repository that holds `folder`: validate the `yesmerge.toml` of its primary
    checkout, print the warnings of `project_instructions.setup_warnings`, which refuse nothing, check that `gh` reads the repository, create and keep its labels, install the plugin in
    the primary checkout, then write its row. A second run changes nothing. A failed install registers
    no project. Every git, GitHub and Claude call runs before the database opens, so no transaction
    waits on one."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(folder.expanduser().resolve(), timeout)
    for warning in project_instructions.setup_warnings(checkout, strict_project_config(checkout)):
        print(warning)
    repo = github.repository_name(git.origin_repository(checkout, timeout), timeout)
    _keep_labels(repo, timeout)
    plugin_check.install(checkout)
    with open_database() as connection:
        project, created = add_project(connection, repo, checkout)
    print(f"{'registered' if created else 'already registered'}: {project.repo} at {project.primary_checkout}")
    return 0


def list_all() -> int:
    """Print each registered project, its primary checkout and its values on this machine. A project
    whose values cannot be read, such as a row from before the carry whose file is gone or is not UTF-8,
    prints the reason in place of its values, and the command then exits 1 after every project."""
    unreadable = False
    with open_database() as connection:
        for project in list_projects(connection):
            try:
                values = _values_text(settings_of(connection, project))
            except (YesMergeError, OSError, UnicodeDecodeError) as error:
                values, unreadable = f"values unreadable: {error}", True
            print(f"{project.repo}  {project.primary_checkout}  {values}")
    return 1 if unreadable else 0


def set_values(repository: str, change: ProjectSettingsChange) -> int:
    """Keep the values of the registered `repository` that `change` names, and print every value of the
    project. A change that names no value is refused."""
    if not change:
        raise YesMergeError("name at least one of --runner, --backlog and --cap")
    with open_database() as connection:
        project = project_of_repo(connection, repository)
        settings = change_settings_of(connection, project, change)
    print(f"{project.repo}  {_values_text(settings)}")
    return 0


def _values_text(settings: ProjectSettings) -> str:
    """The values of a project on this machine, in the words of the dashboard's daily-cap bar."""
    return (
        f"runner: {_on_off(settings.runner_enabled)}, backlog auto-start: {_on_off(settings.backlog_auto_start)}, "
        f"daily cap: {settings.daily_cap}"
    )


def _on_off(on: bool) -> str:
    return "on" if on else "off"


def _keep_labels(repo: str, timeout: float) -> None:
    """Create each label of `PROJECT_LABELS` that the repository lacks, and give each the color and
    the description of `PROJECT_LABELS`."""
    existing = {label.name: label for label in github.labels(repo, timeout)}
    for label in PROJECT_LABELS:
        if label.name not in existing:
            github.create_label(repo, label, timeout)
            print(f"created the label {label.name} on {repo}")
        elif existing[label.name] != label:
            github.edit_label(repo, label.name, label, timeout)
            print(f"set the color and the description of {label.name} on {repo}")
