"""The `challenges` table, the runs of the direction check that answered, the
`failed_challenge_runs` table, the runs of the direction check that failed, and the tables of the
judge's ranked list: `judged_reports`, `ranked_entries` and `ranked_entry_reports`. The table
`ranked_choices` holds the entry of a judge's list that the human chose, and the table
`shadow_rankings` holds each shadow run that answered beside the judge's row. The reads of the table
*Inventors* of `yesmerge weekly-report numbers` and the read of the judges' runs for the panel *Inventors*
of the dashboard end the module."""

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from yesmerge.models import YesMergeError
from yesmerge.models.challenges import (
    KEEP_ANSWERS,
    Challenge,
    ChallengeRun,
    FailedChallengeRun,
    JudgedReportFact,
    JudgedRun,
    ListedChallenge,
    NewChallenge,
    NewFailedChallengeRun,
    NewShadowRanking,
    RankedChoice,
    RankedList,
)
from yesmerge.models.work import BACKLOG_BRANCH_PREFIX
from yesmerge.store.rows import fetch_all, fetch_one, insert_returning, usage_text
from yesmerge.store.transaction import write_transaction

#: The column of each run of the direction check that the store fills at the write, as `_stored` says.
_RECORDED_AT = "recorded_at"
_COLUMNS = (*NewChallenge.model_fields, _RECORDED_AT)
_FAILED_RUN_COLUMNS = (*NewFailedChallengeRun.model_fields, _RECORDED_AT)
_SHADOW_COLUMNS = (*NewShadowRanking.model_fields, _RECORDED_AT)
#: A row whose answer is a "keep" answer.
KEEP_ANSWER = f"challenges.answer IN ({', '.join(f"'{answer}'" for answer in sorted(KEEP_ANSWERS))})"
#: The rows of the list of keeps: each "keep" answer, and each "change" of a file whose
#: cause is the code.
_LIST_OF_KEEPS = f"({KEEP_ANSWER} OR (challenges.kind = 'file' AND challenges.cause = 'code'))"
#: Each run of the direction check, answered or failed, with its work item, as `ChallengeRun` names
#: it. The placeholder `?1` is the prefix of the branch of a backlog issue.
_CHALLENGE_RUNS = """
SELECT run.kind, run.model, run.session_id, run.usage, run.started_at, run.ended_at, run.failed, run.id,
    coalesce(run.work_item_id, (
        SELECT item.id FROM work_items AS item
        WHERE item.project_id = run.project_id AND item.branch = ?1 || run.issue
        ORDER BY item.started_at DESC, item.id DESC LIMIT 1
    )) AS work_item_id
FROM (
    SELECT kind, model, session_id, usage, work_item_id, project_id, issue, started_at, ended_at, id, 0 AS failed
    FROM challenges
    UNION ALL
    SELECT kind, model, session_id, usage, work_item_id, project_id, issue, started_at, ended_at, id, 1
    FROM failed_challenge_runs
) AS run
"""
#: The session and the work item of each run of the direction check, oldest first.
_CHALLENGE_SESSIONS = f"""
SELECT session_id, work_item_id FROM ({_CHALLENGE_RUNS})
WHERE session_id IS NOT NULL AND work_item_id IS NOT NULL
ORDER BY started_at, id
"""


def add_challenge(connection: sqlite3.Connection, challenge: NewChallenge) -> Challenge:
    """Write one run that answered. The unique index over the work item, the signal and the event key
    refuses a second answer of one event."""
    try:
        with write_transaction(connection):
            return _insert_challenge(connection, challenge)
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname != "SQLITE_CONSTRAINT_UNIQUE":
            raise
        raise YesMergeError(f"the event of this {challenge.signal} answer already holds an answer") from error


def add_failed_challenge_runs(
    connection: sqlite3.Connection, runs: Sequence[NewFailedChallengeRun]
) -> list[FailedChallengeRun]:
    """Write the failed runs in one transaction, and return the stored rows."""
    columns = ", ".join(_FAILED_RUN_COLUMNS)
    values = ", ".join(f":{column}" for column in _FAILED_RUN_COLUMNS)
    sql = f"INSERT INTO failed_challenge_runs ({columns}) VALUES ({values}) RETURNING *"
    with write_transaction(connection):
        return [insert_returning(connection, FailedChallengeRun, sql, _stored(run)) for run in runs]


