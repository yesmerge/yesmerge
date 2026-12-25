"""The checks of the gate's table, one function per check. Each takes its facts as arguments, so a
caller can pass live or cached copies. A PR may merge only when every check passes."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from textwrap import shorten

from yesmerge.domain.after_the_merge import has_destructive_command
from yesmerge.domain.approvals import items_text
from yesmerge.domain.backlog import closes_at_the_merge
from yesmerge.domain.complexity import Ladder
from yesmerge.domain.deliveries import blocking_delivery, owes_migration
from yesmerge.domain.direction import (
    DIRECTION_CHECK_SIGNALS,
    HUMAN_ANSWERS,
    PROTECTED_CHANGE,
    SignalEvent,
    answer_words,
    challenge_command,
    lets_merge,
    protected_change_events,
    run_name,
)
from yesmerge.domain.evidence import evidence_verdict
from yesmerge.domain.human_list import EffectiveItem, EffectiveList, built_in_item
from yesmerge.domain.intake import first_line, intake_problem
from yesmerge.domain.kinds import backlog_issue
from yesmerge.domain.plans import PlanRefusedError, added_plans
from yesmerge.domain.protected_paths import (
    ProtectedChanges,
    ProtectedPathFacts,
    own_item_paths,
    protected_changes,
    touched_protected_paths,
)
from yesmerge.domain.tiers import (
    BINARY_ITEM,
    attention,
    documentation_only_detail,
    is_documentation_only,
    tier_label,
)
from yesmerge.models import YesMergeError
from yesmerge.models.approvals import ApprovalRecord, ApprovalResolution
from yesmerge.models.challenges import Challenge
from yesmerge.models.complexity import ComplexityCheckpoint
from yesmerge.models.deliveries import DeliveryFacts, blocking_text
from yesmerge.models.evidence import EvidenceCheck
from yesmerge.models.gate import CheckOutcome, GateResult
from yesmerge.models.github import (
    GREEN_CONCLUSION,
    REMOVED_STATUS,
    ChangedFile,
    CheckRun,
    PullRequest,
    ReviewThread,
)
from yesmerge.models.tier_changes import Tier, TierState
from yesmerge.project import ChecksSection

#: The mark of a review thread that must be resolved before the merge, anywhere in its first comment.
MUST_FIX = "must-fix"
#: How much of the intake line the table repeats.
INTAKE_LINE_WIDTH = 100
#: How much of a failed check's detail the note of a refused delivery keeps.
REFUSAL_DETAIL_WIDTH = 160
#: git's line for a binary file it cannot diff. The destination is `/dev/null` for a deletion, which
#: carries nothing, and a path for an added or modified binary. A pure rename prints no such line.
_BINARY_MARKER = re.compile(
    r'^Binary files (?:"?a/.+?"?|/dev/null) and (?:"?b/(?P<destination>.+?)"?|/dev/null) differ$'
)


@dataclass(frozen=True)
class CheckpointFacts:
    """What `checkpoint` reads of a PR at the checked tier auto: its changed files, its diff, the
    complexity checkpoints of its work item in the order they were recorded, the project's
    `[project] test_paths`, its head, the read of its merge base with the default branch, which runs
    only when a checkpoint at the head needs it, whether the item of a binary file is at `human`, and
    whether the project's `yesmerge.toml` has a `[complexity]` table."""

    files: Sequence[ChangedFile]
    diff: str
    checkpoints: Sequence[ComplexityCheckpoint]
    test_paths: Sequence[str]
    head: str
    merge_base: Callable[[], str]
    binary_files_at_human: bool
    measures_complexity: bool


@dataclass(frozen=True)
class ApprovalFacts:
    """What `approval` reads of a PR: the read of its resolution, which walks the issues above the PR,
    its head, the migration files it carries, the read of the paths changed between a commit and the
    head, the read of the PR's items of the tier-human list, as `approval_items` gives them, the
    read of the challenger's answers on it, and `[tiers] approve_every_pr` of its project."""

    pr: int
    resolution: Callable[[], ApprovalResolution]
    head: str
    carried_migrations: Sequence[str]
    paths_changed_since: Callable[[str], Sequence[str]]
    items: Callable[[], frozenset[int] | None]
    answers: Callable[[], Sequence[Challenge]]
    approve_every_pr: bool


