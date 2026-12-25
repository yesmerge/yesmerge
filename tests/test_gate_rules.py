"""The checks of the gate's table, over facts built in the test."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from conftest import COMMENT_URL, OWN_PROJECT_CONFIG
from test_direction import answer_row, finding

from yesmerge.domain import gate
from yesmerge.domain.approvals import approval_resolution
from yesmerge.domain.direction import SignalEvent, escalation_events
from yesmerge.domain.escapes import FORMS, EscapeFacts, escape_line_check
from yesmerge.domain.human_list import EffectiveList, effective_list
from yesmerge.domain.intake import intake_of_line
from yesmerge.domain.protected_paths import (
    FileTexts,
    OwnPaths,
    ProtectedPathFacts,
    protected_changes,
    small_change_covered_paths,
)
from yesmerge.domain.tiers import is_documentation_only
from yesmerge.models import YesMergeError
from yesmerge.models.approvals import Approval, Decision, IssueApproval
from yesmerge.models.challenges import SECOND_REVIEW_KEY, Answer, Challenge, checkpoint_key, finding_key, protected_key
from yesmerge.models.complexity import CheckpointKind, ComplexityCheckpoint
from yesmerge.models.deliveries import DeliveryFacts, DeliveryStep
from yesmerge.models.evidence import EvidenceCheck
from yesmerge.models.gate import CheckOutcome, GateCheck, GateResult
from yesmerge.models.github import (
    ChangedFile,
    CheckRun,
    Comment,
    IssueReference,
    Mergeable,
    MergeState,
    PullRequest,
    PullRequestState,
    ReviewThread,
)
from yesmerge.models.guard import GuardSection
from yesmerge.models.human_list import HumanTiers
from yesmerge.models.tier_changes import Tier, TierState
from yesmerge.models.work import Intake
from yesmerge.project import ChecksSection, ProjectConfig, ReviewSection, TiersSection, load_project_config

NOW = datetime(2026, 9, 26, 12, 0, tzinfo=UTC)
HEAD = "c" * 40
OLD_HEAD = "d" * 40
BASE = "b" * 40
MIGRATIONS = "database/schema_migrations/*.py"
OWN_ITEM = 1
BINARY_DIFF = "diff --git a/logo.png b/logo.png\nnew file mode 100644\nBinary files /dev/null and b/logo.png differ\n"
#: The effective list of a project that sets no switch and adds no own item.
BUILT_IN_LIST = effective_list(HumanTiers(), TiersSection())
#: The effective list of a project that sets items 2, 5 and 11 to `auto` and adds the own item 12.
SWITCHED_LIST = effective_list(
    HumanTiers(),
    TiersSection(
        human=HumanTiers.model_validate(
            {
                "llm_prompts": "auto",
                "migrations": "auto",
                "binary_files": "auto",
                "own": {"12": {"words": "a migration that creates a table"}},
            }
        )
    ),
)
DELETED_BINARY_DIFF = (
    "diff --git a/old.png b/old.png\ndeleted file mode 100644\nBinary files a/old.png and /dev/null differ\n"
)


def changed(path: str, status: str = "modified", previous: str | None = None) -> ChangedFile:
    return ChangedFile(path=path, additions=1, deletions=0, status=status, previous_path=previous)


def failed(detail: str, reason: str = "") -> CheckOutcome:
    return CheckOutcome.model_validate({"passed": False, "detail": detail, "reason": reason})


def passed(detail: str, reason: str = "") -> CheckOutcome:
    return CheckOutcome.model_validate({"passed": True, "detail": detail, "reason": reason})


@pytest.mark.parametrize(
    ("path", "cause", "detail"),
    [
        (("human",), "criterion 1", "first tier:human, effective tier:human"),
        (("auto", "human"), "list-item", "first tier:auto, effective tier:human, path tier:auto → tier:human"),
        (
            ("human", "auto"),
            "misread-list",
            "first tier:human, effective tier:auto, path tier:human → tier:auto, promoted: misread-list",
        ),
    ],
    ids=["intake", "demotion", "promotion"],
)
def test_the_tier_history_shows_the_path_and_the_cause_of_a_promotion(
    path: tuple[Tier, ...], cause: str, detail: str
) -> None:
    state = TierState(pr=7, branch="feature", intake=path[0], tier=path[-1], path=path, cause=cause, reason="")
    assert gate.tier_history(state) == passed(detail)


@pytest.mark.parametrize(
    ("body", "intake", "problem"),
    [
        ('\n\nTier: auto — criterion 1: "a task of an approved design and plan"\nNot built here', "auto", None),
        ("[Claude] **Tier: Auto** — Criterion 7: clean review", "auto", None),
        ("Tier: auto — a bug with a confirmed cause", "auto", None),
        ("Tier: auto — ", "auto", None),
        ("**Tier: auto**", "auto", None),
        ("Tier: auto", "human", "the first line says tier auto"),
        ('Tier: human — list: "the process documents"', "human", None),
        ("Tier: human — list item 8", "human", None),
        ('Tier: human — list item 8: "the process documents"', "human", None),
        ("Tier: human — List Item 10", "human", None),
        ('Tier: human — list item 11: "a binary file"', "human", None),
        ("Tier: human — list item 12", "human", "names the item of the tier-human list"),
        ("Tier: human — list item 0", "human", "names the item of the tier-human list"),
        ('Tier: human — list item 7: "the value of a secret sent to a new place"', "human", None),
        ("Tier: human — **list item 2**: “LLM prompts and model choices, except a small change”", "human", None),
        ('Tier: human — list item 8: "the process documents" — spend in the PR body', "human", None),
        ("Tier: human — list item 7 — rotates credentials without spend", "human", None),
        (
            'Tier: human — list item 7: "spend"',
            "human",
            'names list item 7, "the value of a secret sent to a new place", and quotes "spend", the words of item 3, "spend". Quote the words',
        ),
        ('Tier: human — list item 7: "spend" — rotates the secrets', "human", 'quotes "spend", the words of item 3'),
        ('Tier: human — list item 7: "`spend`"', "human", 'quotes "spend", the words of item 3'),
        (
            'Tier: human — list item 12: "spend"',
            "human",
            'names list item 12, which the list does not hold, and quotes "spend"',
        ),
        ('Tier: human — list item 7: "credentials"', "human", 'quotes "credentials", the words of no item'),
        (
            'Tier: human — list item 7: "spend and the process documents"',
            "human",
            'the words of item 3, "spend" and item 8, "the process documents"',
        ),
        ("Tier: human — list: `spend`", "human", None),
        ("Tier: human — list: “visible changes in the UI”", "human", "names the item of the tier-human list"),
        ("Tier: human — the human should see this", "human", "names the item of the tier-human list"),
        ('Tier: A — criterion 1: "a task of an approved design and plan"', "auto", "names no tier"),
        (
            'Tier: human — list: "a design spec that meets a condition of the stop for the human at stage B"',
            "human",
            None,
        ),
        (
            "Tier: human — list: secrets",
            "auto",
            "the first line says tier human, and the work item's first tier is auto",
        ),
        ("Tier: C — C list: secrets", "human", "names no tier"),
        ("A PR without an intake line", "auto", "names no tier"),
        ("", "human", "names no tier"),
    ],
)
def test_the_intake_line_names_the_intake_tier_and_what_decided_it(
    body: str, intake: Tier, problem: str | None
) -> None:
    outcome = gate.intake_line(body, intake, BUILT_IN_LIST)
    assert outcome.passed is (problem is None)
    if problem is not None:
        assert problem in outcome.detail


@pytest.mark.parametrize(
    ("line", "tier", "criterion"),
    [
        ('Tier: human — list: "the process documents"', "human", 'list: "the process documents"'),
        ("[Claude] **Tier: Auto** — Criterion 7: clean review", "auto", "Criterion 7: clean review"),
        ('Tier: human - list: "spend"', "human", 'list: "spend"'),
        ("Tier: auto — a refactor behind tests", "auto", "a refactor behind tests"),
        ("Tier: auto", "auto", ""),
        ("Tier: human — list item 7", "human", "list item 7"),
    ],
)
def test_the_intake_line_gives_its_tier_and_the_rest_of_the_line_as_the_criterion(
    line: str, tier: Tier, criterion: str
) -> None:
    assert intake_of_line(line, BUILT_IN_LIST) == Intake(tier=tier, criterion=criterion)


@pytest.mark.parametrize(
    ("line", "human_list", "problem"),
    [
        ('Tier: human — list item 12: "a migration that creates a table"', SWITCHED_LIST, None),
        ('Tier: human — list item 2: "LLM prompts and model choices"', SWITCHED_LIST, None),
        ('Tier: human — list item 12: "a migration that creates a table"', BUILT_IN_LIST, "names the item of the tier-human list"),
    ],
    ids=["own-item", "item-at-auto", "own-item-of-no-file"],
)  # fmt: skip
def test_the_intake_line_quotes_an_item_of_the_effective_list_at_any_value(
    line: str, human_list: EffectiveList, problem: str | None
) -> None:
    outcome = gate.intake_line(line, "human", human_list)
    assert outcome.passed is (problem is None)
    assert problem is None or problem in outcome.detail


@pytest.mark.parametrize(
    ("line", "problem"),
    [
        ("A PR without an intake line", "names no tier"),
        ("Tier: human — the human should see this", "names the item of the tier-human list"),
        ('Tier: human — list item 7: "spend"', 'quotes "spend", the words of item 3'),
    ],
)
def test_a_line_that_the_intake_check_fails_gives_no_intake(line: str, problem: str) -> None:
    with pytest.raises(YesMergeError, match=problem):
        intake_of_line(line, BUILT_IN_LIST)


def test_a_long_intake_line_is_shortened() -> None:
    outcome = gate.intake_line("Tier: auto — criterion 1: " + "word " * 40, "auto", BUILT_IN_LIST)
    assert (outcome.passed, len(outcome.detail) <= gate.INTAKE_LINE_WIDTH, outcome.detail[-1]) == (True, True, "…")


def checkpoint(kind: CheckpointKind, head: str, cognitive: int, base: str = BASE) -> ComplexityCheckpoint:  # noqa: PLR0913
    return ComplexityCheckpoint.model_validate(
        {
            "id": 1,
            "work_item_id": OWN_ITEM,
            "kind": kind,
            "label": "",
            "base_sha": base,
            "head_sha": head,
            "recorded_at": NOW,
            "cognitive_src": cognitive,
            "cognitive_tests": 0,
            "cyclomatic_src": 0,
            "source_lines": None,
            "source_functions": None,
            "source_classes": None,
            "source_parameters": None,
            "per_file": {"src/app.py": {"base": {"cognitive": 100}, "head": {"cognitive": cognitive}}},
        }
    )


MEASURED = (checkpoint("feature", HEAD, 120),)


def never_read() -> str:
    raise AssertionError("the merge base was read")


def facts_never_read() -> gate.CheckpointFacts:
    raise AssertionError("the facts were read")


def checkpoint_facts(  # noqa: PLR0913 -- one model of the six would only repeat CheckpointFacts
    files: Sequence[ChangedFile] = (changed("src/app.py"),),
    checkpoints: Sequence[ComplexityCheckpoint] = MEASURED,
    diff: str = "",
    merge_base: str | None = BASE,
    binary_files_at_human: bool = True,
    measures_complexity: bool = True,
) -> gate.CheckpointFacts:
    return gate.CheckpointFacts(
        files=files,
        diff=diff,
        checkpoints=checkpoints,
        test_paths=["**/tests/**"],
        head=HEAD,
        merge_base=never_read if merge_base is None else lambda: merge_base,
        binary_files_at_human=binary_files_at_human,
        measures_complexity=measures_complexity,
    )


@pytest.mark.parametrize(
    ("tiers", "read_facts", "outcome"),
    [
        (("human", "human"), facts_never_read, passed("tier human needs no complexity checkpoint")),
        (("auto", "auto"), partial(checkpoint_facts, diff=BINARY_DIFF), failed(
            "a binary file at tier auto, which has no line count: logo.png; run: yesmerge tier demote <pr> "
            "--trigger list-item --reason 'list item 11: \"a binary file\"'"
        )),
        (("auto", "auto"), partial(checkpoint_facts, diff=BINARY_DIFF, binary_files_at_human=False), passed(
            "head − baseline +20 cognitive"
        )),
        (("human", "auto"), partial(checkpoint_facts, diff=BINARY_DIFF), passed("head − baseline +20 cognitive")),
        (("auto", "auto"), partial(checkpoint_facts, files=(changed("README.md"),), diff=DELETED_BINARY_DIFF), passed("changes no Python file, so no complexity budget measured the PR")),
        (("auto", "auto"), checkpoint_facts, passed("head − baseline +20 cognitive")),
        (("auto", "auto"), partial(checkpoint_facts, checkpoints=(checkpoint("feature", OLD_HEAD, 101),), merge_base=None), failed(
            f"no complexity checkpoint at {HEAD[:8]}; run `yesmerge complexity checkpoint --kind feature`, or "
            "`--kind review_round --label <round>` after a review round"
        )),
        (("auto", "auto"), partial(checkpoint_facts, checkpoints=(), merge_base=None), failed(
            "no feature or review_round checkpoint; run `yesmerge complexity checkpoint --kind feature`"
        )),
        (("auto", "auto"), partial(checkpoint_facts, merge_base="e" * 40), failed(
            "the branch has taken the default branch since its checkpoint; run the checkpoint again"
        )),
        (("auto", "auto"), partial(checkpoint_facts, checkpoints=(), merge_base=None, measures_complexity=False), passed(
            gate.NO_COMPLEXITY_DETAIL
        )),
        (("auto", "auto"), partial(checkpoint_facts, diff=BINARY_DIFF, measures_complexity=False), failed(
            "a binary file at tier auto, which has no line count: logo.png; run: yesmerge tier demote <pr> "
            "--trigger list-item --reason 'list item 11: \"a binary file\"'"
        )),
    ],
    ids=[
        "tier-human",
        "binary",
        "binary-at-auto",
        "binary-of-a-tier-human-pr-checked-at-auto",
        "no-python",
        "measured",
        "old-head",
        "no-row",
        "stale-base",
        "no-complexity-table",
        "binary-without-a-complexity-table",
    ],
)  # fmt: skip
def test_the_checkpoint_of_a_tier_auto_pr(
    tiers: tuple[Tier, Tier], read_facts: Callable[[], gate.CheckpointFacts], outcome: CheckOutcome
) -> None:
    """`tiers` holds the PR's own tier and the checked tier."""
    tier, checked_tier = tiers
    assert gate.checkpoint(tier, checked_tier, read_facts) == outcome