def add_judge(  # noqa: PLR0913 -- one model of the list and the ids would serve only this call
    connection: sqlite3.Connection, judge: NewChallenge, ranked: RankedList, report_ids: Mapping[str, int]
) -> Challenge:
    """Write the judge's row and its ranked list in one transaction. `report_ids` gives the row of
    `challenges` of each report that the judge read, by the report's letter. Write one row of
    `judged_reports` per report, one row of `ranked_entries` per entry, and one row of
    `ranked_entry_reports` per report that proposed an entry."""
    with write_transaction(connection):
        row = _insert_challenge(connection, judge)
        connection.executemany(
            "INSERT INTO judged_reports (judge_id, letter, report_id, claims_confirmed, claims_wrong, "
            "claims_not_checkable) VALUES (?, ?, ?, ?, ?, ?)",
            [
                (row.id, counts.letter, report_ids[counts.letter], counts.confirmed, counts.wrong, counts.not_checkable)
                for counts in ranked.claims
            ],
        )
        connection.executemany(
            "INSERT INTO ranked_entries (judge_id, rank, title, kind, untested) VALUES (?, ?, ?, ?, ?)",
            [(row.id, entry.rank, entry.title, entry.kind, entry.untested) for entry in ranked.entries],
        )
        connection.executemany(
            "INSERT INTO ranked_entry_reports (judge_id, rank, letter, place) VALUES (?, ?, ?, ?)",
            [(row.id, entry.rank, report.letter, report.place) for entry in ranked.entries for report in entry.reports],
        )
    return row


def add_shadow_ranking(connection: sqlite3.Connection, shadow: NewShadowRanking) -> None:
    """Write the shadow run's row beside the judge's row of the same case. The unique judge refuses a
    second shadow row of one judge."""
    columns = ", ".join(_SHADOW_COLUMNS)
    values = ", ".join(f":{column}" for column in _SHADOW_COLUMNS)
    with write_transaction(connection):
        connection.execute(
            f"INSERT INTO shadow_rankings ({columns}) VALUES ({values})",
            _stored(shadow),
        )


def shadow_ranking_count(connection: sqlite3.Connection) -> int:
    """How many shadow runs answered, in every project of the database."""
    (count,) = connection.execute("SELECT count(*) FROM shadow_rankings").fetchone()
    return count


def add_ranked_choice(connection: sqlite3.Connection, choice: RankedChoice) -> None:
    """Write the human's choice of the judge's list. The primary key refuses a second choice of one
    judge, and the foreign key refuses a rank that the judge's list does not hold."""
    try:
        with write_transaction(connection):
            connection.execute(
                "INSERT INTO ranked_choices (judge_id, rank, chosen_at) VALUES (?, ?, ?)",
                (choice.judge_id, choice.rank, choice.chosen_at),
            )
    except sqlite3.IntegrityError as error:
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_PRIMARYKEY":
            raise YesMergeError(f"the judge's answer {choice.judge_id} holds the human's choice already") from error
        if error.sqlite_errorname == "SQLITE_CONSTRAINT_FOREIGNKEY":
            raise YesMergeError(
                f"the ranked list of the judge's answer {choice.judge_id} holds no entry of rank {choice.rank}"
            ) from error
        raise


def ranked_choice(connection: sqlite3.Connection, judge_id: int) -> RankedChoice | None:
    """The human's choice of the judge's list, or None while the human's choice is not recorded."""
    return fetch_one(connection, RankedChoice, "SELECT * FROM ranked_choices WHERE judge_id = ?", (judge_id,))


#: A judge's row whose ranked list the store holds. A judge that ran before migration 0030 stored no list.
_RANKED_JUDGE = "kind = 'judge' AND EXISTS (SELECT 1 FROM ranked_entries WHERE judge_id = challenges.id)"


def newest_ranked_judge(connection: sqlite3.Connection, project_id: int, issue: int) -> Challenge | None:
    """The newest judge's row of the direction issue `issue` whose ranked list the store holds, or
    None when no such judge ran on the issue."""
    return fetch_one(
        connection,
        Challenge,
        f"SELECT * FROM challenges WHERE project_id = ? AND issue = ? AND {_RANKED_JUDGE} ORDER BY id DESC LIMIT 1",
        (project_id, issue),
    )


def is_ranked_judge(connection: sqlite3.Connection, project_id: int, challenge_id: int) -> bool:
    """Whether the row `challenge_id` of the project is a judge's row whose ranked list the store holds."""
    sql = f"SELECT 1 FROM challenges WHERE id = ? AND project_id = ? AND {_RANKED_JUDGE}"
    return connection.execute(sql, (challenge_id, project_id)).fetchone() is not None


def _insert_challenge(connection: sqlite3.Connection, challenge: NewChallenge) -> Challenge:
    """Insert the row inside the caller's transaction."""
    columns = ", ".join(_COLUMNS)
    values = ", ".join(f":{column}" for column in _COLUMNS)
    return insert_returning(
        connection,
        Challenge,
        f"INSERT INTO challenges ({columns}) VALUES ({values}) RETURNING *",
        _stored(challenge),
    )