#: The number of the item of the tier-human list that holds a PR with a binary file.
_BINARY_ITEM_NUMBER = built_in_item("binary_files").number


@dataclass(frozen=True)
class ItemFacts:
    """What gives a PR's items of the tier-human list: the project's effective list, the item that
    holds the PR at tier human, as `tier_reason` quotes it, the migration files the PR carries, its
    body, whether it changes a protected path, and whether it adds or modifies a binary file."""

    human_list: EffectiveList
    quoted_item: EffectiveItem | None
    carried_migrations: Sequence[str]
    body: str
    changes_a_protected_path: bool
    carries_a_binary_file: bool


def approval_items(facts: ItemFacts) -> frozenset[int] | None:
    """The built-in items at `human` that a PR falls on: the quoted item, 5 for any migration file, 6
    for a destructive command of the section "After the merge", 8 for any protected path and 11 for any
    binary file. An own item adds no number, because a yes on an issue that covers an item covers every
    own item. None when no item holds the PR at tier human, or when the quoted item is one that only
    the PR's own yes settles."""
    quoted = facts.quoted_item
    if quoted is None or quoted.issue_coverage == "never":
        return None
    found = {
        "migrations": bool(facts.carried_migrations),
        "destructive_operations": has_destructive_command(facts.body),
        "process_documents": facts.changes_a_protected_path,
        "binary_files": facts.carries_a_binary_file,
    }
    hits = {built_in_item(key).number for key, holds in found.items() if holds and facts.human_list.at_human(key)}
    return frozenset(hits if quoted.own else hits | {quoted.number})


def tier_history(state: TierState) -> CheckOutcome:
    """The tier of the PR's work item, with the path of its tiers and the cause of a promotion."""
    detail = f"first {tier_label(state.intake)}, effective {tier_label(state.tier)}"
    if len(state.path) > 1:
        detail += f", path {' → '.join(map(tier_label, state.path))}"
        if attention(state.path[-1]) < attention(state.path[-2]):
            detail += f", promoted: {state.cause}"
    return CheckOutcome(passed=True, detail=detail)


def intake_line(body: str, intake: Tier, human_list: EffectiveList) -> CheckOutcome:
    """The first non-blank line of the PR body names the intake tier. At tier human it quotes or
    numbers an item of the effective list `human_list`."""
    line = first_line(body)
    problem = intake_problem(line, intake, human_list)
    if problem is not None:
        return CheckOutcome(passed=False, detail=problem)
    return CheckOutcome(passed=True, detail=shorten(line, INTAKE_LINE_WIDTH, placeholder="…"))


def issue_stays_open(repo: str, branch: str, read_merge_text: Callable[[], str]) -> CheckOutcome:
    """A PR of a `backlog/<n>` branch fails when its title, its body or a commit message closes issue n of `repo` at
    the merge, because issue n stays open until the delivery of the PR ends. Only a PR of such a branch
    reads the text."""
    number = backlog_issue(branch)
    if number is None:
        return CheckOutcome(passed=True, detail="not a branch of a backlog issue")
    if closes_at_the_merge(read_merge_text(), repo, number):
        return CheckOutcome(passed=False, detail=_closing_word_detail(number))
    return CheckOutcome(passed=True, detail=f"the merge leaves #{number} open")


def _closing_word_detail(number: int) -> str:
    return (
        f"the title, the body or a commit message of the PR closes #{number} at the merge, by a word such as `Closes`; write "
        f"`Issue: #{number}` in its place, because YesMerge closes the issue once its work ends"
    )


def refused_checks(result: GateResult) -> str:
    """Each failed check of the gate as `name: detail`, with the detail cut to `REFUSAL_DETAIL_WIDTH`."""
    return " | ".join(
        f"{check.name}: {shorten(check.detail, REFUSAL_DETAIL_WIDTH, placeholder='…')}"
        for check in result.checks
        if not check.passed
    )