@pytest.mark.parametrize(
    ("tier", "files", "outcome"),
    [
        ("auto", [changed("src/app.py")], passed("changes no protected path")),
        ("auto", [changed("yesmerge.toml", "removed")], failed("protected paths need tier human: yesmerge.toml")),
        ("auto", [changed(".agent/shared/rules.md"), changed("CLAUDE.md")], failed(
            "protected paths need tier human: .agent/shared/rules.md, CLAUDE.md"
        )),
        ("auto", [changed("docs/rules.md", "renamed", ".agent/rules.md")], failed(
            "protected paths need tier human: .agent/rules.md"
        )),
        ("auto", [changed(".agentic/notes.md"), changed("CLAUDE.md.bak")], failed("protected paths need tier human: CLAUDE.md.bak")),
        ("human", [changed("yesmerge.toml", "added")], passed("protected paths at tier human: yesmerge.toml")),
    ],
    ids=["unprotected", "yesmerge-toml", "folder-and-file", "renamed-out", "a-prefix-is-no-folder", "tier-human"],
)  # fmt: skip
def test_a_protected_path_needs_tier_human(tier: Tier, files: list[ChangedFile], outcome: CheckOutcome) -> None:
    facts = ProtectedPathFacts(files, _config([".agent/", "CLAUDE.md"]), _no_texts, NO_OWN)
    assert gate.protected_paths(tier, facts) == outcome


SMALL_CHANGE_TIERS = TiersSection(small_change_paths=[".agent/"])
#: The number of words of the protected markdown file that `_edited` builds.
FILE_WORDS = 100
#: A growth one byte over the tier-auto limit of a small change.
OVER_THE_GROWTH_LIMIT = TiersSection().small_change_max_growth_bytes + 1


def _no_texts(path: str) -> FileTexts:
    raise AssertionError(f"the check read the texts of {path}, which no small change covers")


def _config(
    prefixes: list[str], tiers: TiersSection | None = None, coding_standards: str | None = None
) -> ProjectConfig:
    """A project config with the protected path prefixes, the `[tiers]` table and the file that
    `[review] coding_standards` names."""
    return ProjectConfig(
        guard=GuardSection(protected_paths=prefixes),
        tiers=tiers or TiersSection(),
        review=ReviewSection(coding_standards=None if coding_standards is None else Path(coding_standards)),
    )


def _no_comments() -> list[Comment]:
    raise AssertionError("the check read the comments of a PR that changes no path of an own item with words")


#: A project without own items with paths.
NO_OWN = OwnPaths((), _no_comments)
#: Own item 12 holds paths only, 13 paths and words, and 14 words only.
OWN_ITEMS = effective_list(
    HumanTiers(),
    TiersSection.model_validate(
        {
            "human": {
                "own": {
                    "12": {"paths": ["src/billing/"]},
                    "13": {"words": "a change of the tax rules", "paths": ["src/tax/"]},
                    "14": {"words": "a change of the terms"},
                }
            }
        }
    ),
).path_items()
BILLING_HIT = 'src/billing/pay.py (list item 12: "a change under src/billing")'
TAX_HIT = 'src/tax/rate.py (list item 13: "a change of the tax rules")'


def _comments(*bodies: str) -> Callable[[], list[Comment]]:
    return lambda: [
        Comment.model_validate(
            {
                "id": number,
                "html_url": COMMENT_URL,
                "body": body,
                "user": {"login": "msoikis"},
                "author_association": "OWNER",
                "created_at": NOW,
            }
        )
        for number, body in enumerate(bodies)
    ]


