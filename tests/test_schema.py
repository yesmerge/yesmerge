import re
import sqlite3
from typing import get_args

import pytest
from pydantic import BaseModel
from sample_rows import VALID_ROWS, insert

from yesmerge.models import Project, ProjectSettings
from yesmerge.models.answers import HumanAnswer
from yesmerge.models.approvals import Approval, Decision, IssueApproval, IssueSource
from yesmerge.models.challenges import (
    Answer,
    Cause,
    Challenge,
    ChallengeKind,
    EntryKind,
    FailedChallengeRun,
    NewShadowRanking,
    RankedChoice,
)
from yesmerge.models.complexity import CheckpointKind, ComplexityCheckpoint
from yesmerge.models.deliveries import Delivery
from yesmerge.models.escapes import Cause as EscapeCause
from yesmerge.models.escapes import NewEscape, StageLetter
from yesmerge.models.evidence import CheckName, EvidenceCheck
from yesmerge.models.guard import GuardConfirmation
from yesmerge.models.health import LevelClass, SignatureDay, SignatureRow, SignatureState, SourceCursor
from yesmerge.models.launch_notes import LaunchNote, LaunchNoteKind
from yesmerge.models.notice_clocks import NoticeClock
from yesmerge.models.obs_github import GithubObservation
from yesmerge.models.reviews import (
    Artifact,
    FixDisposition,
    GateFailed,
    Independence,
    ReviewFinding,
    ReviewRun,
    RunRole,
    RunStatus,
    Severity,
)
from yesmerge.models.tier_changes import Tier, TierChange
from yesmerge.models.usage import (
    FailedRow,
    FailureKind,
    LaunchBlock,
    LaunchCause,
    Sample,
    SampledVendor,
    UsageAttribution,
    UsageCursor,
)
from yesmerge.models.work import AcquiredBy, Lease, Outcome, WorkItem

#: Every table of the schema, each with the models of its rows.
MODELS: dict[str, tuple[type[BaseModel], ...]] = {
    "projects": (Project, ProjectSettings),
    "work_items": (WorkItem,),
    "leases": (Lease,),
    "approvals": (Approval,),
    "issue_approvals": (IssueApproval,),
    "human_answers": (HumanAnswer,),
    "launch_notes": (LaunchNote,),
    "tier_changes": (TierChange,),
    "evidence_checks": (EvidenceCheck,),
    "complexity_checkpoints": (ComplexityCheckpoint,),
    "review_runs": (ReviewRun,),
    "review_findings": (ReviewFinding,),
    "deliveries": (Delivery,),
    "notice_clocks": (NoticeClock,),
    "obs_github": (GithubObservation,),
    "usage_samples": (Sample, FailedRow),
    "usage_attributions": (UsageAttribution,),
    "usage_cursors": (UsageCursor,),
    "launch_blocks": (LaunchBlock,),
    "guard_confirmations": (GuardConfirmation,),
    "challenges": (Challenge,),
    "failed_challenge_runs": (FailedChallengeRun,),
    "judged_reports": (),
    "ranked_entries": (),
    "ranked_entry_reports": (),
    "ranked_choices": (RankedChoice,),
    "shadow_rankings": (NewShadowRanking,),
    "escapes": (NewEscape,),
    "health_signatures": (SignatureRow,),
    "health_cursors": (SourceCursor,),
    "health_signature_days": (SignatureDay,),
}

#: The columns of a table that no model of its rows holds: the store writes them, or reads them as plain values.
COLUMNS_WITHOUT_MODEL: dict[str, set[str]] = {
    "usage_samples": {"id", "vendor", "failed"},
    "judged_reports": {
        "judge_id",
        "letter",
        "report_id",
        "claims_confirmed",
        "claims_wrong",
        "claims_not_checkable",
    },
    "ranked_entries": {"judge_id", "rank", "title", "kind", "untested"},
    "ranked_entry_reports": {"judge_id", "rank", "letter", "place"},
    "shadow_rankings": {"id", "recorded_at"},
}
#: The fields of a model of a table's rows that the table does not store.
FIELDS_WITHOUT_COLUMN: dict[str, set[str]] = {"usage_samples": {"fields", "status"}}