#: The detail of the check `checkpoint` for a PR that changes no Python file, the only files that
#: ruff and complexipy measure.
NO_PYTHON_DETAIL = "changes no Python file, so no complexity budget measured the PR"
#: The detail of the check `checkpoint` in a project whose `yesmerge.toml` has no `[complexity]`
#: table, which `yesmerge complexity checkpoint` needs to measure a PR.
NO_COMPLEXITY_DETAIL = "the project's yesmerge.toml has no [complexity], so no complexity budget measured the PR"


def checkpoint(tier: Tier, checked_tier: Tier, read_facts: Callable[[], CheckpointFacts]) -> CheckOutcome:
    """At the checked tier auto, a PR that changes a Python file needs a complexity checkpoint at its
    head, measured from its merge base with the default branch. A project without `[complexity]`
    needs no checkpoint. A binary file that the PR adds or modifies fails only at the PR's own tier
    `tier` auto, while the item of a binary file is at `human`. Every other checked tier passes
    without reading a fact."""
    if checked_tier != "auto":
        return CheckOutcome(passed=True, detail=f"tier {checked_tier} needs no complexity checkpoint")
    facts = read_facts()
    if tier == "auto" and facts.binary_files_at_human and (binaries := binary_paths(facts.diff)):
        return CheckOutcome(
            passed=False,
            detail=f"a binary file at tier auto, which has no line count: {', '.join(binaries)}; run: yesmerge "
            f"tier demote <pr> --trigger list-item --reason 'list item {_BINARY_ITEM_NUMBER}: \"{BINARY_ITEM}\"'",
        )
    if not any(file.path.endswith(".py") for file in facts.files):
        return CheckOutcome(passed=True, detail=NO_PYTHON_DETAIL)
    if not facts.measures_complexity:
        return CheckOutcome(passed=True, detail=NO_COMPLEXITY_DETAIL)
    return _measured_head(facts)


def binary_paths(diff: str) -> list[str]:
    """The binary files that the diff adds or modifies, never the ones it only deletes."""
    return [
        match["destination"]
        for line in diff.splitlines()
        if (match := _BINARY_MARKER.match(line)) and match["destination"] is not None
    ]


def protected_paths(tier: Tier, facts: ProtectedPathFacts) -> CheckOutcome:
    """A tier-auto PR fails when it changes a path under one of the prefixes, unless the change is
    small, or when it adds, removes or renames the project's `yesmerge.toml` or changes one of its
    `PROTECTING_KEYS`. A rename changes its old path too. A file named `README.md` or `__init__.py`
    is no protected path under the prefixes, in any folder and at any size of change. A tier-auto PR
    also fails on each path that `own_item_paths` gives."""
    touched = touched_protected_paths(facts)
    own = own_item_paths(facts)
    if not (touched or own):
        return CheckOutcome(passed=True, detail="changes no protected path")
    if tier != "auto":
        names = sorted([*(path for _, paths in touched for path in paths), *own])
        return CheckOutcome(passed=True, detail=f"protected paths at tier {tier}: {', '.join(names)}")
    return _tier_auto_outcome(protected_changes(facts))


def answered_protected_paths(  # noqa: PLR0913
    tier: Tier, pr: int, facts: ProtectedPathFacts, answers: Sequence[Challenge]
) -> CheckOutcome:
    """The check `protected_paths`: a tier-auto PR whose every protected change a small change may
    cover passes only with the small-change check's `small` at the signal `protected-change`, at any
    size of change. The `small` makes small the changes over the limits. The `small` must answer the texts that the gate measures now. Without that answer the
    outcome names the command that starts the small-change check. No answer makes small a change that no small change
    covers. Every other tier reads `protected_paths`."""
    if tier != "auto" or not touched_protected_paths(facts):
        return protected_paths(tier, facts)
    changes = protected_changes(facts)
    outcome = _tier_auto_outcome(changes)
    events = protected_change_events(tier, changes.measure)
    if not events:
        return outcome
    measured = events[0].line
    if lets_merge(events[0], answers):
        return CheckOutcome(passed=True, detail=f"{measured}; passed by the small-change check's small")
    return CheckOutcome(passed=False, detail=f"{measured}; run `{challenge_command(pr, PROTECTED_CHANGE, None)}`")


def _tier_auto_outcome(changes: ProtectedChanges) -> CheckOutcome:
    if changes.large:
        return CheckOutcome(passed=False, detail=changes.large_detail)
    return CheckOutcome(
        passed=True, detail=f"small changes to protected paths at tier auto: {', '.join(changes.small)}"
    )


