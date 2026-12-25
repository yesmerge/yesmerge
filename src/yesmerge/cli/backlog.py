"""`yesmerge backlog`: the backlog items, GitHub issues that each carry the label `backlog` and a
body of Why, Where and Source, with an optional `after` line of the items that the issue waits for
and a From line of the pull request that the issue came from. Each command acts on the repository of
the project that holds the current folder, and reads the issue live, because it writes back what it
read. `yesmerge backlog done` also takes an issue of another registered project. `yesmerge backlog
file` files through `file_and_measure` of `yesmerge.cli.direction`, which measures the signals on
the files of the new issue. The filing of `yesmerge deliver` files the
parent and the sub-issues of each short manifest that a merged PR adds, and `yesmerge backlog split`
files the task block of one document through the same code."""

import json
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from functools import cache, partial
from pathlib import Path

from yesmerge.cli.closing import closing_lines, work_item_closing
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.domain.after_the_merge import after_the_merge_commands, fenced, has_after_the_merge
from yesmerge.domain.backlog import (
    HOLD_LABEL,
    HUMAN_ACTION_LABEL,
    ItemText,
    Recurrence,
    after_with_replacements,
    item_body,
    not_before_text,
    numbers_text,
    open_sub_issues_text,
    parse_body,
    task_source,
    with_after,
    with_done_when,
    with_not_before,
    with_recurrence,
)
from yesmerge.domain.deliveries import production_check_pr
from yesmerge.domain.kinds import backlog_branch, backlog_issue
from yesmerge.domain.plans import added_documents, added_plans, parse_plan
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.github import (
    BACKLOG_LABEL,
    NO_SUB_ISSUES,
    BacklogIssue,
    ChangedFile,
    Issue,
    IssueCloseReason,
    IssueReference,
    ListedIssue,
    NewIssue,
    PullReference,
)
from yesmerge.models.plans import ShortPlan
from yesmerge.origins import git, github
from yesmerge.store.connection import open_database
from yesmerge.store.projects import find_project_of_repo, project_of_repo
from yesmerge.store.work import close_work_item, find_open_work_item

#: The fewest tasks of a task block that `yesmerge backlog split` files, because one task needs no split.
_FEWEST_SPLIT_TASKS = 2
#: The help of `yesmerge backlog split` after its arguments: an example of a task block and its fields.
TASK_BLOCK_EXAMPLE = f"""\
An example of a document with a task block of two tasks:

## Tasks

```yaml
name: forecast-on-the-board
tasks:
  - id: T1
    title: Read each task's forecast from its issue
    start_after: []
    forecast: 40
    where: [src/board/forecast.py, tests/test_forecast.py]
  - id: T2
    title: Show the forecast of each task on the board
    start_after: [T1]
    forecast: 25
    where: [src/board/page.py]
```

The fields of the task block:
- name: the plan's name.
- parent: optional. The open issue that takes the sub-issues. --parent may name only the same issue.
- tasks: the list of the tasks, {_FEWEST_SPLIT_TASKS} or more.

The fields of each task:
- id: the task's name in start_after.
- title: the title of the task's sub-issue.
- start_after: the id of each task whose result the task reads or builds on. Write [] for a task
  that waits for no task.
- forecast: optional. The count of the net code lines that the task's PR is expected to add,
  tests excluded: lines that hold code, outside a comment and a docstring.
- where: optional. The files that the task changes, which the Where line of the task's sub-issue
  names. Without it, the Where line names the parent issue, or the document when the split opens a
  new parent issue.

The command refuses every other field. Write a title in double quotes when the title holds a colon
followed by a space, or a space followed by #, or when the title starts with a character other than
a letter or a digit."""


class BacklogItem(ItemText):
    """A finding to file, with the labels beside the label `backlog`. `file_item` gives an item
    without a From line's pull request the open pull request of the current branch."""

    title: str
    labels: tuple[str, ...]
    #: The issue whose plan the new issue joins as a sub-issue. None for no plan.
    parent: int | None = None


class MergedBranch(FrozenModel):
    """A merged PR and its branch, whose issue stays open until the delivery of the PR ends."""

    repo: str
    timeout: float
    pr: int
    branch: str

    @property
    def issue(self) -> int | None:
        """Issue n of a `backlog/<n>` branch, or None for any other branch."""
        return backlog_issue(self.branch)


class PlanFiling(FrozenModel):
    """A merged PR whose added plan documents the filing reads, and the folders it reads them in."""

    repo: str
    timeout: float
    checkout: Path
    plans_dir: Path
    specs_dir: Path
    pr: int
    #: The PR's head, which holds the text that the merge added.
    head: str
    branch: str
    files: tuple[ChangedFile, ...]


class Sighting(FrozenModel):
    """Where a recurrence was seen, and the report that its comment carries."""

    source: str
    detail: str | None


def file_item(item: BacklogItem, as_json: bool) -> ListedIssue:
    """Open the issue, print its number, and return it as filed. An item without a From line's pull
    request gets the open pull request of the current branch. A new production-check issue gets the
    fold comment on each production-check issue of its `after` line, as `_post_the_folds` says."""
    repo, timeout = repository_and_timeout()
    from_pr = item.from_pr if item.from_pr is not None else _open_pull_request_of_the_branch(repo, timeout)
    waited = _waited_production_checks(repo, timeout, item)
    filed = file_issue(repo, timeout, item.model_copy(update={"from_pr": from_pr}))
    print(
        json.dumps({"number": filed.number})
        if as_json
        else f"filed {repo}#{filed.number}: {item.title} ({', '.join(filed.labels)})"
    )
    _post_the_folds(filed, waited, timeout)
    return filed


