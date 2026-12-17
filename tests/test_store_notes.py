import re
import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import JsonValue
from sample_rows import T0, insert

from yesmerge.models import YesMergeError
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.notice_clocks import NoticeClaim, NoticeClock, stop_item_key
from yesmerge.models.obs_github import GithubObservation
from yesmerge.models.tier_changes import NewTierChange
from yesmerge.store.launch_notes import (
    clear_launch_note,
    find_launch_note,
    launch_notes_of_project,
    put_launch_note,
    settle_launch_note,
)
from yesmerge.store.notice_clocks import (
    claim_notice_once,
    delete_notice_clocks,
    find_notice_clock,
    notice_clocks_of_project,
    release_notice_claim,
)
from yesmerge.store.obs_github import find_observation, put_observation
from yesmerge.store.tier_changes import RETIRED_CAUSES, add_tier_change, tier_changes_of

NOW = datetime(2026, 9, 24, 10, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)


def _note(kind: LaunchNoteKind, since: datetime, branch: str = "plan/T7") -> LaunchNote:
    return LaunchNote(project_id=1, branch=branch, kind=kind, reason=kind, since=since)


def _notified_at(connection: sqlite3.Connection, item_key: str) -> datetime | None:
    item = find_notice_clock(connection, 1, item_key)
    assert item is not None
    return item.notified_at


def _clock(item_key: str) -> NoticeClock:
    """The clock of the item as the fixture `notified` writes it."""
    return NoticeClock(project_id=1, item_key=item_key, notified_at=NOW)


@pytest.fixture
def notified(connection: sqlite3.Connection) -> sqlite3.Connection:
    """The database with a notice sent for `plan/T7` and one for `plan/T8`."""
    for branch in ("plan/T7", "plan/T8"):
        insert(connection, "notice_clocks", {"project_id": 1, "item_key": f"launch:{branch}", "notified_at": T0})
    return connection


@pytest.mark.parametrize("kind", ["throttled", "failed"])
def test_a_capped_note_is_not_replaced_by_another_kind(connection: sqlite3.Connection, kind: LaunchNoteKind) -> None:
    capped = put_launch_note(connection, _note("capped", NOW))
    with pytest.raises(YesMergeError, match="plan/T7 carries a capped launch note, which only the human clears"):
        put_launch_note(connection, _note(kind, LATER))
    assert find_launch_note(connection, 1, "plan/T7") == capped


def test_a_replaced_note_keeps_the_time_of_the_first_refusal(connection: sqlite3.Connection) -> None:
    put_launch_note(connection, _note("throttled", NOW))
    replaced = put_launch_note(connection, _note("capped", LATER))
    assert (replaced.kind, replaced.since) == ("capped", NOW)
    assert put_launch_note(connection, _note("capped", LATER)) == replaced


@pytest.mark.parametrize(
    ("first", "second", "kept"),
    [
        ("failed", "failed", True),
        ("failed", "throttled", True),
        ("throttled", "failed", True),
        ("failed", "capped", False),
        ("throttled", "capped", False),
    ],
    ids=["same-kind", "failed-to-throttled", "throttled-to-failed", "failed-to-capped", "throttled-to-capped"],
)
def test_a_capped_note_that_replaces_another_kind_deletes_the_clock_of_its_notice(  # noqa: PLR0913 -- a fixture and the three values of a case, which a model of the case would only rename
    notified: sqlite3.Connection, first: LaunchNoteKind, second: LaunchNoteKind, kept: bool
) -> None:
    put_launch_note(notified, _note(first, NOW))
    put_launch_note(notified, _note(second, LATER))
    assert find_notice_clock(notified, 1, "launch:plan/T7") == (_clock("launch:plan/T7") if kept else None)
    assert _notified_at(notified, "launch:plan/T8") == NOW


@pytest.mark.parametrize("cause", sorted(RETIRED_CAUSES))
def test_a_retired_trigger_or_ground_is_refused(connection: sqlite3.Connection, cause: str) -> None:
    with pytest.raises(YesMergeError, match=f"{cause} is a retired trigger or ground"):
        add_tier_change(connection, NewTierChange(work_item_id=1, tier="human", cause=cause, reason="old", at=NOW))
    assert tier_changes_of(connection, 1) == []


def test_the_tier_changes_read_back_intake_first(connection: sqlite3.Connection) -> None:
    demotion = add_tier_change(
        connection, NewTierChange(work_item_id=1, tier="human", cause="escalation", reason="a finding", at=LATER)
    )
    intake = add_tier_change(
        connection, NewTierChange(work_item_id=1, tier="auto", cause='criterion 1: "a plan task"', reason="", at=NOW)
    )
    assert tier_changes_of(connection, 1) == [intake, demotion]


