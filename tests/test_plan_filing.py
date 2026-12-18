"""The filing of `yesmerge deliver`: the parent
and the sub-issues of each short manifest that a merged PR adds, and the rerun that files the rest.
A fake stands in for GitHub, and the plan's text stands in for the PR's head."""

from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import FakeGithub

from yesmerge.cli.backlog import PlanFiling, file_the_plans
from yesmerge.domain.backlog import ItemText, item_body, task_source
from yesmerge.domain.plans import PlanRefusedError
from yesmerge.models import YesMergeError
from yesmerge.models.github import BACKLOG_LABEL, ChangedFile, FiledIssue, NewIssue
from yesmerge.origins import git, github

REPO = "acme/widget"
PLAN_PATH = "docs/plans/2026-10-22-widget-plan.md"
SPEC_PATH = "docs/specs/2026-10-22-widget-design.md"
SPEC_PR = 12
MANIFEST = """# Plan — widget

## Tasks

```yaml
name: widget
tasks:
  - id: T1
    title: Build the widget
    start_after: []
    forecast: 120
  - id: T2
    title: Show the widget
    start_after: [T1]
  - id: T3
    title: Document the widget
    start_after: [T1]
```
"""
OLD_MANIFEST = """# Plan — widget

## Tasks

```yaml
name: widget
spec_pr: 12
tasks:
  - id: T1
    title: Build the widget
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: widget/T1
```
"""
TITLES = {"T1": "Build the widget", "T2": "Show the widget", "T3": "Document the widget"}
AFTER = {"T1": (), "T2": ("T1",), "T3": ("T1",)}
FORECASTS = {"T1": 120}
NEW_PARENT_BODY = (
    f"**Why:** The plan widget of spec PR #{SPEC_PR}. Read {SPEC_PATH} for the design and {PLAN_PATH} for the "
    "tasks.\n\n**Done when:** every sub-issue has closed.\n"
)