def _waited_production_checks(repo: str, timeout: float, item: BacklogItem) -> tuple[int, ...]:
    """The items of the `after` line of a production-check item whose titles are production-check
    titles. The reads run before the filing, so that a failed read files nothing."""
    if production_check_pr(item.title) is None:
        return ()
    return tuple(
        waited for waited in item.after if production_check_pr(github.issue(repo, waited, timeout).title) is not None
    )


def _post_the_folds(filed: ListedIssue, waited: Sequence[int], timeout: float) -> None:
    """Post the fold comment on each production-check issue of `waited`. The comment says that the
    worker of that issue also checks the delivery of the PR of `filed`. Step 1 of that worker reads
    the PRs to check from such comments."""
    pr = production_check_pr(filed.title)
    for number in waited:
        comment = (
            f"The worker of this issue also checks the delivery of #{pr}, "
            f"whose production-check issue is #{filed.number}."
        )
        try:
            github.add_comment(filed.repo, number, comment, timeout)
        except YesMergeError as error:
            raise YesMergeError(
                f"filed {filed.repo}#{filed.number}, but could not post on #{number} that its worker also checks "
                f"the delivery of #{pr}: {error}; file no second issue, and run "
                f'`gh issue comment {number} --repo {filed.repo} --body "{comment}"`'
            ) from error


def file_issue(repo: str, timeout: float, item: BacklogItem) -> ListedIssue:
    """Open the issue of the item in the repository, with the label `backlog` first among its labels,
    as a sub-issue of the item's parent as `_attach_to_the_parent` makes it, and return it as filed."""
    read = _read_the_named_items(repo, timeout, item.after)
    parent = None if item.parent is None else _refuse_a_parent_that_is_no_open_issue(read, item.parent)
    labels = tuple(dict.fromkeys((BACKLOG_LABEL, *item.labels)))
    body = item_body(item)
    filed = github.create_issue(repo, NewIssue(title=item.title, body=body, labels=labels), timeout)
    number = filed.number
    if item.parent is not None and parent is not None:
        _attach_to_the_parent(repo, timeout, number, item.parent, parent.labels)
    now = datetime.now(UTC)
    return ListedIssue(
        number=number,
        title=item.title,
        body=body,
        labels=labels,
        created_at=now,
        repo=repo,
        closed_at=None,
        closing=None,
        parent=item.parent,
        sub_issues=NO_SUB_ISSUES,
        author=filed.author,
        author_role=filed.author_role,
    )


def _attach_to_the_parent(  # noqa: PLR0913 -- one model of the five values would serve only this call
    repo: str, timeout: float, number: int, parent: int, parent_labels: Sequence[str]
) -> None:
    """Make the filed issue `number` a sub-issue of issue `parent`. A parent that carries the label
    `backlog` loses that label, because a split issue is no task for a worker. A failed step raises
    with the command of each step that is left, so that the filer finishes the filing by hand."""
    unlabel = f"`gh issue edit {parent} --repo {repo} --remove-label {BACKLOG_LABEL}`"
    has_the_label = BACKLOG_LABEL in parent_labels
    try:
        github.make_sub_issue(repo, number, parent, timeout)
    except YesMergeError as error:
        link = f"`gh issue edit {number} --repo {repo} --parent {parent}`"
        commands = f"{link}, then {unlabel}" if has_the_label else link
        raise YesMergeError(
            f"filed {repo}#{number}, but {error}; file no second sub-issue, and run {commands}"
        ) from error
    if not has_the_label:
        return
    try:
        github.remove_label(repo, parent, BACKLOG_LABEL, timeout)
    except YesMergeError as error:
        raise YesMergeError(
            f"filed {repo}#{number} under #{parent}, but could not remove the label {BACKLOG_LABEL} "
            f"from #{parent}: {error}; file no second sub-issue, and run {unlabel}"
        ) from error


def file_the_plans(filing: PlanFiling) -> list[str]:
    """File the parent and the sub-issues of each short manifest that the PR adds, and return one
    line per plan. A task that an issue of the repository carries already, by its task source, is
    filed already. A refused manifest and a failed call raise."""
    if not added_documents(filing.files, filing.plans_dir):
        return []
    git.fetch_commit(filing.checkout, filing.head, filing.timeout)
    plans = added_plans(filing.files, filing.plans_dir, partial(_text_at_head, filing))
    filed = _issues_by_source(filing.repo, filing.timeout)
    return [_file_the_plan(filing, plan, filed) for plan in plans]