@pytest.mark.parametrize(
    ("tier", "files", "comments", "outcome"),
    [
        ("auto", [changed("src/billing/pay.py")], _no_comments, failed(f"protected paths need tier human: {BILLING_HIT}")),
        ("auto", [changed("src/billing/README.md")], _no_comments, failed(
            'protected paths need tier human: src/billing/README.md (list item 12: "a change under src/billing")'
        )),
        ("auto", [changed("src/tax/rate.py")], _comments(), failed(f"protected paths need tier human: {TAX_HIT}")),
        ("auto", [changed("src/tax/rate.py")], _comments("[Claude] Own item 13 does not match: it renames a test"), passed(
            "changes no protected path"
        )),
        ("auto", [changed("src/tax/rate.py")], _comments("[Claude] Own item 13 does not match:"), failed(
            f"protected paths need tier human: {TAX_HIT}"
        )),
        ("auto", [changed("src/tax/rate.py"), changed("src/billing/pay.py")], _comments(
            "[Claude] Own item 12 does not match: it renames a test", "[Claude] Own item 13 does not match: same"
        ), failed(f"protected paths need tier human: {BILLING_HIT}")),
        ("auto", [changed("src/app.py"), changed("docs/terms.md")], _no_comments, passed("changes no protected path")),
        ("human", [changed("src/billing/pay.py")], _no_comments, passed(f"protected paths at tier human: {BILLING_HIT}")),
    ],
    ids=[
        "paths-only", "a-readme-counts", "paths-and-words", "words-do-not-match", "no-reason",
        "paths-only-takes-no-comment", "no-hit", "tier-human",
    ],
)  # fmt: skip
def test_an_own_item_with_paths_needs_tier_human(  # noqa: PLR0913 -- the fixtures and the case
    tier: Tier, files: list[ChangedFile], comments: Callable[[], list[Comment]], outcome: CheckOutcome
) -> None:
    facts = ProtectedPathFacts(files, _config([".agent/"]), _no_texts, OwnPaths(OWN_ITEMS, comments))
    assert gate.answered_protected_paths(tier, 7, facts, []) == outcome


def test_a_comment_with_a_number_too_long_for_an_item_matches_no_item() -> None:
    long_number = "1" * 4301
    own = OwnPaths(OWN_ITEMS, _comments(f"[Claude] Own item {long_number} does not match: a reason"))
    assert own.unmatched() == frozenset()


def test_a_path_of_an_own_item_leaves_no_change_for_the_small_change_check() -> None:
    files = [changed(".agent/rules.md"), changed("src/billing/pay.py")]
    own = OwnPaths(OWN_ITEMS, _no_comments)
    changes = protected_changes(ProtectedPathFacts(files, _config([".agent/"], SMALL_CHANGE_TIERS), _edited(1, 0), own))
    assert changes.uncovered == (BILLING_HIT,)
    assert changes.measure is None


def _edited(words: int, growth: int) -> Callable[[str], FileTexts]:
    """The texts of a file whose first `words` words are replaced, the first one longer by `growth` bytes."""
    before = [f"rule{number}" for number in range(FILE_WORDS)]
    after = [word.upper() for word in before[:words]] + before[words:]
    after[0] += "x" * growth
    return lambda _: FileTexts(before=" ".join(before), after=" ".join(after))


@pytest.mark.parametrize(
    ("files", "words", "growth", "outcome"),
    [
        ([changed(".agent/rules.md")], 9, 150, passed(
            "small changes to protected paths at tier auto: .agent/rules.md (+150 bytes)"
        )),
        ([changed(".agent/rules.md")], 2, 300, passed(
            "small changes to protected paths at tier auto: .agent/rules.md (+300 bytes)"
        )),
        ([changed(".agent/rules.md")], FILE_WORDS, 0, passed(
            "small changes to protected paths at tier auto: .agent/rules.md (+0 bytes)"
        )),
        ([changed(".agent/rules.md")], 2, 301, failed(
            "protected paths need tier human: .agent/rules.md (+301 bytes)"
        )),
        ([changed(".agent/rules.md"), changed(".agent/new.md", "added")], 2, 0, failed(
            "protected paths need tier human: .agent/new.md"
        )),
    ],
    ids=["under-the-limit", "at-the-growth-limit", "every-word-changed", "over-the-growth-limit", "with-a-large-change"],
)  # fmt: skip
def test_a_small_change_to_a_protected_markdown_file_stays_at_tier_auto(  # noqa: PLR0913
    files: list[ChangedFile], words: int, growth: int, outcome: CheckOutcome
) -> None:
    facts = ProtectedPathFacts(
        files, _config([".agent/", "CLAUDE.md"], SMALL_CHANGE_TIERS), _edited(words, growth), NO_OWN
    )
    assert gate.protected_paths("auto", facts) == outcome


OVER_THE_LIMITS = f"protected paths need tier human: .agent/rules.md (+{OVER_THE_GROWTH_LIMIT} bytes)"
CHALLENGE_COMMAND = "yesmerge challenge pr 7 --signal protected-change"
PROTECTED_MEASURE = "markdown changes to protected paths at tier auto"
MEASURED_OVER = (
    f"{PROTECTED_MEASURE}, over the limits of a small change: .agent/rules.md (+{OVER_THE_GROWTH_LIMIT} bytes)"
)
RUN_THE_CHALLENGER = f"{MEASURED_OVER}; run `{CHALLENGE_COMMAND}`"
WITHIN_THE_LIMITS = f"{PROTECTED_MEASURE}, within the limits: .agent/rules.md (+0 bytes)"


def rules_facts(growth: int, *more: ChangedFile) -> ProtectedPathFacts:
    """The facts of a PR that grows `.agent/rules.md` by `growth` bytes, and the files of `more`."""
    files = [changed(".agent/rules.md"), *more]
    return ProtectedPathFacts(files, _config([".agent/"], SMALL_CHANGE_TIERS), _edited(1, growth), NO_OWN)


#: The fingerprint of the texts of `.agent/rules.md` grown one byte over the limit.
READ = protected_changes(rules_facts(OVER_THE_GROWTH_LIMIT)).fingerprint
#: The fingerprint of the texts of `.agent/rules.md` reworded at its size.
READ_SMALL = protected_changes(rules_facts(0)).fingerprint


@pytest.mark.parametrize(
    ("tier", "growth", "answers", "outcome"),
    [
        ("auto", OVER_THE_GROWTH_LIMIT, [], failed(RUN_THE_CHALLENGER)),
        ("auto", OVER_THE_GROWTH_LIMIT, [answer_row("protected-change", protected_key(READ))], passed(
            f"{MEASURED_OVER}; passed by the small-change check's small"
        )),
        ("auto", OVER_THE_GROWTH_LIMIT, [answer_row("protected-change", protected_key(READ), "change"), answer_row("complexity", checkpoint_key(2))], failed(
            RUN_THE_CHALLENGER
        )),
        ("auto", OVER_THE_GROWTH_LIMIT, [answer_row("protected-change", protected_key("texts of an earlier head"))], failed(
            RUN_THE_CHALLENGER
        )),
        ("human", OVER_THE_GROWTH_LIMIT, [answer_row("protected-change", protected_key(READ), "change")], passed(
            "protected paths at tier human: .agent/rules.md"
        )),
        ("auto", 0, [], failed(f"{WITHIN_THE_LIMITS}; run `{CHALLENGE_COMMAND}`")),
        ("auto", 0, [answer_row("protected-change", protected_key(READ_SMALL))], passed(
            f"{WITHIN_THE_LIMITS}; passed by the small-change check's small"
        )),
        ("auto", 0, [answer_row("protected-change", protected_key(READ_SMALL), "change")], failed(
            f"{WITHIN_THE_LIMITS}; run `{CHALLENGE_COMMAND}`"
        )),
    ],
    ids=[
        "no-answer", "keep", "change-or-another-signal", "keep-of-other-texts", "moved-to-tier-human-by-a-change",
        "small-without-an-answer", "small-and-kept", "small-and-changed",
    ],
)  # fmt: skip
def test_a_protected_markdown_change_passes_at_tier_auto_only_on_the_challenger_s_keep_of_its_texts(  # noqa: PLR0913
    tier: Tier, growth: int, answers: list[Challenge], outcome: CheckOutcome
) -> None:
    assert gate.answered_protected_paths(tier, 7, rules_facts(growth), answers) == outcome


#: A protected file of 200 words that holds the copy of one rule.
SURVIVOR = " ".join(f"word{number}" for number in range(196)) + " The rule stands here."


def test_a_keep_no_longer_answers_once_a_small_change_drops_the_surviving_copy_from_another_file() -> None:
    """The challenger kept a change to `.agent/rules.md` alone. A later small change drops the copy of
    a rule from `.agent/survivor.md`."""

    def texts(path: str) -> FileTexts:
        if path == ".agent/survivor.md":
            return FileTexts(before=SURVIVOR, after=SURVIVOR.replace(" The rule stands here.", ""))
        return _edited(1, OVER_THE_GROWTH_LIMIT)(path)

    later = ProtectedPathFacts(
        [changed(".agent/rules.md"), changed(".agent/survivor.md")],
        _config([".agent/"], SMALL_CHANGE_TIERS),
        texts,
        NO_OWN,
    )
    assert gate.answered_protected_paths(
        "auto", 7, later, [answer_row("protected-change", protected_key(READ))]
    ) == failed(f"{MEASURED_OVER}; within the limits: .agent/survivor.md (-22 bytes); run `{CHALLENGE_COMMAND}`")


