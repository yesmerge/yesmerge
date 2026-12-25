"""The backlog items: the body in both directions, the six
`yesmerge backlog` commands and their refusals. A fake stands in for GitHub."""

import json
import os
import re
import shutil
from collections.abc import Callable, Generator, Mapping
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import MappingProxyType
from typing import NamedTuple
from zoneinfo import ZoneInfo

import pytest
from board_samples import pull, sub_issue
from conftest import CALL_TIMEOUT, COMMENT_URL, FakeGithub, RegisteredCheckout, add_a_plan_of_two_tasks, git, local_zone

from yesmerge.cli import main
from yesmerge.cli.backlog import (
    _parent_close,  # pyright: ignore[reportPrivateUsage]
    drop_close,
    finish_step,
    hold_issue,
)
from yesmerge.cli.worktree_cleanup import clean_up
from yesmerge.domain.backlog import (
    HOLD_LABEL,
    HUMAN_ACTION_LABEL,
    UNDONE_STATES,
    URGENT_LABEL,
    BacklogBody,
    ItemText,
    Recurrence,
    after_with_replacements,
    backlog_line,
    backlog_wait,
    closes_at_the_merge,
    item_body,
    newest_merged_pull_request,
    parse_body,
    with_after,
    with_done_when,
    with_not_before,
    with_recurrence,
)
from yesmerge.domain.plans import parse_plan
from yesmerge.models.github import (
    NO_SUB_ISSUES,
    BacklogIssue,
    Comment,
    FiledIssue,
    IssueCloseReason,
    IssueReference,
    NewIssue,
    SubIssueCount,
)
from yesmerge.models.plans import ShortPlan, ShortTask
from yesmerge.models.work import Claim, Intake
from yesmerge.origins import github
from yesmerge.store.connection import open_database
from yesmerge.store.projects import add_project, project_of_repo
from yesmerge.store.work import claim, find_open_work_item, open_lease_of_branch, work_items_of_branch

WHY = "a retry sleep\n\npages #ai-monitor"
NOW = datetime(2026, 10, 6, 9, 0, tzinfo=UTC)
INTAKE = Intake(tier="auto", criterion="criterion 1: a bug with a confirmed cause")
FIELDS = {
    "--title": "Raise the gap",
    "--why": WHY,
    "--where": "monitor.py:23",
    "--source": "daily review",
}
FILED_BODY = f"**Why:** {WHY}\n\n**Where:** monitor.py:23\n\n**Source:** daily review\n"
CYCLE_STANDARD = Path(__file__).parents[1] / "src" / "yesmerge" / "standards" / "cycle-standards.md"
SPECS_SKILL = Path(__file__).parents[1] / "src" / "yesmerge" / "skills" / "writing-design-specs" / "SKILL.md"
#: A body that the old tooling filed and dated, with a made-up problem.
OLD_TOOLING_BODY = (
    "**Why:** 12 health-check runs described a live checkout outage as a state unknown from here, "
    "because the monitor shares a host with the shop\n\n**Where:** scripts/healthcheck/checks.py:270\n\n"
    "**Source:** daily review 2026-09-25\n\n## Recurrence\n\n- 2026-09-26, daily review\n"
)


def test_a_body_with_recurrences_reads_back_its_recurrences() -> None:
    body = item_body(ItemText(why=WHY, where="monitor.py:23", source="daily review"))
    for day, source in [(26, "daily review"), (26, "PR #9"), (27, "daily review")]:
        added = with_recurrence(body, Recurrence(day=date(2026, 9, day), source=source))
        assert added is not None
        body = added
    assert body == (
        f"{FILED_BODY}\n## Recurrence\n\n- 2026-09-26, daily review\n- 2026-09-26, PR #9\n- 2026-09-27, daily review\n"
    )
    assert parse_body(body).recurrences == (
        Recurrence(day=date(2026, 9, 26), source="daily review"),
        Recurrence(day=date(2026, 9, 26), source="PR #9"),
        Recurrence(day=date(2026, 9, 27), source="daily review"),
    )
    assert with_recurrence(body, Recurrence(day=date(2026, 9, 26), source="PR #9")) is None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            OLD_TOOLING_BODY,
            BacklogBody(
                recurrences=(Recurrence(day=date(2026, 9, 26), source="daily review"),),
                paths=("scripts/healthcheck/checks.py",),
                why=OLD_TOOLING_BODY.removeprefix("**Why:** ").partition("\n\n")[0],
                source="daily review 2026-09-25",
            ),
        ),
        (
            "**Why:** slow\r\n\r\n**Where:** a.py\r\n\r\n**Source:** PR #3\r\n\r\n**From:** #3\r\n\r\n"
            "## Recurrence\r\n\r\n- 2026-09-20, PR #4\r\n",
            BacklogBody(
                recurrences=(Recurrence(day=date(2026, 9, 20), source="PR #4"),),
                from_pr=3,
                paths=("a.py",),
                why="slow",
                source="PR #3",
            ),
        ),
        ("Found by hand.\n\n**Where:** a.py", BacklogBody(recurrences=(), paths=("a.py",))),
    ],
    ids=["filed-by-the-old-tooling", "edited-on-github", "written-by-hand"],
)
def test_a_body_reads_the_fields_it_holds(body: str, expected: BacklogBody) -> None:
    assert parse_body(body) == expected


JERUSALEM = ZoneInfo("Asia/Jerusalem")


@pytest.mark.parametrize(
    ("body", "not_before", "problem"),
    [
        pytest.param(
            "Decide later.\n\nNot before: 2026-10-18\n", datetime(2026, 10, 18, tzinfo=JERUSALEM), None, id="a-day"
        ),
        pytest.param(
            "Not before: 2026-10-18 06:30", datetime(2026, 10, 18, 6, 30, tzinfo=JERUSALEM), None, id="a-day-and-a-time"
        ),
        pytest.param(
            "**Not before:** 2026-10-18 06:30", datetime(2026, 10, 18, 6, 30, tzinfo=JERUSALEM), None, id="in-bold"
        ),
        pytest.param(
            "**Source:** the health monitor\n\n## Recurrence\n\n- 2026-10-19, the health monitor\n\n"
            "Not before: 2026-10-20 04:00\n",
            datetime(2026, 10, 20, 4, 0, tzinfo=JERUSALEM),
            None,
            id="appended-below-the-recurrence-heading",
        ),
        pytest.param(
            "Not before: 2026-10-18 04:00\n\n## Recurrence\n\n- 2026-10-19, the health monitor\n\n"
            "Not before: 2026-10-20 04:00\n",
            datetime(2026, 10, 20, 4, 0, tzinfo=JERUSALEM),
            None,
            id="a-newer-line-appended-below-an-older-one",
        ),
        pytest.param(
            "Not before: next week",
            None,
            "the line `Not before: next week` holds no date YYYY-MM-DD or YYYY-MM-DD HH:MM",
            id="neither-form",
        ),
        pytest.param("Decide later.", None, None, id="no-line"),
    ],
)
@pytest.mark.usefixtures("jerusalem_time")
def test_the_not_before_line_reads_as_a_local_time_or_as_its_problem(
    body: str, not_before: datetime | None, problem: str | None
) -> None:
    parsed = parse_body(body)
    assert (parsed.not_before, parsed.not_before_problem) == (not_before, problem)