#: Each table's foreign keys, as (column, parent table).
FOREIGN_KEYS: dict[str, set[tuple[str, str]]] = {
    "projects": set(),
    "work_items": {("project_id", "projects")},
    "leases": {("work_item_id", "work_items")},
    "approvals": {("work_item_id", "work_items")},
    "issue_approvals": {("project_id", "projects")},
    "human_answers": {("project_id", "projects")},
    "launch_notes": {("project_id", "projects")},
    "tier_changes": {("work_item_id", "work_items")},
    "evidence_checks": {("work_item_id", "work_items")},
    "complexity_checkpoints": {("work_item_id", "work_items")},
    "review_runs": {("work_item_id", "work_items")},
    "review_findings": {("run_id", "review_runs")},
    "deliveries": {("work_item_id", "work_items")},
    "notice_clocks": {("project_id", "projects")},
    "obs_github": {("project_id", "projects")},
    "usage_samples": set(),
    "usage_attributions": set(),
    "usage_cursors": set(),
    "launch_blocks": {("project_id", "projects")},
    "guard_confirmations": {("project_id", "projects")},
    "challenges": {("project_id", "projects"), ("work_item_id", "work_items")},
    "failed_challenge_runs": {("project_id", "projects"), ("work_item_id", "work_items")},
    "judged_reports": {("judge_id", "challenges"), ("report_id", "challenges")},
    "ranked_entries": {("judge_id", "challenges")},
    "ranked_entry_reports": {
        ("judge_id", "ranked_entries"),
        ("rank", "ranked_entries"),
        ("judge_id", "judged_reports"),
        ("letter", "judged_reports"),
    },
    "ranked_choices": {("judge_id", "challenges"), ("judge_id", "ranked_entries"), ("rank", "ranked_entries")},
    "shadow_rankings": {("judge_id", "challenges")},
    "escapes": {("work_item_id", "work_items")},
    "health_signatures": {("project_id", "projects")},
    "health_cursors": {("project_id", "projects")},
    "health_signature_days": {("signature_id", "health_signatures")},
}

#: Each column that holds one of a closed set of values, as (table, column, the model's literal type).
CLOSED_VALUE_SETS: list[tuple[str, str, object]] = [
    ("work_items", "outcome", Outcome),
    ("leases", "acquired_by", AcquiredBy),
    ("approvals", "decision", Decision),
    ("issue_approvals", "decision", Decision),
    ("issue_approvals", "source", IssueSource),
    ("launch_notes", "kind", LaunchNoteKind),
    ("tier_changes", "tier", Tier),
    ("evidence_checks", "check", CheckName),
    ("complexity_checkpoints", "kind", CheckpointKind),
    ("review_runs", "role", RunRole),
    ("review_runs", "status", RunStatus),
    ("review_runs", "independence", Independence),
    ("review_findings", "artifact", Artifact),
    ("review_findings", "severity_claimed", Severity),
    ("review_findings", "gate_failed", GateFailed),
    ("review_findings", "fix_disposition", FixDisposition),
    ("usage_samples", "vendor", SampledVendor),
    ("usage_samples", "kind", FailureKind),
    ("launch_blocks", "cause", LaunchCause),
    ("challenges", "kind", ChallengeKind),
    ("challenges", "answer", Answer),
    ("challenges", "cause", Cause),
    ("failed_challenge_runs", "kind", ChallengeKind),
    ("ranked_entries", "kind", EntryKind),
    ("shadow_rankings", "first_kind", EntryKind),
    ("escapes", "stage", StageLetter),
    ("escapes", "cause", EscapeCause),
    ("health_signatures", "state", SignatureState),
    ("health_signatures", "level_class", LevelClass),
]