@pytest.mark.parametrize(
    ("uncovered", "detail"),
    [
        (changed(".agent/new.md", "added"), f"protected paths need tier human: .agent/new.md, .agent/rules.md (+{OVER_THE_GROWTH_LIMIT} bytes)"),
        (changed("yesmerge.toml", "removed"), f"protected paths need tier human: .agent/rules.md (+{OVER_THE_GROWTH_LIMIT} bytes), yesmerge.toml"),
    ],
    ids=["added", "yesmerge-toml"],
)  # fmt: skip
def test_no_keep_makes_small_a_protected_change_that_no_small_change_covers(
    uncovered: ChangedFile, detail: str
) -> None:
    facts = rules_facts(OVER_THE_GROWTH_LIMIT, uncovered)
    assert protected_changes(facts).measure is None
    keep = answer_row("protected-change", protected_key(protected_changes(facts).fingerprint))
    assert gate.answered_protected_paths("auto", 7, facts, [keep]) == failed(detail)


@pytest.mark.parametrize(
    ("file", "outcome"),
    [
        (changed(".agent/new.md", "added"), failed("protected paths need tier human: .agent/new.md")),
        (changed(".agent/settings.json"), failed("protected paths need tier human: .agent/settings.json")),
        (changed("CLAUDE.md"), failed("protected paths need tier human: CLAUDE.md")),
        (changed(".agent/README.md"), passed("changes no protected path")),
        (changed(".agent/skills/review/README.md", "added"), passed("changes no protected path")),
        (changed(".agent/README.md", "removed"), passed("changes no protected path")),
        (changed(".agent/skills/README.md", "renamed", ".agent/README.md"), passed("changes no protected path")),
        (changed(".agent/README.md", "renamed", ".agent/rules.md"), failed("protected paths need tier human: .agent/rules.md")),
        (changed(".agent/README.md.bak"), failed("protected paths need tier human: .agent/README.md.bak")),
        (changed(".agent/README.md/rules.json"), failed("protected paths need tier human: .agent/README.md/rules.json")),
        (changed(".agent/__init__.py"), passed("changes no protected path")),
        (changed(".agent/skills/__init__.py", "added"), passed("changes no protected path")),
        (changed(".agent/__init__.py.bak"), failed("protected paths need tier human: .agent/__init__.py.bak")),
        (changed(".agent/rules.py"), failed("protected paths need tier human: .agent/rules.py")),
    ],
    ids=[
        "added",
        "not-markdown",
        "outside-the-small-change-paths",
        "readme-modified",
        "readme-added-in-a-subfolder",
        "readme-removed",
        "readme-renamed",
        "readme-renamed-from-a-protected-file",
        "a-longer-name-than-readme",
        "a-folder-named-readme",
        "init-modified",
        "init-added-in-a-subfolder",
        "a-longer-name-than-init",
        "another-python-file",
    ],
)  # fmt: skip
def test_only_an_unprotected_name_or_a_small_change_leaves_the_protected_paths(
    file: ChangedFile, outcome: CheckOutcome
) -> None:
    facts = ProtectedPathFacts([file], _config([".agent/", "CLAUDE.md"], SMALL_CHANGE_TIERS), _no_texts, NO_OWN)
    assert gate.protected_paths("auto", facts) == outcome


#: A `yesmerge.toml` at a PR's merge base, which each case of the test below changes at the head.
CONFIG_AT_THE_MERGE_BASE = """[guard]
protected_paths = ["CLAUDE.md"]

[tiers]
auto_daily_cap = 30
small_change_paths = [".agent/"]
"""


@pytest.mark.parametrize(
    ("head", "outcome"),
    [
        (CONFIG_AT_THE_MERGE_BASE.replace("30", "120"), passed("changes no protected path")),
        (CONFIG_AT_THE_MERGE_BASE + "# a comment\n", passed("changes no protected path")),
        (CONFIG_AT_THE_MERGE_BASE.replace('["CLAUDE.md"]', "[]"), failed("protected paths need tier human: yesmerge.toml")),
        (CONFIG_AT_THE_MERGE_BASE + '\n[guard.production]\ndatabase = "app"\n', failed("protected paths need tier human: yesmerge.toml")),
        (CONFIG_AT_THE_MERGE_BASE.replace('[".agent/"]', '["src/"]'), failed("protected paths need tier human: yesmerge.toml")),
        (CONFIG_AT_THE_MERGE_BASE + "small_change_max_growth_bytes = 9000\n", failed("protected paths need tier human: yesmerge.toml")),
        (CONFIG_AT_THE_MERGE_BASE + "approve_every_pr = true\n", failed("protected paths need tier human: yesmerge.toml")),
        (CONFIG_AT_THE_MERGE_BASE + '\n[tiers.human]\nsecrets = "auto"\n', failed("protected paths need tier human: yesmerge.toml")),
        (CONFIG_AT_THE_MERGE_BASE + '\n[review]\ncoding_standards = "docs/rules.md"\n', failed("protected paths need tier human: yesmerge.toml")),
    ],
    ids=["another-key", "a-comment", "protected-paths", "another-guard-key", "small-change-paths", "growth-limit", "approve-every-pr", "tier-human-switch", "coding-standards"],
)  # fmt: skip
def test_only_a_change_to_a_protecting_key_makes_yesmerge_toml_a_protected_path(
    head: str, outcome: CheckOutcome
) -> None:
    texts = FileTexts(before=CONFIG_AT_THE_MERGE_BASE, after=head)
    facts = ProtectedPathFacts([changed("yesmerge.toml")], _config(["CLAUDE.md"]), lambda _: texts, NO_OWN)
    assert gate.protected_paths("auto", facts) == outcome


@pytest.mark.parametrize(
    ("prefixes", "status", "uncovered_and_small"),
    [
        (["CLAUDE.md"], "added", (("docs/python.md",), ())),
        (["CLAUDE.md"], "modified", ((), ("docs/python.md (+0 bytes)",))),
        (["docs/"], "modified", (("docs/python.md",), ())),
    ],
    ids=["added", "modified", "under-a-protected-prefix"],
)
def test_the_file_that_coding_standards_names_is_a_process_document(
    prefixes: list[str], status: str, uncovered_and_small: tuple[tuple[str, ...], tuple[str, ...]]
) -> None:
    """The file that `[review] coding_standards` names is a protected path, and a small change may
    cover a change to it in place, though no prefix of `[tiers] small_change_paths` matches it. Under a
    prefix of `[guard] protected_paths`, the file stays as protected as that prefix makes it."""
    config = _config(prefixes, SMALL_CHANGE_TIERS, coding_standards="docs/python.md")
    changes = protected_changes(ProtectedPathFacts([changed("docs/python.md", status)], config, _edited(1, 0), NO_OWN))
    assert (changes.uncovered, changes.small) == uncovered_and_small


def test_the_check_reads_the_texts_of_yesmerge_toml_once() -> None:
    reads: list[str] = []

    def texts_of(path: str) -> FileTexts:
        reads.append(path)
        return FileTexts(before=CONFIG_AT_THE_MERGE_BASE, after=CONFIG_AT_THE_MERGE_BASE.replace("30", "120"))

    facts = ProtectedPathFacts([changed("yesmerge.toml")], _config(["CLAUDE.md"]), texts_of, NO_OWN)
    assert gate.answered_protected_paths("auto", 7, facts, []) == passed("changes no protected path")
    assert reads == ["yesmerge.toml"]


def test_a_yesmerge_toml_that_is_no_toml_fails_the_check_loud() -> None:
    texts = FileTexts(before=CONFIG_AT_THE_MERGE_BASE, after="[guard\n")
    facts = ProtectedPathFacts([changed("yesmerge.toml")], _config([]), lambda _: texts, NO_OWN)
    with pytest.raises(YesMergeError, match="yesmerge.toml at the head is not valid TOML"):
        gate.protected_paths("auto", facts)


@pytest.mark.parametrize(
    ("path", "outcome"),
    [
        (".claude/settings.json", failed("protected paths need tier human: .claude/settings.json")),
        (".claude/settings.local.json", failed("protected paths need tier human: .claude/settings.local.json")),
        ("src/yesmerge/prompts/__init__.py", passed("changes no protected path")),
    ],
)
def test_yesmerge_s_own_config_decides_the_tier_of_its_protected_paths(
    path: str, outcome: CheckOutcome, tmp_path: Path
) -> None:
    """`load_project_config` reads only a primary checkout, which a `.git` folder marks, and the suite
    may run in a linked worktree, so the test reads a copy of the file."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "yesmerge.toml").write_text(OWN_PROJECT_CONFIG.read_text())
    config = load_project_config(tmp_path)
    facts = ProtectedPathFacts([changed(path)], config, _no_texts, NO_OWN)
    assert gate.protected_paths("auto", facts) == outcome


def test_yesmerge_s_own_python_rules_are_a_process_document_that_a_small_change_may_cover(tmp_path: Path) -> None:
    """YesMerge's `[review] coding_standards` names its Python rules, outside every prefix of its
    `[guard] protected_paths`. The test reads a copy of the file, as the test above says."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "yesmerge.toml").write_text(OWN_PROJECT_CONFIG.read_text())
    config = load_project_config(tmp_path)
    rules = "src/yesmerge/project/templates/conventions/python.md"
    assert (rules in config.process_document_paths, rules in small_change_covered_paths(config)) == (True, True)


