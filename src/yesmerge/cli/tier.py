"""`yesmerge tier`: the tier of a PR's work item. The database owns the tier, and the PR's tier
label shows it. Each command acts on the project whose repository holds the current folder, and
finds the PR's work item through `work_item_of_pr` of `yesmerge.cli.work_items`."""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial

from pydantic import TypeAdapter

from yesmerge.cli.approvals import is_held_now
from yesmerge.cli.complexity_comments import refresh_complexity_summary
from yesmerge.cli.direction_events import PullRequestRecords, protected_changes_at_head
from yesmerge.cli.note import project_database
from yesmerge.cli.work_items import project_human_list, work_item_of_pr
from yesmerge.config import load_machine_config
from yesmerge.domain.markdown import markdown_quote
from yesmerge.domain.protected_paths import ProtectedChanges
from yesmerge.domain.tiers import (
    TIER_OF_LABEL,
    PromotionFacts,
    cleared_demotions,
    move_refusal,
    promotion_refusal,
    tier_label,
    tier_state,
    tier_states,
)
from yesmerge.models import Project, YesMergeError
from yesmerge.models.approvals import HumanWords
from yesmerge.models.tier_changes import (
    CONTRADICTION_TRIGGER,
    SCOPE_REDUCED_GROUND,
    NewTierChange,
    Tier,
    TierChange,
    TierMoveKind,
    TierState,
)
from yesmerge.models.work import WorkItem
from yesmerge.origins import github
from yesmerge.project import load_project_config
from yesmerge.store.challenges import challenge_of_id
from yesmerge.store.connection import Connection
from yesmerge.store.tier_changes import add_tier_change, tier_changes_of, tier_changes_of_open_work_items

#: The cause of the human's `yesmerge tier set`.
SET_CAUSE = "set by the human"
_STATES = TypeAdapter(list[TierState])
#: The PR comment of a contradiction that moves no tier: its title, and the note after the reason. The
#: note names no command, because `yesmerge tier demote` and `yesmerge challenge pr` both post it.
KEPT_TITLE = f"**Tier kept**, trigger `{CONTRADICTION_TRIGGER}`"
KEPT_NOTE = (
    "`[tiers.human] contradictions` is at `auto`, so a contradiction with a PR of another session moves no tier."
)
#: What the command prints for the agent after such a contradiction.
KEPT_STEP = (
    "`[tiers.human] contradictions` is at `auto`. Write the contradiction and your choice under "
    "**Decisions I made** in the PR body."
)


@dataclass(frozen=True)
class TierMove:
    """A move of PR `pr` to `target`, with its cause: the trigger of a demotion, the ground of a
    promotion, or `SET_CAUSE`. A set carries the human's quoted words when the command named them."""

    kind: TierMoveKind
    pr: int
    target: Tier
    cause: str
    reason: str
    words: HumanWords | None = None


def show(pr: int | None) -> int:
    """Print as JSON the tier of the PR's work item, or without a PR the tier of every open work
    item of the project, read at once."""
    with project_database() as (connection, project):
        if pr is None:
            print(_STATES.dump_json(tier_states(tier_changes_of_open_work_items(connection, project.id))).decode())
            return 0
        item = work_item_of_pr(connection, project, pr, load_machine_config().call_timeout_seconds)
        print(tier_state_of(connection, item).model_dump_json())
    return 0


def demote(request: TierMove) -> int:
    """`yesmerge tier demote`: refuse the trigger `contradiction`, which only `yesmerge challenge pr`
    moves a tier on, and make every other demotion with `move`."""
    if request.cause == CONTRADICTION_TRIGGER:
        raise YesMergeError(
            f"PR #{request.pr}: the trigger {CONTRADICTION_TRIGGER} moves no tier here. Settle the contradiction with "
            f"`yesmerge challenge pr {request.pr} --signal {CONTRADICTION_TRIGGER} --other <the other PR> "
            '--reason "<the decision and the two choices>"`. For a PR of another repository, write the '
            "contradiction and your choice under **Decisions I made**."
        )
    return move(request)


def move(request: TierMove) -> int:
    """Write the move and commit it, then make the PR's tier label show the new tier and post the
    comment that says why. A failed write on GitHub leaves the database as it is and is printed. A
    demotion then refreshes the PR's complexity summary, which names the tier. A demotion on a
    contradiction, which `yesmerge challenge pr` makes, moves nothing while the project's switch of
    contradictions is at `auto`."""
    timeout = load_machine_config().call_timeout_seconds
    with project_database() as (connection, project):
        item = work_item_of_pr(connection, project, request.pr, timeout)
        rows = _tier_changes(connection, item)
        before = rows[-1].tier
        if request.kind == "promote":
            records = PullRequestRecords(connection, project, item, project.primary_checkout, timeout)
            facts = promotion_facts(records, rows, _measure_of_the_ground(records, request))
            refusal = promotion_refusal(rows, request.target, facts)
        else:
            refusal = move_refusal(request.kind, [row.tier for row in rows], request.target)
        if refusal is not None:
            raise YesMergeError(f"PR #{request.pr}: {refusal}")
        kept = _is_a_contradiction_at_auto(request, project)
        if not kept:
            change = NewTierChange(
                work_item_id=item.id,
                tier=request.target,
                cause=request.cause,
                reason=request.reason,
                at=datetime.now(UTC),
            )
            add_tier_change(connection, change)
    if kept:
        return _keep_the_tier(request, project.repo, timeout)
    print(f"PR #{request.pr}: {tier_label(before)} -> {tier_label(request.target)}, {request.cause}")
    try:
        labels = github.pull_request(project.repo, request.pr, timeout).labels
        write_tier_label(project.repo, request.pr, labels, request.target, timeout)
        github.add_comment(project.repo, request.pr, _comment(request, before), timeout)
    except YesMergeError as error:
        print(f"the tier moved, and a GitHub write failed: {error}", file=sys.stderr)
    if request.kind == "demote":
        _refresh_complexity_summary(request.pr)
    return 0


