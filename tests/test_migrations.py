import sqlite3
import threading
from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path

import pytest
from conftest import LATEST_VERSION
from sample_rows import PARENT_ROWS, RANKED_LIST_PARENT_ROWS, T0, T1, VALID_ROWS, insert

from yesmerge.models import YesMergeError
from yesmerge.store.complexity import checkpoints_of
from yesmerge.store.connection import open_database
from yesmerge.store.migrate import (
    _migrations,  # pyright: ignore[reportPrivateUsage] - the one reader of the migration scripts
    migrate,
    schema_version,
)
from yesmerge.store.projects import project_settings

#: The threads that open one new database file at the same moment.
RACING_THREADS = 8


@contextmanager
def older_database(path: Path, version: int, *, foreign_keys: bool = False) -> Generator[sqlite3.Connection]:
    """A database file at `path` that the migrations up to `version` built, for the block to fill
    with the rows of that version. The file is marked as `version` when the block ends."""
    path.parent.mkdir(parents=True)
    scripts = _migrations()
    with closing(sqlite3.connect(path, autocommit=True)) as older:
        # Without this setting, SQLite syncs to the disk after each statement, which is slow on Windows.
        older.execute("PRAGMA synchronous = OFF")
        if foreign_keys:
            older.execute("PRAGMA foreign_keys = ON")
        for number in sorted(number for number in scripts if number <= version):
            older.executescript(scripts[number])
        yield older
        older.execute(f"PRAGMA user_version = {version}")


def test_a_new_file_reaches_the_latest_version_in_wal_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yesmerge.store.connection.migrate", migrate)
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        (journal_mode,) = connection.execute("PRAGMA journal_mode").fetchone()
    assert journal_mode == "wal"