def test_an_unresolved_must_fix_thread_fails_the_review() -> None:
    threads = [
        ReviewThread(
            id=str(number),
            resolved=resolved,
            first_comment=body,
            first_comment_id=number,
            trusted_comment_count=1,
            first_comment_author="acme",
            first_comment_author_role="OWNER",
        )
        for number, resolved, body in [
            (1, False, "**[Claude] Must-Fix** — the lock"),
            (2, True, "must-fix: the name"),
            (3, False, "nice-to-have: a comment"),
        ]
    ]
    assert gate.review_clean(threads) == failed("1 unresolved must-fix thread(s)")
    assert gate.review_clean(threads[1:]) == passed("no unresolved must-fix thread")


ESCALATION_EVENTS = escalation_events([finding(4, "escalated"), finding(5, "escalated", 9)])


def test_an_escalated_finding_fails_tier_auto_until_a_keep_answer() -> None:
    assert gate.escalations_answered(
        "auto", 7, lambda: ESCALATION_EVENTS, [answer_row("escalation", finding_key(4), "change")]
    ) == failed(
        "2 escalated finding(s) without a keep answer, first finding 4, 7-code-04, scores 8 and is escalated; "
        "its comment is https://github.com/acme/widget/pull/7#discussion_r4; the implementer's note: the fix "
        "splits the parser; run `yesmerge challenge pr 7 --signal escalation --finding 4`"
    )
    assert gate.escalations_answered(
        "auto", 7, lambda: ESCALATION_EVENTS, [answer_row("escalation", finding_key(4), "keep-fix")]
    ) == failed(
        "1 escalated finding(s) without a keep answer, first finding 5, 7-code-05, scores 9 and is escalated; "
        "its comment is https://github.com/acme/widget/pull/7#discussion_r5; the implementer's note: the fix "
        "splits the parser; run `yesmerge challenge pr 7 --signal escalation --finding 5`"
    )
    kept = [
        answer_row("escalation", finding_key(4), "keep-fix"),
        answer_row("escalation", finding_key(5), "keep-without-fix"),
    ]
    assert gate.escalations_answered("auto", 7, lambda: ESCALATION_EVENTS, kept) == passed(
        "2 escalated finding(s), each answered by a keep"
    )
    assert gate.escalations_answered("auto", 7, list, []) == passed("no escalated finding")


def test_the_check_escalations_answered_reads_no_event_at_tier_human() -> None:
    def no_read() -> list[SignalEvent]:
        raise AssertionError("tier human reads no event")

    assert gate.escalations_answered("human", 7, no_read, []) == passed("tier human waits for the human")


FORECAST_EVENT = SignalEvent(
    signal="forecast", finding_id=None, checkpoint_id=3, score=None, line="built +300", key="checkpoint:3"
)
SECOND_REVIEW_EVENT = SignalEvent(
    signal="second-review", finding_id=None, checkpoint_id=None, score=8, line="round 2", key="round:2"
)


@pytest.mark.parametrize(
    ("answers", "outcome"),
    [
        (
            [
                answer_row("forecast", checkpoint_key(3)),
                answer_row("second-review", SECOND_REVIEW_KEY, "change-rewrite"),
            ],
            passed(
                "2 event(s) of the signals forecast, second-review, complexity, review-fixes, each answered by an answer that lets it merge"
            ),
        ),
        (
            [answer_row("forecast", checkpoint_key(3), "change"), answer_row("second-review", SECOND_REVIEW_KEY)],
            failed(
                "1 event(s) without an answer that lets it merge, first signal forecast: built +300; "
                "run `yesmerge challenge pr 7 --signal forecast`"
            ),
        ),
        (
            [answer_row("complexity", checkpoint_key(3))],
            failed(
                "2 event(s) without an answer that lets it merge, first signal forecast: built +300; "
                "run `yesmerge challenge pr 7 --signal forecast`"
            ),
        ),
    ],
)
def test_an_event_of_a_direction_check_signal_fails_tier_auto_until_a_keep(
    answers: list[Challenge], outcome: CheckOutcome
) -> None:
    assert gate.direction("auto", 7, lambda: [FORECAST_EVENT, SECOND_REVIEW_EVENT], answers) == outcome


def test_the_direction_check_reads_no_event_at_tier_human() -> None:
    def no_read() -> list[SignalEvent]:
        raise AssertionError("tier human reads no event")

    assert gate.direction("human", 7, no_read, []) == passed(
        "tier human waits for the human's yes, which the check approval reads"
    )
    assert gate.direction("auto", 7, list, []) == passed(
        "0 event(s) of the signals forecast, second-review, complexity, review-fixes, each answered by an answer that lets it merge"
    )


def row(decision: Decision, said_at: datetime, head: str | None = OLD_HEAD) -> Approval:
    return Approval(
        id=1,
        work_item_id=OWN_ITEM,
        decision=decision,
        said_at=said_at,
        words="yes, merge it" if decision == "yes" else "hold",
        said_in_session="session-1",
        head_sha=head if decision == "yes" else None,
        recorded_at=said_at,
    )


YES = row("yes", NOW - timedelta(hours=2))
HOLD = row("hold", NOW - timedelta(hours=1))
LATER_YES = row("yes", NOW, HEAD)


OWN_MIGRATION = "database/schema_migrations/0042_add.py"
DEFAULT_BRANCH_MIGRATION = "database/schema_migrations/0041_other.py"


def approval_facts(  # noqa: PLR0913 -- one object of the facts would repeat `gate.ApprovalFacts`, which the helper builds
    rows: Sequence[Approval],
    carried: Sequence[str],
    changed: Sequence[str] | None,
    issue_rows: Sequence[tuple[IssueReference, IssueApproval | None]] = (),
    items: frozenset[int] | None = frozenset({8}),
    answers: Sequence[Challenge] = (),
    approve_every_pr: bool = False,
) -> gate.ApprovalFacts:
    """The facts of PR #7 at `HEAD`, with the newest row of each issue above it, the PR's items, the
    challenger's answers and `[tiers] approve_every_pr`. `changed` None means that the test never reads
    the paths changed since a yes."""

    def paths_changed_since(since: str) -> Sequence[str]:
        if changed is None:
            raise AssertionError("the paths changed since the yes were read")
        return changed

    return gate.ApprovalFacts(
        pr=7,
        resolution=lambda: approval_resolution(rows, issue_rows),
        head=HEAD,
        carried_migrations=carried,
        paths_changed_since=paths_changed_since,
        items=lambda: items,
        answers=lambda: answers,
        approve_every_pr=approve_every_pr,
    )


PLAN = IssueReference(repo="acme/widget", number=50)
TASK = IssueReference(repo="acme/widget", number=51)


def issue_row(decision: Decision, said_at: datetime, items: tuple[int, ...] = (1, 2, 3, 5, 8)) -> IssueApproval:
    return IssueApproval(
        id=1,
        project_id=1,
        issue_number=PLAN.number,
        decision=decision,
        items=items if decision == "yes" else (),
        said_at=said_at,
        words="",
        said_in_session="",
        source="dashboard",
        recorded_at=said_at,
    )


ISSUE_YES = issue_row("yes", NOW - timedelta(hours=3))
ISSUE_HOLD = issue_row("hold", NOW - timedelta(hours=1))


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("tier", "rows", "issue_rows", "items", "outcome"),
    [
        ("auto", [], [(TASK, None), (PLAN, ISSUE_HOLD)], None, failed(
            "issue acme/widget#50 is held since 2026-09-26T14:00+03:00; the hold stands until the human "
            "approves acme/widget#50 again",
            "held",
        )),
        ("human", [YES], [(TASK, None), (PLAN, ISSUE_HOLD)], frozenset({8}), failed(
            "issue acme/widget#50 is held since 2026-09-26T14:00+03:00; the hold stands until the human "
            "approves acme/widget#50 again",
            "held",
        )),
        ("human", [], [(TASK, None), (PLAN, ISSUE_YES)], frozenset({5, 8}), passed(
            "yes on issue acme/widget#50 at 2026-09-26T12:00+03:00 covers items 5 and 8", "ok"
        )),
        ("human", [], [(PLAN, ISSUE_YES)], frozenset[int](), passed(
            "yes on issue acme/widget#50 at 2026-09-26T12:00+03:00 covers the PR's own item", "ok"
        )),
        ("human", [], [(PLAN, ISSUE_YES)], frozenset({1, 6}), failed(
            "the yes on issue acme/widget#50 leaves out item 6; ask the human for a yes on #7 and record it "
            "with `yesmerge approve 7 --quote '<their message>'`",
            "want-of-yes",
        )),
        ("human", [], [(PLAN, ISSUE_YES)], None, failed(
            "the yes on issue acme/widget#50 covers no PR whose tier line names no item or an item that a yes on an "
            "issue never covers; ask the "
            "human for a yes on #7 and record it with `yesmerge approve 7 --quote '<their message>'`",
            "want-of-yes",
        )),
    ],
    ids=[
        "issue-hold-tier-auto", "issue-hold-beats-own-yes", "issue-yes-covers", "issue-yes-covers-an-own-item",
        "issue-yes-leaves-out", "no-item",
    ],
)  # fmt: skip
def test_the_approval_from_an_issue(  # noqa: PLR0913
    tier: Tier,
    rows: list[Approval],
    issue_rows: list[tuple[IssueReference, IssueApproval | None]],
    items: frozenset[int] | None,
    outcome: CheckOutcome,
) -> None:
    facts = approval_facts(rows, (), None, issue_rows, items)
    assert gate.approval(tier, facts) == outcome