@pytest.fixture
def texts(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The text of each document at the PR's head."""
    found = {PLAN_PATH: MANIFEST, SPEC_PATH: "# Widget — design spec\n"}

    def fetch_commit(checkout: Path, commit: str, timeout: float) -> None:
        return None

    def file_at_ref(checkout: Path, ref: str, path: str, timeout: float) -> str:  # noqa: PLR0913
        return found[path]

    monkeypatch.setattr(git, "fetch_commit", fetch_commit)
    monkeypatch.setattr(git, "file_at_ref", file_at_ref)
    return found


def filing(branch: str, status: str = "added") -> PlanFiling:
    files = tuple(
        ChangedFile(path=path, additions=1, deletions=0, status=status, previous_path=None)
        for path in (PLAN_PATH, SPEC_PATH, "src/widget.py")
    )
    return PlanFiling(
        repo=REPO,
        timeout=1,
        checkout=Path("/checkout"),
        plans_dir=Path("docs/plans"),
        specs_dir=Path("docs/specs"),
        pr=SPEC_PR,
        head="abc",
        branch=branch,
        files=files,
    )


def task_body(task_id: str, parent: int, after: Sequence[int]) -> str:
    why = (
        f"Task {task_id} of the plan widget. Read parent issue #{parent} for the goal, and what "
        f"{PLAN_PATH} says of {task_id}."
    )
    text = ItemText(
        why=why,
        where=PLAN_PATH,
        source=task_source(task_id, "widget", f"spec PR #{SPEC_PR}"),
        after=tuple(after),
        forecast=FORECASTS.get(task_id),
    )
    return item_body(text)


def add_issue(fake: FakeGithub, number: int, labels: Sequence[str] = (), title: str | None = None) -> None:  # noqa: PLR0913
    fake.issues[number] = (title or f"Issue {number}", "")
    fake.labels[number] = list(labels)


def add_task(fake: FakeGithub, task_id: str, number: int, parent: int | None, after: Sequence[int] = ()) -> None:  # noqa: PLR0913
    """A sub-issue that an earlier run of the filing opened, or one whose attachment failed."""
    fake.issues[number] = (TITLES[task_id], task_body(task_id, 40, after))
    fake.labels[number] = ["backlog"]
    if parent is not None:
        fake.parents[number] = parent


def assert_filed(fake: FakeGithub, parent: int, numbers: dict[str, int]) -> None:
    """Each task's issue holds the task's title and body, the label `backlog`, and the parent."""
    for task_id, number in numbers.items():
        after = [numbers[waited] for waited in AFTER[task_id]]
        assert fake.issues[number] == (TITLES[task_id], task_body(task_id, parent, after))
        assert (fake.labels[number], fake.parents[number]) == (["backlog"], parent)


@pytest.mark.parametrize(
    ("branch", "manifest_parent", "parent"),
    [("backlog/40", None, 40), ("feature", 50, 50), ("feature", None, 51)],
    ids=["backlog-branch", "parent-key", "new-parent"],
)
def test_the_filing_files_each_task_under_the_parent_in_start_order(  # noqa: PLR0913
    fake_github: FakeGithub, texts: dict[str, str], branch: str, manifest_parent: int | None, parent: int
) -> None:
    add_issue(fake_github, 40)
    add_issue(fake_github, 50)
    if manifest_parent is not None:
        texts[PLAN_PATH] = MANIFEST.replace("name: widget\n", f"name: widget\nparent: {manifest_parent}\n")
    first = 52 if parent == 51 else 51
    numbers = {"T1": first, "T2": first + 1, "T3": first + 2}
    assert file_the_plans(filing(branch)) == [
        f"filed the plan widget under #{parent}: T1 #{first}, T2 #{first + 1}, T3 #{first + 2}"
    ]
    assert_filed(fake_github, parent, numbers)
    if parent == 51:
        assert (fake_github.issues[51], fake_github.labels[51]) == (("Plan widget", NEW_PARENT_BODY), [])


REOPEN_COMMENT = (
    f"Reopened: the merge of #{SPEC_PR} closed this issue, which takes the tasks of its plan, "
    "and closes at its last sub-issue."
)


@pytest.mark.parametrize(
    ("branch", "manifest_parent"), [("backlog/40", None), ("feature", 40)], ids=["backlog-branch", "parent-key"]
)
def test_the_filing_reopens_a_parent_that_the_merge_of_the_spec_pr_closed(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    fake_github: FakeGithub, texts: dict[str, str], branch: str, manifest_parent: int | None
) -> None:
    """The spec PR's body closed the parent, such as by a line `Closes #40`, as #3092 did on 2026-12-18."""
    add_issue(fake_github, 40)
    fake_github.closed[40] = "completed"
    fake_github.closers[40] = SPEC_PR
    if manifest_parent is not None:
        texts[PLAN_PATH] = MANIFEST.replace("name: widget\n", f"name: widget\nparent: {manifest_parent}\n")
    assert file_the_plans(filing(branch)) == ["filed the plan widget under #40: T1 #41, T2 #42, T3 #43"]
    assert_filed(fake_github, 40, {"T1": 41, "T2": 42, "T3": 43})
    assert (fake_github.closed, fake_github.comments) == ({}, [(40, REOPEN_COMMENT)])


def test_a_failed_comment_after_the_reopen_names_the_command_that_posts_it(
    fake_github: FakeGithub, texts: dict[str, str]
) -> None:
    add_issue(fake_github, 40)
    fake_github.closed[40] = "completed"
    fake_github.closers[40] = SPEC_PR
    fake_github.failing.add("add_comment")
    with pytest.raises(YesMergeError) as raised:
        file_the_plans(filing("backlog/40"))
    assert str(raised.value) == (
        f"reopened {REPO}#40, but could not post why: `gh add_comment` exited 1: HTTP 502; run "
        f'`gh issue comment 40 --repo {REPO} --body "{REOPEN_COMMENT}"`'
    )
    assert (fake_github.closed, sorted(fake_github.issues)) == ({}, [40])


@pytest.mark.parametrize("closer", [None, SPEC_PR - 1], ids=["closed-by-a-person", "closed-by-another-pr"])
def test_the_filing_leaves_closed_a_parent_that_the_spec_pr_did_not_close(
    fake_github: FakeGithub, texts: dict[str, str], closer: int | None
) -> None:
    add_issue(fake_github, 40)
    fake_github.closed[40] = "completed"
    if closer is not None:
        fake_github.closers[40] = closer
    with pytest.raises(YesMergeError, match="the parent #40 is no open issue"):
        file_the_plans(filing("backlog/40"))
    assert (fake_github.closed, fake_github.comments, sorted(fake_github.issues)) == ({40: "completed"}, [], [40])


def test_a_rerun_finds_the_new_parent_of_the_first_run_and_opens_no_issue(
    fake_github: FakeGithub, texts: dict[str, str]
) -> None:
    add_issue(fake_github, 40, title="Plan widget")
    file_the_plans(filing("feature"))
    issues = dict(fake_github.issues)
    assert file_the_plans(filing("feature")) == ["the plan widget under #41 is filed already"]
    assert fake_github.issues == issues


def test_a_rerun_files_no_task_twice_when_github_lists_the_label_empty_at_first(
    fake_github: FakeGithub, texts: dict[str, str]
) -> None:
    """GitHub answers the first two lists of the label `backlog` of the rerun with an empty array, as
    GitHub once did, and the third list holds the tasks of the first run."""
    add_issue(fake_github, 40)
    file_the_plans(filing("backlog/40"))
    issues = dict(fake_github.issues)
    fake_github.empty_label_lists[BACKLOG_LABEL] = github.LABEL_LIST_TRIES - 1
    assert file_the_plans(filing("backlog/40")) == ["the plan widget under #40 is filed already"]
    assert fake_github.issues == issues


@pytest.mark.parametrize(
    ("closed", "parent_of_t2"),
    [(False, 40), (True, 40), (False, None)],
    ids=["two-of-three-filed", "a-sub-issue-closed-as-not-planned", "a-failed-attachment"],
)
def test_a_rerun_files_only_the_tasks_that_no_issue_carries(  # noqa: PLR0913
    fake_github: FakeGithub, texts: dict[str, str], closed: bool, parent_of_t2: int | None
) -> None:
    """T1 is issue 41 and T2 is issue 42 from an earlier run. The rerun files T3 after issue 41, also
    when issue 41 was dropped, and attaches issue 42 when its attachment failed."""
    add_issue(fake_github, 40)
    add_task(fake_github, "T1", 41, 40)
    add_task(fake_github, "T2", 42, parent_of_t2, [41])
    if closed:
        fake_github.closed[41] = "not_planned"
    assert file_the_plans(filing("backlog/40")) == ["filed the plan widget under #40: T3 #43"]
    assert_filed(fake_github, 40, {"T1": 41, "T2": 42, "T3": 43})
    assert fake_github.closed == ({41: "not_planned"} if closed else {})


def test_a_failure_on_the_second_task_raises_and_the_rerun_files_the_rest(
    fake_github: FakeGithub, texts: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    add_issue(fake_github, 40)
    calls: list[str] = []

    def fails_on_the_second(repo: str, new: NewIssue, timeout: float) -> FiledIssue:
        calls.append(new.title)
        if len(calls) == 2:
            raise YesMergeError("`gh api` exited 1: HTTP 502")
        return FakeGithub.create_issue(fake_github, repo, new, timeout)

    monkeypatch.setattr(github, "create_issue", fails_on_the_second)
    with pytest.raises(YesMergeError, match="HTTP 502"):
        file_the_plans(filing("backlog/40"))
    assert sorted(fake_github.issues) == [40, 41]
    assert file_the_plans(filing("backlog/40")) == ["filed the plan widget under #40: T2 #42, T3 #43"]
    assert_filed(fake_github, 40, {"T1": 41, "T2": 42, "T3": 43})


@pytest.mark.parametrize(
    ("manifest", "error", "refusal"),
    [
        (MANIFEST.replace("name: widget\n", "name: widget\nparent: 50\n"), YesMergeError, "the parent #50 is no open"),
        (
            MANIFEST.replace("    forecast: 120\n", "    branch: widget/T1\n"),
            PlanRefusedError,
            "line 8: the manifest has fields of the old form",
        ),
        (OLD_MANIFEST, PlanRefusedError, "line 9: the manifest has fields of the old form"),
        (MANIFEST.replace("name: widget\n", "name: widget\nparent: #50\n"), PlanRefusedError, "parent has no value"),
    ],
    ids=["closed-parent", "short-manifest-with-a-branch", "old-manifest", "parent-with-only-a-comment"],
)
def test_the_filing_refuses_a_closed_parent_and_a_manifest_of_the_old_form(  # noqa: PLR0913
    fake_github: FakeGithub, texts: dict[str, str], manifest: str, error: type[YesMergeError], refusal: str
) -> None:
    add_issue(fake_github, 50)
    fake_github.closed[50] = "completed"
    texts[PLAN_PATH] = manifest
    with pytest.raises(error, match=refusal):
        file_the_plans(filing("feature"))
    assert sorted(fake_github.issues) == [50]


def test_a_pr_that_only_modifies_a_plan_files_nothing(fake_github: FakeGithub, texts: dict[str, str]) -> None:
    texts[PLAN_PATH] = MANIFEST
    assert file_the_plans(filing("feature", "modified")) == []
    assert fake_github.issues == {}