def file_the_after_the_merge_commands(merged: MergedBranch) -> list[str]:
    """File one `human-action` issue for each command of the section "After the merge" of the body of
    the merged PR, when no session ran the commands, and return one line per command. Each issue is a
    sub-issue of the branch's backlog issue, as `_parent_of_the_commands` gives it, so that the backlog
    issue closes at its last sub-issue. A command that an issue of the repository carries already, by its Source
    line, is filed already."""
    repo, timeout, pr = merged.repo, merged.timeout, merged.pr
    body = github.pull_request(repo, pr, timeout).body
    commands = after_the_merge_commands(body)
    if not commands:
        no_command = (
            f'the section "After the merge" of #{pr} holds no command in a code block; file each command '
            f"that the section names with `yesmerge backlog file --label human-action --from-pr {pr}`"
        )
        return [no_command] if has_after_the_merge(body) else []
    parent = _parent_of_the_commands(merged)
    filed = _issues_by_source(repo, timeout)
    lines: list[str] = []
    for index, command in enumerate(commands, start=1):
        source = f'command {index} of the section "After the merge" of #{pr}'
        found = filed.get(source)
        if found is None:
            item = BacklogItem(
                title=f'Run command {index} of the section "After the merge" of #{pr}',
                why=f"No session ran this command after the merge of #{pr}:\n\n{fenced(command)}",
                where=f'the section "After the merge" of #{pr}',
                source=source,
                labels=(HUMAN_ACTION_LABEL,),
                from_pr=pr,
                parent=parent,
            )
            lines.append(f"filed {repo}#{file_issue(repo, timeout, item).number} for {source}")
        else:
            if parent is not None and found.parent != parent:
                github.make_sub_issue(repo, found.number, parent, timeout)
            lines.append(f"{repo}#{found.number} holds {source} already")
    return lines


def _parent_of_the_commands(merged: MergedBranch) -> int | None:
    """The open backlog issue of the merged branch. None for a closed issue, because only an open issue
    takes a sub-issue, and for a branch of no backlog issue."""
    number = merged.issue
    if number is None or github.named_item_state(merged.repo, number, merged.timeout) != "open":
        return None
    return number


def _issues_by_source(repo: str, timeout: float) -> dict[str, ListedIssue]:
    """Each issue of the repository that carries the label `backlog`, open or closed, by the text of
    its Source line."""
    issues = github.issues_with_label(repo, BACKLOG_LABEL, "all", timeout)
    return {source: issue for issue in issues if (source := parse_body(issue.body).source) is not None}


def _text_at_head(filing: PlanFiling, path: str) -> str:
    """The text of the document at the PR's head."""
    return git.file_at_ref(filing.checkout, filing.head, path, filing.timeout)


def _file_the_plan(filing: PlanFiling, plan: ShortPlan, filed: dict[str, ListedIssue]) -> str:
    """File the tasks of the plan under the plan's parent as `_file_the_tasks` does, and say so."""
    target = TaskTarget(
        repo=filing.repo,
        timeout=filing.timeout,
        parent=_plan_parent(filing, plan),
        origin=f"spec PR #{filing.pr}",
        document=plan.path,
        where=plan.path,
    )
    return _plan_line(plan, _file_the_tasks(target, plan, filed))


class TaskTarget(FrozenModel):
    """Where `_file_the_tasks` files the tasks of a plan, and what the body of each sub-issue says."""

    repo: str
    timeout: float
    parent: int
    #: What added the plan, which the Source line of each task names, such as `spec PR #12`.
    origin: str
    #: The plan document that says what each task is. None when the title is the whole task.
    document: str | None
    #: The Where line of a sub-issue whose task names no files of its own.
    where: str
    #: The items that each sub-issue waits for beside the issues of its `start_after`.
    after: tuple[int, ...] = ()


class FiledTasks(FrozenModel):
    """The issues of a plan's tasks after `_file_the_tasks`."""

    parent: int
    #: The issue of each task, by task id, in start order.
    issues: dict[str, int]
    #: The ids of the tasks that this run filed, in start order.
    new: tuple[str, ...]


def _file_the_tasks(target: TaskTarget, plan: ShortPlan, filed: dict[str, ListedIssue]) -> FiledTasks:
    """File each task of the plan that no issue of `filed` carries, in start order, under the
    target's parent, and attach a filed task that is no sub-issue of the parent."""
    parent = target.parent
    issue_of_task: dict[str, int] = {}
    new: list[str] = []
    for task in plan.tasks:
        source = task_source(task.id, plan.name, target.origin)
        found = filed.get(source)
        if found is None:
            reading = _what_the_worker_reads(target.document, task.id)
            why = f"Task {task.id} of the plan {plan.name}. Read parent issue #{parent} for {reading}."
            after = tuple(dict.fromkeys((*target.after, *(issue_of_task[waited] for waited in task.start_after))))
            item = BacklogItem(
                title=task.title,
                why=why,
                where=", ".join(task.where) or target.where,
                source=source,
                labels=(),
                after=after,
                parent=parent,
                forecast=task.forecast,
            )
            found = file_issue(target.repo, target.timeout, item)
            new.append(task.id)
        elif found.parent != parent:
            github.make_sub_issue(target.repo, found.number, parent, target.timeout)
        issue_of_task[task.id] = found.number
    return FiledTasks(parent=parent, issues=issue_of_task, new=tuple(new))


def _what_the_worker_reads(document: str | None, task_id: str) -> str:
    """What the worker of task `task_id` reads in the parent issue, and in the plan document
    `document` when one holds the task. The words fit each form of the task in the document, such as
    a row of a task table or a paragraph. Without a document, the task's title is the whole task."""
    if document is None:
        return "the goal"
    return f"the goal, and what {document} says of {task_id}"


def _plan_line(plan: ShortPlan, tasks: FiledTasks) -> str:
    """The line that says which tasks of the plan this run filed."""
    if not tasks.new:
        return f"the plan {plan.name} under #{tasks.parent} is filed already"
    filed = ", ".join(f"{task_id} #{tasks.issues[task_id]}" for task_id in tasks.new)
    return f"filed the plan {plan.name} under #{tasks.parent}: {filed}"