@pytest.mark.parametrize(
    ("quoted", "carried", "body", "protected_and_binary", "items"),
    [
        ((BUILT_IN_LIST, 8), (), "", (False, False), frozenset({8})),
        ((BUILT_IN_LIST, 1), ("migrations/0001.sql",), "## After the merge\n\n(destructive)\n\n`run it`",
         (True, True), frozenset({1, 5, 6, 8, 11})),
        ((BUILT_IN_LIST, 1), (), "## After the merge\n\n```\nlaunchctl kickstart -k gui/501/x\n```", (False, False),
         frozenset({1})),
        ((BUILT_IN_LIST, None), (), "", (False, False), None),
        ((BUILT_IN_LIST, 9), (), "", (False, False), None),
        ((BUILT_IN_LIST, 11), (), "", (True, True), frozenset({8, 11})),
        ((SWITCHED_LIST, 1), ("migrations/0001.sql",), "## After the merge\n\n```\nDROP TABLE notes;\n```",
         (True, True), frozenset({1, 6, 8})),
        ((SWITCHED_LIST, 2), (), "", (False, False), frozenset({2})),
        ((SWITCHED_LIST, 12), ("migrations/0001.sql",), "", (False, False), frozenset[int]()),
    ],
    ids=["item-8", "every-found-item", "a-step-that-deletes-nothing", "no-item", "item-9", "item-11",
         "items-at-auto-left-out", "quoted-item-at-auto", "own-item"],
)  # fmt: skip
def test_the_items_of_a_pr(  # noqa: PLR0913 -- one model of the five would only repeat ItemFacts
    quoted: tuple[EffectiveList, int | None],
    carried: tuple[str, ...],
    body: str,
    protected_and_binary: tuple[bool, bool],
    items: frozenset[int] | None,
) -> None:
    """`quoted` holds the project's effective list and the number of the quoted item."""
    human_list, number = quoted
    protected, binary = protected_and_binary
    facts = gate.ItemFacts(
        human_list=human_list,
        quoted_item=None if number is None else human_list.item(number),
        carried_migrations=carried,
        body=body,
        changes_a_protected_path=protected,
        carries_a_binary_file=binary,
    )
    assert gate.approval_items(facts) == items


LATER_HEAD = f"approved at 2026-09-26T13:00+03:00, head then {OLD_HEAD[:8]}, head now {HEAD[:8]}; the yes is of the PR"


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("tier", "rows", "carried", "changed", "outcome"),
    [
        ("auto", [], (), None, passed("tier auto needs no yes", "ok")),
        ("auto", [YES, HOLD], (), None, failed(
            "held since 2026-09-26T14:00+03:00; the hold stands until the human approves again", "held"
        )),
        ("human", [], (), None, failed(
            "no yes recorded for #7; once the human says yes, record the words with "
            "`yesmerge approve 7 --quote '<their message>'`",
            "want-of-yes",
        )),
        ("human", [HOLD, LATER_YES], (OWN_MIGRATION,), None, passed(
            f"approved at 2026-09-26T15:00+03:00, head then {HEAD[:8]}", "ok"
        )),
        ("human", [YES], (), None, passed(LATER_HEAD, "ok")),
        ("human", [YES], (OWN_MIGRATION,), (OWN_MIGRATION, "app/widget.py"), failed(
            f"migration files changed since the yes at {OLD_HEAD[:8]}: {OWN_MIGRATION}", "want-of-yes"
        )),
        ("human", [YES], (OWN_MIGRATION,), (DEFAULT_BRANCH_MIGRATION,), passed(LATER_HEAD, "ok")),
    ],
    ids=[
        "tier-auto",
        "held-tier-auto",
        "no-yes",
        "yes-after-hold",
        "later-head-without-a-migration",
        "own-migration-changed",
        "another-pr-s-migration-changed",
    ],
)  # fmt: skip
def test_the_approval(  # noqa: PLR0913
    tier: Tier,
    rows: list[Approval],
    carried: tuple[str, ...],
    changed: tuple[str, ...] | None,
    outcome: CheckOutcome,
) -> None:
    assert gate.approval(tier, approval_facts(rows, carried, changed)) == outcome


def challenger_answer(answer: Answer, at: datetime) -> Challenge:
    return answer_row("protected-change", protected_key("texts"), answer).model_copy(update={"id": 169, "ended_at": at})


BEFORE_THE_YES = NOW - timedelta(hours=2, minutes=30)
AFTER_THE_YES = NOW - timedelta(minutes=30)
ASK_FOR_A_YES = "ask the human for a yes on #7 and record it with `yesmerge approve 7 --quote '<their message>'`"


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("answers", "outcome"),
    [
        ([challenger_answer("change", AFTER_THE_YES)], failed(
            f"approved at 2026-09-26T13:00+03:00, head then {OLD_HEAD[:8]}; after the yes came the small-change "
            f"check's not small at 2026-09-26T14:30+03:00, answer 169; {ASK_FOR_A_YES}",
            "want-of-yes",
        )),
        ([challenger_answer("keep", AFTER_THE_YES)], passed(LATER_HEAD, "ok")),
        ([challenger_answer("change", BEFORE_THE_YES)], passed(LATER_HEAD, "ok")),
    ],
    ids=["change-after-the-yes", "keep-after-the-yes", "change-before-the-yes"],
)  # fmt: skip
def test_a_change_answer_after_the_yes_wants_a_new_yes(answers: list[Challenge], outcome: CheckOutcome) -> None:
    assert gate.approval("human", approval_facts([YES], (), (), answers=answers)) == outcome


ISSUE_YES_COVERS_NO_PR = failed(
    f"a yes on an issue covers no PR while `approve_every_pr` is true; {ASK_FOR_A_YES}", "want-of-yes"
)


@pytest.mark.usefixtures("jerusalem_time")
@pytest.mark.parametrize(
    ("tier", "rows", "issue_rows", "outcome"),
    [
        ("auto", [], [], failed(
            "tier auto, and `approve_every_pr` holds the PR for the human's yes; no yes recorded for #7; once the "
            "human says yes, record the words with `yesmerge approve 7 --quote '<their message>'`",
            "want-of-yes",
        )),
        ("auto", [YES], [], passed(LATER_HEAD, "ok")),
        ("auto", [], [(PLAN, ISSUE_YES)], ISSUE_YES_COVERS_NO_PR),
        ("human", [], [(TASK, None), (PLAN, ISSUE_YES)], ISSUE_YES_COVERS_NO_PR),
        ("auto", [YES], [(PLAN, ISSUE_HOLD)], failed(
            "issue acme/widget#50 is held since 2026-09-26T14:00+03:00; the hold stands until the human "
            "approves acme/widget#50 again",
            "held",
        )),
    ],
    ids=["tier-auto-without-a-yes", "tier-auto-own-yes", "tier-auto-issue-yes", "tier-human-issue-yes", "issue-hold"],
)  # fmt: skip
def test_approve_every_pr_needs_the_pr_s_own_yes_at_every_tier(  # noqa: PLR0913 -- one case tuple would hide the names of its four values
    tier: Tier,
    rows: list[Approval],
    issue_rows: list[tuple[IssueReference, IssueApproval | None]],
    outcome: CheckOutcome,
) -> None:
    facts = approval_facts(rows, (), None, issue_rows, approve_every_pr=True)
    assert gate.approval(tier, facts) == outcome


def evidence_check(name: str, head: str = HEAD) -> EvidenceCheck:
    return EvidenceCheck.model_validate(
        {
            "check": name,
            "passed": True,
            "detail": "ok",
            "test_command": "make test" if name == "tests" else None,
            "changed_line_coverage": 100.0 if name == "tests" else None,
            "exercised": "the page" if name == "stage_d" else None,
            "work_item_id": OWN_ITEM,
            "head_sha": head,
            "at": NOW,
        }
    )


def test_the_evidence_is_the_verdict_at_the_head_unless_the_pr_is_documentation_only() -> None:
    section = ChecksSection(precommit="make lint", tests="make test", coverage="make coverage")
    records = [evidence_check(name) for name in ("precommit", "tests", "stage_d")]
    docs = [changed("docs/plan.md"), changed("docs/specs/spec.md", "added")]
    assert gate.evidence(docs, [], None) == passed("documentation-only, 2 .md files under docs/")
    assert gate.evidence([changed("src/app.py")], records, section) == passed(
        "precommit passed, tests passed, stage_d passed"
    )
    assert gate.evidence([changed("src/app.py")], records[:2], section) == failed("missing: stage_d")


def check_run(name: str, conclusion: str | None) -> CheckRun:
    """A run that ended with `conclusion`, or a run that still runs when `conclusion` is None."""
    return CheckRun(name=name, status="in_progress" if conclusion is None else "completed", conclusion=conclusion)


CI_SECTION = ChecksSection(
    precommit="make lint", tests="make test", coverage="make coverage", ci_jobs=["tests", "platform-check"]
)
GREEN_MATRIX = [check_run("tests (ubuntu-latest)", "success"), check_run("platform-check", "success")]