def test_the_after_line_goes_after_the_source_line_and_reads_back() -> None:
    body = with_after(OLD_TOOLING_BODY, (125, 150))
    assert body == OLD_TOOLING_BODY.replace(
        "2026-09-25\n\n## Recurrence", "2026-09-25\n\n**After:** #125, #150\n\n## Recurrence"
    )
    assert parse_body(body).after == (125, 150)
    assert parse_body(with_after(body, (7,))).after == (7,)
    assert with_after(body, ()) == OLD_TOOLING_BODY
    assert (
        item_body(ItemText(why=WHY, where="monitor.py:23", source="daily review", after=(3,)))
        == f"{FILED_BODY}\n**After:** #3\n"
    )
    assert with_after("Found by hand.\n", (3,)) == "Found by hand.\n\n**After:** #3\n"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        pytest.param(FILED_BODY, f"{FILED_BODY}\n**Not before:** 2026-10-21 09:00\n", id="new-line"),
        pytest.param(
            f"{FILED_BODY}\n**Not before:** 2026-10-20 09:00\n\n**From:** #18\n",
            f"{FILED_BODY}\n**Not before:** 2026-10-21 09:00\n\n**From:** #18\n",
            id="replaced-line",
        ),
        pytest.param(
            f"{FILED_BODY}\n## Recurrence\n\n- 2026-10-19, the health monitor\n\n\n\nNot before: next week\n\n\n"
            "Not before: 2026-10-20\n",
            f"{FILED_BODY}\n**Not before:** 2026-10-21 09:00\n\n## Recurrence\n\n- 2026-10-19, the health monitor\n",
            id="lines-appended-by-hand-below-the-recurrence-heading",
        ),
        pytest.param("**Why:** a goal\n", "**Why:** a goal\n\n**Not before:** 2026-10-21 09:00\n", id="no-source-line"),
    ],
)
@pytest.mark.usefixtures("jerusalem_time")
def test_the_not_before_line_goes_after_the_source_line_and_replaces_each_earlier_one(body: str, expected: str) -> None:
    """A hand edit appended the plain lines below the recurrences, the first of them with no date. The
    moment falls in the summer time of Asia/Jerusalem, when the fixed zone of `jerusalem_time` on
    Windows has the same offset."""
    moment = datetime(2026, 10, 21, 6, 0, tzinfo=UTC)
    replaced = with_not_before(body, moment)
    assert replaced == expected
    assert (parse_body(replaced).not_before, parse_body(replaced).not_before_problem) == (moment, None)


def test_the_undone_states_of_the_cycle_standard_are_the_undone_states_of_the_code() -> None:
    paragraph = (
        CYCLE_STANDARD.read_text(encoding="utf-8").split("**The After line.**")[1].split("**A blocked issue.**")[0]
    )
    assert set(re.findall(r"^- `([^`]+)`: ", paragraph, re.MULTILINE)) == UNDONE_STATES


@pytest.mark.parametrize(
    ("body", "forecast"),
    [
        pytest.param(
            item_body(ItemText(why=WHY, where="a.py", source="task T2", after=(3,), forecast=30)),
            30,
            id="written-by-the-filing",
        ),
        pytest.param("**Source:** task T2\r\n\r\n**Forecast:** 0 code lines\r\n", 0, id="edited-on-github"),
        pytest.param("**Source:** task T2\n\n**Forecast:** 40 net source lines\n", 40, id="filed-before-code-lines"),
        pytest.param("**Source:** task T2\n\n**Forecast:** about thirty code lines\n", None, id="no-number"),
        pytest.param(FILED_BODY, None, id="no-line"),
    ],
)
def test_the_forecast_line_reads_back_its_code_lines(body: str, forecast: int | None) -> None:
    assert parse_body(body).forecast == forecast


@pytest.fixture
def repository(registered_checkout: RegisteredCheckout) -> None:
    """The registered repository `acme/widget` as the current folder."""
    (registered_checkout.folder / "yesmerge.toml").write_text("")


def file_command(**changed: str) -> list[str]:
    """`yesmerge backlog file` with `FIELDS`, and each field of `changed` in place of its value or added."""
    fields = FIELDS | {f"--{name}": value for name, value in changed.items()}
    return ["backlog", "file", *(item for field in fields.items() for item in field)]