def _plan_parent(filing: PlanFiling, plan: ShortPlan) -> int:
    """The parent of the plan: the open issue that `parent` names, issue n of a `backlog/<n>`
    branch, or the issue `Plan <name>` of the spec PR as `_open_plan_issue` finds or opens it."""
    if plan.parent is not None:
        _refuse_a_parent_that_is_no_open_issue(
            lambda item: github.issue(filing.repo, item, filing.timeout), plan.parent
        )
        return plan.parent
    number = backlog_issue(filing.branch)
    if number is not None:
        return number
    mark = f"The plan {plan.name} of spec PR #{filing.pr}."
    spec = next(iter(added_documents(filing.files, filing.specs_dir)), f"spec PR #{filing.pr}")
    why = f"**Why:** {mark} Read {spec} for the design and {plan.path} for the tasks."
    body = f"{why}\n\n**Done when:** every sub-issue has closed.\n"
    new = NewIssue(title=f"Plan {plan.name}", body=body, labels=())
    return _open_plan_issue(filing.repo, filing.timeout, new, mark)


def _open_plan_issue(repo: str, timeout: float, new: NewIssue, mark: str) -> int:  # noqa: PLR0913
    """The open issue of the title of `new` whose body holds `mark`, which an earlier run opened, or
    a new issue `new`."""
    titled = [
        item.number for item in github.open_items(repo, timeout) if item.title == new.title and not item.pull_request
    ]
    opened = next((item for item in titled if mark in github.issue(repo, item, timeout).body), None)
    return opened if opened is not None else github.create_issue(repo, new, timeout).number


def _refuse_a_parent_that_is_no_open_issue(read: Callable[[int], Issue], parent: int) -> Issue:
    """Refuse a parent that is a PR, a closed issue, or no item of the repository, before the filing,
    and return the parent as read."""
    try:
        found = read(parent)
    except YesMergeError as error:
        raise YesMergeError(f"the parent #{parent} is no issue of the repository: {error}") from error
    if found.pull_request or found.state != "open":
        raise YesMergeError(f"the parent #{parent} is no open issue, so no plan can take a sub-issue under it")
    return found


def _open_pull_request_of_the_branch(repo: str, timeout: float) -> int | None:
    """The open pull request whose head is the current folder's branch, or None."""
    branch = git.current_branch(Path.cwd(), timeout)
    return None if branch is None else _open_pull_request_of(repo, branch, timeout)


def seen(number: int, source: str, detail: str | None) -> int:
    repo, timeout = repository_and_timeout()
    print(record_recurrence(repo, timeout, number, Sighting(source=source, detail=detail)))
    return 0


def record_recurrence(repo: str, timeout: float, number: int, sighting: Sighting) -> str:  # noqa: PLR0913
    """Record the recurrence as `recurrence_recorded` does, and say whether it did."""
    if recurrence_recorded(repo, timeout, number, sighting):
        return f"recorded a recurrence on {repo}#{number} via {sighting.source}"
    return f"{repo}#{number} already recorded a recurrence via {sighting.source} today"


def recurrence_recorded(repo: str, timeout: float, number: int, sighting: Sighting) -> bool:  # noqa: PLR0913
    """Add the recurrence line of today's local date to the body of the issue, then post a comment,
    unless the source recorded a recurrence today already. Return whether the comment went out."""
    source, detail = sighting.source, sighting.detail
    recurrence = Recurrence(day=datetime.now(UTC).astimezone().date(), source=source)
    body = with_recurrence(live_backlog_issue(repo, number, timeout).body, recurrence)
    if body is None:
        return False
    github.edit_issue_body(repo, number, body, timeout)
    report = "" if detail is None else f"\n\nReport: {detail}"
    github.add_comment(repo, number, f"Seen again via {source}.{report}", timeout)
    return True


class AfterChange(FrozenModel):
    """The items that `yesmerge backlog after` names on the `after` line of an issue."""

    named: tuple[int, ...]
    #: True adds `named` after the line's other items. False replaces the line with `named`.
    keep_others: bool = False


def set_after(number: int, change: AfterChange, blocked_why: str | None) -> int:
    """Write the `after` line of the issue as `change` says, each item once, or remove the line when
    it names nothing. With `blocked_why`, then post a comment that names the line's items and the
    reason, and close the open work item of the issue's backlog branch as `_resolve_the_work_item` does."""
    if blocked_why is not None and not change.named:
        raise YesMergeError("--blocked needs --on or --add, the items that block the issue")
    repo, timeout = repository_and_timeout()
    body = live_backlog_issue(repo, number, timeout).body
    kept = parse_body(body).after if change.keep_others else ()
    named = tuple(dict.fromkeys((*kept, *change.named)))
    _refuse_a_loop(_read_the_named_items(repo, timeout, named), number, named)
    github.edit_issue_body(repo, number, with_after(body, named), timeout)
    print(f"{repo}#{number} waits for {numbers_text(named) or 'nothing'}")
    if blocked_why is not None:
        github.add_comment(repo, number, f"Blocked: waits for {numbers_text(named)}. {blocked_why}", timeout)
        print(_work_item_line(repo, timeout, number))
    return 0


def set_not_before(number: int, not_before: datetime) -> int:
    """Write the not-before line of the issue with `not_before`, in place of each earlier not-before
    line, so that the runner starts no worker on the issue before that time."""
    repo, timeout = repository_and_timeout()
    body = live_backlog_issue(repo, number, timeout).body
    github.edit_issue_body(repo, number, with_not_before(body, not_before), timeout)
    print(f"{repo}#{number} waits until {not_before_text(not_before)}")
    return 0