@pytest.mark.parametrize("payload", [[{"number": 7, "title": "T2"}], "diff --git a/x b/x", {"mergeable": True}])
def test_an_observation_replaces_the_older_copy(connection: sqlite3.Connection, payload: JsonValue) -> None:
    put_observation(connection, GithubObservation(project_id=1, kind="diff", key="7", payload="old", observed_at=NOW))
    newer = GithubObservation(project_id=1, kind="diff", key="7", payload=payload, observed_at=LATER)
    put_observation(connection, newer)
    assert find_observation(connection, 1, "diff", "7") == newer
    assert find_observation(connection, 1, "pr", "7") is None
    put_observation(connection, GithubObservation(project_id=1, kind="diff", key="7", payload="slow", observed_at=NOW))
    assert find_observation(connection, 1, "diff", "7") == newer


@pytest.mark.parametrize(("kind", "kept"), [("throttled", False), ("failed", False), ("capped", True)])
def test_a_settle_removes_a_throttled_or_failed_note_and_the_clock_of_its_notice_and_keeps_a_capped_one(
    notified: sqlite3.Connection, kind: LaunchNoteKind, kept: bool
) -> None:
    note = put_launch_note(notified, _note(kind, NOW))
    assert settle_launch_note(notified, 1, "plan/T7") == note
    assert find_launch_note(notified, 1, "plan/T7") == (note if kept else None)
    assert find_notice_clock(notified, 1, "launch:plan/T7") == (_clock("launch:plan/T7") if kept else None)
    assert _notified_at(notified, "launch:plan/T8") == NOW


@pytest.mark.parametrize("kind", ["throttled", "failed", "capped"])
def test_a_clear_removes_a_note_of_any_kind_and_deletes_the_clock_of_its_notice(
    notified: sqlite3.Connection, kind: LaunchNoteKind
) -> None:
    put_launch_note(notified, _note(kind, NOW))
    assert clear_launch_note(notified, 1, "plan/T7") == _note(kind, NOW)
    assert launch_notes_of_project(notified, 1) == []
    assert find_notice_clock(notified, 1, "launch:plan/T7") is None
    assert clear_launch_note(notified, 1, "plan/T7") is None


@pytest.mark.parametrize("item_key", ["launch:plan/T6", "launch:plan/T9"], ids=["new-item", "empty-clock"])
def test_a_once_claim_takes_an_item_whose_notice_never_went_out(notified: sqlite3.Connection, item_key: str) -> None:
    insert(notified, "notice_clocks", {"project_id": 1, "item_key": "launch:plan/T9"})
    claim = claim_notice_once(notified, 1, item_key, LATER)
    assert claim == NoticeClaim(project_id=1, item_key=item_key, claimed_at=LATER)
    assert _notified_at(notified, item_key) == LATER


def test_a_once_claim_never_takes_an_item_whose_notice_went_out_until_a_release(notified: sqlite3.Connection) -> None:
    assert claim_notice_once(notified, 1, "launch:plan/T7", LATER + timedelta(days=30)) is None
    assert _notified_at(notified, "launch:plan/T7") == NOW
    claim = claim_notice_once(notified, 1, "launch:plan/T6", LATER)
    assert claim is not None
    release_notice_claim(notified, claim)
    assert claim_notice_once(notified, 1, "launch:plan/T6", LATER) == claim


def test_a_deletion_removes_only_the_named_items(notified: sqlite3.Connection) -> None:
    delete_notice_clocks(notified, 1, ["launch:plan/T7", "launch:plan/T5"])
    assert [item.item_key for item in notice_clocks_of_project(notified, 1)] == ["launch:plan/T8"]


def test_a_release_gives_the_claim_back_unless_a_settle_deleted_the_clock(notified: sqlite3.Connection) -> None:
    released = claim_notice_once(notified, 1, "launch:plan/T6", LATER)
    assert released is not None
    release_notice_claim(notified, released)
    assert _notified_at(notified, "launch:plan/T6") is None
    settled = claim_notice_once(notified, 1, "launch:plan/T6", LATER + timedelta(minutes=1))
    assert settled is not None
    put_launch_note(notified, _note("failed", NOW, branch="plan/T6"))
    settle_launch_note(notified, 1, "plan/T6")
    release_notice_claim(notified, settled)
    assert find_notice_clock(notified, 1, "launch:plan/T6") is None


def test_a_stop_key_names_what_the_stop_waits_for_and_a_hash_of_its_text() -> None:
    key = stop_item_key("decision:plan/T7", "Round 2.\n\nGATE: decision")
    assert re.fullmatch(r"decision:plan/T7:[0-9a-f]{12}", key)
    assert stop_item_key("decision:plan/T7", "Round 2.\n\nGATE: decision") == key
    assert stop_item_key("decision:plan/T7", "Round 3.\n\nGATE: decision") != key
    assert stop_item_key("pr:641", "Round 2.\n\nGATE: decision") != key