def _stored(run: NewChallenge | NewFailedChallengeRun | NewShadowRanking) -> Mapping[str, object]:
    """The values of the row of `run`: its fields, its tokens as JSON text, and the time of the write
    in `recorded_at`. YesMerge writes the row after the run ends, so `recorded_at` can lie after the
    run's `ended_at`."""
    return run.model_dump() | {"usage": usage_text(run.usage), _RECORDED_AT: datetime.now(UTC)}


def challenge_of_id(connection: sqlite3.Connection, project_id: int, challenge_id: int) -> Challenge:
    """The row `challenge_id` of the project. A row of another project, or none, is refused."""
    row = fetch_one(
        connection, Challenge, "SELECT * FROM challenges WHERE id = ? AND project_id = ?", (challenge_id, project_id)
    )
    if row is None:
        raise YesMergeError(f"answer {challenge_id} is no answer of this project")
    return row


def challenges_of_work_item(connection: sqlite3.Connection, work_item_id: int) -> list[Challenge]:
    """Every answer of the work item's pull request, oldest first."""
    return fetch_all(
        connection,
        Challenge,
        "SELECT * FROM challenges WHERE work_item_id = ? AND kind = 'pr' ORDER BY id",
        (work_item_id,),
    )


def challenges_of_path(  # noqa: PLR0913
    connection: sqlite3.Connection, project_id: int, path: str, pull_requests: Sequence[int]
) -> list[Challenge]:
    """The rows on the file `path`, oldest first: each row whose path is `path`, each answer whose
    cause outside its pull request is `path`, and each answer on one of `pull_requests`."""
    marks = ", ".join("?" * len(pull_requests))
    return fetch_all(
        connection,
        Challenge,
        "SELECT * FROM challenges WHERE project_id = ? AND (path = ? OR outside_path = ? "
        f"OR work_item_id IN (SELECT id FROM work_items WHERE pr_number IN ({marks}))) ORDER BY id",
        (project_id, path, path, *pull_requests),
    )


def challenges_of_outside_paths(connection: sqlite3.Connection, outside_paths: Sequence[str]) -> list[Challenge]:
    """The answers of every project whose cause outside their pull request is one of `outside_paths`, oldest first."""
    marks = ", ".join("?" * len(outside_paths))
    return fetch_all(
        connection,
        Challenge,
        f"SELECT * FROM challenges WHERE outside_path IN ({marks}) ORDER BY id",
        tuple(outside_paths),
    )


def challenge_sessions(connection: sqlite3.Connection) -> dict[str, int]:
    """The work item of each session that a run of the direction check names, answered or failed:
    the run's work item, or else the newest work item of the branch of the run's direction issue in
    the run's project. A session of two runs keeps the item of its newest run. A run without such an
    item names none."""
    rows: list[tuple[str, int]] = connection.execute(_CHALLENGE_SESSIONS, (BACKLOG_BRANCH_PREFIX,)).fetchall()
    return dict(rows)


def challenge_runs_between(connection: sqlite3.Connection, start: datetime, end: datetime) -> list[ChallengeRun]:
    """Every run of the direction check, answered or failed, that ran at some time at or after
    `start` and before `end`, the oldest first."""
    return fetch_all(
        connection,
        ChallengeRun,
        f"SELECT * FROM ({_CHALLENGE_RUNS}) WHERE started_at < ?3 AND ended_at >= ?2 ORDER BY started_at, failed, id",
        (BACKLOG_BRANCH_PREFIX, start, end),
    )


def list_of_keeps(connection: sqlite3.Connection, project_id: int) -> list[ListedChallenge]:
    """The rows of the project's list of keeps, newest first."""
    return fetch_all(
        connection,
        ListedChallenge,
        "SELECT challenges.*, work_items.pr_number FROM challenges "
        "LEFT JOIN work_items ON work_items.id = challenges.work_item_id "
        f"WHERE challenges.project_id = ? AND {_LIST_OF_KEEPS} ORDER BY challenges.ended_at DESC, challenges.id DESC",
        (project_id,),
    )


def keeps_count(connection: sqlite3.Connection, project_id: int, since: datetime) -> int:
    """How many rows of the project's list of keeps ended at `since` or later."""
    (count,) = connection.execute(
        f"SELECT count(*) FROM challenges WHERE project_id = ? AND ended_at >= ? AND {_LIST_OF_KEEPS}",
        (project_id, since),
    ).fetchone()
    return count


#: The rows of the reports that the judges of `yesmerge challenge designs` read: each inventor's row,
#: and the row of each challenger of a file whose direction issue holds an inventor's row.
_DESIGN_REPORT = (
    "(kind = 'inventor' OR (kind = 'file' AND issue IN "
    "(SELECT issue FROM challenges AS inventors WHERE inventors.kind = 'inventor' "
    "AND inventors.project_id = challenges.project_id)))"
)