def _work_item_line(repo: str, timeout: float, number: int) -> str:
    """Close the open work item of the backlog branch of issue `number` as `_resolve_the_work_item`
    does, and return the line that says what the close did."""
    resolved = _resolve_the_work_item(repo, timeout, number)
    closed_none = f"closed no work item of {backlog_branch(number)}: none is open, or an open PR tracks it"
    return "; ".join(resolved or [closed_none])


class Split(FrozenModel):
    """A task block to file as the sub-issues of a parent, and the parent's Done-when line."""

    #: The document whose `## Tasks` heading holds the task block.
    document: Path
    #: The open issue that takes the sub-issues. None takes the block's `parent`, or a new issue.
    parent: int | None
    done_when: str


def split(request: Split) -> int:
    """File the task block of `request.document` under its parent as `_file_the_tasks` does, print
    what the filing did, and post one comment on the parent that names the parts, unless the parent
    holds that comment already. Under an existing parent, each sub-issue also waits for the open items of the parent's
    `after` line, the parent's body takes the Done-when line, and the open work item of the parent's
    backlog branch closes as `_resolve_the_work_item` does. Without a parent, the parent is a new
    issue `Plan <name>`."""
    plan = _task_block(request.document)
    if request.parent is not None and plan.parent not in (None, request.parent):
        raise YesMergeError(f"--parent names #{request.parent}, but the task block names the parent #{plan.parent}")
    parent = request.parent or plan.parent
    repo, timeout = repository_and_timeout()
    if parent is None:
        target = _new_parent_target(repo, timeout, plan, request.done_when)
    else:
        target = _split_target(repo, timeout, parent, request.done_when)
    tasks = _file_the_tasks(target, plan, _issues_by_source(repo, timeout))
    print(_plan_line(plan, tasks))
    marker = f"Split into the plan {plan.name}:"
    if not github.comments_by_marker(repo, target.parent, marker, timeout):
        parts = ", ".join(f"{task_id} #{number}" for task_id, number in tasks.issues.items())
        github.add_comment(repo, target.parent, f"{marker} {parts}. Done when: {request.done_when}", timeout)
    if parent is not None:
        print(_work_item_line(repo, timeout, parent))
    return 0


def _task_block(path: Path) -> ShortPlan:
    """The task block of the document at `path`, which a split files. Refuses a document without
    one and a block of fewer than `_FEWEST_SPLIT_TASKS` tasks."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise YesMergeError(f"cannot read the task block {path}: {error}") from error
    plan = parse_plan(str(path), text)
    if plan is None:
        raise YesMergeError(f"{path} has no `## Tasks` heading, so it holds no task block")
    if len(plan.tasks) < _FEWEST_SPLIT_TASKS:
        raise YesMergeError(f"a split needs {_FEWEST_SPLIT_TASKS} or more tasks, and {path} holds {len(plan.tasks)}")
    return plan


def _new_parent_target(repo: str, timeout: float, plan: ShortPlan, done_when: str) -> TaskTarget:  # noqa: PLR0913
    """The target of a split under the issue `Plan <name>`, as `_open_plan_issue` finds or opens it,
    with the Done-when line of `done_when` in its body, also on a rerun. The plan's name alone marks the issue and the Source line
    of each task, so that a rerun that spells the document's path in another way files nothing twice."""
    origin = "`yesmerge backlog split`"
    mark = f"The plan {plan.name} of {origin}."
    body = f"**Why:** {mark} Read {plan.path} for the tasks.\n\n**Done when:** {done_when}\n"
    parent = _open_plan_issue(repo, timeout, NewIssue(title=f"Plan {plan.name}", body=body, labels=()), mark)
    found = github.issue(repo, parent, timeout).body
    if (refreshed := with_done_when(found, done_when)) != found:
        github.edit_issue_body(repo, parent, refreshed, timeout)
    return TaskTarget(repo=repo, timeout=timeout, parent=parent, origin=origin, document=plan.path, where=plan.path)


def _split_target(repo: str, timeout: float, parent: int, done_when: str) -> TaskTarget:  # noqa: PLR0913
    """The target of a split under the open issue `parent`, whose sub-issues take the open items of
    its `after` line. A sub-issue whose task names no files names the parent in its Where line, in
    place of the parent's own files, which only some tasks change. Writes the Done-when line into
    the parent's body."""
    issue = _refuse_a_parent_that_is_no_open_issue(lambda item: github.issue(repo, item, timeout), parent)
    body = parse_body(issue.body)
    after = tuple(item for item in body.after if github.named_item_state(repo, item, timeout) == "open")
    github.edit_issue_body(repo, parent, with_done_when(issue.body, done_when), timeout)
    return TaskTarget(
        repo=repo,
        timeout=timeout,
        parent=parent,
        origin=f"issue #{parent}",
        document=None,
        where=f"parent issue #{parent}",
        after=after,
    )


def _read_the_named_items(repo: str, timeout: float, named: Sequence[int]) -> Callable[[int], Issue]:
    """The read of an issue or PR of the repository, with each item of `named` read once. Refuses a
    number that is no issue or PR of the repository."""

    @cache
    def read(item: int) -> Issue:
        return github.issue(repo, item, timeout)

    for item in named:
        try:
            read(item)
        except YesMergeError as error:
            raise YesMergeError(f"#{item} is no issue or PR of {repo}: {error}") from error
    return read


