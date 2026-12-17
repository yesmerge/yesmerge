"""`yesmerge note`, from the command line to the rows and the cleared log."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from yesmerge.cli import main
from yesmerge.domain.display import local_time

THROTTLED = "2.1 GB free, needs 3.0 GB"
CAPPED = "resumed 2 times after a wedge"


pytestmark = pytest.mark.usefixtures("registered_checkout")


def put(branch: str, kind: str, reason: str) -> int:
    return main(["note", "put", branch, "--kind", kind, "--reason", reason])


def printed(capsys: pytest.CaptureFixture[str], *arguments: str) -> str:
    """What the command printed, after what earlier commands printed."""
    capsys.readouterr()
    assert main(list(arguments)) == 0
    return capsys.readouterr().out.strip()


def test_a_put_note_shows_as_text_and_as_json(capsys: pytest.CaptureFixture[str]) -> None:
    before = datetime.now(UTC)
    assert put("plan/T7", "throttled", THROTTLED) == 0
    shown = json.loads(printed(capsys, "note", "show", "plan/T7", "--json"))
    since = datetime.fromisoformat(shown.pop("since"))
    assert shown == {
        "project_id": 1,
        "branch": "plan/T7",
        "kind": "throttled",
        "reason": THROTTLED,
    }
    assert before <= since <= datetime.now(UTC)
    text = f"plan/T7: throttled since {local_time(since)}: {THROTTLED}"
    assert printed(capsys, "note", "show", "plan/T7") == text
    assert printed(capsys, "note", "list") == text
    assert [note["branch"] for note in json.loads(printed(capsys, "note", "list", "--json"))] == ["plan/T7"]


def test_a_branch_without_a_note_shows_null(capsys: pytest.CaptureFixture[str]) -> None:
    assert printed(capsys, "note", "show", "plan/T7", "--json") == "null"
    assert printed(capsys, "note", "show", "plan/T7") == "plan/T7 carries no launch note"
    assert printed(capsys, "note", "list", "--json") == "[]"
    assert printed(capsys, "note", "list") == "no launch note"


def test_a_put_of_another_kind_leaves_a_capped_note(capsys: pytest.CaptureFixture[str]) -> None:
    put("plan/T7", "capped", CAPPED)
    assert put("plan/T7", "failed", "stage A failed") == 1
    assert "plan/T7 carries a capped launch note, which only the human clears" in capsys.readouterr().err
    assert json.loads(printed(capsys, "note", "show", "plan/T7", "--json"))["reason"] == CAPPED


@pytest.mark.parametrize(
    ("kind", "said", "left"),
    [
        (None, "plan/T7 carries no launch note", None),
        ("throttled", "settled the throttled launch note of plan/T7", None),
        ("failed", "settled the failed launch note of plan/T7", None),
        ("capped", "kept the capped launch note of plan/T7, which only `yesmerge note clear` removes", "capped"),
    ],
)
def test_a_settle_removes_every_note_but_a_capped_one(  # noqa: PLR0913
    capsys: pytest.CaptureFixture[str], kind: str | None, said: str, left: str | None
) -> None:
    if kind is not None:
        put("plan/T7", kind, "a reason")
    assert printed(capsys, "note", "settle", "plan/T7") == said
    shown = json.loads(printed(capsys, "note", "show", "plan/T7", "--json"))
    assert (None if shown is None else shown["kind"]) == left


def test_a_clear_removes_a_capped_note_and_logs_it(capsys: pytest.CaptureFixture[str], temporary_state: Path) -> None:
    put("plan/T7", "capped", CAPPED)
    since = json.loads(printed(capsys, "note", "show", "plan/T7", "--json"))["since"]
    cleared = printed(capsys, "note", "clear", "plan/T7", "--reason", "the human looked at the wedge")
    assert cleared.startswith("cleared the launch note of plan/T7: capped since ")
    assert printed(capsys, "note", "list", "--json") == "[]"
    (log,) = (temporary_state.parent / "logs").glob("cleared-*.jsonl")
    line = json.loads(log.read_text())
    assert log.name == f"cleared-{datetime.fromisoformat(line.pop('at')):%Y-%m}.jsonl"
    assert line == {
        "level": "INFO",
        "repo": "acme/widget",
        "branch": "plan/T7",
        "kind": "capped",
        "since": since,
        "note_reason": CAPPED,
        "clear_reason": "the human looked at the wedge",
        "human_words": None,
    }


def test_a_clear_of_a_branch_without_a_note_is_refused(
    capsys: pytest.CaptureFixture[str], temporary_state: Path
) -> None:
    assert main(["note", "clear", "plan/T7", "--reason", "a typo"]) == 1
    assert capsys.readouterr().err == "yesmerge: plan/T7 carries no launch note\n"
    assert not (temporary_state.parent / "logs").exists()
