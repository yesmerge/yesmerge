"""`yesmerge approve`, `hold`, `grant` and `approval show`, and the refusal of a promotion while the
human holds the PR. The human's messages are transcript lines that the
tests write, and a fake stands in for GitHub."""

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import FakeGithub, Human, MakeRepository, RegisteredCheckout
from sample_rows import insert

from yesmerge.cli import main
from yesmerge.cli.lease import SESSION_MARKER_VARIABLE
from yesmerge.domain.leases import CALLER_SESSION_VARIABLE
from yesmerge.models.github import IssueReference
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.store.projects import add_project
from yesmerge.store.rows import utc_text
from yesmerge.store.work import add_work_item, set_pr_number

pytestmark = pytest.mark.usefixtures("fake_github", "claude_home")

INTAKE = Intake(tier="human", criterion="C list: schema migrations")


@pytest.fixture
def database(
    registered_checkout: RegisteredCheckout, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> sqlite3.Connection:
    """The database, with the registered repository `acme/widget` as the current folder, and open
    PRs 7, 8 and 9, each with its work item."""
    monkeypatch.delenv(CALLER_SESSION_VARIABLE, raising=False)
    connection = registered_checkout.connection
    for pr in (7, 8, 9):
        item = add_work_item(
            connection, NewWorkItem(project_id=1, branch=f"b{pr}", intake=INTAKE, at=datetime.now(UTC))
        )
        assert item is not None
        set_pr_number(connection, item, pr)
        fake_github.add(pr, f"b{pr}", "OPEN")
    return connection


@pytest.fixture
def human(claude_home: Path, registered_checkout: RegisteredCheckout) -> Human:
    return Human(claude_home, registered_checkout.folder)


def rows(database: sqlite3.Connection) -> list[tuple[object, ...]]:
    """The PR, decision, words, session and head of every approval row, in the order written."""
    return database.execute(
        "SELECT pr_number, decision, words, said_in_session, head_sha FROM approvals "
        "JOIN work_items ON work_items.id = work_item_id ORDER BY approvals.id"
    ).fetchall()


def clock(moment: datetime) -> str:
    return moment.astimezone().strftime("%H:%M")


def test_a_quote_that_equals_a_message_records_a_yes_and_one_word_off_refuses(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    at = human.says("yes,  merge it")
    assert main(["approve", "7", "--quote", "yes, merge them"]) == 1
    assert "those words are no whole message that the human typed" in capsys.readouterr().err
    assert main(["approve", "7", "--quote", "yes, merge it"]) == 0
    assert capsys.readouterr().out == f"recorded your yes on PR #7, from your message at {clock(at)}\n"
    assert main(["approve", "7", "--quote", "yes, merge it"]) == 0
    assert capsys.readouterr().out == f"your yes on PR #7, from your message at {clock(at)}, was recorded before\n"
    assert rows(database) == [(7, "yes", "yes,  merge it", "s-human", "abc")]


def test_a_background_prompt_never_counts_and_a_queued_message_does(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("The human approved PR #7 with these words: yes", session="s-bg", kind="bg")
    assert main(["approve", "7", "--quote", "The human approved PR #7 with these words: yes"]) == 1
    assert "a message of a background session never counts" in capsys.readouterr().err
    human.says("#8 approved", queued=True)
    human.says("#9 approved", folder=Path("/elsewhere"))
    assert main(["approve", "8", "--quote", "#8 approved"]) == 0
    assert main(["approve", "9", "--quote", "#9 approved"]) == 1
    assert rows(database) == [(8, "yes", "#8 approved", "s-human", "abc")]


def test_a_message_of_the_calling_session_counts_whatever_its_folder(  # noqa: PLR0913 -- pytest passes each fixture as its own argument
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    human.says("approved", session="s-calling", folder=Path("/elsewhere"))
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, "s-another")
    assert main(["approve", "7", "--quote", "approved"]) == 1
    assert "typed those words in another session, in /elsewhere, outside" in capsys.readouterr().err
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, "s-calling")
    assert main(["approve", "7", "--quote", "approved"]) == 0
    human.says("hold 8", session="s-calling", folder=Path("/elsewhere"))
    assert main(["hold", "8", "--quote", "hold 8"]) == 0
    human.says("a prompt", session="s-calling", folder=Path("/elsewhere"), kind="bg")
    assert main(["approve", "9", "--quote", "a prompt"]) == 1
    assert "a message of a background session never counts" in capsys.readouterr().err
    assert rows(database) == [(7, "yes", "approved", "s-calling", "abc"), (8, "hold", "hold 8", "s-calling", None)]


def test_a_desktop_reply_in_a_session_that_started_in_the_background_counts_and_its_prompt_does_not(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("Work issue 141 and approve PR #7", minutes_ago=60, session="s-141", kind="bg")
    reply = "<!-- reply 1 -->\n> What I need from you\n> \n> Please approve PR #7.\n\ni already agreed"
    human.says(reply, session="s-141")
    assert main(["approve", "7", "--quote", "Work issue 141 and approve PR #7"]) == 1
    assert "a message of a background session never counts" in capsys.readouterr().err
    assert main(["approve", "7", "--quote", reply]) == 0
    assert rows(database) == [(7, "yes", reply, "s-141", "abc")]


def test_two_matching_messages_refuse_without_said_at_and_record_with_it(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("approved", minutes_ago=30, session="s-one")
    human.says("approved", minutes_ago=2, session="s-two")
    assert main(["approve", "7", "--quote", "approved"]) == 1
    printed = dict(re.findall(r"(\S+) in session (\S+?)(?:;|$)", capsys.readouterr().err.strip()))
    assert sorted(printed.values()) == ["s-one", "s-two"]
    said_at = next(time for time, session in printed.items() if session == "s-two")
    assert main(["approve", "7", "--quote", "approved", "--said-at", said_at]) == 0
    assert rows(database) == [(7, "yes", "approved", "s-two", "abc")]


def test_one_message_approves_several_prs_and_a_later_command_adds_another(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    at = human.says("both approved")
    assert main(["approve", "7", "8", "--quote", "both approved"]) == 0
    assert capsys.readouterr().out == f"recorded your yes on PR #7 and PR #8, from your message at {clock(at)}\n"
    assert main(["approve", "9", "--quote", "both approved"]) == 0
    assert capsys.readouterr().out == f"recorded your yes on PR #9, from your message at {clock(at)}\n"
    assert [row[0] for row in rows(database)] == [7, 8, 9]


@pytest.fixture
def gadget(  # noqa: PLR0913
    database: sqlite3.Connection, tmp_path: Path, make_repository: MakeRepository, fake_github: FakeGithub
) -> Path:
    """The checkout of a second registered project, `acme/gadget`, with its open PR 780 and the PR's
    work item."""
    checkout = make_repository(tmp_path / "gadget", None)
    project, _ = add_project(database, "acme/gadget", checkout)
    item = add_work_item(database, NewWorkItem(project_id=project.id, branch="g1", intake=INTAKE, at=datetime.now(UTC)))
    assert item is not None
    set_pr_number(database, item, 780)
    fake_github.add(780, "g1", "OPEN")
    return checkout


def test_one_message_approves_prs_of_two_projects_and_only_their_checkouts_count(  # noqa: PLR0913
    database: sqlite3.Connection, human: Human, gadget: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("#9 approved", folder=gadget)
    assert main(["approve", "9", "--quote", "#9 approved"]) == 1
    assert f"in {gadget}, outside every checkout of the command's projects" in capsys.readouterr().err
    at = human.says("approve both", folder=gadget)
    assert main(["approve", "7", "acme/gadget#780", "--quote", "approve both"]) == 0
    assert (
        capsys.readouterr().out == f"recorded your yes on PR #7 and acme/gadget#780, from your message at {clock(at)}\n"
    )
    assert main(["approve", "acme/gadget#780", "--quote", "approve both"]) == 0
    assert "your yes on acme/gadget#780" in capsys.readouterr().out
    assert main(["approve", "8", "acme/gadget#780", "--quote", "approve both"]) == 0
    assert capsys.readouterr().out == (
        f"recorded your yes on PR #8, from your message at {clock(at)}\n"
        f"your yes on acme/gadget#780, from your message at {clock(at)}, was recorded before\n"
    )
    assert [row[0] for row in rows(database)] == [7, 780, 8]


@pytest.mark.usefixtures("gadget")
def test_a_message_typed_in_the_current_folder_approves_a_pr_of_another_project_alone(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    at = human.says("yes to the gadget")
    assert main(["approve", "ACME/Gadget#780", "--quote", "yes to the gadget"]) == 0
    assert capsys.readouterr().out == f"recorded your yes on acme/gadget#780, from your message at {clock(at)}\n"
    assert [row[0] for row in rows(database)] == [780]


def test_approve_refuses_a_repository_that_no_project_registers(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("yes")
    assert main(["approve", "acme/nothing#5", "--quote", "yes"]) == 1
    assert "no project is registered for acme/nothing" in capsys.readouterr().err


def test_approve_refuses_a_pr_that_is_no_number_and_no_repository_reference(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        main(["approve", "acme#5", "--quote", "yes"])
    assert "a PR is a number or <owner>/<repo>#<number>, not acme#5" in capsys.readouterr().err


def test_a_hold_without_matching_words_records_the_session_and_a_second_hold_writes_nothing(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(CALLER_SESSION_VARIABLE, "s-agent")
    assert main(["hold", "7", "--quote", "stop that one"]) == 0
    first, second = capsys.readouterr().out.splitlines()
    assert first == "held PR #7."
    assert re.fullmatch(r"the hold carries no words of yours; session s-agent ran the command at \d\d:\d\d", second)
    assert main(["hold", "7"]) == 0
    assert re.fullmatch(r"PR #7 is already held since [\d-]+ \d\d:\d\d\n", capsys.readouterr().out)
    assert rows(database) == [(7, "hold", "", "s-agent", None)]


def test_a_hold_says_what_it_does_to_the_delivery_once_the_project_has_one(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    merged_at = datetime(2026, 9, 26, 9, 13, tzinfo=UTC)
    insert(database, "deliveries", {"work_item_id": 1, "evaluated_head": "a" * 40, "stage": 0})
    merged = {"work_item_id": 2, "evaluated_head": "b" * 40, "stage": 4, "merge_sha": "c" * 40}
    insert(database, "deliveries", merged | {"merged_at": utc_text(merged_at), "closed_at": utc_text(merged_at)})
    assert main(["hold", "7", "8", "9"]) == 0
    assert capsys.readouterr().out.splitlines()[:6] == [
        "held PR #7.",
        "PR #7 has an open delivery, which reads the approval right before its merge call",
        "held PR #8.",
        f"PR #8 merged at {merged_at.astimezone():%Y-%m-%d %H:%M}, and a hold cannot undo a merge",
        "held PR #9.",
        "PR #9 has no open delivery, and no delivery merged it",
    ]


def test_a_hold_carries_the_words_that_match_and_refuses_a_yes_said_before_it(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("approved", minutes_ago=10)
    at = human.says("hold 7")
    assert main(["hold", "7", "--quote", "hold 7"]) == 0
    assert capsys.readouterr().out == f"held PR #7.\nthe hold carries your message at {clock(at)}\n"
    assert main(["approve", "7", "--quote", "approved"]) == 1
    assert "acme/widget#7 is held since" in capsys.readouterr().err
    assert rows(database) == [(7, "hold", "hold 7", "s-human", None)]


def test_show_prints_the_state_of_a_pr_and_of_every_open_work_item(
    database: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("7 approved")
    main(["approve", "7", "--quote", "7 approved"])
    main(["hold", "8"])
    capsys.readouterr()
    assert main(["approval", "show", "7", "--json"]) == 0
    seven = json.loads(capsys.readouterr().out)
    assert (seven["state"], seven["yes"]["words"], seven["yes"]["head_sha"], seven["hold"]) == (
        "approved",
        "7 approved",
        "abc",
        None,
    )
    assert (seven["resolution"]["kind"], seven["resolution"]["row"]["words"]) == ("own yes", "7 approved")
    assert set(seven["yes"]) == {
        "said_at",
        "words",
        "said_in_session",
        "work_item_id",
        "decision",
        "head_sha",
        "recorded_at",
    }
    assert main(["approval", "show", "--json"]) == 0
    assert [(entry["pr"], entry["state"]) for entry in json.loads(capsys.readouterr().out)] == [
        (7, "approved"),
        (8, "held"),
    ]
    assert main(["approval", "show", "9", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "pr": 9,
        "state": "none",
        "yes": None,
        "hold": None,
        "resolution": {"kind": "none", "row": None, "issue": None},
    }
    assert main(["approval", "show", "99", "--json"]) == 1
    assert "no work item carries PR #99" in capsys.readouterr().err


def test_a_promotion_is_refused_while_the_human_holds_the_pr(
    database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["hold", "7"])
    assert main(["tier", "promote", "7", "--ground", "scope-reduced", "--reason", "smaller"]) == 1
    assert "PR #7: the human holds the PR" in capsys.readouterr().err
    assert main(["tier", "promote", "8", "--ground", "scope-reduced", "--reason", "smaller"]) == 0


@pytest.mark.parametrize(
    "command",
    [
        ["tier", "set", "7", "--to", "auto", "--reason", "the human's call"],
        ["note", "clear", "b7", "--reason", "the human looked"],
    ],
)
def test_inside_a_session_a_command_of_the_human_refuses_to_run_without_a_quote(  # noqa: PLR0913
    command: list[str],
    database: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")
    main(["note", "put", "b7", "--kind", "capped", "--reason", "wedged"])
    tier_changes = database.execute("SELECT count(*) FROM tier_changes").fetchone()
    assert main(command) == 1
    assert capsys.readouterr().err == (
        "yesmerge: inside a Claude session this command runs only with --quote of the human's message\n"
    )
    assert main([*command, "--quote", "set it"]) == 1
    assert "no whole message that the human typed" in capsys.readouterr().err
    assert database.execute("SELECT count(*) FROM launch_notes").fetchone() == (1,)
    assert database.execute("SELECT count(*) FROM tier_changes").fetchone() == tier_changes


def test_inside_a_session_a_tier_set_quotes_the_human_s_words_on_the_pr(  # noqa: PLR0913
    database: sqlite3.Connection, human: Human, fake_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")
    human.says("set 7 to auto\nthe fixes are fine")
    quote = "set 7 to auto the fixes are fine"
    assert main(["tier", "set", "7", "--to", "auto", "--reason", "the human's call", "--quote", quote]) == 0
    assert fake_github.comments[-1][1].startswith(
        "**Tier set: tier:human → tier:auto**, by the human\n\n> set 7 to auto\n> the fixes are fine\n\nthe human's call"
    )


def test_inside_a_session_a_note_clear_logs_the_human_s_words(  # noqa: PLR0913
    database: sqlite3.Connection, human: Human, monkeypatch: pytest.MonkeyPatch, temporary_state: Path
) -> None:
    monkeypatch.setenv(SESSION_MARKER_VARIABLE, "1")
    main(["note", "put", "b7", "--kind", "capped", "--reason", "wedged"])
    human.says("clear the note of b7")
    assert main(["note", "clear", "b7", "--reason", "the human looked", "--quote", "clear the note of b7"]) == 0
    (log,) = (temporary_state.parent / "logs").glob("cleared-*.jsonl")
    assert json.loads(log.read_text())["human_words"] == "clear the note of b7"


@pytest.mark.parametrize(
    "command",
    [
        ["tier", "set", "7", "--to", "auto", "--reason", "the human's call"],
        ["note", "clear", "b7", "--reason", "the human looked"],
        ["hold", "7"],
    ],
)
def test_said_at_without_a_quote_is_refused(
    command: list[str], database: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    main(["note", "put", "b7", "--kind", "capped", "--reason", "wedged"])
    capsys.readouterr()
    assert main([*command, "--said-at", "2026-10-05T09:00:00+00:00"]) == 1
    assert capsys.readouterr().err == "yesmerge: --said-at names the time of the message of --quote; pass --quote too\n"
    assert database.execute("SELECT count(*) FROM launch_notes").fetchone() == (1,)


@pytest.fixture
def plan_under_another_repository(
    database: sqlite3.Connection, gadget: Path, fake_github: FakeGithub
) -> sqlite3.Connection:
    """PR 10 of branch `backlog/50`, whose issue 50 sits under issue 40, and issue 40 under issue
    `acme/gadget#100` of the second registered project."""
    item = add_work_item(database, NewWorkItem(project_id=1, branch="backlog/50", intake=INTAKE, at=datetime.now(UTC)))
    assert item is not None
    set_pr_number(database, item, 10)
    fake_github.add(10, "backlog/50", "OPEN")
    fake_github.parents[50] = 40
    fake_github.outside_parents[40] = IssueReference(repo="acme/gadget", number=100)
    fake_github.labels[40] = ["hold"]
    return database


def resolution(capsys: pytest.CaptureFixture[str]) -> dict[str, dict[str, object]]:
    capsys.readouterr()
    assert main(["approval", "show", "10", "--json"]) == 0
    return json.loads(capsys.readouterr().out)["resolution"]


def test_a_yes_on_an_issue_covers_each_pr_below_it_and_a_hold_stops_them(  # noqa: PLR0913
    plan_under_another_repository: sqlite3.Connection,
    human: Human,
    fake_github: FakeGithub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    at = human.says("approve the plan", minutes_ago=30)
    assert main(["approve", "--issue", "acme/gadget#100", "--quote", "approve the plan"]) == 0
    assert capsys.readouterr().out == (
        f"recorded your yes on issue acme/gadget#100, items 1, 2, 3, 5, 8 and 11, from your message at {clock(at)}\n"
    )
    assert fake_github.comments[-1][0] == 100
    assert "covering items 1, 2, 3, 5, 8 and 11 of the tier-human list" in fake_github.comments[-1][1]
    assert "In a project whose `approve_every_pr` is true, the yes covers no PR." in fake_github.comments[-1][1]
    shown = resolution(capsys)
    assert (shown["kind"], shown["issue"]) == ("issue yes", {"repo": "acme/gadget", "number": 100})

    human.says("hold #40", minutes_ago=20)
    assert main(["hold", "--issue", "40", "--quote", "hold #40"]) == 0
    assert capsys.readouterr().out == "held issue acme/widget#40 and each PR under it\n"
    assert fake_github.comments[-1][1].startswith("The human held this issue in their words at ")
    shown = resolution(capsys)
    assert (shown["kind"], shown["issue"]) == ("hold", {"repo": "acme/widget", "number": 40})

    assert main(["approve", "--issue", "40", "--quote", "approve the plan"]) == 1
    assert "issue #40 is held since" in capsys.readouterr().err
    human.says("go on with #40, and the secret too")
    assert main(["approve", "--issue", "40", "--include-secrets", "--quote", "go on with #40, and the secret too"]) == 0
    assert fake_github.labels[40] == []
    shown = resolution(capsys)
    assert (shown["kind"], shown["issue"], shown["row"]) == (
        "issue yes",
        {"repo": "acme/widget", "number": 40},
        shown["row"] | {"items": [1, 2, 3, 5, 7, 8, 11]},
    )


def test_an_approval_names_prs_or_issues_and_approvable_items_only(
    plan_under_another_repository: sqlite3.Connection, human: Human, capsys: pytest.CaptureFixture[str]
) -> None:
    human.says("yes")
    assert main(["approve", "10", "--issue", "40", "--quote", "yes"]) == 1
    assert "name the PRs or, with --issue, the issues, and not both" in capsys.readouterr().err
    assert main(["approve", "10", "--include-destructive", "--quote", "yes"]) == 1
    assert "--include-destructive and --include-secrets name what a yes on an issue covers" in capsys.readouterr().err
    assert main(["hold"]) == 1
    assert "name the PRs or, with --issue, the issues" in capsys.readouterr().err