def _refuse_a_loop(read: Callable[[int], Issue], number: int, named: Sequence[int]) -> None:
    """Refuse the `after` line of issue `number` when the line names the issue itself, or an item whose
    `after` lines lead back to the issue."""
    if number in named:
        raise YesMergeError(f"#{number} cannot wait for itself")
    loop = _loop_back(read, number, named)
    if loop is not None:
        chain = ", which waits for ".join(f"#{item}" for item in loop[1:])
        raise YesMergeError(f"#{number} cannot wait for #{loop[0]}, because #{loop[0]} already waits for {chain}")


def _loop_back(read: Callable[[int], Issue], number: int, named: Sequence[int]) -> tuple[int, ...] | None:
    """The chain of named items from one of `named` to issue `number`, following the `after` lines of
    the open issues, or None when no chain reaches the issue."""
    seen: set[int] = set()
    chains: list[tuple[int, ...]] = [(item,) for item in named]
    while chains:
        chain = chains.pop()
        item = chain[-1]
        if item == number:
            return chain
        if item in seen:
            continue
        seen.add(item)
        found = read(item)
        if found.state == "open" and not found.pull_request:
            chains.extend((*chain, after) for after in parse_body(found.body).after)
    return None


class Drop(FrozenModel):
    """An issue to drop, why it goes, and the issues and PRs that carry its work."""

    issue: int
    reason: str
    #: The items that each dependent issue names in place of the dropped issue. Empty changes no
    #: `after` line.
    replaced_by: tuple[int, ...] = ()


def drop(request: Drop) -> int:
    """Drop the issue as `drop_issue` does. With `replaced_by`, first check the new `after` line of
    each dependent issue as `set_after` checks a line, then drop the issue, then post a comment on it
    that names the items, also when the issue was closed already, then write the lines.
    Without it, print the dependent issues and the command that moves their lines. A dependent issue
    is an open backlog issue whose `after` line names the dropped issue."""
    repo, timeout = repository_and_timeout()
    dependents = [
        issue for issue in github.open_backlog_issues(repo, timeout) if request.issue in parse_body(issue.body).after
    ]
    if not request.replaced_by:
        print(drop_issue(repo, timeout, request.issue, request.reason))
        if dependents:
            print(_dependents_line(request.issue, [issue.number for issue in dependents]))
        return 0
    new_after = _checked_new_after_lines(repo, timeout, request, dependents)
    print(drop_issue(repo, timeout, request.issue, request.reason))
    github.add_comment(repo, request.issue, f"Replaced by {numbers_text(request.replaced_by)}.", timeout)
    for issue in dependents:
        github.edit_issue_body(repo, issue.number, with_after(issue.body, new_after[issue.number]), timeout)
        print(f"{repo}#{issue.number} waits for {numbers_text(new_after[issue.number])}")
    return 0


def _checked_new_after_lines(  # noqa: PLR0913 - a model of repo and timeout would serve no other function of the module
    repo: str, timeout: float, request: Drop, dependents: Sequence[BacklogIssue]
) -> dict[int, tuple[int, ...]]:
    """The new `after` line of each dependent issue by number, with the items of `request.replaced_by`
    in place of the dropped issue. Refuses a replacement by the dropped issue itself, a replacement
    that is no issue or PR of `repo`, and a new line that loops back to its issue, before any write."""
    if request.issue in request.replaced_by:
        raise YesMergeError(f"#{request.issue} cannot replace itself")
    read = _read_the_named_items(repo, timeout, request.replaced_by)
    new_after: dict[int, tuple[int, ...]] = {}
    for issue in dependents:
        new_after[issue.number] = after_with_replacements(
            parse_body(issue.body).after, request.issue, request.replaced_by
        )
        _refuse_a_loop(read, issue.number, new_after[issue.number])
    return new_after


def _dependents_line(number: int, dependents: Sequence[int]) -> str:
    """The line that names the dependent issues of the dropped issue `number`, and the command that
    moves their `after` lines to the items that carry the work of the dropped issue."""
    return (
        f"{numbers_text(dependents)} still name #{number} in the After line; when other issues or PRs "
        f'carry the work of #{number}, run `yesmerge backlog drop {number} --reason "<why>" '
        "--replaced-by <each such item>`"
    )


def drop_issue(repo: str, timeout: float, number: int, reason: str) -> str:  # noqa: PLR0913
    """Drop the open sub-issues of the issue as `_drop_the_open_sub_issues` does, then close the issue
    as not planned with the reason, as `close_backlog_issue` does. The comment on the issue names the
    dropped sub-issues."""
    below = _drop_the_open_sub_issues(repo, timeout, number, reason)
    said = close_backlog_issue(repo, timeout, number, drop_close(repo, reason, below.issues))
    return "; ".join((*below.lines, said))


class SubIssueDrops(FrozenModel):
    """The sub-issues that a drop dropped at any depth, and the lines that say so."""

    issues: tuple[IssueReference, ...]
    lines: tuple[str, ...]


def _drop_the_open_sub_issues(repo: str, timeout: float, number: int, reason: str) -> SubIssueDrops:  # noqa: PLR0913
    """Drop each open sub-issue of issue `number` of `repo` with the reason, at any depth and the
    deepest first, and close the open work item of each as `_resolve_the_work_item` does. A sub-issue
    of another repository drops in that repository. The walk also goes below a closed sub-issue. A
    sub-issue that the human closed by hand can still hold an open sub-issue. No parent closes here,
    so that issue `number` closes with the reason of its own drop and not as `close_a_finished_parent`
    closes a parent."""
    issues: list[IssueReference] = []
    lines: list[str] = []
    for sub_issue in github.sub_issues(repo, number, timeout):
        below = _drop_the_open_sub_issues(sub_issue.repo, timeout, sub_issue.number, reason)
        lines.extend(below.lines)
        issues.extend(below.issues)
        if sub_issue.closing is None:
            close = drop_close(sub_issue.repo, reason, below.issues)
            lines.extend(_close_and_resolve(sub_issue.repo, timeout, sub_issue.number, close))
            issues.append(IssueReference(repo=sub_issue.repo, number=sub_issue.number))
    return SubIssueDrops(issues=tuple(issues), lines=tuple(lines))