@pytest.mark.parametrize(
    ("runs", "problems"),
    [
        ([*GREEN_MATRIX, check_run("tests (windows-latest)", "success"), check_run("lint", "failure")], None),
        ([*GREEN_MATRIX, check_run("tests (windows-latest)", "failure")], "tests (windows-latest) failure"),
        # A matrix entry with two values, such as one half of the Windows tests, counts for its job too.
        (
            [*GREEN_MATRIX, check_run("tests (windows-latest, 1/2)", "success")]
            + [check_run("tests (windows-latest, 2/2)", "failure")],
            "tests (windows-latest, 2/2) failure",
        ),
        (
            [check_run("tests", "skipped"), check_run("tests", "skipped"), check_run("platform-check", "success")],
            "tests skipped",
        ),
        (
            [check_run("tests", "skipped"), check_run("platform-check", "skipped")],
            "tests skipped; platform-check skipped",
        ),
        (
            [check_run("tests", "success"), check_run("platform-check (macos-latest)", None)],
            "platform-check (macos-latest) in_progress",
        ),
        (
            [check_run("tests", "success"), check_run("platform-checker", "success")],
            "the job platform-check has no run",
        ),
    ],
)
def test_each_job_of_ci_jobs_must_end_green_at_the_head(runs: list[CheckRun], problems: str | None) -> None:
    outcome = gate.ci_jobs(7, CI_SECTION, lambda: runs)
    if problems is None:
        assert outcome == passed("green at the head: tests, platform-check")
    else:
        wait = "`gh pr checks 7 --watch` waits for a queued or running job"
        assert outcome == failed(f"not green at the head: {problems}. {wait}")


def no_read() -> list[CheckRun]:
    raise AssertionError("a project that names no CI job reads no check run")


@pytest.mark.parametrize(
    "section", [None, ChecksSection(precommit="make lint", tests="make test", coverage="make coverage")]
)
def test_a_project_that_names_no_ci_job_passes_without_a_read(section: ChecksSection | None) -> None:
    assert gate.ci_jobs(7, section, no_read) == passed("[checks] ci_jobs names no job")


def test_a_pr_that_changes_a_tested_document_needs_the_evidence() -> None:
    section = ChecksSection(
        precommit="make lint", tests="make test", coverage="make coverage", tested_documents=["docs/architecture.md"]
    )
    assert gate.evidence([changed("docs/architecture.md")], [], section) == failed("missing: precommit, tests, stage_d")


@pytest.mark.parametrize(
    ("files", "documentation_only"),
    [
        ([changed("docs/plan.md"), changed("docs/old.md", "removed")], True),
        ([changed("docs/plan.MD")], True),
        ([changed("docs/plan.md", "renamed", "src/plan.py")], False),
        ([changed("docs/plan.md"), changed("CLAUDE.md")], False),
        ([changed("docs/page.html")], False),
        ([changed("documents/plan.md")], False),
        ([], False),
    ],
    ids=["added-and-removed", "upper-case-suffix", "renamed", "outside-docs", "not-markdown", "prefix-only", "empty"],
)
def test_a_documentation_only_pr(files: list[ChangedFile], documentation_only: bool) -> None:
    assert is_documentation_only(files, None) is documentation_only


@pytest.mark.parametrize(
    ("path", "documentation_only"),
    [
        ("docs/architecture.md", False),
        ("docs/reference/commands.md", False),
        ("docs/architecture-notes.md", True),
    ],
    ids=["tested-file", "under-a-tested-folder", "beside-a-tested-file"],
)
def test_a_pr_that_changes_a_tested_document_is_not_documentation_only(path: str, documentation_only: bool) -> None:
    section = ChecksSection(
        precommit="make lint",
        tests="make test",
        coverage="make coverage",
        tested_documents=["docs/architecture.md", "docs/reference/"],
    )
    files = [changed("docs/plan.md"), changed(path, "removed")]
    assert is_documentation_only(files, section) is documentation_only
    assert is_documentation_only(files, None)


PLANS_DIR = Path("docs/plans")
PLAN_PATH = "docs/plans/2026-10-27-widget-plan.md"
MANIFEST = "# Plan\n\n## Tasks\n\n```yaml\nname: widget\ntasks:\n  - id: T1\n    title: {title}\n```\n"


@pytest.mark.parametrize(
    ("plans_dir", "file", "title", "outcome"),
    [
        (None, changed(PLAN_PATH, "added"), "A slice", passed("the project names no plans_dir")),
        (PLANS_DIR, changed(PLAN_PATH), "a: b", passed("adds no task block")),
        (PLANS_DIR, changed("docs/plans/old/2026-10-27-widget-plan.md", "added"), "a: b", passed("adds no task block")),
        (PLANS_DIR, changed("docs/plans/2026-10-27-widget-design.md", "added"), None, passed("adds no task block")),
        (PLANS_DIR, changed(PLAN_PATH, "added"), "A slice", passed(f"the plan reader reads {PLAN_PATH}")),
        (PLANS_DIR, changed(PLAN_PATH, "added"), "a: b", failed(f"{PLAN_PATH} line 9: the reader cannot read the yaml: mapping values are not allowed here")),
    ],
    ids=["no-plans-dir", "modified-plan", "nested-folder", "no-manifest", "readable", "refused"],
)  # fmt: skip
def test_a_plan_that_the_pr_adds_needs_a_manifest_that_the_plan_reader_reads(  # noqa: PLR0913
    plans_dir: Path | None, file: ChangedFile, title: str | None, outcome: CheckOutcome
) -> None:
    def text_at_head(path: str) -> str:
        assert path == file.path
        return "# Design\n\nNo task list.\n" if title is None else MANIFEST.format(title=title)

    def read_facts() -> gate.ManifestFacts:
        assert plans_dir is not None
        return gate.ManifestFacts(repo="acme/widget", merge_text=str, files=[file], text_at_head=text_at_head)

    assert gate.manifest(plans_dir, read_facts) == outcome


CLOSES_31 = (
    "the title, the body or a commit message of the PR closes #31 at the merge, by a word such as `Closes`; write "
    "`Issue: #31` in its place, because YesMerge closes the issue once its work ends"
)


@pytest.mark.parametrize(
    ("body", "outcome"),
    [
        ("Closes #31", failed(CLOSES_31)),
        ("Issue: #31", passed(f"the plan reader reads {PLAN_PATH}")),
        ("Closes #32", passed(f"the plan reader reads {PLAN_PATH}")),
    ],
)
def test_a_body_may_not_close_the_parent_that_an_added_plan_names(body: str, outcome: CheckOutcome) -> None:
    plan = MANIFEST.format(title="A slice").replace("name: widget\n", "name: widget\nparent: 31\n")
    facts = gate.ManifestFacts(
        repo="acme/widget", merge_text=lambda: body, files=[changed(PLAN_PATH, "added")], text_at_head=lambda _: plan
    )
    assert gate.manifest(PLANS_DIR, lambda: facts) == outcome


@pytest.mark.parametrize(
    ("branch", "body", "outcome"),
    [
        ("backlog/31", "Closes #31", failed(CLOSES_31)),
        ("backlog/31", "Issue: #31\n\nCloses #32", passed("the merge leaves #31 open")),
        ("feature", "Closes #31", passed("not a branch of a backlog issue")),
    ],
    ids=["closes-its-issue", "names-its-issue", "no-backlog-branch"],
)
def test_the_body_of_a_backlog_pr_may_not_close_its_issue(branch: str, body: str, outcome: CheckOutcome) -> None:
    assert gate.issue_stays_open("acme/widget", branch, lambda: body) == outcome


def test_the_migrations_are_the_files_the_glob_matches_that_the_pr_does_not_remove() -> None:
    files = [
        changed("database/schema_migrations/0042_add.py", "added"),
        changed("database/schema_migrations/0041_old.py", "removed"),
        changed("database/schema_migrations/README.md"),
        changed("database/schema_migrations/nested/0043.py"),
        changed("database/schema_migrations/0040_first.py"),
    ]
    assert gate.carried_migrations(files, MIGRATIONS) == (
        "database/schema_migrations/0040_first.py",
        "database/schema_migrations/0042_add.py",
    )
    assert gate.carried_migrations(files, None) == ()


def delivery(stage: DeliveryStep, **changes: object) -> DeliveryFacts:
    """An open delivery of the other work item 2, PR #702, unless `changes` says otherwise."""
    merged = stage != DeliveryStep.PREPARED
    return DeliveryFacts.model_validate(
        {
            "id": 1,
            "work_item_id": 2,
            "evaluated_head": "a" * 40,
            "stage": stage,
            "merge_sha": "e" * 40 if merged else None,
            "merged_at": NOW if merged else None,
            "deployed_at": None,
            "verification": None,
            "note": None,
            "closed_at": None,
            "owner_pid": None,
            "owner_started_at": None,
            "migration_files": ["database/schema_migrations/0041_old.py"],
            "pr_number": 702,
            "branch": "other",
            "outcome": None,
        }
        | changes
    )


CARRIED = ("database/schema_migrations/0042_add.py",)