@pytest.mark.usefixtures("repository")
def test_file_opens_the_issue_with_the_mark_and_the_labels_beside_it(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([*file_command(), "--label", "cleanup", "escape"]) == 0
    assert capsys.readouterr().out == "filed acme/widget#1: Raise the gap (backlog, cleanup, escape)\n"
    assert main([*file_command(), "--label", "cleanup", "--label", "escape", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"number": 2}
    assert fake_github.issues == {1: ("Raise the gap", FILED_BODY), 2: ("Raise the gap", FILED_BODY)}
    assert fake_github.labels == {1: ["backlog", "cleanup", "escape"], 2: ["backlog", "cleanup", "escape"]}


@pytest.mark.usefixtures("repository")
def test_file_refuses_a_tier_and_writes_the_mark_once(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        main(file_command(tier="auto"))
    assert "unrecognized arguments: --tier auto" in capsys.readouterr().err
    assert main([*file_command(), "--label", "backlog", "cleanup"]) == 0
    assert fake_github.labels == {1: ["backlog", "cleanup"]}


@pytest.mark.parametrize(
    ("field", "value", "refusal"),
    [
        ("title", " ", "a blank text"),
        ("title", "Raise\nthe gap", "a text of several lines"),
        ("why", "\n", "a blank text"),
        ("where", "monitor.py\n23", "a text of several lines"),
        ("source", "daily\nreview", "a text of several lines"),
        ("label", "clean\nup", "a text of several lines"),
        ("quote", " \n", "a blank text"),
    ],
)
@pytest.mark.usefixtures("repository")
def test_file_refuses_a_blank_field_and_a_line_break(  # noqa: PLR0913
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], field: str, value: str, refusal: str
) -> None:
    with pytest.raises(SystemExit):
        main(file_command(**{field: value}))
    assert refusal in capsys.readouterr().err
    assert fake_github.issues == {}


@pytest.mark.usefixtures("repository")
def test_file_opens_the_body_with_the_human_s_words_as_a_quote_and_reads_the_fields_back(
    fake_github: FakeGithub,
) -> None:
    assert main([*file_command(), "--quote", "keep the gap\n\nat one minute"]) == 0
    body = fake_github.issues[1][1]
    assert body == f"## The human's words\n\n> keep the gap\n>\n> at one minute\n\n{FILED_BODY}"
    assert parse_body(body) == BacklogBody(recurrences=(), paths=("monitor.py",), why=WHY, source="daily review")


def test_a_quote_that_holds_the_recurrence_heading_leaves_the_fields_and_the_recurrences_readable() -> None:
    text = ItemText(
        why=WHY, where="monitor.py:23", source="daily review", after=(3,), quote="## Recurrence\n- 2026-09-20, me"
    )
    filed = item_body(text)
    assert filed == f"## The human's words\n\n> ## Recurrence\n> - 2026-09-20, me\n\n{FILED_BODY}\n**After:** #3\n"
    body = with_recurrence(filed, Recurrence(day=date(2026, 9, 26), source="PR #9"))
    assert body is not None
    assert parse_body(body) == BacklogBody(
        recurrences=(Recurrence(day=date(2026, 9, 26), source="PR #9"),),
        after=(3,),
        paths=("monitor.py",),
        why=WHY,
        source="daily review",
    )


@pytest.mark.usefixtures("repository")
def test_file_writes_the_after_line_of_the_items_the_issue_waits_for(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.add(9, "feature", "OPEN")
    assert main([*file_command(), "--after", "9"]) == 0
    assert fake_github.issues[10] == ("Raise the gap", f"{FILED_BODY}\n**After:** #9\n")
    fake_github.unknown.add(30)
    assert main([*file_command(), "--after", "9", "30"]) == 1
    assert capsys.readouterr().err.startswith("yesmerge: #30 is no issue or PR of acme/widget: ")
    assert list(fake_github.issues) == [10]


@pytest.mark.usefixtures("repository")
def test_a_production_check_issue_that_waits_for_another_posts_the_fold_on_it_alone(
    fake_github: FakeGithub,
) -> None:
    fake_github.issues[7] = ("Check the delivery of #5 in production", "")
    fake_github.issues[8] = ("Check the delivery of #6 in production for good", "")
    fake_github.add(9, "feature", "OPEN")
    assert main([*file_command(title="Check the delivery of #9 in production"), "--after", "7", "8", "9"]) == 0
    assert main([*file_command(), "--after", "7"]) == 0
    assert fake_github.comments == [
        (7, "The worker of this issue also checks the delivery of #9, whose production-check issue is #10.")
    ]


@pytest.mark.usefixtures("repository")
def test_the_fold_reads_the_waited_issue_before_the_filing(
    fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_github.issues[7] = ("Check the delivery of #5 in production", "")
    create = github.create_issue

    def create_then_fail_each_read(repo: str, new: NewIssue, timeout: float) -> FiledIssue:
        filed = create(repo, new, timeout)
        fake_github.failing.add("issue")
        return filed

    monkeypatch.setattr(github, "create_issue", create_then_fail_each_read)
    assert main([*file_command(title="Check the delivery of #9 in production"), "--after", "7"]) == 0
    assert fake_github.comments == [
        (7, "The worker of this issue also checks the delivery of #9, whose production-check issue is #1.")
    ]


@pytest.mark.usefixtures("repository")
def test_a_failed_post_of_the_fold_names_the_filed_issue_and_the_comment_to_post(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[7] = ("Check the delivery of #5 in production", "")
    fake_github.failing.add("add_comment")
    assert main([*file_command(title="Check the delivery of #9 in production"), "--after", "7"]) == 1
    errors = capsys.readouterr().err
    assert "filed acme/widget#1, but could not post on #7 that its worker also checks the delivery of #9" in errors
    assert "`gh issue comment 7 --repo acme/widget --body " in errors
    assert list(fake_github.issues) == [7, 1]


@pytest.mark.parametrize("not_before", ["2026-10-21 03:15", "2026-10-21T00:15+00:00"], ids=["local", "with-offset"])
@pytest.mark.usefixtures("repository", "jerusalem_time")
def test_file_writes_the_not_before_line_in_local_time(fake_github: FakeGithub, not_before: str) -> None:
    """The moment falls in the summer time of Asia/Jerusalem, when the fixed zone of `jerusalem_time`
    on Windows has the same offset."""
    assert main([*file_command(), "--not-before", not_before]) == 0
    expected = f"{FILED_BODY}\n**Not before:** 2026-10-21 03:15\n"
    assert fake_github.issues == {1: ("Raise the gap", expected)}
    assert parse_body(expected).not_before == datetime(2026, 10, 21, 3, 15, tzinfo=JERUSALEM)


@pytest.mark.parametrize(
    ("not_before", "refusal"),
    [
        ("after the run", "'after the run' holds no date YYYY-MM-DD or YYYY-MM-DD HH:MM"),
        ("2026-10-28 03:15:59", "'2026-10-28 03:15:59' holds seconds, and the not-before line holds the minute alone"),
    ],
    ids=["no-time", "seconds"],
)
@pytest.mark.usefixtures("repository")
def test_file_refuses_a_not_before_text_of_no_minute(  # noqa: PLR0913
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], not_before: str, refusal: str
) -> None:
    with pytest.raises(SystemExit):
        main([*file_command(), "--not-before", not_before])
    assert refusal in capsys.readouterr().err
    assert fake_github.issues == {}


@pytest.mark.usefixtures("repository")
def test_file_with_a_parent_files_a_sub_issue_of_an_open_issue_alone_and_removes_its_label_backlog(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[4] = ("The plan", "")
    fake_github.labels[4] = ["backlog", "cleanup"]
    assert main([*file_command(), "--parent", "4"]) == 0
    assert main([*file_command(), "--parent", "4"]) == 0
    assert fake_github.parents == {5: 4, 6: 4}
    assert fake_github.labels[4] == ["cleanup"]
    fake_github.add(9, "feature", "OPEN")
    fake_github.issues[10] = ("A closed plan", "")
    fake_github.labels[10] = []
    fake_github.closed[10] = "completed"
    assert main([*file_command(), "--parent", "9"]) == 1
    assert main([*file_command(), "--parent", "10"]) == 1
    fake_github.unknown.add(30)
    assert main([*file_command(), "--parent", "30"]) == 1
    errors = capsys.readouterr().err
    assert "the parent #9 is no open issue" in errors
    assert "the parent #10 is no open issue" in errors
    assert "the parent #30 is no issue of the repository" in errors
    assert list(fake_github.issues) == [4, 5, 6, 10]


@pytest.mark.usefixtures("repository")
def test_a_failed_removal_of_the_parent_s_label_names_the_filed_sub_issue(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[4] = ("The plan", "")
    fake_github.labels[4] = ["backlog"]
    fake_github.failing.add("remove_label")
    assert main([*file_command(), "--parent", "4"]) == 1
    assert fake_github.parents == {5: 4}
    errors = capsys.readouterr().err
    assert "filed acme/widget#5 under #4, but could not remove the label backlog from #4" in errors
    assert "file no second sub-issue" in errors


@pytest.mark.parametrize(
    ("parent_labels", "commands"),
    [
        (
            ["backlog"],
            "`gh issue edit 5 --repo acme/widget --parent 4`, "
            "then `gh issue edit 4 --repo acme/widget --remove-label backlog`",
        ),
        (["cleanup"], "`gh issue edit 5 --repo acme/widget --parent 4`\n"),
    ],
)
@pytest.mark.usefixtures("repository")
def test_a_failed_sub_issue_link_names_the_commands_that_finish_the_filing(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], parent_labels: list[str], commands: str
) -> None:
    fake_github.issues[4] = ("The plan", "")
    fake_github.labels[4] = parent_labels
    fake_github.failing.add("make_sub_issue")
    assert main([*file_command(), "--parent", "4"]) == 1
    assert (list(fake_github.issues), fake_github.parents, fake_github.labels[4]) == ([4, 5], {}, parent_labels)
    errors = capsys.readouterr().err
    assert (
        f"filed acme/widget#5, but `gh make_sub_issue` exited 1: HTTP 502; file no second sub-issue, and run {commands}"
        in errors
    )


@pytest.mark.usefixtures("repository")
def test_after_replaces_and_clears_the_line(fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]) -> None:
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    fake_github.labels[4] = ["tier:human"]
    fake_github.add(9, "feature", "MERGED")
    fake_github.issues[5] = ("Other", FILED_BODY)
    assert main(["backlog", "after", "4", "--on", "9", "5"]) == 0
    assert parse_body(fake_github.issues[4][1]).after == (9, 5)
    assert main(["backlog", "after", "4", "--clear"]) == 0
    assert fake_github.issues[4][1] == FILED_BODY
    assert capsys.readouterr().out == "acme/widget#4 waits for #9, #5\nacme/widget#4 waits for nothing\n"


@pytest.mark.usefixtures("repository")
def test_after_add_keeps_the_other_items_and_names_each_item_once(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    for number in (5, 6, 7):
        fake_github.issues[number] = (f"Issue {number}", FILED_BODY)
    assert main(["backlog", "after", "4", "--add", "5"]) == 0
    assert main(["backlog", "after", "4", "--add", "6", "5", "7"]) == 0
    assert parse_body(fake_github.issues[4][1]).after == (5, 6, 7)
    assert capsys.readouterr().out == "acme/widget#4 waits for #5\nacme/widget#4 waits for #5, #6, #7\n"


@pytest.mark.parametrize(("added", "looping"), [(5, 5), (7, 6)], ids=["added-item", "kept-item"])
@pytest.mark.usefixtures("repository")
def test_after_add_refuses_a_loop_through_any_item_of_the_new_line_before_any_write(  # noqa: PLR0913 -- two fixtures and the two values of a case, which a model of the case would only rename
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], added: int, looping: int
) -> None:
    """Issue #4 waits for #6. #5 waits for #4, and so does #6 when #6 is the looping item, such as an
    issue that reopened after #4 named it."""
    fake_github.issues[4] = ("Raise the gap", item_body(ItemText(why="why", where="a.py", source="a test", after=(6,))))
    for number in (5, 6, 7):
        after = (4,) if number in (5, looping) else ()
        fake_github.issues[number] = (
            f"Issue {number}",
            item_body(ItemText(why="why", where="a.py", source="a test", after=after)),
        )
    before = fake_github.issues[4][1]
    assert main(["backlog", "after", "4", "--add", str(added)]) == 1
    expected = f"yesmerge: #4 cannot wait for #{looping}, because #{looping} already waits for #4\n"
    assert capsys.readouterr().err == expected
    assert fake_github.issues[4][1] == before


@pytest.mark.usefixtures("repository", "jerusalem_time")
def test_not_before_writes_and_replaces_the_line(fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]) -> None:
    fake_github.issues[4] = ("Check the delivery of #9 in production", FILED_BODY)
    assert main(["backlog", "not-before", "4", "2026-11-13 09:00"]) == 0
    assert main(["backlog", "not-before", "4", "2026-11-14"]) == 0
    assert fake_github.issues[4][1] == f"{FILED_BODY}\n**Not before:** 2026-11-14 00:00\n"
    assert (
        capsys.readouterr().out == "acme/widget#4 waits until 2026-11-13 09:00\nacme/widget#4 waits until 2026-11-14\n"
    )


@pytest.mark.parametrize(
    ("named", "refusal"),
    [
        (["4"], "#4 cannot wait for itself"),
        (["5"], "#4 cannot wait for #5, because #5 already waits for #4"),
        (["8", "6"], "#4 cannot wait for #6, because #6 already waits for #5, which waits for #4"),
    ],
    ids=["itself", "a-loop-of-two", "a-loop-of-three"],
)
@pytest.mark.usefixtures("repository")
def test_after_refuses_the_issue_itself_and_a_loop_before_any_write(  # noqa: PLR0913
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], named: list[str], refusal: str
) -> None:
    """Open issue #6 waits for open issue #5, which waits for #4. Closed issue #7 waits for #4 too, and
    #8 waits for closed #7, so no loop runs through #7."""
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    fake_github.labels[4] = ["tier:human"]
    for number, after in ((5, (4,)), (6, (5,)), (7, (4,)), (8, (7,))):
        fake_github.issues[number] = (
            f"Issue {number}",
            item_body(ItemText(why="why", where="a.py", source="a test", after=after)),
        )
    fake_github.closed[7] = "completed"
    assert main(["backlog", "after", "4", "--on", *named]) == 1
    assert capsys.readouterr().err == f"yesmerge: {refusal}\n"
    assert fake_github.issues[4][1] == FILED_BODY


@pytest.fixture
def local_day_off_the_utc_day(monkeypatch: pytest.MonkeyPatch) -> Generator[date]:
    """A local zone whose day differs from the UTC day now, 11 hours behind UTC before 11:00 UTC, as in
    Pacific/Pago_Pago, and 14 hours ahead from then on, as in Pacific/Kiritimati. Returns the local day."""
    now = datetime.now(UTC)
    hours_ahead, zone = (-11, "SST11") if now.hour < 11 else (14, "LIN-14")
    local_day = now.astimezone(timezone(timedelta(hours=hours_ahead))).date()
    assert local_day != now.date()
    with local_zone(monkeypatch, zone):
        yield local_day


@pytest.mark.usefixtures("repository")
def test_seen_dates_the_recurrence_with_the_local_day_once_a_day_per_source(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], local_day_off_the_utc_day: date
) -> None:
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    fake_github.labels[4] = ["tier:human"]
    seen = ["backlog", "seen", "4", "--source", "daily review", "--detail", "reports/2026-09-26.md"]
    assert main(seen) == 0
    assert main(seen) == 0
    assert capsys.readouterr().out == (
        "recorded a recurrence on acme/widget#4 via daily review\n"
        "acme/widget#4 already recorded a recurrence via daily review today\n"
    )
    recurrence = Recurrence(day=local_day_off_the_utc_day, source="daily review")
    assert parse_body(fake_github.issues[4][1]).recurrences == (recurrence,)
    assert fake_github.comments == [(4, "Seen again via daily review.\n\nReport: reports/2026-09-26.md")]


@pytest.mark.usefixtures("repository")
def test_drop_posts_the_reason_and_closes_the_issue_once(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.labels[4] = ["tier:human"]
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #9"]) == 0
    assert capsys.readouterr().out == "dropped acme/widget#4: fixed by PR #9\n"
    assert (fake_github.comments, fake_github.closed) == ([(4, "Dropped: fixed by PR #9")], {4: "not_planned"})
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #10"]) == 0
    assert capsys.readouterr().out == "acme/widget#4 is closed already\n"
    assert fake_github.comments == [(4, "Dropped: fixed by PR #9")]
    with pytest.raises(SystemExit):
        main(["backlog", "drop", "4", "--reason", "fixed\nby PR #9"])


@pytest.mark.parametrize(
    ("after", "replacements", "expected"),
    [
        ((4,), (10,), (10,)),
        ((7, 4, 8), (10, 11), (7, 10, 11, 8)),
        ((4, 10), (10, 11), (10, 11)),
        ((7,), (10,), (7,)),
    ],
    ids=["the-only-item", "in-place", "each-item-once", "no-dropped-item"],
)
def test_after_with_replacements_puts_the_replacements_in_place_of_the_dropped_item(
    after: tuple[int, ...], replacements: tuple[int, ...], expected: tuple[int, ...]
) -> None:
    assert after_with_replacements(after, 4, replacements) == expected


def add_the_dependents_of_issue_4(fake_github: FakeGithub) -> None:
    """Backlog issue #4, and the issues whose `after` line names #4: open backlog issues #5 and #6,
    closed backlog issue #7, and open issue #8 without the label `backlog`. Open issue #10 and open PR
    #11 can carry the work of #4."""
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    fake_github.labels[4] = ["backlog"]
    for number, after in ((5, (4, 10)), (6, (9, 4)), (7, (4,)), (8, (4,)), (10, ())):
        fake_github.issues[number] = (
            f"Issue {number}",
            item_body(ItemText(why="why", where="a.py", source="a test", after=after)),
        )
        fake_github.labels[number] = ["backlog"]
    fake_github.labels[8] = []
    fake_github.issues[9] = ("Issue 9", FILED_BODY)
    fake_github.labels[9] = []
    fake_github.closed[7] = "not_planned"
    fake_github.add(11, "feature", "OPEN")


@pytest.mark.usefixtures("repository")
def test_drop_without_replacements_names_the_dependent_issues_and_keeps_their_after_lines(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    add_the_dependents_of_issue_4(fake_github)
    bodies = dict(fake_github.issues)
    assert main(["backlog", "drop", "4", "--reason", "stale"]) == 0
    assert capsys.readouterr().out == (
        "dropped acme/widget#4: stale\n"
        "#5, #6 still name #4 in the After line; when other issues or PRs carry the work of #4, "
        'run `yesmerge backlog drop 4 --reason "<why>" --replaced-by <each such item>`\n'
    )
    assert fake_github.issues == bodies
    assert main(["backlog", "drop", "4", "--reason", "stale", "--replaced-by", "10"]) == 0
    assert capsys.readouterr().out == (
        "acme/widget#4 is closed already\nacme/widget#5 waits for #10\nacme/widget#6 waits for #9, #10\n"
    )
    assert fake_github.comments == [(4, "Dropped: stale"), (4, "Replaced by #10.")]


@pytest.mark.usefixtures("repository")
def test_drop_with_replacements_puts_them_in_the_after_line_of_each_dependent_issue(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    add_the_dependents_of_issue_4(fake_github)
    assert main(["backlog", "drop", "4", "--reason", "stale", "--replaced-by", "10", "11"]) == 0
    assert capsys.readouterr().out == (
        "dropped acme/widget#4: stale\nacme/widget#5 waits for #10, #11\nacme/widget#6 waits for #9, #10, #11\n"
    )
    assert (fake_github.comments, fake_github.closed[4]) == (
        [(4, "Dropped: stale"), (4, "Replaced by #10, #11.")],
        "not_planned",
    )
    assert [parse_body(fake_github.issues[number][1]).after for number in (5, 6, 7, 8)] == [
        (10, 11),
        (9, 10, 11),
        (4,),
        (4,),
    ]


@pytest.mark.parametrize(
    ("replacements", "refusal"),
    [
        (["4"], "#4 cannot replace itself"),
        (["30"], "#30 is no issue or PR of acme/widget"),
        (["5"], "#5 cannot wait for itself"),
        (["12"], "#6 cannot wait for #12, because #12 already waits for #6"),
    ],
    ids=["the-dropped-issue", "no-issue", "a-dependent-issue", "a-loop"],
)
@pytest.mark.usefixtures("repository")
def test_drop_refuses_a_bad_replacement_before_any_write(  # noqa: PLR0913
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], replacements: list[str], refusal: str
) -> None:
    add_the_dependents_of_issue_4(fake_github)
    fake_github.issues[12] = ("Issue 12", item_body(ItemText(why="why", where="a.py", source="a test", after=(6,))))
    fake_github.labels[12] = []
    fake_github.unknown.add(30)
    bodies = dict(fake_github.issues)
    assert main(["backlog", "drop", "4", "--reason", "stale", "--replaced-by", *replacements]) == 1
    assert refusal in capsys.readouterr().err
    assert (fake_github.issues, fake_github.comments, 4 in fake_github.closed) == (bodies, [], False)


class ParentClose(NamedTuple):
    """The drop of issue 5 after the issues in `closed_before` closed, and what it does to issue 4."""

    closed_before: dict[int, IssueCloseReason]
    #: What the drop says after the line of issue 5.
    said: str
    #: The comments on issue 4.
    comments: list[str]
    #: How issue 4 closed. None while it is open.
    reason: IssueCloseReason | None
    #: The repository of each sub-issue that lies in another repository than issue 4.
    repositories: Mapping[int, str] = MappingProxyType({})


PARENT_CLOSED = "Closed: every sub-issue of this issue closed."
PARENT_CLOSES = {
    "a-sub-issue-still-open": ParentClose({}, "", [], None),
    "the-last-sub-issue": ParentClose(
        {6: "completed"},
        "; closed acme/widget#4: every sub-issue closed",
        [f"{PARENT_CLOSED}\n\nDone: #6.\n\nDropped: #5."],
        "completed",
    ),
    "every-sub-issue-dropped": ParentClose(
        {6: "not_planned"},
        "; closed acme/widget#4: every sub-issue closed",
        [f"{PARENT_CLOSED}\n\nDropped: #5, #6."],
        "not_planned",
    ),
    "a-sub-issue-of-another-repository": ParentClose(
        {6: "completed"},
        "; closed acme/widget#4: every sub-issue closed",
        [f"{PARENT_CLOSED}\n\nDone: acme/gadget#6.\n\nDropped: #5."],
        "completed",
        {6: "acme/gadget"},
    ),
}


@pytest.mark.parametrize("case", PARENT_CLOSES)
@pytest.mark.usefixtures("repository")
def test_drop_of_the_last_open_sub_issue_closes_the_parent_and_names_the_dropped_sub_issues(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    expected = PARENT_CLOSES[case]
    add_a_plan_of_two_tasks(fake_github)
    fake_github.closed |= expected.closed_before
    fake_github.repositories |= expected.repositories
    assert main(["backlog", "drop", "5", "--reason", "stale"]) == 0
    assert capsys.readouterr().out == f"dropped acme/widget#5: stale{expected.said}\n"
    assert [body for number, body in fake_github.comments if number == 4] == expected.comments
    assert fake_github.closed.get(4) == expected.reason


@pytest.mark.usefixtures("repository")
def test_drop_of_the_last_open_sub_issue_closes_a_parent_of_another_repository_in_that_repository(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue 4 of `acme/gadget` is the parent of the issues 5 and 6 of `acme/widget`, and #6 is done."""
    add_a_plan_of_two_tasks(fake_github)
    parent = IssueReference(repo="acme/gadget", number=4)
    for number in (5, 6):
        del fake_github.parents[number]
        fake_github.outside_parents[number] = parent
        fake_github.repositories[number] = "acme/widget"
    fake_github.repositories[4] = "acme/gadget"
    fake_github.closed[6] = "completed"
    assert main(["backlog", "drop", "5", "--reason", "stale"]) == 0
    assert capsys.readouterr().out == "dropped acme/widget#5: stale; closed acme/gadget#4: every sub-issue closed\n"
    assert [body for number, body in fake_github.comments if number == 4] == [
        f"{PARENT_CLOSED}\n\nDone: acme/widget#6.\n\nDropped: acme/widget#5."
    ]
    assert fake_github.closed[4] == "completed"


def test_the_close_of_a_parent_tells_two_sub_issues_of_one_number_apart_by_their_repository() -> None:
    """#6 of `acme/widget` was dropped, and #6 of `acme/gadget` is done."""
    dropped = sub_issue(6, closing="closed as not planned")
    done = sub_issue(6, closing="closed as completed").model_copy(update={"repo": "acme/gadget"})
    close = _parent_close("acme/widget", [dropped, done])
    assert (close.reason, close.comment) == ("completed", f"{PARENT_CLOSED}\n\nDone: acme/gadget#6.\n\nDropped: #6.")


@pytest.mark.usefixtures("repository")
def test_a_step_marked_done_closes_its_issue_as_completed_and_a_hold_adds_the_hold_label(
    fake_github: FakeGithub,
) -> None:
    """The dashboard's Mark my step done and Hold write an issue as these functions do."""
    fake_github.labels[4] = ["human-action"]
    fake_github.labels[5] = ["tier:auto"]
    assert finish_step("acme/widget", 1.0, 4) == "closed acme/widget#4: the human's step is done"
    assert (fake_github.comments, fake_github.closed) == (
        [(4, "Done: the human marked the step done on the dashboard.")],
        {4: "completed"},
    )
    assert hold_issue("acme/widget", 1.0, 5) == "held acme/widget#5: the runner starts no worker on it"
    assert fake_github.labels[5] == ["tier:auto", "hold"]


@pytest.fixture
def backlog_work_item(repository: None, claude_home: Path) -> int:
    """The open work item of `backlog/4`, which a runner lease holds, and the project's id."""
    with open_database() as connection:
        project_id = project_of_repo(connection, "acme/widget").id
        request = Claim(
            project_id=project_id, branch="backlog/4", session_id="worker", acquired_by="runner", at=NOW, intake=INTAKE
        )
        claim(connection, request)
    return project_id


@pytest.mark.parametrize("edited", [False, True], ids=["a-clean-worktree", "a-worktree-with-edits"])
def testdrop_closes_the_open_work_item_of_the_backlog_branch_as_resolved_and_leaves_its_worktree_to_the_sweep(  # noqa: PLR0913 -- the fixtures and the case
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int, edited: bool
) -> None:
    """The session `worker` holds the lease of backlog/4, which may still run in the worktree. Its
    uncommitted edits go with the drop, so that the sweep's cleanup removes the worktree."""
    fake_github.labels[4] = ["tier:auto"]
    worktree = Path.cwd().parent.resolve() / "worktrees" / "backlog-4"
    git(Path.cwd(), "worktree", "add", "--quiet", "-b", "backlog/4", str(worktree))
    said = "dropped acme/widget#4: fixed by PR #9; ended lease 1 of backlog/4: complete; "
    said += "closed the work item of backlog/4 as resolved"
    if edited:
        (worktree / "CHANGELOG.md").write_text("## [0.2.0]\n", encoding="utf-8")
        said += f"; discarded the uncommitted edits of the worktree {worktree} of backlog/4: CHANGELOG.md"
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #9"]) == 0
    assert capsys.readouterr().out.splitlines() == [said]
    assert worktree.exists()
    assert clean_up(Path.cwd(), [], "backlog/4", CALL_TIMEOUT) is None
    assert not worktree.exists()
    with open_database() as connection:
        (item,) = work_items_of_branch(connection, backlog_work_item, "backlog/4")
        assert item.outcome == "resolved"
        assert open_lease_of_branch(connection, backlog_work_item, "backlog/4") is None


def _checked_out_in_the_primary_checkout(checkout: Path) -> Path:
    """Check out backlog/4 in the primary checkout, which holds an edit of the human."""
    git(checkout, "checkout", "--quiet", "-b", "backlog/4")
    (checkout / "mine.txt").write_text("the human's edit\n", encoding="utf-8")
    return checkout / "mine.txt"


def _a_worktree_whose_folder_is_gone(checkout: Path) -> Path:
    """Add the worktree of backlog/4, whose folder then goes while git still lists it."""
    worktree = checkout.parent.resolve() / "worktrees" / "backlog-4"
    git(checkout, "worktree", "add", "--quiet", "-b", "backlog/4", str(worktree))
    (checkout / "kept.txt").write_text("an edit of another branch\n", encoding="utf-8")
    shutil.rmtree(worktree)
    return checkout / "kept.txt"


@pytest.mark.parametrize(
    "arrange", [_checked_out_in_the_primary_checkout, _a_worktree_whose_folder_is_gone], ids=["primary", "gone"]
)
@pytest.mark.usefixtures("backlog_work_item")
def test_drop_discards_nothing_outside_a_worktree_of_the_branch(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], arrange: Callable[[Path], Path]
) -> None:
    fake_github.labels[4] = ["tier:auto"]
    kept = arrange(Path.cwd())
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #9"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "dropped acme/widget#4: fixed by PR #9; ended lease 1 of backlog/4: complete; "
        "closed the work item of backlog/4 as resolved",
    ]
    assert kept.exists()


def test_drop_names_the_failure_when_the_edits_of_the_worktree_cannot_go(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int
) -> None:
    """The worker made a repository of its own in the worktree, which the discard keeps."""
    fake_github.labels[4] = ["tier:auto"]
    worktree = Path.cwd().parent.resolve() / "worktrees" / "backlog-4"
    git(Path.cwd(), "worktree", "add", "--quiet", "-b", "backlog/4", str(worktree))
    git(worktree, "init", "--quiet", "clone")
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #9"]) == 0
    assert capsys.readouterr().out.endswith(
        "; could not discard every uncommitted edit of backlog/4, so its worktree stays: "
        f"{worktree} holds the nested repository clone/, so the discard keeps every edit\n"
    )
    assert (worktree / "clone").is_dir()
    with open_database() as connection:
        assert find_open_work_item(connection, backlog_work_item, "backlog/4") is None


def test_done_closes_a_step_of_the_human_as_completed_with_the_open_work_item_of_its_branch(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int
) -> None:
    fake_github.labels[4] = ["human-action"]
    assert main(["backlog", "done", "4"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "closed acme/widget#4: the human's step is done; ended lease 1 of backlog/4: complete; "
        "closed the work item of backlog/4 as resolved",
    ]
    assert (fake_github.comments, fake_github.closed) == (
        [(4, "Done: the human marked the step done with yesmerge backlog done.")],
        {4: "completed"},
    )
    with open_database() as connection:
        assert find_open_work_item(connection, backlog_work_item, "backlog/4") is None


@pytest.mark.usefixtures("repository")
def test_done_closes_a_step_of_another_registered_project(fake_github: FakeGithub, tmp_path: Path) -> None:
    with open_database() as connection:
        add_project(connection, "acme/gadget", tmp_path / "gadget")
    fake_github.repositories[4] = "acme/gadget"
    fake_github.labels[4] = ["human-action"]
    assert main(["backlog", "done", "acme/gadget#4"]) == 0
    assert fake_github.closed == {4: "completed"}


@pytest.mark.usefixtures("repository")
@pytest.mark.parametrize(
    ("issue", "labels", "refusal"),
    [
        ("4", ["backlog"], "acme/widget#4 has no label human-action, so it is no step of the human"),
        ("acme/nothing#4", ["human-action"], "no project is registered for acme/nothing"),
    ],
    ids=["no-label-human-action", "an-unregistered-repository"],
)
def test_done_refuses_and_closes_nothing(  # noqa: PLR0913 -- two fixtures and the three values of a case
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], issue: str, labels: list[str], refusal: str
) -> None:
    fake_github.labels[4] = labels
    assert main(["backlog", "done", issue]) == 1
    assert refusal in capsys.readouterr().err
    assert (fake_github.comments, fake_github.closed) == ([], {})


@pytest.mark.parametrize(
    ("dropped_sub_issues", "comment"),
    [
        ((), "Dropped: stale"),
        ((("acme/widget", 9), ("Acme/Widget", 8)), "Dropped: stale\n\nDropped with this issue: #9, #8."),
        ((("acme/gadget", 9), ("acme/widget", 8)), "Dropped: stale\n\nDropped with this issue: acme/gadget#9, #8."),
    ],
    ids=["no-sub-issue", "sub-issues", "a-sub-issue-of-another-repository"],
)
def test_the_comment_of_a_drop_names_the_dropped_sub_issues(
    dropped_sub_issues: tuple[tuple[str, int], ...], comment: str
) -> None:
    references = [IssueReference(repo=repo, number=number) for repo, number in dropped_sub_issues]
    close = drop_close("acme/widget", "stale", references)
    assert (close.reason, close.comment, close.text) == ("not_planned", comment, "stale")


def test_drop_of_a_parent_drops_its_open_sub_issues_at_any_depth_first_and_names_them(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int
) -> None:
    """Issue 1 holds the sub-issues 4, 8 and 10, issue 8 holds issue 9, and issue 10 holds issue 11.
    Issue 10 is closed already, and issue 11 is still open. The session `worker` holds the lease of
    backlog/4."""
    fake_github.issues |= {number: (f"issue {number}", "") for number in (1, 4, 8, 9, 10, 11)}
    fake_github.labels |= {1: [], 4: ["backlog"], 8: [], 9: ["backlog"], 10: [], 11: ["backlog"]}
    fake_github.parents |= {4: 1, 8: 1, 9: 8, 10: 1, 11: 10}
    fake_github.closed[10] = "completed"
    assert main(["backlog", "drop", "1", "--reason", "the goal went"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "dropped acme/widget#4: the goal went; ended lease 1 of backlog/4: complete; "
        "closed the work item of backlog/4 as resolved; dropped acme/widget#9: the goal went; "
        "dropped acme/widget#8: the goal went; dropped acme/widget#11: the goal went; "
        "dropped acme/widget#1: the goal went",
    ]
    assert fake_github.comments == [
        (4, "Dropped: the goal went"),
        (9, "Dropped: the goal went"),
        (8, "Dropped: the goal went\n\nDropped with this issue: #9."),
        (11, "Dropped: the goal went"),
        (1, "Dropped: the goal went\n\nDropped with this issue: #4, #9, #8, #11."),
    ]
    assert fake_github.closed == {
        10: "completed",
        4: "not_planned",
        9: "not_planned",
        8: "not_planned",
        11: "not_planned",
        1: "not_planned",
    }
    with open_database() as connection:
        (item,) = work_items_of_branch(connection, backlog_work_item, "backlog/4")
        assert item.outcome == "resolved"


@pytest.mark.usefixtures("repository")
def test_drop_of_a_parent_drops_a_sub_issue_of_another_repository_in_that_repository(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue 1 holds issue 13 of `acme/gadget`, a repository that no project registers. The fake
    refuses a comment or a close of issue 13 in `acme/widget`."""
    fake_github.issues |= {1: ("issue 1", ""), 13: ("issue 13", "")}
    fake_github.labels |= {1: [], 13: ["backlog"]}
    fake_github.parents[13] = 1
    fake_github.repositories[13] = "acme/gadget"
    assert main(["backlog", "drop", "1", "--reason", "the goal went"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "dropped acme/gadget#13: the goal went; dropped acme/widget#1: the goal went",
    ]
    assert fake_github.comments == [
        (13, "Dropped: the goal went"),
        (1, "Dropped: the goal went\n\nDropped with this issue: acme/gadget#13."),
    ]
    assert fake_github.closed == {13: "not_planned", 1: "not_planned"}


@pytest.mark.parametrize(
    ("open_pull_request", "said"),
    [
        (False, "ended lease 1 of backlog/4: complete; closed the work item of backlog/4 as resolved"),
        (True, "closed no work item of backlog/4: none is open, or an open PR tracks it"),
    ],
    ids=["no-pr", "open-pr"],
)
def test_after_blocked_writes_the_line_posts_why_and_closes_the_work_item(  # noqa: PLR0913
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    backlog_work_item: int,
    open_pull_request: bool,
    said: str,
) -> None:
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    fake_github.labels[4] = ["tier:auto"]
    fake_github.issues[5] = ("The table", FILED_BODY)
    if open_pull_request:
        fake_github.add(9, "backlog/4", "OPEN", labels=["tier:auto"])
    assert main(["backlog", "after", "4", "--on", "5", "--blocked", "#4 reads the table of #5."]) == 0
    assert parse_body(fake_github.issues[4][1]).after == (5,)
    assert fake_github.comments == [(4, "Blocked: waits for #5. #4 reads the table of #5.")]
    assert capsys.readouterr().out.splitlines() == ["acme/widget#4 waits for #5", said]
    with open_database() as connection:
        assert (find_open_work_item(connection, backlog_work_item, "backlog/4") is not None) is open_pull_request


@pytest.mark.usefixtures("repository")
def test_after_blocked_refuses_an_issue_blocked_by_nothing_before_any_write(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_github.issues[4] = ("Raise the gap", FILED_BODY)
    assert main(["backlog", "after", "4", "--clear", "--blocked", "why"]) == 1
    assert capsys.readouterr().err == "yesmerge: --blocked needs --on or --add, the items that block the issue\n"
    assert fake_github.issues[4][1] == FILED_BODY
    assert fake_github.comments == []


def test_drop_of_an_issue_closed_already_still_closes_its_open_work_item(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int
) -> None:
    fake_github.labels[4] = ["tier:auto"]
    fake_github.closed[4] = "not_planned"
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #9"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "acme/widget#4 is closed already; ended lease 1 of backlog/4: complete; "
        "closed the work item of backlog/4 as resolved",
    ]
    assert fake_github.comments == []
    with open_database() as connection:
        assert find_open_work_item(connection, backlog_work_item, "backlog/4") is None


def test_drop_keeps_the_work_item_of_a_branch_with_an_open_pull_request(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int
) -> None:
    fake_github.labels[4] = ["tier:auto"]
    fake_github.add(9, "backlog/4", "OPEN", labels=["tier:auto"])
    assert main(["backlog", "drop", "4", "--reason", "fixed by PR #9"]) == 0
    assert capsys.readouterr().out == "dropped acme/widget#4: fixed by PR #9\n"
    with open_database() as connection:
        assert find_open_work_item(connection, backlog_work_item, "backlog/4") is not None


@pytest.mark.parametrize(
    "arguments",
    [["seen", "7", "--source", "daily review"], ["drop", "7", "--reason", "stale"]],
    ids=["seen", "drop"],
)
@pytest.mark.usefixtures("repository")
def test_a_pull_request_is_refused(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    fake_github.add(7, "feature", "OPEN", labels=["tier:auto"])
    assert main(["backlog", *arguments]) == 1
    assert capsys.readouterr().err == ("yesmerge: acme/widget#7 is a pull request, not a backlog issue\n")
    assert (fake_github.labels[7], fake_github.comments, fake_github.closed) == (["tier:auto"], [], {})


def issue(number: int, labels: tuple[str, ...], days_ago: int, parent: int | None = None) -> BacklogIssue:  # noqa: PLR0913
    return BacklogIssue(
        number=number,
        title="",
        body="",
        labels=labels,
        created_at=NOW - timedelta(days=days_ago),
        parent=parent,
        sub_issues=NO_SUB_ISSUES,
        author="acme",
        author_role="OWNER",
    )


@pytest.mark.parametrize(
    ("taken", "expected"),
    [
        pytest.param(set[str](), [5, 9, 7], id="oldest-first"),
        pytest.param({"backlog/9"}, [5, 7], id="taken-left-out"),
    ],
)
def test_the_backlog_line_holds_the_issues_oldest_first_without_the_taken_branches(
    taken: set[str], expected: list[int]
) -> None:
    issues = [issue(7, ("backlog", "cleanup"), 1), issue(5, ("backlog",), 9), issue(9, ("backlog",), 3)]
    assert [line.number for line in backlog_line(issues, taken)] == expected


def test_the_backlog_line_starts_the_urgent_issues_first_the_oldest_first_within_each_group() -> None:
    issues = [
        issue(7, ("backlog", "cleanup"), 1),
        issue(5, ("backlog",), 9),
        issue(9, ("backlog", URGENT_LABEL), 3),
        issue(4, ("backlog", URGENT_LABEL), 2),
    ]
    assert [line.number for line in backlog_line(issues, set[str]())] == [9, 4, 5, 7]


def test_the_backlog_line_starts_the_sub_issues_of_a_plan_after_the_urgent_issues_and_before_the_rest() -> None:
    issues = [
        issue(5, ("backlog",), 9),
        issue(12, ("backlog",), 1, parent=10),
        issue(11, ("backlog",), 2, parent=10),
        issue(9, ("backlog", URGENT_LABEL), 3),
        issue(4, ("backlog", URGENT_LABEL), 2, parent=10),
    ]
    assert [line.number for line in backlog_line(issues, set[str]())] == [9, 4, 11, 12, 5]


#: The local time of the pass that reads a backlog issue, in the zone of the fixture `jerusalem_time`.
PASS_TIME = datetime(2026, 10, 7, 6, 30, tzinfo=JERUSALEM)


@pytest.mark.parametrize(
    ("labels", "body", "expected"),
    [
        pytest.param(("backlog", "cleanup"), BacklogBody(recurrences=()), None, id="waiting-for-nothing"),
        pytest.param(("backlog",), BacklogBody(recurrences=(), after=(20, 21)), None, id="named-items-closed"),
        pytest.param(("backlog",), BacklogBody(recurrences=(), after=(40, 41)), None, id="named-items-dropped"),
        pytest.param(("backlog",), BacklogBody(recurrences=(), after=(20, 30)), "after: #30", id="an-open-named-item"),
        pytest.param(
            ("backlog",),
            BacklogBody(recurrences=(), after=(30, 40, 41)),
            "after: #30",
            id="an-open-named-item-beside-dropped-ones",
        ),
        pytest.param(
            ("backlog", HOLD_LABEL), BacklogBody(recurrences=()), "held: the issue carries the label hold", id="held"
        ),
        pytest.param(
            ("backlog", HUMAN_ACTION_LABEL),
            BacklogBody(recurrences=()),
            "human action: the issue carries the label human-action",
            id="only-the-human-can-finish",
        ),
        pytest.param(
            ("backlog", HUMAN_ACTION_LABEL),
            BacklogBody(recurrences=(), after=(20, 30)),
            "after: #30",
            id="only-the-human-can-finish-after-an-open-named-item",
        ),
        pytest.param(
            ("backlog", HUMAN_ACTION_LABEL),
            BacklogBody(recurrences=(), after=(20, 40)),
            "human action: the issue carries the label human-action",
            id="only-the-human-can-finish-after-closed-named-items",
        ),
        pytest.param(
            ("backlog", HOLD_LABEL, HUMAN_ACTION_LABEL),
            BacklogBody(recurrences=(), after=(30,)),
            "held: the issue carries the label hold",
            id="held-before-an-open-named-item",
        ),
        pytest.param(
            ("backlog",),
            BacklogBody(recurrences=(), not_before=datetime(2026, 10, 8, tzinfo=JERUSALEM)),
            "not before: 2026-10-08",
            id="a-day-before-its-midnight",
        ),
        pytest.param(
            ("backlog",),
            BacklogBody(recurrences=(), not_before=datetime(2026, 10, 7, tzinfo=JERUSALEM)),
            None,
            id="a-day-after-its-midnight",
        ),
        pytest.param(
            ("backlog",),
            BacklogBody(recurrences=(), not_before=PASS_TIME + timedelta(minutes=1)),
            "not before: 2026-10-07 06:31",
            id="a-minute-before-its-time",
        ),
        pytest.param(("backlog",), BacklogBody(recurrences=(), not_before=PASS_TIME), None, id="at-its-time"),
        pytest.param(
            ("backlog",),
            BacklogBody(recurrences=(), not_before_problem="the line holds no date"),
            "held: the line holds no date",
            id="a-not-before-line-without-a-date",
        ),
    ],
)
@pytest.mark.usefixtures("jerusalem_time")
def test_a_pass_starts_an_issue_with_one_tier_label_unless_it_is_held_early_or_waits_for_an_open_item(
    labels: tuple[str, ...], body: BacklogBody, expected: str | None
) -> None:
    """Item 30 is open. Items 20 and 21 were done, issue 40 closed as not planned and PR 41 closed without
    a merge, so only item 30 blocks."""
    wait = backlog_wait(issue(1, labels, 0), body, {30}, PASS_TIME)
    assert (None if wait is None else f"{wait.kind}: {wait.reason}") == expected


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        pytest.param(SubIssueCount(total=3, closed=1), "sub-issues: 2 open sub-issues of 3", id="two-open"),
        pytest.param(SubIssueCount(total=3, closed=2), "sub-issues: 1 open sub-issue of 3", id="one-open"),
        pytest.param(
            SubIssueCount(total=3, closed=3), "sub-issues: 0 open sub-issues of 3", id="every-sub-issue-closed"
        ),
        pytest.param(SubIssueCount(total=0, closed=0), None, id="no-sub-issue"),
    ],
)
def test_a_pass_starts_no_issue_that_has_a_sub_issue(count: SubIssueCount, expected: str | None) -> None:
    parent = issue(1, ("backlog",), 0).model_copy(update={"sub_issues": count})
    wait = backlog_wait(parent, BacklogBody(recurrences=()), {}, PASS_TIME)
    assert (None if wait is None else f"{wait.kind}: {wait.reason}") == expected


SPLIT_BLOCK = """# The split of #4

## Tasks

```yaml
name: widget
tasks:
  - id: T1
    title: Build the widget
    start_after: []
    where: [src/widget.py, tests/conftest.py]
  - id: T2
    title: Show the widget
    start_after: [T1]
  - id: T3
    title: Document the widget
    start_after: []
```
"""
DONE_WHEN = "the widget shows on the board"


def split_body(task_id: str, after: tuple[int, ...], where: str = "parent issue #4") -> str:
    """The body of the sub-issue of task `task_id` of a split under issue 4."""
    text = ItemText(
        why=f"Task {task_id} of the plan widget. Read parent issue #4 for the goal.",
        where=where,
        source=f"task {task_id} of the plan widget of issue #4",
        after=after,
    )
    return item_body(text)


@pytest.fixture
def split_block(tmp_path: Path) -> Path:
    """A document whose task block holds three tasks, T2 after T1."""
    block = tmp_path / "split.md"
    block.write_text(SPLIT_BLOCK)
    return block


def test_split_files_the_tasks_under_the_parent_and_closes_its_work_item(  # noqa: PLR0913
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], backlog_work_item: int, split_block: Path
) -> None:
    """Issue 4 waits for the open issue 5 and the closed issue 6, so each sub-issue waits for issue 5.
    Only T1 names its files, so only T1 names them in its Where line, and no sub-issue names the
    file monitor.py of issue 4.
    The first rerun finds no comment of the split on issue 4, as after a failed post, and posts it;
    the second rerun finds the comment and posts none."""
    fake_github.issues |= {4: ("Raise the gap", with_after(FILED_BODY, (5, 6))), 5: ("The table", ""), 6: ("Old", "")}
    fake_github.labels |= {4: ["backlog"], 5: ["backlog"], 6: ["backlog"]}
    fake_github.closed[6] = "completed"
    command = ["backlog", "split", str(split_block), "--parent", "4", "--done-when", DONE_WHEN]
    assert main(command) == 0
    assert capsys.readouterr().out.splitlines() == [
        "filed the plan widget under #4: T1 #7, T2 #8, T3 #9",
        "ended lease 1 of backlog/4: complete; closed the work item of backlog/4 as resolved",
    ]
    assert {number: fake_github.issues[number] for number in (7, 8, 9)} == {
        7: ("Build the widget", split_body("T1", (5,), "src/widget.py, tests/conftest.py")),
        8: ("Show the widget", split_body("T2", (5, 7))),
        9: ("Document the widget", split_body("T3", (5,))),
    }
    assert [fake_github.parents[number] for number in (7, 8, 9)] == [4, 4, 4]
    assert fake_github.issues[4][1] == f"{FILED_BODY}\n**Done when:** {DONE_WHEN}\n\n**After:** #5, #6\n"
    assert fake_github.labels[4] == []
    assert fake_github.comments == [(4, f"Split into the plan widget: T1 #7, T2 #8, T3 #9. Done when: {DONE_WHEN}")]
    with open_database() as connection:
        assert find_open_work_item(connection, backlog_work_item, "backlog/4") is None
    issues = dict(fake_github.issues)
    assert main(command) == 0
    assert capsys.readouterr().out.splitlines()[0] == "the plan widget under #4 is filed already"
    assert (fake_github.issues, len(fake_github.comments)) == (issues, 2)
    posted = Comment(
        id=1, url=COMMENT_URL, body=fake_github.comments[0][1], author="msoikis", author_role="OWNER", created_at=NOW
    )
    fake_github.conversation[4] = [posted]
    assert main(command) == 0
    assert len(fake_github.comments) == 2


def _yaml_block(text: str) -> str:
    """The text of the one fenced `yaml` block of `text`."""
    (block,) = re.findall(r"^```yaml\n(.*?)^```$", text, re.DOTALL | re.MULTILINE)
    return block


def test_split_help_shows_a_task_block_that_the_split_reads_and_the_skill_repeats(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["backlog", "split", "--help"])
    assert exit_info.value.code == 0
    help_text = capsys.readouterr().out

    plan = parse_plan("help", help_text)

    assert plan is not None
    assert [(task.id, task.start_after, task.forecast) for task in plan.tasks] == [("T1", (), 40), ("T2", ("T1",), 25)]
    assert _yaml_block(help_text) == _yaml_block(SPECS_SKILL.read_text(encoding="utf-8"))
    field_names = set(re.findall(r"^- (\w+):", help_text, re.MULTILINE))
    assert field_names == (set(ShortPlan.model_fields) - {"path"}) | set(ShortTask.model_fields)


@pytest.mark.usefixtures("repository")
def test_split_without_a_parent_files_the_tasks_under_a_new_issue_plan_name(
    fake_github: FakeGithub, capsys: pytest.CaptureFixture[str], split_block: Path
) -> None:
    """The rerun names the document by a path relative to the current folder."""
    command = ["backlog", "split", str(split_block), "--done-when", DONE_WHEN]
    assert main(command) == 0
    assert capsys.readouterr().out == "filed the plan widget under #1: T1 #2, T2 #3, T3 #4\n"
    why = f"**Why:** The plan widget of `yesmerge backlog split`. Read {split_block} for the tasks."
    assert fake_github.issues[1] == ("Plan widget", f"{why}\n\n**Done when:** {DONE_WHEN}\n")
    assert fake_github.issues[2][1].startswith(
        f"**Why:** Task T1 of the plan widget. Read parent issue #1 for the goal, and what {split_block} says of T1."
    )
    assert [fake_github.parents[number] for number in (2, 3, 4)] == [1, 1, 1]
    assert fake_github.comments == [(1, f"Split into the plan widget: T1 #2, T2 #3, T3 #4. Done when: {DONE_WHEN}")]
    assert main(["backlog", "split", os.path.relpath(split_block), "--done-when", "the board shows it"]) == 0
    assert capsys.readouterr().out == "the plan widget under #1 is filed already\n"
    assert sorted(fake_github.issues) == [1, 2, 3, 4]
    assert fake_github.issues[1][1] == f"{why}\n\n**Done when:** the board shows it\n"


@pytest.mark.parametrize(
    ("block", "arguments", "refusal"),
    [
        (SPLIT_BLOCK.split("  - id: T2")[0] + "```\n", ["--parent", "4"], "a split needs 2 or more tasks, and "),
        ("# No tasks\n", ["--parent", "4"], " has no `## Tasks` heading, so it holds no task block"),
        (SPLIT_BLOCK.replace("name: widget\n", "name: widget\nparent: 5\n"), ["--parent", "4"], "--parent names #4"),
        (SPLIT_BLOCK, ["--parent", "6"], "the parent #6 is no open issue"),
        (SPLIT_BLOCK.replace("name: widget\n", "name: widget\nparent: #4\n"), ["--parent", "4"], "parent has no value"),
    ],
    ids=["one-task", "no-task-block", "two-parents", "closed-parent", "parent-with-only-a-comment"],
)
@pytest.mark.usefixtures("repository")
def test_split_refuses_before_any_write(  # noqa: PLR0913
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
    split_block: Path,
    block: str,
    arguments: list[str],
    refusal: str,
) -> None:
    fake_github.issues |= {4: ("Raise the gap", FILED_BODY), 6: ("Old", FILED_BODY)}
    fake_github.labels |= {4: ["backlog"], 6: ["backlog"]}
    fake_github.closed[6] = "completed"
    split_block.write_text(block, encoding="utf-8")
    assert main(["backlog", "split", str(split_block), *arguments, "--done-when", DONE_WHEN]) == 1
    assert refusal in capsys.readouterr().err
    assert (sorted(fake_github.issues), fake_github.issues[4][1], fake_github.comments) == ([4, 6], FILED_BODY, [])


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (FILED_BODY, f"{FILED_BODY}\n**Done when:** the end\n"),
        (
            f"{FILED_BODY}\n**Done when:** the start\n\n## Recurrence\n\n- 2026-09-26, daily review\n",
            f"{FILED_BODY}\n**Done when:** the end\n\n## Recurrence\n\n- 2026-09-26, daily review\n",
        ),
        ("**Why:** a goal\n", "**Why:** a goal\n\n**Done when:** the end\n"),
    ],
    ids=["new-line", "replaced-line", "no-source-line"],
)
def test_the_done_when_line_goes_after_the_source_line_and_replaces_an_earlier_one(body: str, expected: str) -> None:
    assert with_done_when(body, "the end") == expected


@pytest.mark.parametrize(
    ("body", "closes"),
    [
        ("Closes #12", True),
        ("It fixes: acme/widget#12.", True),
        ("resolved https://github.com/acme/widget/issues/12", True),
        ("Issue: #12", False),
        ("Closes #123", False),
        ("Closes acme/other#12", False),
        ("It discloses #12", False),
    ],
)
def test_a_body_closes_the_issue_at_the_merge_only_by_a_closing_word_before_its_name(body: str, closes: bool) -> None:
    assert closes_at_the_merge(body, "acme/widget", 12) is closes


@pytest.mark.parametrize(
    ("merged", "unmerged", "newest"),
    [((), (), None), ((), (9,), None), ((4, 7), (9,), 7), ((7, 4), (), 7)],
    ids=["no-pr", "none-merged", "a-newer-unmerged-pr", "out-of-order"],
)
def test_the_newest_merged_pull_request_is_the_highest_merged_number(
    merged: tuple[int, ...], unmerged: tuple[int, ...], newest: int | None
) -> None:
    pulls = [*(pull(number, merged=True) for number in merged), *(pull(number) for number in unmerged)]
    assert newest_merged_pull_request(pulls) == newest