def review_clean(threads: Sequence[ReviewThread]) -> CheckOutcome:
    """Every tier fails while a review thread whose first comment says `MUST_FIX` is unresolved."""
    open_must_fix = [thread for thread in threads if not thread.resolved and MUST_FIX in thread.first_comment.lower()]
    if open_must_fix:
        return CheckOutcome(passed=False, detail=f"{len(open_must_fix)} unresolved must-fix thread(s)")
    return CheckOutcome(passed=True, detail="no unresolved must-fix thread")


def escalations_answered(  # noqa: PLR0913
    tier: Tier, pr: int, read_events: Callable[[], Sequence[SignalEvent]], answers: Sequence[Challenge]
) -> CheckOutcome:
    """A tier-auto PR fails while an event of the signal `escalation` holds no answer that lets it
    merge. Tier human waits for the human anyway, and the check reads no event."""
    if tier != "auto":
        return CheckOutcome(passed=True, detail=f"tier {tier} waits for the human")
    events = read_events()
    if not events:
        return CheckOutcome(passed=True, detail="no escalated finding")
    unanswered = [event for event in events if not lets_merge(event, answers)]
    if not unanswered:
        return CheckOutcome(passed=True, detail=f"{len(events)} escalated finding(s), each answered by a keep")
    first = unanswered[0]
    return CheckOutcome(
        passed=False,
        detail=f"{len(unanswered)} escalated finding(s) without a keep answer, first {first.line}; "
        f"run `{challenge_command(pr, 'escalation', first.finding_id)}`",
    )


def direction(  # noqa: PLR0913
    tier: Tier, pr: int, read_events: Callable[[], Sequence[SignalEvent]], answers: Sequence[Challenge]
) -> CheckOutcome:
    """A tier-auto PR fails while an event of a signal of `DIRECTION_CHECK_SIGNALS` holds no answer
    that lets it merge. At tier human the check reads no event, and the check `approval` decides."""
    if tier != "auto":
        return CheckOutcome(
            passed=True, detail=f"tier {tier} waits for the human's yes, which the check approval reads"
        )
    events = read_events()
    unanswered = [event for event in events if not lets_merge(event, answers)]
    if not unanswered:
        signals = ", ".join(DIRECTION_CHECK_SIGNALS)
        return CheckOutcome(
            passed=True,
            detail=f"{len(events)} event(s) of the signals {signals}, each answered by an answer that lets it merge",
        )
    first = unanswered[0]
    return CheckOutcome(
        passed=False,
        detail=f"{len(unanswered)} event(s) without an answer that lets it merge, first signal {first.signal}: {first.line}; "
        f"run `{challenge_command(pr, first.signal, first.finding_id)}`",
    )


def approval(tier: Tier, facts: ApprovalFacts) -> CheckOutcome:
    """A hold of the PR or of an issue above it fails at every tier. Tier auto needs no yes, unless
    `approve_every_pr` is true. Then every tier needs the PR's own yes. The PR's own standing yes
    passes at any later head, unless a `change` answer of the challenger came after the human said the
    yes, or a migration file that the PR carries changed since the head it approved. An issue's yes
    passes when it covers every item of the PR, and fails while `approve_every_pr` is true."""
    resolution = facts.resolution()
    if resolution.kind == "hold":
        return CheckOutcome(passed=False, detail=_held_detail(resolution), reason="held")
    if tier == "auto" and not facts.approve_every_pr:
        return CheckOutcome(passed=True, detail="tier auto needs no yes", reason="ok")
    if resolution.kind == "own yes" and isinstance(resolution.row, ApprovalRecord):
        return _own_yes(resolution.row, facts)
    if resolution.kind == "issue yes" and facts.approve_every_pr:
        detail = f"a yes on an issue covers no PR while `approve_every_pr` is true; {_ask(facts.pr)}"
        return CheckOutcome(passed=False, detail=detail, reason="want-of-yes")
    if resolution.kind == "issue yes":
        return _issue_yes(resolution, facts)
    held = "tier auto, and `approve_every_pr` holds the PR for the human's yes; " if tier == "auto" else ""
    detail = (
        f"{held}no yes recorded for #{facts.pr}; once the human says yes, record the words with "
        f"`yesmerge approve {facts.pr} --quote '<their message>'`"
    )
    return CheckOutcome(passed=False, detail=detail, reason="want-of-yes")