def design_reports(connection: sqlite3.Connection, project_id: int, until: datetime) -> list[Challenge]:
    """The rows of the project's design reports that ended before `until`, oldest first."""
    return fetch_all(
        connection,
        Challenge,
        f"SELECT * FROM challenges WHERE project_id = ? AND ended_at < ? AND {_DESIGN_REPORT} ORDER BY id",
        (project_id, until),
    )


def judged_report_facts(connection: sqlite3.Connection, project_id: int, until: datetime) -> list[JudgedReportFact]:
    """Each report that a judge of the project read, of a judge that ended before `until`."""
    entry_of_report = "FROM ranked_entry_reports AS e WHERE e.judge_id = r.judge_id AND e.letter = r.letter"
    chosen_entry = f"{entry_of_report} AND e.rank = ranked_choices.rank"
    held = f"EXISTS (SELECT 1 {chosen_entry})"
    holders = (
        "SELECT count(*) FROM ranked_entry_reports AS e WHERE e.judge_id = r.judge_id AND e.rank = ranked_choices.rank"
    )
    return fetch_all(
        connection,
        JudgedReportFact,
        "SELECT r.report_id, r.claims_confirmed, r.claims_wrong, r.claims_not_checkable, "
        f"(SELECT count(*) {entry_of_report}) AS entries, "
        f"(SELECT count(*) {entry_of_report} AND EXISTS (SELECT 1 FROM ranked_entries AS n "
        "WHERE n.judge_id = e.judge_id AND n.rank = e.rank AND n.untested)) AS untested_entries, "
        "ranked_choices.judge_id IS NOT NULL AS chosen, "
        f"ranked_choices.judge_id IS NOT NULL AND EXISTS (SELECT 1 {entry_of_report} AND e.place IS NOT NULL) "
        "AS ordered_chosen, "
        f"{held} AS held_chosen, "
        f"EXISTS (SELECT 1 {chosen_entry} AND e.place = 1) AS first_choice, "
        f"{held} AND ({holders}) = 1 AS alone_held "
        "FROM judged_reports AS r JOIN challenges AS judges ON judges.id = r.judge_id "
        "LEFT JOIN ranked_choices ON ranked_choices.judge_id = r.judge_id "
        "WHERE judges.project_id = ? AND judges.ended_at < ? ORDER BY r.judge_id, r.letter",
        (project_id, until),
    )


def ranked_choices_of_project(connection: sqlite3.Connection, project_id: int, until: datetime) -> list[RankedChoice]:
    """The human's choice of the list of each judge of the project that ended before `until`."""
    return fetch_all(
        connection,
        RankedChoice,
        "SELECT ranked_choices.* FROM ranked_choices JOIN challenges ON challenges.id = ranked_choices.judge_id "
        "WHERE challenges.project_id = ? AND challenges.ended_at < ? ORDER BY ranked_choices.judge_id",
        (project_id, until),
    )


def failed_design_runs(connection: sqlite3.Connection, project_id: int, until: datetime) -> list[FailedChallengeRun]:
    """The project's failed runs of an inventor and of a challenger of a file that ended before `until`."""
    return fetch_all(
        connection,
        FailedChallengeRun,
        "SELECT * FROM failed_challenge_runs WHERE project_id = ? AND ended_at < ? "
        "AND kind IN ('inventor', 'file') ORDER BY id",
        (project_id, until),
    )


def judged_runs(connection: sqlite3.Connection, project_id: int, until: datetime) -> list[JudgedRun]:
    """Each run of a judge of the project that ended before `until`, the newest first."""
    holders = (
        "SELECT json_group_array(r.report_id) FROM ranked_entry_reports AS e JOIN judged_reports AS r "
        "ON r.judge_id = e.judge_id AND r.letter = e.letter "
        "WHERE e.judge_id = judges.id AND e.rank = ranked_choices.rank"
    )
    return fetch_all(
        connection,
        JudgedRun,
        "SELECT judges.project_id, judges.path, judges.issue, judges.ended_at, "
        "EXISTS (SELECT 1 FROM ranked_entries WHERE judge_id = judges.id) AS ranked, "
        "ranked_choices.judge_id IS NOT NULL AS chosen, ranked_choices.rank, ranked_entries.title, "
        f"({holders}) AS holder_ids "
        "FROM challenges AS judges LEFT JOIN ranked_choices ON ranked_choices.judge_id = judges.id "
        "LEFT JOIN ranked_entries ON ranked_entries.judge_id = judges.id AND ranked_entries.rank = ranked_choices.rank "
        "WHERE judges.project_id = ? AND judges.kind = 'judge' AND judges.ended_at < ? "
        "ORDER BY judges.ended_at DESC, judges.id DESC",
        (project_id, until),
    )