#: One row per CHECK: the valid row of the table with the named columns changed so that one
#: CHECK refuses it.
REFUSED_BY_A_CHECK: list[tuple[str, dict[str, object]]] = [
    ("work_items", {"outcome": "merged"}),
    ("work_items", {"outcome": None}),
    ("work_items", {"closed_at": None, "usage": None}),
    ("work_items", {"closed_at": None, "outcome": None}),
    ("work_items", {"usage": "{"}),
    ("review_runs", {"usage": "{"}),
    ("usage_attributions", {"answered": "["}),
    ("usage_attributions", {"called": "{"}),
    ("work_items", {"pr_number": 0}),
    ("leases", {"acquired_by": "robot"}),
    ("leases", {"end_reason": "finished"}),
    ("leases", {"end_reason": "wedged: "}),
    ("leases", {"end_reason": None}),
    ("leases", {"session_id": None}),
    ("approvals", {"decision": "maybe"}),
    ("issue_approvals", {"issue_number": 0}),
    ("issue_approvals", {"decision": "hold"}),
    ("issue_approvals", {"source": "browser"}),
    ("issue_approvals", {"words": ""}),
    ("human_answers", {"number": 0}),
    ("human_answers", {"words": ""}),
    ("human_answers", {"said_in_session": ""}),
    ("human_answers", {"body": ""}),
    ("approvals", {"words": "y" * 201}),
    ("approvals", {"words": ""}),
    ("approvals", {"said_in_session": ""}),
    ("approvals", {"decision": "hold"}),
    ("launch_notes", {"kind": "paused"}),
    ("tier_changes", {"tier": "E"}),
    ("evidence_checks", {"check": "lint"}),
    ("evidence_checks", {"passed": 2}),
    ("evidence_checks", {"changed_line_coverage": 100.5}),
    ("evidence_checks", {"exercised": "the page"}),
    ("evidence_checks", {"check": "precommit", "changed_line_coverage": None}),
    ("evidence_checks", {"check": "precommit", "test_command": None}),
    ("evidence_checks", {"check": "stage_d", "test_command": None, "changed_line_coverage": None}),
    ("complexity_checkpoints", {"kind": "final"}),
    ("complexity_checkpoints", {"per_file": "not json"}),
    ("review_runs", {"review_number": 0}),
    ("review_runs", {"role": "extra"}),
    ("review_runs", {"status": "late"}),
    ("review_runs", {"independence": "partial"}),
    ("review_runs", {"duration_s": -1.0}),
    ("review_runs", {"page": 2}),
    ("review_findings", {"artifact": "page"}),
    ("review_findings", {"severity_claimed": "major"}),
    ("review_findings", {"line": 0}),
    ("review_findings", {"gate_failed": "4"}),
    ("review_findings", {"score": 0}),
    ("review_findings", {"score": 11}),
    ("review_findings", {"fix_disposition": "ignored"}),
    ("deliveries", {"stage": 5}),
    ("deliveries", {"verification": "{"}),
    ("deliveries", {"migration_files": "["}),
    ("obs_github", {"payload": "not json"}),
    ("usage_samples", {"failed": 2}),
    ("usage_samples", {"kind": "timeout"}),
    ("usage_samples", {"kind": "network"}),
    ("usage_samples", {"failed": 1}),
    ("usage_samples", {"failed": 1, "kind": "network"}),
    ("usage_samples", {"window_started_at": None}),
    ("usage_samples", {"vendor": "openai"}),
    ("usage_samples", {"vendor": "codex"}),
    ("usage_samples", {"vendor": "gemini", "fable_percent": None}),
    ("usage_samples", {"model_group": "Gemini Models"}),
    ("launch_blocks", {"cause": "budget"}),
    ("launch_blocks", {"branch": "feature"}),
    ("launch_blocks", {"project_id": 1, "branch": "feature"}),
    ("launch_blocks", {"cause": "fable"}),
    ("guard_confirmations", {"reason": None}),
    ("guard_confirmations", {"reason": None, "confirmed_at": None}),
    ("challenges", {"kind": "panel"}),
    ("challenges", {"answer": "maybe"}),
    ("challenges", {"cause": "luck"}),
    ("challenges", {"work_item_id": None}),
    ("challenges", {"signal": None}),
    ("challenges", {"answer": None}),
    ("challenges", {"kind": "judge"}),
    ("challenges", {"usage": "{"}),
    ("failed_challenge_runs", {"kind": "panel"}),
    ("failed_challenge_runs", {"usage": "{"}),
    ("failed_challenge_runs", {"kind": "pr", "work_item_id": None}),
    ("failed_challenge_runs", {"kind": "pr", "signal": None}),
    ("judged_reports", {"letter": "AB"}),
    ("judged_reports", {"claims_confirmed": -1}),
    ("judged_reports", {"claims_wrong": -1}),
    ("judged_reports", {"claims_not_checkable": -1}),
    ("ranked_entries", {"rank": 0}),
    ("ranked_entries", {"title": ""}),
    ("ranked_entries", {"kind": "effect"}),
    ("ranked_entries", {"untested": 2}),
    ("ranked_entry_reports", {"place": 0}),
    ("ranked_choices", {"rank": 0}),
    ("shadow_rankings", {"first_title": ""}),
    ("shadow_rankings", {"first_kind": "effect"}),
    ("shadow_rankings", {"usage": "{"}),
    ("escapes", {"introduced_pr": 0}),
    ("escapes", {"stage": "H"}),
    ("escapes", {"cause": "luck"}),
    ("escapes", {"introduced_pr": None}),
    ("escapes", {"stage": None, "cause": None, "cause_note": None}),
    ("escapes", {"cause_note": None}),
    ("escapes", {"cause": "no-test"}),
    ("health_signatures", {"count": 0}),
    ("health_signatures", {"reported_count": 4}),
    ("health_signatures", {"state": "closed"}),
    ("health_signatures", {"issue_number": 0}),
    ("health_signatures", {"issue_number": None}),
    ("health_signatures", {"urgent": 2}),
    ("health_signatures", {"samples": "["}),
    ("health_signatures", {"level_class": "count"}),
    ("health_signatures", {"closed_at": "2026-09-24T12:00:00.000000+00:00"}),
    ("health_signatures", {"state": "counting", "issue_number": None}),
    ("health_signatures", {"ignored_at": "2026-09-24T12:00:00.000000+00:00"}),
    ("health_signature_days", {"count": 0}),
]

