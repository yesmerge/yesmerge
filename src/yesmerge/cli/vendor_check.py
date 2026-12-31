"""The vendor step of the runner pass, for a project whose `yesmerge.toml` holds a `[vendors]` section.
From Sunday 06:00, the step files the week's vendor-check issue once, as
`yesmerge.cli.weekly_issue` says. The issue's body is the prompt `vendors/weekly_check.md`, and an
ordinary worker of the runner follows it: the worker checks the AI vendors that the project uses,
files one backlog issue for the work that each change asks for, writes the week's report file below
`VENDOR_REPORTS`, and sends a notice every week. The prompt names the day since which the
worker reads the vendors' pages: the local day on which the newest vendor-check issue closed as
completed. In a moved issue, the prompt names the project's public repository and its primary
checkout, from which the worker reads the code, files each task and sends the notice."""

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from yesmerge.cli.backlog import BacklogItem
from yesmerge.cli.gate import GateRun
from yesmerge.cli.weekly_issue import WeeklyIssue, file_weekly_issue, moved_issue
from yesmerge.config import issue_repository
from yesmerge.domain.backlog import HUMAN_ACTION_LABEL, URGENT_LABEL
from yesmerge.domain.health import MovedIssue, ReportWeek, report_week
from yesmerge.models.github import ListedIssue
from yesmerge.names import TOOL_NAME
from yesmerge.project import VendorsSection
from yesmerge.prompts import filled_prompt

#: The label of every vendor-check issue.
VENDOR_CHECK_LABEL = "vendor-check"
#: The row of `health_cursors` that holds the first day of the newest week whose vendor-check issue
#: the step filed or found.
VENDOR_CURSOR = "vendor check"
#: The folder of the vendor reports, with one folder per repository below it, as the prompt names it. An
#: add-on that shows the reports reads the files `<owner>/<repo>/<report Sunday>.md` of this folder.
VENDOR_REPORTS = f"~/.local/share/{TOOL_NAME}/vendor-reports"
#: How far back the first check of a project reads the vendors' pages.
FIRST_CHECK_SPAN = timedelta(days=90)
#: The name that starts each line that the step prints.
VENDOR_STEP = "vendors"
#: The source that the step's issues name, and the subject of the step's logged failure.
VENDOR_SOURCE = "the vendor step"


def check_vendors(run: GateRun, *, dry_run: bool) -> None:
    """File the week's vendor-check issue once. A project without `[vendors]` is left alone."""
    section = run.config.vendors
    if section is None:
        return
    week = report_week(run.now)
    weekly = WeeklyIssue(
        step=VENDOR_STEP,
        subject="the weekly vendor check",
        cursor=VENDOR_CURSOR,
        label=VENDOR_CHECK_LABEL,
        week=week,
        item=VendorCheck(run.project.repo, section, week, moved_issue(run, issue_repository(run.project))).item,
    )
    file_weekly_issue(run, weekly, dry_run=dry_run)


@dataclass(frozen=True)
class VendorCheck:
    """The repository, the `[vendors]` section and the week of one project's vendor check, and the place
    of the check's issue when the issue moved. `item` builds the week's issue from the vendor-check
    issues that `file_weekly_issue` lists."""

    repo: str
    section: VendorsSection
    week: ReportWeek
    moved: MovedIssue | None

    def item(self, check_issues: Sequence[ListedIssue]) -> BacklogItem:
        """The backlog issue of the week's vendor check, whose body is the prompt
        `vendors/weekly_check.md`, with the day of the last check read from `check_issues`."""
        check_day = self.week.report_day
        brief = filled_prompt(
            "vendors/weekly_check.md",
            repo=self.repo,
            since=last_check_day(check_issues) or check_day - FIRST_CHECK_SPAN,
            pin_files=pin_files_text(self.section.pin_files),
            human_action_label=HUMAN_ACTION_LABEL,
            urgent_label=URGENT_LABEL,
            report_file=f"{VENDOR_REPORTS}/{self.repo}/{check_day}.md",
            notice_key=f"vendor-check:{check_day}",
            issue_repo=self.repo if self.moved is None else self.moved.issue_repo,
            moved_issue=self._moved_text(),
        )
        return BacklogItem(
            title=f"Weekly vendor check of {self.repo}, {check_day}",
            why=brief,
            where="the [vendors] section of yesmerge.toml",
            source=VENDOR_SOURCE,
            labels=(VENDOR_CHECK_LABEL,),
            after=(),
            from_pr=None,
        )

    def _moved_text(self) -> str:
        """The sentences that close the prompt's first paragraph in a moved issue, or nothing."""
        if self.moved is None:
            return ""
        moved = filled_prompt(
            "vendors/moved_issue.md",
            repo=self.repo,
            issue_repo=self.moved.issue_repo,
            checkout=shlex.quote(str(self.moved.checkout)),
        )
        return f" {moved.strip()}"


def last_check_day(check_issues: Sequence[ListedIssue]) -> date | None:
    """The local day on which the newest of `check_issues` closed as completed, or None before the
    first check. An issue closed as not planned holds no check."""
    closed = (issue.closed_at for issue in check_issues if issue.closing == "closed as completed")
    newest = max((moment for moment in closed if moment is not None), default=None)
    return None if newest is None else newest.astimezone().date()


#: The words of the prompt's step 2 for a project whose `[vendors] pin_files` names no file.
NO_PIN_FILES = "none"


def pin_files_text(pin_files: list[Path]) -> str:
    """The names of the files of `[vendors] pin_files`, which close step 2 of the prompt, or
    `NO_PIN_FILES` when the key names no file. Each name holds forward slashes, as a path of the
    repository does on every platform."""
    return ", ".join(f"`{path.as_posix()}`" for path in pin_files) or NO_PIN_FILES
