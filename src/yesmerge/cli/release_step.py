"""The release step of the runner pass, for a project whose `yesmerge.toml` holds a `[release]` section.
From Sunday 06:00, the step files the week's release issue once, as `yesmerge.cli.weekly_issue` says.
The issue's body is the prompt `release/weekly_release.md`, and an ordinary worker of the runner
follows it: the worker releases the project by the steps of the document that `[release] steps`
names. In a moved issue, the prompt names the project's public repository and its primary checkout."""

from collections.abc import Sequence
from dataclasses import dataclass

from yesmerge.cli.backlog import BacklogItem
from yesmerge.cli.gate import GateRun
from yesmerge.cli.weekly_issue import WeeklyIssue, file_weekly_issue, moved_issue, moved_issue_text
from yesmerge.config import issue_repository
from yesmerge.domain.health import MovedIssue, ReportWeek, report_week
from yesmerge.models.github import ListedIssue
from yesmerge.project import ReleaseSection
from yesmerge.prompts import filled_prompt

#: The label of every release issue.
RELEASE_LABEL = "release"
#: The row of `health_cursors` that holds the first day of the newest week whose release issue the
#: step filed or found.
RELEASE_CURSOR = "weekly release"
#: The name that starts each line that the step prints.
RELEASE_STEP = "release"
#: The source that the step's issues name, and the subject of the step's logged failure.
RELEASE_SOURCE = "the release step"


def check_release(run: GateRun, *, dry_run: bool) -> None:
    """File the week's release issue once. A project without `[release]` is left alone."""
    section = run.config.release
    if section is None:
        return
    week = report_week(run.now)
    weekly = WeeklyIssue(
        step=RELEASE_STEP,
        subject="the weekly release",
        cursor=RELEASE_CURSOR,
        label=RELEASE_LABEL,
        week=week,
        item=WeeklyRelease(run.project.repo, section, week, moved_issue(run, issue_repository(run.project))).item,
    )
    file_weekly_issue(run, weekly, dry_run=dry_run)


@dataclass(frozen=True)
class WeeklyRelease:
    """The repository, the `[release]` section and the week of one project's release, and the place of
    the release issue when the issue moved."""

    repo: str
    section: ReleaseSection
    week: ReportWeek
    moved: MovedIssue | None

    def item(self, _release_issues: Sequence[ListedIssue]) -> BacklogItem:
        """The backlog issue of the week's release, whose body is the prompt `release/weekly_release.md`.
        The body needs no earlier release issue, because the release document reads the releases."""
        brief = filled_prompt(
            "release/weekly_release.md",
            repo=self.repo,
            steps=self.section.steps.as_posix(),
            moved_issue=moved_issue_text(self.moved),
        )
        return BacklogItem(
            title=f"Weekly release of {self.repo}, {self.week.report_day}",
            why=brief,
            where=f"{self.section.steps.as_posix()}, the [release] section of yesmerge.toml",
            source=RELEASE_SOURCE,
            labels=(RELEASE_LABEL,),
            after=(),
            from_pr=None,
        )