#: Whether a second copy of the valid row breaks a unique rule. A lease and a delivery have no key
#: but their id; the sample lease has ended, so no partial index holds it.
SECOND_COPY_REFUSED: dict[str, bool] = {
    "work_items": True,
    "leases": False,
    "approvals": True,
    "issue_approvals": False,
    "human_answers": True,
    "launch_notes": True,
    "tier_changes": True,
    "evidence_checks": True,
    "complexity_checkpoints": True,
    "review_runs": True,
    "review_findings": True,
    "deliveries": False,
    "notice_clocks": True,
    "obs_github": True,
    "usage_samples": True,
    "usage_attributions": True,
    "usage_cursors": True,
    "launch_blocks": False,
    "guard_confirmations": False,
    "challenges": True,
    "failed_challenge_runs": False,
    "judged_reports": True,
    "ranked_entries": True,
    "ranked_entry_reports": True,
    "ranked_choices": True,
    "shadow_rankings": True,
    "escapes": True,
    "health_signatures": True,
    "health_cursors": True,
    "health_signature_days": True,
}


def _table_sql(connection: sqlite3.Connection, table: str) -> str:
    (sql,) = connection.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)).fetchone()
    return sql


def test_the_file_holds_the_thirty_one_tables(connection: sqlite3.Connection) -> None:
    tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables == set(MODELS)


@pytest.mark.parametrize("table", sorted(MODELS))
def test_every_table_is_strict_and_its_models_name_its_columns(connection: sqlite3.Connection, table: str) -> None:
    columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    fields = {field for model in MODELS[table] for field in model.model_fields} - FIELDS_WITHOUT_COLUMN.get(
        table, set()
    )
    assert fields | COLUMNS_WITHOUT_MODEL.get(table, set()) == columns
    assert _table_sql(connection, table).rstrip().endswith("STRICT")