def drop_close(repo: str, reason: str, dropped_sub_issues: Sequence[IssueReference]) -> IssueClose:
    """The close of a dropped issue of `repo`, whose comment names the reason and the dropped
    sub-issues. A sub-issue of another repository is named with its repository, such as
    `msoikis/other#12`, since its bare number would link to the issue of that number in `repo`."""
    comment = f"Dropped: {reason}"
    if dropped_sub_issues:
        comment += f"\n\nDropped with this issue: {_names_in(repo, dropped_sub_issues)}."
    return IssueClose(reason="not_planned", comment=comment, verb="dropped", text=reason)


def _names_in(repo: str, issues: Sequence[IssueReference]) -> str:
    """The issues as a comment in `repo` links them, such as `#12, owner/name#13`, each named as
    `IssueReference.name_in` names it."""
    return ", ".join(issue.name_in(repo) for issue in issues)


def finish_step(repo: str, timeout: float, number: int) -> str:
    """Close an issue of a step that only the human can do as completed, as `close_backlog_issue` does,
    once the human marked the step done on the dashboard."""
    return close_backlog_issue(repo, timeout, number, _step_done("on the dashboard"))


def done(issue: PullReference) -> int:
    """`yesmerge backlog done`: close the issue of a step that only the human can do, of the current
    folder's project or of another registered project, as `finish_step` closes it. An issue without the
    label `human-action` is refused, and nothing is closed."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, current):
        repo = current.repo if issue.repo is None else project_of_repo(connection, issue.repo).repo
    if HUMAN_ACTION_LABEL not in live_backlog_issue(repo, issue.number, timeout).labels:
        raise YesMergeError(f"{repo}#{issue.number} has no label {HUMAN_ACTION_LABEL}, so it is no step of the human")
    print(close_backlog_issue(repo, timeout, issue.number, _step_done("with yesmerge backlog done")))
    return 0


def _step_done(where: str) -> IssueClose:
    """The close of the issue of a step that the human marked done `where`, such as on the dashboard."""
    return IssueClose(
        reason="completed",
        comment=f"Done: the human marked the step done {where}.",
        verb="closed",
        text="the human's step is done",
    )


def hold_issue(repo: str, timeout: float, number: int) -> str:
    """Add the label `hold` to the issue, so that the runner starts no worker on it, and say so."""
    github.add_label(repo, number, HOLD_LABEL, timeout)
    return f"held {repo}#{number}: the runner starts no worker on it"


class IssueClose(FrozenModel):
    """How `close_issue_with_comment` closes an issue: why, the comment it posts first, and the verb
    and the text of the line that says so."""

    reason: IssueCloseReason
    comment: str
    verb: str
    text: str


def close_backlog_issue(repo: str, timeout: float, number: int, close: IssueClose) -> str:  # noqa: PLR0913
    """Close the issue as `close_issue_with_comment` does, then close the open work item of the
    issue's backlog branch as `_resolve_the_work_item` does, then the issue's parent as
    `close_a_finished_parent` does, and say so. The open work item of an issue closed already still
    closes."""
    closed = _close_and_resolve(repo, timeout, number, close)
    parent = close_a_finished_parent(repo, timeout, number)
    return "; ".join((*closed, *([] if parent is None else [parent])))


def _close_and_resolve(repo: str, timeout: float, number: int, close: IssueClose) -> list[str]:  # noqa: PLR0913
    """Close the issue as `close_issue_with_comment` does, then close the open work item of the
    issue's backlog branch as `_resolve_the_work_item` does, and return the lines that say so."""
    said = close_issue_with_comment(repo, timeout, number, close)
    return [said, *(_resolve_the_work_item(repo, timeout, number) or [])]


def close_a_finished_parent(repo: str, timeout: float, number: int) -> str | None:
    """Close the parent of issue `number` once every sub-issue of the parent closed, because a
    parent holds no work of its own, as `close_backlog_issue` does, and say so. A parent of another
    repository closes in that repository. None when the issue has no parent, or when a sub-issue of
    the parent is still open."""
    parent = github.issue(repo, number, timeout).parent_reference(repo)
    if parent is None:
        return None
    sub_issues = github.sub_issues(parent.repo, parent.number, timeout)
    if any(sub_issue.closing is None for sub_issue in sub_issues):
        return None
    return close_backlog_issue(parent.repo, timeout, parent.number, _parent_close(parent.repo, sub_issues))


def close_the_finished_parent_of_branch(repo: str, branch: str, timeout: float) -> None:
    """Close the parent of the issue of a `backlog/<n>` branch as `close_a_finished_parent` does, at
    the close of the branch's delivery, and print what the close did. A failed GitHub call prints a
    note and never stops the close of the delivery."""
    number = backlog_issue(branch)
    if number is None:
        return
    try:
        said = close_a_finished_parent(repo, timeout, number)
    except YesMergeError as error:
        print(f"could not close the finished parent of {repo}#{number}: {error}", file=sys.stderr)
        return
    if said is not None:
        print(said)