@pytest.mark.parametrize(
    ("carried", "deliveries", "outcome"),
    [
        ((), [delivery(DeliveryStep.MERGED)], passed("no migration")),
        (CARRIED, [], passed("1 migration file(s)")),
        (CARRIED, [delivery(DeliveryStep.DEPLOYED)], failed(
            "the delivery of #702 has not applied database/schema_migrations/0041_old.py; "
            "another migration merges after it"
        )),
        (CARRIED, [delivery(DeliveryStep.PREPARED)], failed(
            "the delivery of #702 has not applied database/schema_migrations/0041_old.py; "
            "another migration merges after it"
        )),
        (CARRIED, [delivery(DeliveryStep.MIGRATED)], passed("1 migration file(s)")),
        (CARRIED, [delivery(DeliveryStep.MERGED, closed_at=NOW)], passed("1 migration file(s)")),
        (CARRIED, [delivery(DeliveryStep.MERGED, migration_files=[])], passed("1 migration file(s)")),
        (CARRIED, [delivery(DeliveryStep.MERGED, migration_files=None)], passed("1 migration file(s)")),
    ],
    ids=["none", "carried", "owed-merged", "owed-before-the-merge", "applied", "closed", "no-files", "imported"],
)  # fmt: skip
def test_a_migration_waits_for_another_pr_s_apply(
    carried: tuple[str, ...], deliveries: list[DeliveryFacts], outcome: CheckOutcome
) -> None:
    assert gate.migrations(MIGRATIONS, carried, deliveries) == outcome


def test_the_migrations_check_of_a_project_without_a_migration_glob_says_that_it_names_none() -> None:
    owed = [delivery(DeliveryStep.MERGED)]
    assert gate.migrations(None, (), owed) == passed("the project names no [deliver] migrations")


def pull_request(  # noqa: PLR0913
    state: PullRequestState = "OPEN", mergeable: Mergeable = "MERGEABLE", *, draft: bool = False, base: str = "main"
) -> PullRequest:
    return PullRequest(
        number=7,
        title="PR 7",
        body="",
        state=state,
        draft=draft,
        head_branch="feature",
        head_sha=HEAD,
        base_branch=base,
        labels=(),
        mergeable=mergeable,
        merge_state="CLEAN",
        merge_sha="e" * 40 if state == "MERGED" else None,
        merged_at=NOW if state == "MERGED" else None,
        author="acme",
        author_role="OWNER",
    )


def with_merge_state(merge_state: MergeState) -> PullRequest:
    """An open PR without conflicts, whose merge state of GitHub is `merge_state`."""
    return pull_request().model_copy(update={"merge_state": merge_state})


@pytest.mark.parametrize(
    ("answer", "unsettled_passes", "outcome"),
    [
        (pull_request(), False, passed("GitHub would merge it")),
        (pull_request("MERGED", "UNKNOWN"), False, passed("merged")),
        (pull_request("MERGED", base="feature-x"), False, failed(
            "targets feature-x, not main; merging it would deploy nothing"
        )),
        (pull_request("CLOSED", "MERGEABLE"), False, failed("closed; a PR that is not open cannot merge")),
        (pull_request(draft=True), False, failed("a draft; GitHub refuses to merge one")),
        (pull_request(mergeable="CONFLICTING"), True, failed(
            "GitHub reports conflicts with the default branch; update the branch"
        )),
        (pull_request(mergeable="UNKNOWN"), False, failed(
            "GitHub has not settled the mergeability; run the gate again in a moment"
        )),
        (pull_request(mergeable="UNKNOWN"), True, passed("GitHub would merge it")),
        (with_merge_state("BLOCKED"), False, failed(
            "a rule of main blocks the merge, such as a required check that has not passed or not started"
        )),
        (with_merge_state("BEHIND"), False, failed(
            "a rule of main needs the branch up to date with main; update the branch"
        )),
        (with_merge_state("UNSTABLE"), False, passed("GitHub would merge it")),
    ],
    ids=[
        "mergeable", "merged", "other-base", "closed", "draft", "conflicting", "unsettled", "unsettled-on-the-board",
        "blocked-by-a-rule", "behind", "unstable",
    ],
)  # fmt: skip
def test_whether_github_would_merge_the_pr(answer: PullRequest, unsettled_passes: bool, outcome: CheckOutcome) -> None:
    assert gate.mergeable(answer, "main", unsettled_passes=unsettled_passes) == outcome


@pytest.mark.parametrize(
    ("deliveries", "blocks"),
    [
        ([], False),
        ([delivery(DeliveryStep.DEPLOYED)], True),
        ([delivery(DeliveryStep.PREPARED)], False),
        ([delivery(DeliveryStep.VERIFIED)], False),
    ],
    ids=["none", "blocking", "not-merged", "verified"],
)
def test_another_pr_s_blocking_delivery_holds_the_merge(deliveries: list[DeliveryFacts], blocks: bool) -> None:
    outcome = gate.previous_delivery(deliveries)
    assert outcome.passed is not blocks


def test_the_blocking_delivery_names_its_step_and_the_ways_out() -> None:
    assert gate.previous_delivery([delivery(DeliveryStep.DEPLOYED)]) == failed(
        "the delivery of #702 blocks at step 2; finish it with `yesmerge deliver 702`, "
        'or resolve it with `yesmerge resolve 702 --reason "<why>"`'
    )


ESCAPE_INTAKE = 'Tier: auto — criterion 1: "a bug with a confirmed cause"'


@pytest.mark.parametrize(
    ("line", "repair", "outcome"),
    [
        (
            "Escape. Introduced by PR 366. Cause no-test.",
            None,
            failed(
                f"`Escape. Introduced by PR 366. Cause no-test.` reads as neither form; the escape line reads {FORMS}"
            ),
        ),
        (
            "",
            "backlog issue 402 carries the label escape",
            failed(
                f"backlog issue 402 carries the label escape, so the PR is an escape PR and needs an escape line: {FORMS}"
            ),
        ),
        (
            "Escape. Introduced by PR 402. Should have been caught by stage D. Review missed. Cause no-test.",
            "backlog issue 402 carries the label escape",
            failed("the line names the PR itself, and a PR cannot have caused the defect that the PR repairs"),
        ),
        (
            "Escape. Introduced by PR 365. Should have been caught by stage D. Review missed. Cause no-test.",
            "backlog issue 402 carries the label escape",
            failed("the line names #365, which is closed, not merged"),
        ),
        ("", None, passed("not an escape PR")),
        (
            "Escape. None.",
            "backlog issue 402 carries the label log-error",
            passed("no merged PR caused the defect"),
        ),
        (
            "Escape. Introduced by PR 366. Should have been caught by stage D. Review missed. Cause failure-path.",
            "backlog issue 402 carries the label escape",
            passed("introduced by #366, stage D, cause failure-path, review missed"),
        ),
        (
            "Escape. Introduced by PR acme/gadget#12. Should have been caught by stage D. Review missed. Cause no-test.",
            "backlog issue 402 carries the label escape",
            passed("introduced by acme/gadget#12, stage D, cause no-test, review missed"),
        ),
        (
            "Escape. Introduced by PR Acme/Widget#366. Should have been caught by stage D. Review missed. Cause no-test.",
            "backlog issue 402 carries the label escape",
            failed("the line names Acme/Widget, this repository; write `#366`"),
        ),
        (
            "Escape. Introduced by PR 366. Should have been caught by stage D. "
            "Review declined https://github.com/Acme/Widget/pull/366#discussion_r1. Cause no-test.",
            "backlog issue 402 carries the label escape",
            passed(
                "introduced by #366, stage D, cause no-test, "
                "review declined https://github.com/Acme/Widget/pull/366#discussion_r1"
            ),
        ),
        (
            "Escape. Introduced by PR 366. Should have been caught by stage D. "
            "Review declined https://github.com/acme/gadget/pull/366#discussion_r1. Cause no-test.",
            "backlog issue 402 carries the label escape",
            failed("the URL of the finding names acme/gadget, and the causing PR is of acme/widget"),
        ),
    ],
    ids=[
        "problem",
        "repair-without-line",
        "names-itself",
        "named-pr-not-merged",
        "no-repair-no-line",
        "none",
        "valid",
        "other-repository",
        "this-repository-by-name",
        "finding-of-this-repository",
        "finding-of-another-repository",
    ],
)
def test_escape_line(line: str, repair: str | None, outcome: CheckOutcome) -> None:
    states: dict[int, PullRequestState] = {365: "CLOSED", 366: "MERGED"}
    facts = EscapeFacts(
        repo="acme/widget",
        pr=402,
        body=f"{ESCAPE_INTAKE}\n{line}\n\nWhat the PR repairs.",
        repair_reason=lambda: repair,
        state_of=states.__getitem__,
    )
    assert escape_line_check(facts) == outcome


def test_a_refused_delivery_names_each_failed_check_with_its_detail_cut() -> None:
    checks = (
        GateCheck(name="intake_line", passed=True, detail="Tier: auto"),
        GateCheck(name="mergeable", passed=False, detail="a draft; GitHub refuses to merge one"),
        GateCheck(name="evidence", passed=False, detail="word " * 100),
    )
    result = GateResult(pr=7, head=HEAD, tier="auto", passed=False, checks=checks)
    mergeable, evidence = gate.refused_checks(result).split(" | ")
    assert mergeable == "mergeable: a draft; GitHub refuses to merge one"
    assert evidence.startswith("evidence: word word")
    assert evidence.endswith("…")
    assert len(evidence) <= len("evidence: ") + gate.REFUSAL_DETAIL_WIDTH