def _said(resolution: ApprovalResolution) -> str:
    """The local time of the words of the row that decides, which every kind but `none` carries."""
    return "" if resolution.row is None else _local(resolution.row.said_at)


def _held_detail(resolution: ApprovalResolution) -> str:
    if resolution.issue is None:
        return f"held since {_said(resolution)}; the hold stands until the human approves again"
    return (
        f"issue {resolution.issue} is held since {_said(resolution)}; the hold stands until the human approves "
        f"{resolution.issue} again"
    )


def _own_yes(yes: ApprovalRecord, facts: ApprovalFacts) -> CheckOutcome:
    """The PR's own yes passes at its head and at any later head, unless a `change` answer of the
    challenger came after the human said the yes, or a carried migration file changed since the head
    it approved."""
    if yes.head_sha is None:
        return CheckOutcome(passed=False, detail=f"the yes of #{facts.pr} names no head", reason="want-of-yes")
    approved = f"approved at {_local(yes.said_at)}, head then {yes.head_sha[:8]}"
    if later_changes := _change_answers_after_the_yes(yes.said_at, facts):
        detail = f"{approved}; after the yes came {', '.join(later_changes)}; {_ask(facts.pr)}"
        return CheckOutcome(passed=False, detail=detail, reason="want-of-yes")
    if yes.head_sha == facts.head:
        return CheckOutcome(passed=True, detail=approved, reason="ok")
    carried = set(facts.carried_migrations)
    if carried and (changed := [path for path in facts.paths_changed_since(yes.head_sha) if path in carried]):
        detail = f"migration files changed since the yes at {yes.head_sha[:8]}: {', '.join(changed)}"
        return CheckOutcome(passed=False, detail=detail, reason="want-of-yes")
    detail = f"{approved}, head now {facts.head[:8]}; the yes is of the PR"
    return CheckOutcome(passed=True, detail=detail, reason="ok")


def _change_answers_after_the_yes(said_at: datetime, facts: ApprovalFacts) -> list[str]:
    """Each `change` answer of the challenger or of the small-change check recorded after the human
    said the yes, oldest first, such as "the small-change check's not small at <the time>"."""
    return [
        f"{_run_and_answer(answer)} at {_local(answer.ended_at)}, answer {answer.id}"
        for answer in sorted(facts.answers(), key=lambda answer: answer.ended_at)
        if answer.answer in HUMAN_ANSWERS and answer.ended_at > said_at
    ]


def _run_and_answer(answer: Challenge) -> str:
    """The name of the run and the words of the stored answer of a pull request, such as "the challenger's change"."""
    if answer.answer is None:
        raise YesMergeError(f"answer {answer.id} of a pull request holds no answer")
    return f"{run_name(answer.signal)}'s {answer_words(answer.signal, answer.answer)}"


def _ask(pr: int) -> str:
    return f"ask the human for a yes on #{pr} and record it with `yesmerge approve {pr} --quote '<their message>'`"


def _issue_yes(resolution: ApprovalResolution, facts: ApprovalFacts) -> CheckOutcome:
    """An issue's yes passes when it covers every item of the PR. A PR whose item only its own yes
    settles fails."""
    ask = _ask(facts.pr)
    items = facts.items()
    if items is None:
        detail = (
            f"the yes on issue {resolution.issue} covers no PR whose tier line names no item or an item that a yes on "
            f"an issue never covers; {ask}"
        )
        return CheckOutcome(passed=False, detail=detail, reason="want-of-yes")
    if left_out := sorted(items - set(resolution.items)):
        detail = f"the yes on issue {resolution.issue} leaves out {items_text(left_out)}; {ask}"
        return CheckOutcome(passed=False, detail=detail, reason="want-of-yes")
    # An own item adds no number to `items`, so an empty set means the PR's only item is an own item.
    covered = items_text(sorted(items)) if items else "the PR's own item"
    detail = f"yes on issue {resolution.issue} at {_said(resolution)} covers {covered}"
    return CheckOutcome(passed=True, detail=detail, reason="ok")