def close_the_delivered_issue(merged: MergedBranch, comment: str) -> str | None:
    """Close the backlog issue of the merged branch as completed, after `comment`, and say so. An issue
    with an open sub-issue stays open, because it closes at its last sub-issue. None for a branch of no
    backlog issue, and for an issue that is gone from GitHub. The work item stays open for the close of
    the delivery."""
    number = merged.issue
    found = None if number is None else github.named_item(merged.repo, number, merged.timeout)
    if number is None or found is None:
        return None
    if found.state == "open" and found.sub_issues.open:
        return f"left {merged.repo}#{number} open: it has {open_sub_issues_text(found.sub_issues)}"
    close = IssueClose(reason="completed", comment=comment, verb="closed", text=f"#{merged.pr} merged")
    return close_issue_with_comment(merged.repo, merged.timeout, number, close)


def _parent_close(repo: str, sub_issues: Sequence[ListedIssue]) -> IssueClose:
    """The close of a parent of `repo` whose every sub-issue closed. The comment names the done and
    the dropped sub-issues as `_names_in` names them. A parent whose every sub-issue was dropped
    closes as not planned, so that an `after` line that names the parent keeps waiting."""
    references = {
        IssueReference(repo=sub_issue.repo, number=sub_issue.number): sub_issue.closing == "closed as completed"
        for sub_issue in sub_issues
    }
    done = [reference for reference, completed in references.items() if completed]
    dropped = [reference for reference, completed in references.items() if not completed]
    lines = ["Closed: every sub-issue of this issue closed."]
    if done:
        lines.append(f"Done: {_names_in(repo, done)}.")
    if dropped:
        lines.append(f"Dropped: {_names_in(repo, dropped)}.")
    return IssueClose(
        reason="completed" if done else "not_planned",
        comment="\n\n".join(lines),
        verb="closed",
        text="every sub-issue closed",
    )


def close_issue_with_comment(repo: str, timeout: float, number: int, close: IssueClose) -> str:  # noqa: PLR0913
    """Post the comment, then close the issue, and say so. An issue closed already is left as it is."""
    if live_backlog_issue(repo, number, timeout).state == "closed":
        return f"{repo}#{number} is closed already"
    github.add_comment(repo, number, close.comment, timeout)
    github.close_issue(repo, number, close.reason, timeout)
    return f"{close.verb} {repo}#{number}: {close.text}"


def _resolve_the_work_item(repo: str, timeout: float, number: int) -> list[str] | None:
    """Close the open work item of the backlog branch of issue `number` as `resolved`, and return the
    lines that say so. The close ends the item's open lease, also the lease of a worker that still
    runs, because the drop ends the work. Then the uncommitted edits of the branch's worktree go, as
    `_discarded_edits_lines` says, so that the next sweep removes the worktree. A
    branch without an open work item gives None. So does a branch with an open PR, whose work item
    tracks that PR, and an issue of a repository that no project registers, such as a sub-issue in
    another repository."""
    branch = backlog_branch(number)
    with open_database() as connection:
        project = find_project_of_repo(connection, repo)
        if project is None:
            return None
        item = find_open_work_item(connection, project.id, branch)
        if item is None or _open_pull_request_number(repo, number, timeout) is not None:
            return None
        closing = work_item_closing(connection, item, "resolved", datetime.now(UTC))
        close_work_item(connection, closing)
    return [*closing_lines(closing), *_discarded_edits_lines(project.primary_checkout, branch, timeout)]


def _discarded_edits_lines(checkout: Path, branch: str, timeout: float) -> list[str]:
    """Discard the uncommitted edits of the worktree of `branch` as `git.discard_changes` does, and
    return the line that names the discarded paths. The sweep's cleanup keeps a worktree with such
    edits for good, and the work that made them ended. No worktree, a worktree without edits and
    the primary checkout give no line. A failed git call gives the line that names the failure,
    because the issue and the work item closed already."""
    try:
        worktree = git.worktree_of_branch(checkout, branch, timeout)
        if worktree is None or not worktree.is_dir() or worktree.resolve() == checkout.resolve():
            return []
        if git.is_clean(worktree, timeout):
            return []
        discarded = git.discard_changes(worktree, timeout)
    except YesMergeError as error:
        return [f"could not discard every uncommitted edit of {branch}, so its worktree stays: {error}"]
    return [f"discarded the uncommitted edits of the worktree {worktree} of {branch}: {', '.join(discarded)}"]


def _open_pull_request_number(repo: str, number: int, timeout: float) -> int | None:
    """The number of the open PR whose head is the backlog branch of issue `number`, or None."""
    return _open_pull_request_of(repo, backlog_branch(number), timeout)


def _open_pull_request_of(repo: str, branch: str, timeout: float) -> int | None:
    """The number of the open PR whose head is `branch`, or None."""
    pulls = github.open_pull_requests(repo, timeout).pull_requests
    return next((pull.number for pull in pulls if pull.head_branch == branch), None)


def repository_and_timeout() -> tuple[str, float]:
    """The repository of the project that holds the current folder, and the timeout of a call."""
    with project_database() as (_, project):
        return project.repo, load_machine_config().call_timeout_seconds


def live_backlog_issue(repo: str, number: int, timeout: float) -> Issue:
    """The issue, read live. A PR is refused, because a PR is no backlog issue."""
    found = github.issue(repo, number, timeout)
    if found.pull_request:
        raise YesMergeError(f"{repo}#{number} is a pull request, not a backlog issue")
    return found