def test_threads_that_open_one_new_file_at_once_keep_every_row() -> None:
    barrier = threading.Barrier(RACING_THREADS)

    def open_and_write(number: int) -> None:
        barrier.wait()
        with open_database() as connection:
            connection.execute(
                "INSERT INTO projects (repo, primary_checkout) VALUES (?, ?)", (f"acme/w{number}", f"/src/w{number}")
            )

    threads = [threading.Thread(target=open_and_write, args=(number,)) for number in range(RACING_THREADS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with open_database() as connection:
        assert connection.execute("SELECT count(*) FROM projects").fetchone() == (RACING_THREADS,)


def test_a_second_open_changes_nothing() -> None:
    with open_database() as connection:
        connection.execute("INSERT INTO projects (repo, primary_checkout) VALUES ('acme/widget', '/src/widget')")
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute("SELECT repo FROM projects").fetchall() == [("acme/widget",)]


def test_a_version_1_file_keeps_its_projects_row(temporary_state: Path) -> None:
    with older_database(temporary_state, 1) as older:
        older.execute("INSERT INTO projects (repo, primary_checkout) VALUES ('acme/widget', '/src/widget')")
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute("SELECT id, repo, primary_checkout FROM projects").fetchall() == [
            (1, "acme/widget", "/src/widget")
        ]


def test_the_rebuild_of_approvals_keeps_every_row(temporary_state: Path) -> None:
    row = (1, 1, "yes", T0, "go ahead", "session-1", "abc", T1)
    with older_database(temporary_state, 4) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
        older.execute("INSERT INTO approvals VALUES (?, ?, ?, ?, ?, ?, ?, ?)", row)
    with open_database() as connection:
        assert connection.execute("SELECT * FROM approvals").fetchall() == [row]


def test_the_rebuild_of_leases_keeps_every_row_and_accepts_an_imported_end(temporary_state: Path) -> None:
    row = (1, 1, "session-1", "runner", T0, T1, "session-gone")
    with older_database(temporary_state, 6) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
        older.execute("INSERT INTO leases VALUES (?, ?, ?, ?, ?, ?, ?)", row)
    with open_database() as connection:
        assert connection.execute("SELECT * FROM leases").fetchall() == [row]
        connection.execute("INSERT INTO leases VALUES (2, 1, 'session-2', 'human', ?, ?, 'imported')", (T0, T1))


def test_the_two_tiers_rebuild_reads_a_as_auto_and_every_other_letter_as_human(temporary_state: Path) -> None:
    rows = [
        (index, 1, letter, "cause", "", f"2026-09-2{index}T00:00:00.000000+00:00")
        for index, letter in enumerate("ABCD")
    ]
    with older_database(temporary_state, 8) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
        older.executemany("INSERT INTO tier_changes VALUES (?, ?, ?, ?, ?, ?)", rows)
    with open_database() as connection:
        assert [tier for (tier,) in connection.execute("SELECT tier FROM tier_changes ORDER BY id")] == [
            "auto",
            "human",
            "human",
            "human",
        ]
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
            connection.execute("INSERT INTO tier_changes VALUES (9, 1, 'human', 'cause', '', ?)", (rows[1][-1],))
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            connection.execute("INSERT INTO tier_changes VALUES (9, 1, 'C', 'cause', '', ?)", (T1,))


def test_a_database_newer_than_the_tool_stops_the_command(temporary_state: Path) -> None:
    temporary_state.parent.mkdir(parents=True)
    with closing(sqlite3.connect(temporary_state, autocommit=True)) as newer:
        newer.execute("PRAGMA user_version = 99")
    with (
        pytest.raises(YesMergeError, match="the database is newer than this YesMerge; update the tool"),
        open_database(),
    ):
        pass


def test_a_version_5_file_keeps_its_rows_and_empties_the_github_copies(temporary_state: Path) -> None:
    with older_database(temporary_state, 5) as older:
        older.execute("INSERT INTO projects (repo, primary_checkout) VALUES ('acme/widget', '/src/widget')")
        older.execute("INSERT INTO obs_github VALUES (1, 'open_prs', '', '[]', '2026-09-26T00:00:00+00:00')")
    with open_database() as connection:
        assert connection.execute("SELECT repo FROM projects").fetchall() == [("acme/widget",)]
        assert connection.execute("SELECT count(*) FROM obs_github").fetchone() == (0,)
        connection.execute(
            "INSERT INTO obs_github VALUES (1, 'closed_prs', '2026-08-27', '[]', '2026-09-26T00:00:00+00:00')"
        )


@pytest.mark.parametrize(
    ("version", "table"), [(9, "guard_confirmations"), (10, "challenges")], ids=["guard-confirmations", "challenges"]
)
def test_an_older_file_gains_the_empty_table_of_the_next_version(
    temporary_state: Path, version: int, table: str
) -> None:
    with older_database(temporary_state, version):
        pass
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute(f"SELECT * FROM {table}").fetchall() == []


def test_a_version_13_file_reads_every_stored_run_as_a_run_of_stage_e(temporary_state: Path) -> None:
    with older_database(temporary_state, 13) as older:
        for table, parent in PARENT_ROWS[:3]:
            insert(older, table, parent)
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute("SELECT id, page FROM review_runs").fetchall() == [(1, 0)]
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute("UPDATE review_runs SET page = 2 WHERE id = 1")


def test_a_version_11_file_gains_the_empty_table_of_escapes(temporary_state: Path) -> None:
    with older_database(temporary_state, 11) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute("SELECT * FROM escapes").fetchall() == []
        assert connection.execute("SELECT id, branch FROM work_items").fetchall() == [(1, "parent")]
        for broken in ((1, "D", None, None), (1, "D", "other", None)):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                connection.execute(
                    "INSERT INTO escapes (work_item_id, introduced_pr, stage, cause, cause_note) VALUES (1, ?, ?, ?, ?)",
                    broken,
                )


def test_a_version_12_file_keeps_its_escapes_and_accepts_a_causing_pr_of_another_repository(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 12) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
        insert(
            older,
            "escapes",
            {"work_item_id": 1, "introduced_pr": 366, "stage": "D", "cause": "no-test", "merged_at": T1},
        )
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute("SELECT * FROM escapes").fetchall() == [
            (1, 366, None, "D", "no-test", None, None, None)
        ]
        connection.execute("DELETE FROM escapes")
        insert_escape = (
            "INSERT INTO escapes (work_item_id, introduced_pr, introduced_other_repo_pr, stage, cause) "
            "VALUES (1, ?, ?, ?, ?)"
        )
        for broken in (
            (366, "acme/gadget#12", "D", "no-test"),
            (None, "acme/gadget#12", None, None),
            (None, "gadget#12", "D", "no-test"),
            (None, "acme/gadget#0", "D", "no-test"),
            (None, "acme/gadget#12junk", "D", "no-test"),
            (None, "acme//gadget#12", "D", "no-test"),
            (None, "acme/gadget#1/extra", "D", "no-test"),
            (None, "acme/gad get#12", "D", "no-test"),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                connection.execute(insert_escape, broken)
        connection.execute(insert_escape, (None, "acme/gadget#12", "D", "no-test"))


def test_a_version_26_file_keeps_its_escapes_without_a_review_class_and_checks_the_class_of_a_new_row(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 26) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
        insert(older, "escapes", {"work_item_id": 1, "introduced_pr": 366, "stage": "D", "cause": "no-test"})
    with open_database() as connection:
        assert connection.execute("SELECT review_class, finding_url FROM escapes").fetchall() == [(None, None)]
        connection.execute("DELETE FROM escapes")
        insert_escape = (
            "INSERT INTO escapes (work_item_id, introduced_pr, stage, cause, review_class, finding_url) "
            "VALUES (1, ?, ?, ?, ?, ?)"
        )
        finding = "https://github.com/acme/widget/pull/366#discussion_r1"
        for broken in (
            (366, "D", "no-test", "luck", None),
            (None, None, None, "missed", None),
            (366, "D", "no-test", "declined", None),
            (366, "D", "no-test", "missed", finding),
            (366, "D", "no-test", None, finding),
            (366, "D", "no-test", "declined", "https://example.com/366"),
            (366, "D", "no-test", "declined", f"{finding} junk"),
        ):
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                connection.execute(insert_escape, broken)
        connection.execute(insert_escape, (366, "D", "no-test", "fix-incomplete", finding))


def test_a_version_14_file_keeps_each_confirmation_as_a_warning_and_drops_the_grants(temporary_state: Path) -> None:
    with older_database(temporary_state, 14) as older:
        insert(older, *PARENT_ROWS[0])
        older.execute(
            "INSERT INTO guard_confirmations (code, project_id, session_id, rules, fingerprint, excerpt, warned_at) "
            "VALUES ('ACDE', 1, 's', 'merge-route', 'f', 'gh pr merge 1', ?)",
            (T0,),
        )
    with open_database() as connection:
        assert schema_version(connection) == LATEST_VERSION
        assert connection.execute("SELECT code, reason FROM guard_confirmations").fetchall() == [("ACDE", None)]
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "grants" not in tables


def test_the_rebuild_of_the_signature_rows_keeps_each_row_and_its_day_counts(temporary_state: Path) -> None:
    with older_database(temporary_state, 16, foreign_keys=True) as older:
        insert(older, "projects", PARENT_ROWS[0][1])
        columns = "project_id, hash, signature, source, first_at, last_at, count, reported_count, state, issue_number, samples"
        older.execute(
            f"INSERT INTO health_signatures ({columns}) VALUES (1, 'a', 'app: boom', 'app', ?, ?, 2, 2, 'issued', 7, '[]')",
            (T0, T1),
        )
        older.execute(
            f"INSERT INTO health_signatures ({columns}) VALUES (1, 'b', 'app: bust', 'app', ?, ?, 1, 0, 'waiting', NULL, '[]')",
            (T0, T0),
        )
        older.execute("INSERT INTO health_signature_days VALUES (1, '2026-09-24', 2)")
    with open_database() as connection:
        rows = connection.execute("SELECT id, hash, level_class, state, issue_number, closed_at FROM health_signatures")
        assert rows.fetchall() == [(1, "a", "issue", "issued", 7, None), (2, "b", "issue", "waiting", None, None)]
        assert connection.execute("SELECT * FROM health_signature_days").fetchall() == [(1, "2026-09-24", 2)]
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            connection.execute(
                f"INSERT INTO health_signatures ({columns}, level_class) "
                "VALUES (1, 'a', 'app: boom', 'app', ?, ?, 1, 0, 'waiting', NULL, '[]', 'issue')",
                (T0, T0),
            )


def test_an_ignored_row_takes_the_time_of_its_first_line_as_the_time_of_its_drop(temporary_state: Path) -> None:
    with older_database(temporary_state, 48, foreign_keys=True) as older:
        insert(older, "projects", PARENT_ROWS[0][1])
        row = {"project_id": 1, "source": "app", "level_class": "issue", "first_at": T0, "last_at": T1, "count": 2}
        shared = {**row, "signature": "app: boom", "issue_number": 7, "samples": "[]"}
        insert(older, "health_signatures", {**shared, "hash": "a", "state": "ignored"})
        insert(older, "health_signatures", {**shared, "hash": "b", "state": "issued"})
    with open_database() as connection:
        rows = connection.execute("SELECT hash, state, ignored_at FROM health_signatures ORDER BY id")
        assert rows.fetchall() == [("a", "ignored", T0), ("b", "issued", None)]


def test_the_rebuild_of_the_review_runs_keeps_each_run_and_finding_and_accepts_the_role_reuse(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 17, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(older, "challenges", OLDER_CHALLENGE | {"signal": "escalation", "finding_id": 1})
        older.execute("UPDATE review_runs SET page = 1")
    with open_database() as connection:
        assert connection.execute("SELECT id, role, page FROM review_runs").fetchall() == [(1, "scheduled", 1)]
        assert connection.execute("SELECT id, run_id FROM review_findings").fetchall() == [(1, 1)]
        assert connection.execute("SELECT event_key FROM challenges").fetchall() == [("finding:1",)]
        connection.execute("UPDATE review_runs SET role = 'reuse' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute("UPDATE review_runs SET role = 'extra' WHERE id = 1")
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            connection.execute("UPDATE review_findings SET run_id = 99 WHERE id = 1")


#: The sample answer without the tokens of migration 31.
_CHALLENGE_BEFORE_31 = {
    column: value for column, value in VALID_ROWS["challenges"].items() if column not in {"usage", "recorded_at"}
}
#: The sample answer without its event key, as a file before migration 22 stores it beside the finding,
#: the checkpoint or the bare fingerprint of its event.
OLDER_CHALLENGE = {
    column: value for column, value in _CHALLENGE_BEFORE_31.items() if column not in {"event_key", "signal"}
}


@pytest.mark.parametrize(
    ("signal", "event", "key"),
    [
        ("escalation", {"finding_id": 1}, "finding:1"),
        ("complexity", {"checkpoint_id": 1}, "checkpoint:1"),
        ("protected-change", {"event_key": "f1"}, "protected:f1"),
        ("protected-change", {"event_key": "protected:f1"}, "protected:f1"),
        ("second-review", {}, "round:2"),
        ("failed-fixes", {}, None),
    ],
    ids=["finding", "checkpoint", "bare-fingerprint", "stored-key", "round-2", "failed-fixes"],
)
def test_a_version_21_answer_keeps_its_row_and_gains_the_key_of_its_event(  # noqa: PLR0913
    temporary_state: Path, signal: str, event: dict[str, object], key: str | None
) -> None:
    with older_database(temporary_state, 21, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(older, "complexity_checkpoints", VALID_ROWS["complexity_checkpoints"] | {"id": 1})
        insert(older, "challenges", OLDER_CHALLENGE | {"id": 5, "signal": signal} | event)
    with open_database() as connection:
        assert connection.execute("SELECT id, signal, event_key, report FROM challenges").fetchall() == [
            (5, signal, key, OLDER_CHALLENGE["report"])
        ]


def test_the_rebuild_refuses_a_second_answer_of_one_event_and_keeps_the_answers_without_a_key(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 21) as older:
        for table, parent in PARENT_ROWS[:2]:
            insert(older, table, parent)
        for row_id in (1, 2):
            insert(older, "challenges", OLDER_CHALLENGE | {"id": row_id, "signal": "failed-fixes"})
        insert(older, "challenges", OLDER_CHALLENGE | {"id": 3, "signal": "second-review"})
    with open_database() as connection:
        assert connection.execute("SELECT count(*) FROM challenges").fetchone() == (3,)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            insert(connection, "challenges", OLDER_CHALLENGE | {"signal": "second-review", "event_key": "round:2"})


def test_a_version_21_file_keeps_its_notice_clocks_and_runs_and_empties_the_github_copies(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 21, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        for item_key, notified_at in [("pr:7", T0), ("launch:plan/T7", None)]:
            insert(older, "attention", {"project_id": 1, "item_key": item_key, "notified_at": notified_at})
        insert(older, "obs_github", {"project_id": 1, "kind": "issues", "key": "", "payload": "[]", "observed_at": T0})
    with open_database() as connection:
        assert connection.execute("SELECT * FROM notice_clocks ORDER BY item_key").fetchall() == [
            (1, "launch:plan/T7", None),
            (1, "pr:7", T0),
        ]
        assert connection.execute("SELECT id, run_id FROM review_findings").fetchall() == [(1, 1)]
        assert connection.execute("SELECT count(*) FROM obs_github").fetchone() == (0,)
        insert(connection, "review_runs", {**dict(PARENT_ROWS)["review_runs"], "id": 2, "page": 1})
        assert connection.execute("SELECT id, page FROM review_runs ORDER BY id").fetchall() == [(1, 0), (2, 1)]


#: The columns of `complexity_checkpoints` that a version-20 file holds and a later migration drops.
_UNREAD_TOTALS = {"cyclomatic_tests": 5, "functions_ruff": 30, "functions_complexipy": 30, "worst_cognitive": 3}


def test_the_drop_of_the_unread_columns_keeps_each_row_but_the_baseline_checkpoints(temporary_state: Path) -> None:
    with older_database(temporary_state, 20, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(
            older,
            "approval_stops",
            {"project_id": 1, "said_at": T0, "words": "stop", "said_in_session": "s", "recorded_at": T1},
        )
        checkpoint = VALID_ROWS["complexity_checkpoints"] | _UNREAD_TOTALS
        insert(older, "complexity_checkpoints", checkpoint | {"id": 1, "kind": "baseline", "label": ""})
        insert(older, "complexity_checkpoints", checkpoint | {"id": 2})
        insert(
            older,
            "challenges",
            _CHALLENGE_BEFORE_31 | {"event_key": None, "checkpoint_id": 2, "disagreed_at": T1, "disagree_quote": "no"},
        )
        insert(older, "deliveries", VALID_ROWS["deliveries"] | {"remedy_work_item_id": 1})
        insert(older, "evidence_checks", VALID_ROWS["evidence_checks"] | {"master_sha": "def"})
        insert(older, "launch_notes", VALID_ROWS["launch_notes"] | {"kind": "throttled", "retry_after": T1})
        insert(older, "escapes", VALID_ROWS["escapes"] | {"merged_at": T1})
        insert(older, "health_cursors", VALID_ROWS["health_cursors"] | {"read_at": T1, "failure": "gone"})
        insert(older, "guard_confirmations", VALID_ROWS["guard_confirmations"] | {"refused": 1, "words": "go"})
    with open_database() as connection:
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert "approval_stops" not in tables
        assert connection.execute("SELECT id, kind FROM complexity_checkpoints").fetchall() == [(2, "review_round")]
        assert connection.execute("SELECT event_key, answer FROM challenges").fetchall() == [
            ("checkpoint:2", "keep-fix")
        ]
        counts = {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in VALID_ROWS}
        kept = {"deliveries", "evidence_checks", "launch_notes", "escapes", "health_cursors", "guard_confirmations"}
        assert {table: counts[table] for table in kept} == dict.fromkeys(kept, 1)
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute("UPDATE complexity_checkpoints SET kind = 'baseline'")


def test_the_drop_of_triage_minutes_keeps_each_finding(temporary_state: Path) -> None:
    with older_database(temporary_state, 23, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(older, "review_findings", _FINDING_BEFORE_25 | {"id": 2, "triage_minutes": 4.5})
    with open_database() as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(review_findings)")}
        assert "triage_minutes" not in columns
        assert connection.execute("SELECT id, note FROM review_findings ORDER BY id").fetchall() == [
            (1, None),
            (2, "sent to the human"),
        ]


#: The columns that migration 25 adds to `review_findings`.
_FINDING_COLUMNS_OF_25 = {"path", "line", "principle"}
#: The valid finding of the samples without the columns of migration 25.
_FINDING_BEFORE_25 = {
    column: value for column, value in VALID_ROWS["review_findings"].items() if column not in _FINDING_COLUMNS_OF_25
}


def test_the_place_of_a_finding_and_the_effort_of_a_run_are_null_in_each_older_row(temporary_state: Path) -> None:
    with older_database(temporary_state, 24, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(older, "review_findings", _FINDING_BEFORE_25 | {"id": 2})
    with open_database() as connection:
        assert connection.execute("SELECT effort FROM review_runs").fetchall() == [(None,)]
        assert connection.execute("SELECT id, path, line, principle FROM review_findings ORDER BY id").fetchall() == [
            (1, None, None, None),
            (2, None, None, None),
        ]


def test_a_checkpoint_of_version_25_reads_its_other_line_growth_as_unavailable(temporary_state: Path) -> None:
    with older_database(temporary_state, 25, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(older, "complexity_checkpoints", VALID_ROWS["complexity_checkpoints"] | {"id": 1})
    with open_database() as connection:
        [checkpoint] = checkpoints_of(connection, 1)
        assert (checkpoint.id, checkpoint.source_lines, checkpoint.other_line_growth) == (1, 900, None)


def test_the_rebuild_of_version_27_keeps_each_run_as_a_review_of_the_whole_change_and_takes_any_vendor(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 27, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        older.execute("UPDATE review_runs SET effort = 'high'")
    with open_database() as connection:
        assert connection.execute("SELECT id, vendor, effort, scope FROM review_runs").fetchall() == [
            (1, "codex", "high", "all")
        ]
        assert connection.execute("SELECT id, run_id FROM review_findings").fetchall() == [(1, 1)]
        insert(connection, "review_runs", {**dict(PARENT_ROWS)["review_runs"], "id": 2, "vendor": "gemini"})
        insert(connection, "review_runs", {**dict(PARENT_ROWS)["review_runs"], "id": 3, "scope": "code"})
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            insert(connection, "review_runs", {**dict(PARENT_ROWS)["review_runs"], "id": 4})
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            connection.execute("UPDATE review_findings SET run_id = 99 WHERE id = 1")


def test_the_rebuild_of_version_28_keeps_each_run_and_takes_the_status_skipped(temporary_state: Path) -> None:
    with older_database(temporary_state, 28, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        older.execute("UPDATE review_runs SET scope = 'code', effort = 'high'")
    with open_database() as connection:
        assert connection.execute("SELECT id, vendor, effort, scope, status FROM review_runs").fetchall() == [
            (1, "codex", "high", "code", "ok")
        ]
        assert connection.execute("SELECT id, run_id FROM review_findings").fetchall() == [(1, 1)]
        insert(connection, "review_runs", {**dict(PARENT_ROWS)["review_runs"], "id": 2, "status": "skipped"})
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            insert(connection, "review_runs", {**dict(PARENT_ROWS)["review_runs"], "id": 3, "status": "late"})
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            connection.execute("UPDATE review_findings SET run_id = 99 WHERE id = 1")


def test_a_version_30_answer_holds_no_tokens_and_the_file_gains_the_empty_table_of_failed_runs(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 30, foreign_keys=True) as older:
        for table, parent in PARENT_ROWS:
            insert(older, table, parent)
        insert(older, "challenges", _CHALLENGE_BEFORE_31 | {"id": 1})
    with open_database() as connection:
        assert connection.execute("SELECT id, answer, usage FROM challenges").fetchall() == [(1, "keep-fix", None)]
        assert connection.execute("SELECT count(*) FROM failed_challenge_runs").fetchone() == (0,)


def test_a_version_32_response_and_cursor_hold_no_facts_of_a_response(temporary_state: Path) -> None:
    before_33 = {"answered", "called", "agent_id", "turn_end", "title", "entrypoint"}
    with older_database(temporary_state, 32) as older:
        for table in ("usage_attributions", "usage_cursors"):
            insert(
                older, table, {column: value for column, value in VALID_ROWS[table].items() if column not in before_33}
            )
    with open_database() as connection:
        assert connection.execute(
            "SELECT message_id, answered, called, agent_id, turn_end FROM usage_attributions"
        ).fetchall() == [("msg_1", None, None, None, None)]
        assert connection.execute('SELECT "offset", title, entrypoint FROM usage_cursors').fetchall() == [
            (4096, None, None)
        ]


def test_the_rebuild_of_version_33_keeps_each_sample_and_takes_a_sample_of_each_gemini_group(
    temporary_state: Path,
) -> None:
    sample = VALID_ROWS["usage_samples"]
    with older_database(temporary_state, 33) as older:
        insert(older, "usage_samples", sample | {"id": 7})
        insert(older, "usage_samples", sample | {"id": 8, "vendor": "codex", "fable_percent": None})
    gemini = sample | {"vendor": "gemini", "fable_percent": None}
    failed = {"vendor": "gemini", "at": T1, "failed": 1, "kind": "command_failed"}
    with open_database() as connection:
        assert connection.execute("SELECT id, vendor, model_group, fable_percent FROM usage_samples").fetchall() == [
            (7, "claude", "", 33.0),
            (8, "codex", "", None),
        ]
        insert(connection, "usage_samples", gemini | {"model_group": "Gemini 4 Argon"})
        insert(connection, "usage_samples", gemini | {"model_group": "Gemini Models"})
        insert(connection, "usage_samples", failed)
        for refused in [gemini, failed | {"vendor": "claude"}, failed | {"model_group": "Gemini Models"}]:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                insert(connection, "usage_samples", refused)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            insert(connection, "usage_samples", gemini | {"model_group": "Gemini Models"})


def test_a_version_34_review_run_holds_no_tokens(temporary_state: Path) -> None:
    with older_database(temporary_state, 34) as older:
        insert(
            older,
            "review_runs",
            {column: value for column, value in VALID_ROWS["review_runs"].items() if column != "usage"},
        )
    with open_database() as connection:
        assert connection.execute("SELECT reviewer_session_id, usage FROM review_runs").fetchall() == [
            ("session-3", None)
        ]


def test_the_rebuild_of_version_36_keeps_each_launch_block_and_takes_the_machine_cause_sign_in(
    temporary_state: Path,
) -> None:
    block = VALID_ROWS["launch_blocks"]
    with older_database(temporary_state, 36) as older:
        insert(older, "launch_blocks", block | {"id": 7})
        insert(older, "launch_blocks", block | {"id": 8, "ended_at": None})
    sign_in = block | {"cause": "sign_in", "ended_at": None}
    with open_database() as connection:
        assert connection.execute("SELECT id, cause, ended_at FROM launch_blocks").fetchall() == [
            (7, "pace", T1),
            (8, "pace", None),
        ]
        insert(connection, "launch_blocks", sign_in)
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            insert(connection, "launch_blocks", sign_in | {"project_id": 1, "branch": "backlog/1"})
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            insert(connection, "launch_blocks", sign_in)


def test_the_rebuild_of_version_40_keeps_each_sample_and_takes_a_failed_codex_command(temporary_state: Path) -> None:
    sample = VALID_ROWS["usage_samples"]
    with older_database(temporary_state, 40) as older:
        insert(older, "usage_samples", sample | {"id": 7})
        insert(
            older, "usage_samples", sample | {"id": 8, "vendor": "gemini", "fable_percent": None, "model_group": "G"}
        )
    failed = {"vendor": "codex", "at": T1, "failed": 1, "kind": "command_failed"}
    with open_database() as connection:
        assert connection.execute("SELECT id, vendor, model_group, fable_percent FROM usage_samples").fetchall() == [
            (7, "claude", "", 33.0),
            (8, "gemini", "G", None),
        ]
        insert(connection, "usage_samples", failed)
        for refused in [failed | {"vendor": "claude", "at": T0}, failed | {"kind": "keychain", "at": T0}]:
            with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
                insert(connection, "usage_samples", refused)


def test_the_migration_of_version_45_keeps_a_chosen_cap_and_leaves_the_values_of_each_row_to_the_carry(
    temporary_state: Path,
) -> None:
    with older_database(temporary_state, 44) as older:
        older.execute(
            "INSERT INTO projects (repo, primary_checkout, chosen_daily_cap) VALUES ('acme/widget', '/src/widget', 7)"
        )
        older.execute("INSERT INTO projects (repo, primary_checkout) VALUES ('acme/gadget', '/src/gadget')")
    with open_database() as connection:
        rows = connection.execute("SELECT runner_enabled, backlog_auto_start, daily_cap FROM projects ORDER BY id")
        assert rows.fetchall() == [(None, None, 7), (None, None, None)]
        assert [project_settings(connection, project_id) for project_id in (1, 2)] == [None, None]
        with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
            connection.execute("UPDATE projects SET runner_enabled = 2 WHERE id = 1")


#: The tables of the direction check, to which migration `0048` adds the column `recorded_at`.
_DIRECTION_TABLES = ("challenges", "failed_challenge_runs", "shadow_rankings")


def _before_48(table: str, row: Mapping[str, object]) -> dict[str, object]:
    """`row` of `table` as a file of version 47 holds it: without `recorded_at` in a table of the direction check."""
    return {column: value for column, value in row.items() if table not in _DIRECTION_TABLES or column != "recorded_at"}


def test_a_version_47_run_of_the_direction_check_takes_its_end_as_the_time_of_its_write(temporary_state: Path) -> None:
    with older_database(temporary_state, 47) as older:
        for table, parent in (*PARENT_ROWS, *RANKED_LIST_PARENT_ROWS):
            insert(older, table, _before_48(table, parent))
        for table in ("failed_challenge_runs", "shadow_rankings"):
            insert(older, table, _before_48(table, VALID_ROWS[table]))
    with open_database() as connection:
        for table in _DIRECTION_TABLES:
            times = connection.execute(f"SELECT DISTINCT ended_at, recorded_at FROM {table}").fetchall()  # noqa: S608
            assert times == [(T1, T1)]