def evidence(
    files: Sequence[ChangedFile], checks: Sequence[EvidenceCheck], section: ChecksSection | None
) -> CheckOutcome:
    """A documentation-only PR needs no records. Every other PR passes on the verdict of the check
    results at its head."""
    if is_documentation_only(files, section):
        return CheckOutcome(passed=True, detail=documentation_only_detail(files))
    verdict = evidence_verdict(checks, section)
    return CheckOutcome(passed=verdict.passed, detail=verdict.reason)


def ci_jobs(pr: int, section: ChecksSection | None, read_runs: Callable[[], Sequence[CheckRun]]) -> CheckOutcome:
    """The PR passes when each job of `[checks] ci_jobs` has a run at the PR's head and every run of
    the job ended green. A project that names no job passes without a read."""
    jobs = () if section is None else section.ci_jobs
    if not jobs:
        return CheckOutcome(passed=True, detail="[checks] ci_jobs names no job")
    runs = read_runs()
    problems = [problem for job in jobs if (problem := _job_problem(job, runs)) is not None]
    if problems:
        detail = f"not green at the head: {'; '.join(problems)}. `gh pr checks {pr} --watch` waits for a queued or running job"
        return CheckOutcome(passed=False, detail=detail)
    return CheckOutcome(passed=True, detail=f"green at the head: {', '.join(jobs)}")


def _job_problem(job: str, runs: Sequence[CheckRun]) -> str | None:
    """Why the job is not green, or None when the job has a run and every run of the job ended green.
    Each run of a matrix job counts, such as `tests (ubuntu-latest)` of the job `tests`. A push and a
    pull request can each run the job at one head, and the detail names such a pair once."""
    own = [run for run in runs if run.name == job or run.name.startswith(f"{job} (")]
    if not own:
        return f"the job {job} has no run"
    not_green = [f"{run.name} {run.conclusion or run.status}" for run in own if run.conclusion != GREEN_CONCLUSION]
    return ", ".join(dict.fromkeys(not_green)) or None


def carried_migrations(files: Sequence[ChangedFile], glob: str | None) -> tuple[str, ...]:
    """The migration files that the PR adds or modifies, sorted: each path the project's migration
    glob matches. A removed file carries nothing to production. Empty when the project has no glob."""
    if glob is None:
        return ()
    return tuple(
        sorted(
            file.path for file in files if file.status != REMOVED_STATUS and PurePosixPath(file.path).full_match(glob)
        )
    )


@dataclass(frozen=True)
class ManifestFacts:
    """What `manifest` reads of a PR: its repository, its changed files, the read of its title and its body
    with its commit messages, and the read of a file's text at the PR's head. Both reads run only for a plan
    document that the PR adds."""

    repo: str
    merge_text: Callable[[], str]
    files: Sequence[ChangedFile]
    text_at_head: Callable[[str], str]


def manifest(plans_dir: Path | None, read_facts: Callable[[], ManifestFacts]) -> CheckOutcome:
    """A PR fails when a plan document that it adds directly in `plans_dir` holds a short manifest
    that the plan reader refuses, with the reader's message. It fails also when the PR's title, its body or a
    commit message closes the parent that a plan names, because a closed parent takes no sub-issue. The check reads the documents that the
    filing of `yesmerge deliver` reads after the merge, so a refused manifest shows before the merge.
    A project without `[project] plans_dir` passes without reading a fact."""
    if plans_dir is None:
        return CheckOutcome(passed=True, detail="the project names no plans_dir")
    facts = read_facts()
    try:
        plans = added_plans(facts.files, plans_dir, facts.text_at_head)
    except PlanRefusedError as error:
        return CheckOutcome(passed=False, detail=str(error))
    if not plans:
        return CheckOutcome(passed=True, detail="adds no task block")
    for plan in plans:
        if plan.parent is not None and closes_at_the_merge(facts.merge_text(), facts.repo, plan.parent):
            return CheckOutcome(passed=False, detail=_closing_word_detail(plan.parent))
    return CheckOutcome(passed=True, detail=f"the plan reader reads {', '.join(plan.path for plan in plans)}")


