import pytest

from yesmerge.domain.kinds import backlog_issue, kind_of


@pytest.mark.parametrize(
    ("branch", "plan", "kind"),
    [
        ("backlog/7", "#5 Plan tidy", "#5 Plan tidy/#7"),
        ("backlog/42", None, "issue #42"),
        ("backlog/42-more", None, "ad hoc"),
        ("tidy/T1", None, "ad hoc"),
    ],
)
def test_the_kind_names_the_plan_and_the_issue_of_a_backlog_branch(branch: str, plan: str | None, kind: str) -> None:
    assert kind_of(branch, plan) == kind


@pytest.mark.parametrize(("branch", "issue"), [("backlog/42", 42), ("backlog/x", None), ("feature/backlog/42", None)])
def test_a_backlog_branch_names_its_issue(branch: str, issue: int | None) -> None:
    assert backlog_issue(branch) == issue