def _is_a_contradiction_at_auto(request: TierMove, project: Project) -> bool:
    """Whether the move is a demotion on a contradiction in a project whose switch
    `[tiers.human] contradictions` is at `auto`."""
    if request.kind != "demote" or request.cause != CONTRADICTION_TRIGGER:
        return False
    human_list = project_human_list(load_project_config(project.primary_checkout))
    return human_list.contradictions.value == "auto"


def _keep_the_tier(request: TierMove, repo: str, timeout: float) -> int:
    """Post the contradiction on the PR, and print that the PR keeps its tier and what the agent does
    with the contradiction. The command writes no tier row, because no tier moved."""
    github.add_comment(repo, request.pr, f"{KEPT_TITLE}\n\n{request.reason}\n\n{KEPT_NOTE}", timeout)
    print(f"PR #{request.pr} keeps its tier: {KEPT_STEP}")
    return 0


def promotion_facts(
    records: PullRequestRecords, rows: Sequence[TierChange], measure_head: Callable[[], ProtectedChanges | None]
) -> PromotionFacts:
    """Whether the human holds the records' PR, and the rows of `rows` that the PR's head clears, as
    `measure_head` measures the head for `cleared_demotions`."""
    connection = records.connection
    cleared = cleared_demotions(rows, partial(challenge_of_id, connection, records.project.id), measure_head)
    return PromotionFacts(held=is_held_now(connection, records.item, records.timeout), cleared=cleared)


def _measure_of_the_ground(records: PullRequestRecords, request: TierMove) -> Callable[[], ProtectedChanges | None]:
    """The measure of the PR's head in the records' checkout for a promotion on the ground
    scope-reduced. A promotion on another ground measures nothing and clears no demotion."""
    if request.cause == SCOPE_REDUCED_GROUND:
        return partial(protected_changes_at_head, records, request.pr)
    return lambda: None


def write_tier_label(repo: str, number: int, labels: Sequence[str], tier: Tier, timeout: float) -> None:  # noqa: PLR0913
    """Add the tier's label to PR or issue `number` unless `labels` holds it, then remove every other
    tier label that `labels` holds."""
    label = tier_label(tier)
    if label not in labels:
        github.add_label(repo, number, label, timeout)
    for other in labels:
        if other in TIER_OF_LABEL and other != label:
            github.remove_label(repo, number, other, timeout)


def _refresh_complexity_summary(pr: int) -> None:
    """Bring the PR's complexity summary up to date, so it shows the new tier at once. A failed
    refresh leaves the move standing and prints a note."""
    try:
        print(refresh_complexity_summary(pr).changes, file=sys.stderr)
    except YesMergeError as error:
        print(f"note: the complexity summary of #{pr} was not refreshed: {error}", file=sys.stderr)


def tier_state_of(connection: Connection, item: WorkItem) -> TierState:
    return tier_state(item.pr_number, item.branch, _tier_changes(connection, item))


def _tier_changes(connection: Connection, item: WorkItem) -> list[TierChange]:
    """The tier rows of the work item, the intake first. A work item without a tier raises."""
    rows = tier_changes_of(connection, item.id)
    if not rows:
        subject = item.branch if item.pr_number is None else f"PR #{item.pr_number}"
        raise YesMergeError(f"the work item of {subject} has no tier")
    return rows


def _comment(request: TierMove, before: Tier) -> str:
    """The PR comment that says what moved and why."""
    moved = f"{tier_label(before)} → {tier_label(request.target)}"
    match request.kind:
        case "demote":
            title = f"**Tier demoted: {moved}**, trigger `{request.cause}`"
            note = "A demotion asks for more of the human's time, never less. Nothing here needs an answer before the PR's own gate."
        case "promote":
            title = f"**Tier promoted: {moved}**, ground `{request.cause}`"
            note = "The YesMerge database keeps the move and its ground. The human sees the move at the gate."
        case "set":
            title = f"**Tier set: {moved}**, by the human"
            note = "Only the human sets a tier this way."
    return f"{title}\n\n{_quoted_words(request.words)}{request.reason}\n\nRecorded by `yesmerge tier {request.kind}`. {note}"


def _quoted_words(words: HumanWords | None) -> str:
    """The human's words as a block quote and a blank line, or nothing when the command named none."""
    if words is None:
        return ""
    return markdown_quote(words.words) + "\n\n"