#: What the gate and `yesmerge deliver` say of a project that sets no glob, so that no file was looked at.
NO_MIGRATIONS_GLOB = "the project names no [deliver] migrations"


def migrations(glob: str | None, carried: Sequence[str], other_deliveries: Sequence[DeliveryFacts]) -> CheckOutcome:
    """A PR that carries a migration file fails while the open delivery of another PR carries
    migration files and stands below step 3, which applies them. The check reads no tier,
    because the human list of the development-cycle standard says which migration needs tier human.
    A project without a migration glob passes, and the detail says that no glob names the files."""
    if glob is None:
        return CheckOutcome(passed=True, detail=NO_MIGRATIONS_GLOB)
    if not carried:
        return CheckOutcome(passed=True, detail="no migration")
    owed = [row for row in other_deliveries if owes_migration(row)]
    if owed:
        files = ", ".join(owed[0].migration_files or ())
        detail = f"the delivery of #{owed[0].pr_number} has not applied {files}; another migration merges after it"
        return CheckOutcome(passed=False, detail=detail)
    return CheckOutcome(passed=True, detail=f"{len(carried)} migration file(s)")


def mergeable(pull_request: PullRequest, default_branch: str, *, unsettled_passes: bool) -> CheckOutcome:
    """Whether GitHub would merge the PR into the default branch now. A merged PR passes. The board
    passes `unsettled_passes`, so a mergeability GitHub has not settled counts as passing there."""
    problem = _merge_problem(pull_request, default_branch, unsettled_passes=unsettled_passes)
    if problem is not None:
        return CheckOutcome(passed=False, detail=problem)
    return CheckOutcome(passed=True, detail="merged" if pull_request.state == "MERGED" else "GitHub would merge it")


def previous_delivery(other_deliveries: Sequence[DeliveryFacts]) -> CheckOutcome:
    """A PR fails while another PR's delivery blocks the next merge."""
    blocking = blocking_delivery(other_deliveries)
    if blocking is None:
        return CheckOutcome(passed=True, detail="no delivery blocks the next merge")
    return CheckOutcome(
        passed=False,
        detail=blocking_text(blocking),
    )


def _measured_head(facts: CheckpointFacts) -> CheckOutcome:
    """The complexity checkpoint at the PR's head, measured from the PR's merge base."""
    try:
        ladder = Ladder.of(facts.checkpoints, facts.test_paths)
    except YesMergeError as error:
        return CheckOutcome(passed=False, detail=str(error))
    if ladder.head.head_sha != facts.head:
        return CheckOutcome(
            passed=False,
            detail=f"no complexity checkpoint at {facts.head[:8]}; run `yesmerge complexity checkpoint --kind "
            "feature`, or `--kind review_round --label <round>` after a review round",
        )
    if ladder.head.base_sha != facts.merge_base():
        detail = "the branch has taken the default branch since its checkpoint; run the checkpoint again"
        return CheckOutcome(passed=False, detail=detail)
    return CheckOutcome(passed=True, detail=f"head − baseline {ladder.budget_operand:+d} cognitive")


def _merge_problem(pull_request: PullRequest, default_branch: str, *, unsettled_passes: bool) -> str | None:
    if pull_request.base_branch != default_branch:
        return f"targets {pull_request.base_branch}, not {default_branch}; merging it would deploy nothing"
    if pull_request.state == "MERGED":
        return None
    if pull_request.state == "CLOSED":
        return "closed; a PR that is not open cannot merge"
    if pull_request.draft:
        return "a draft; GitHub refuses to merge one"
    if pull_request.mergeable == "CONFLICTING":
        return "GitHub reports conflicts with the default branch; update the branch"
    if pull_request.mergeable == "UNKNOWN" and not unsettled_passes:
        return "GitHub has not settled the mergeability; run the gate again in a moment"
    if pull_request.merge_state == "BLOCKED":
        return (
            f"a rule of {default_branch} blocks the merge, such as a required check that has not passed or not started"
        )
    if pull_request.merge_state == "BEHIND":
        return f"a rule of {default_branch} needs the branch up to date with {default_branch}; update the branch"
    return None


def _local(moment: datetime) -> str:
    return moment.astimezone().isoformat(timespec="minutes")