@pytest.mark.parametrize("table", sorted(FOREIGN_KEYS))
def test_every_foreign_key_points_at_its_parent(connection: sqlite3.Connection, table: str) -> None:
    keys = {(row[3], row[2]) for row in connection.execute(f"PRAGMA foreign_key_list({table})")}
    assert keys == FOREIGN_KEYS[table]


@pytest.mark.parametrize(("table", "column", "values"), CLOSED_VALUE_SETS)
def test_each_closed_value_set_matches_its_model(  # noqa: PLR0913
    connection: sqlite3.Connection, table: str, column: str, values: object
) -> None:
    check = re.search(rf'CHECK \("?{column}"? IN \(([^)]*)\)\)', _table_sql(connection, table))
    assert check is not None
    assert {value.strip().strip("'") for value in check[1].split(",")} == set(get_args(values))


@pytest.mark.parametrize("table", sorted(VALID_ROWS))
def test_the_valid_row_of_each_table_is_accepted(connection: sqlite3.Connection, table: str) -> None:
    count = f"SELECT count(*) FROM {table}"
    (before,) = connection.execute(count).fetchone()
    insert(connection, table, VALID_ROWS[table])
    assert connection.execute(count).fetchone() == (before + 1,)


@pytest.mark.parametrize(("table", "changes"), REFUSED_BY_A_CHECK)
def test_each_check_refuses_its_row(connection: sqlite3.Connection, table: str, changes: dict[str, object]) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK constraint failed"):
        insert(connection, table, VALID_ROWS[table] | changes)


@pytest.mark.parametrize(("table", "refused"), sorted(SECOND_COPY_REFUSED.items()))
def test_a_second_copy_of_a_row_meets_the_unique_rules(
    connection: sqlite3.Connection, table: str, refused: bool
) -> None:
    insert(connection, table, VALID_ROWS[table])
    if refused:
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            insert(connection, table, VALID_ROWS[table])
    else:
        insert(connection, table, VALID_ROWS[table])


def test_a_row_of_a_missing_parent_is_refused(connection: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        insert(connection, "leases", VALID_ROWS["leases"] | {"work_item_id": 99})


@pytest.mark.parametrize(
    "changes", [{"letter": "B"}, {"rank": 2}], ids=["report-the-judge-never-read", "missing-entry"]
)
def test_an_entry_links_only_to_a_report_that_its_judge_read(
    connection: sqlite3.Connection, changes: dict[str, object]
) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
        insert(connection, "ranked_entry_reports", VALID_ROWS["ranked_entry_reports"] | changes)


@pytest.mark.parametrize(("rank", "refused"), [(None, False), (2, True)], ids=["no-entry", "a-rank-the-list-lacks"])
def test_a_choice_names_an_entry_of_its_judge_s_list_or_no_entry(
    connection: sqlite3.Connection, rank: int | None, refused: bool
) -> None:
    row = VALID_ROWS["ranked_choices"] | {"rank": rank}
    if refused:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY constraint failed"):
            insert(connection, "ranked_choices", row)
    else:
        insert(connection, "ranked_choices", row)


def test_a_hold_may_carry_empty_words_and_an_empty_session(connection: sqlite3.Connection) -> None:
    hold = {"decision": "hold", "words": "", "said_in_session": "", "head_sha": None}
    insert(connection, "approvals", VALID_ROWS["approvals"] | hold)
    assert connection.execute("SELECT decision, words FROM approvals").fetchall() == [("hold", "")]


def test_a_run_of_any_vendor_and_a_run_of_a_second_scope_at_one_key_are_kept(connection: sqlite3.Connection) -> None:
    insert(connection, "review_runs", VALID_ROWS["review_runs"])
    insert(connection, "review_runs", VALID_ROWS["review_runs"] | {"vendor": "gemini"})
    insert(connection, "review_runs", VALID_ROWS["review_runs"] | {"scope": "code"})
    assert connection.execute(
        "SELECT vendor, scope FROM review_runs WHERE head_sha = 'abc' ORDER BY id"
    ).fetchall() == [
        ("claude", "all"),
        ("gemini", "all"),
        ("claude", "code"),
    ]
