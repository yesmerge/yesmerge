"""`yesmerge project add`, which also installs the Claude Code plugin, and `yesmerge project list`."""

from pathlib import Path

from yesmerge.cli import plugin_check
from yesmerge.config import load_machine_config
from yesmerge.domain.direction import DIRECTION_LABEL
from yesmerge.domain.escapes import ESCAPE_LABEL
from yesmerge.domain.tiers import tier_label
from yesmerge.models.github import BACKLOG_LABEL, Label
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import git, github
from yesmerge.project import strict_project_config
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project, list_projects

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
    checkout, check that `gh` reads the repository, create and keep its labels, install the plugin in
    the primary checkout, then write its row. A second run changes nothing. A failed install registers
    no project. Every git, GitHub and Claude call runs before the database opens, so no transaction
    waits on one."""
    timeout = load_machine_config().call_timeout_seconds
    checkout = git.primary_checkout(folder.expanduser().resolve(), timeout)
    strict_project_config(checkout)
    repo = github.repository_name(git.origin_repository(checkout, timeout), timeout)
    _keep_labels(repo, timeout)
    plugin_check.install(checkout)
    with open_database() as connection:
        project, created = add_project(connection, repo, checkout)
    print(f"{'registered' if created else 'already registered'}: {project.repo} at {project.primary_checkout}")
    return 0


def list_all() -> int:
    with open_database() as connection:
        projects = list_projects(connection)
    for project in projects:
        print(f"{project.repo}  {project.primary_checkout}")
    return 0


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
