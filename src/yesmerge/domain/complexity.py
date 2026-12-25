"""The numbers a work item's complexity checkpoints give: the ladder of deltas, the alarms, the
forecast note, the cost of one review fix, and the two orders that follow from them, a simplification
pass and an escalation. Nothing here is stored. Each number comes from the
rows on each read. A row's delta is the sum over the source files of its `per_file`, each file at the
head against the same file at the merge base."""

from collections.abc import Callable, Sequence

from pydantic import Field

from yesmerge.domain.measurement import is_test_path
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.models.complexity import (
    GATE_KINDS,
    AlarmNumbers,
    ComplexityCheckpoint,
    FileChange,
    FileTotals,
)
from yesmerge.models.tier_changes import Tier

#: The mark that starts every warning line of a checkpoint.
WARNING_MARK = "⚠ "

#: The net source lines since the approved head, in either direction, beyond which stage E reruns
#: after the human's requested changes.
STAGE_E_RERUN_NET_LINES = 50

#: The growth in source cognitive complexity of one review fix at which the fix's finding is escalated.
ESCALATION_COGNITIVE_GROWTH = 5

#: The source cognitive delta of the newest feature row at which a PR is high-risk. A high-risk PR
#: escaped in 25.3% of the cases, against 7.0% of all PRs, by section 2.7 of the dated
#: report `2026-11-14-review-improvement.md` in the maintainer's private repository.
HIGH_RISK_FEATURE_DELTA = 10

#: The end of the label of the review_round checkpoint after a simplification pass over the review fixes.
SIMPLIFIED_SUFFIX = "-simplified"

#: The size counts of the source files that the line of one review fix names, by their unit.
_FIX_SIZES: tuple[tuple[str, Callable[[FileTotals], int | None]], ...] = (
    ("lines", lambda file: file.lines),
    ("functions", lambda file: file.functions),
    ("classes", lambda file: file.classes),
    ("parameters", lambda file: file.parameters),
)
#: The complexity numbers of the source files that the line of one review fix names, by their unit.
_FIX_COMPLEXITY: tuple[tuple[str, Callable[[FileTotals], int | None]], ...] = (
    ("cognitive", lambda file: file.cognitive),
    ("cyclomatic (src)", lambda file: file.cyclomatic),
)


def cohort(rows: Sequence[ComplexityCheckpoint]) -> list[ComplexityCheckpoint]:
    """The rows at the merge base of the newest feature or review_round row. A rebase or a merge of
    the default branch moves the merge base, and rows at two bases measure two different trees."""
    gate_rows = [row for row in rows if row.kind in GATE_KINDS]
    if not gate_rows:
        raise YesMergeError(
            "no feature or review_round checkpoint; run `yesmerge complexity checkpoint --kind feature`"
        )
    return [row for row in rows if row.base_sha == gate_rows[-1].base_sha]


def source_changes(row: ComplexityCheckpoint, test_paths: Sequence[str]) -> list[FileChange]:
    """The changes of the row's source files, which `test_paths` tells from its test files. The
    reader's `test_paths` decide the split, and not those of the checkpoint that recorded the row."""
    return [change for path, change in row.per_file.items() if not is_test_path(path, test_paths)]


def cognitive_delta(row: ComplexityCheckpoint, test_paths: Sequence[str]) -> int:
    """The row's head − merge base in source cognitive complexity."""
    return sum(change.head.cognitive - change.base.cognitive for change in source_changes(row, test_paths))


def built_lines_of(row: ComplexityCheckpoint, test_paths: Sequence[str]) -> int | None:
    """The net source lines the row's head added to its merge base, or None when a source file of the
    row lacks the count."""
    return _source_growth(row, test_paths, lambda file: file.lines)


def built_code_lines_of(row: ComplexityCheckpoint, test_paths: Sequence[str]) -> int | None:
    """The net code lines the row's head added to its merge base, or None when a source file of the
    row lacks the count, such as on a row recorded before YesMerge counted code lines."""
    return _source_growth(row, test_paths, lambda file: file.code_lines)


def _source_growth(
    row: ComplexityCheckpoint, test_paths: Sequence[str], count: Callable[[FileTotals], int | None]
) -> int | None:
    """What the row's head added to its merge base in `count`, summed over the row's source files, or
    None when a source file of the row lacks the count."""
    growth = 0
    for change in source_changes(row, test_paths):
        base, head = count(change.base), count(change.head)
        if base is None or head is None:
            return None
        growth += head - base
    return growth


class Ladder(FrozenModel):
    """The checkpoints of a work item at one merge base, and the deltas between them."""

    #: The feature and review_round rows, the oldest first.
    gate_rows: tuple[ComplexityCheckpoint, ...] = Field(min_length=1)
    #: The glob patterns of `[project] test_paths`, which tell a test file of `per_file` from a source file.
    test_paths: tuple[str, ...]

    @classmethod
    def of(cls, rows: Sequence[ComplexityCheckpoint], test_paths: Sequence[str]) -> Ladder:
        """The ladder of the cohort of `rows`, which are ordered by their record time."""
        gate_rows = tuple(row for row in cohort(rows) if row.kind in GATE_KINDS)
        return cls(gate_rows=gate_rows, test_paths=tuple(test_paths))

    @property
    def head(self) -> ComplexityCheckpoint:
        """The newest feature or review_round row."""
        return self.gate_rows[-1]

    def delta(self, row: ComplexityCheckpoint) -> int:
        """The row's head − merge base in source cognitive complexity."""
        return cognitive_delta(row, self.test_paths)

    @property
    def budget_operand(self) -> int:
        """The head's source cognitive complexity against its merge base, file by file: the whole cost of
        the PR, review fixes included."""
        return self.delta(self.head)

    @property
    def feature_delta(self) -> int | None:
        """What the newest feature row cost against its merge base, or None without a feature row."""
        feature = self._feature
        return None if feature is None else self.delta(feature)

    @property
    def high_risk(self) -> bool:
        """Whether the newest feature row raised the source cognitive complexity by
        `HIGH_RISK_FEATURE_DELTA` or more."""
        feature = self.feature_delta
        return feature is not None and feature >= HIGH_RISK_FEATURE_DELTA

    @property
    def round_deltas(self) -> list[int] | None:
        """Each review round against the row before it, the feature row for the first. None when
        rounds exist without a feature row, since nothing then separates feature from review cost."""
        feature, rounds = self._feature, self._rounds
        if not rounds:
            return []
        if feature is None:
            return None
        previous = [feature, *rounds[:-1]]
        return [self.delta(row) - self.delta(before) for before, row in zip(previous, rounds, strict=True)]

    @property
    def review_total(self) -> int | None:
        """What the review rounds after the newest feature row cost together. None when rounds exist
        without a feature row."""
        feature, rounds = self._feature, self._rounds
        if feature is None:
            return None if rounds else 0
        return self.delta(rounds[-1]) - self.delta(feature) if rounds else 0

    @property
    def fix_ratio(self) -> float | None:
        """Review total ÷ feature delta, or None when either is unknown or the feature added nothing."""
        feature, review = self.feature_delta, self.review_total
        if feature is None or review is None or feature <= 0:
            return None
        return review / feature

    @property
    def feature_lines(self) -> int | None:
        """The net source lines the newest feature row added to its merge base, or None without a
        feature row or without the count."""
        feature = self._feature
        return None if feature is None else built_lines_of(feature, self.test_paths)

    @property
    def review_lines(self) -> int | None:
        """The net source lines the review rounds after the newest feature row added together, 0
        without a round, or None when the count of the feature row or of the newest round is
        unavailable."""
        rounds = self._rounds
        if not rounds:
            return 0
        feature, newest = self.feature_lines, built_lines_of(rounds[-1], self.test_paths)
        return None if feature is None or newest is None else newest - feature

    @property
    def _feature(self) -> ComplexityCheckpoint | None:
        """The newest feature row. Rounds before it belong to work that stage C redid."""
        return next((row for row in reversed(self.gate_rows) if row.kind == "feature"), None)

    @property
    def _rounds(self) -> list[ComplexityCheckpoint]:
        """The review_round rows after the newest feature row, or every one without a feature row."""
        feature = self._feature
        start = 0 if feature is None else self.gate_rows.index(feature) + 1
        return [row for row in self.gate_rows[start:] if row.kind == "review_round"]


def ladders_at_each_checkpoint(rows: Sequence[ComplexityCheckpoint], test_paths: Sequence[str]) -> list[Ladder]:
    """The ladder at each feature or review_round row of `rows`, in record order, of the rows up to
    that row, so that the row is the head of its ladder."""
    return [Ladder.of(rows[: index + 1], test_paths) for index, row in enumerate(rows) if row.kind in GATE_KINDS]


def delta_text(rows: Sequence[ComplexityCheckpoint], test_paths: Sequence[str]) -> str:
    """Head − baseline in source cognitive complexity, as the history shows it, or why there is none."""
    if not any(row.kind in GATE_KINDS for row in rows):
        return "no checkpoint"
    delta = Ladder.of(rows, test_paths).budget_operand
    return f"{delta:+d}" if delta else "0"


def current_tier(tiers: Sequence[Tier]) -> Tier | None:
    """The tier of a work item: its newest tier row, or None when it has none."""
    return tiers[-1] if tiers else None


def budget_warning(ladder: Ladder, tier: Tier | None, auto_budget: int) -> str | None:
    """The warning of a tier-auto head over the tier-auto budget, at every checkpoint over it."""
    if tier != "auto" or ladder.budget_operand <= auto_budget:
        return None
    return (
        f"{WARNING_MARK}head − baseline {ladder.budget_operand:+d} cognitive — over the tier-auto budget of {auto_budget}: "
        "run a simplification pass and record the head again before merging"
    )


def alarms(ladder: Ladder, tier: Tier | None, numbers: AlarmNumbers) -> list[str]:
    """The review-fix alarm and the size smell this ladder fires. Neither blocks anything."""
    found = [review_fix_alarm(ladder, numbers), None if tier is None else _size_smell(ladder, tier, numbers)]
    return [text for text in found if text is not None]


def stage_e_rerun_lines(rows: Sequence[ComplexityCheckpoint], approved_head: str, test_paths: Sequence[str]) -> str:
    """Two lines: the net source lines that the head of the ladder of `rows` added since the approved
    head, each head against its own merge base, so that a merge of the default branch counts no line,
    and whether stage E reruns after the human's requested changes: yes when the count is more than
    +`STAGE_E_RERUN_NET_LINES` or fewer than -`STAGE_E_RERUN_NET_LINES`, or when the count is
    unavailable. The count is unavailable when no feature or review_round row measured the approved
    head."""
    approved = next((row for row in reversed(rows) if row.kind in GATE_KINDS and row.head_sha == approved_head), None)
    built_then = None if approved is None else built_lines_of(approved, test_paths)
    built_now = built_lines_of(Ladder.of(rows, test_paths).head, test_paths)
    named = f"net source lines since the approved head {approved_head[:8]}"
    if built_then is None or built_now is None:
        return (
            f"{named}: unavailable, no feature or review_round checkpoint counted the source lines of the "
            "approved head and of the newest head\nstage E reruns: yes, the count is unavailable"
        )
    net = built_now - built_then
    limit = STAGE_E_RERUN_NET_LINES
    if abs(net) > limit:
        verdict = f"yes, {net:+d} is more than +{limit} or fewer than -{limit}"
    else:
        verdict = f"no, {net:+d} is within +{limit} and -{limit}"
    return f"{named}: {net:+d}\nstage E reruns: {verdict}"


def overruns_forecast(built: int, forecast: int, overrun_multiple: float) -> bool:
    """Whether the built code lines reach the multiple of the forecast. Against a forecast of 0, any growth does."""
    return built > 0 if forecast == 0 else built / forecast >= overrun_multiple


def forecast_note(ladder: Ladder, forecast: int, overrun_multiple: float) -> str:
    """The net code lines the head added to the baseline, against the task's forecast."""
    built = built_code_lines_of(ladder.head, ladder.test_paths)
    if built is None:
        return f"forecast {forecast} code lines, built unavailable"
    overrun = overruns_forecast(built, forecast, overrun_multiple)
    if forecast == 0:
        line = f"forecast 0 code lines, built {built:+d}"
        return f"{WARNING_MARK}{line} — any growth past a forecast of 0" if overrun else line
    ratio = built / forecast
    shown = f"{ratio:.2f}"
    if ratio < overrun_multiple <= float(shown):
        shown = f"<{overrun_multiple:.2f}"
    line = f"forecast {forecast} code lines, built {built:+d} ({shown}x)"
    return f"{WARNING_MARK}{line} — at or above {overrun_multiple:g}x" if overrun else line


def fix_growth(before: ComplexityCheckpoint, after: ComplexityCheckpoint, test_paths: Sequence[str]) -> str:
    """What one review fix moved: the size counts of the Python source files and the lines of the
    files other than Python, which grow only when text is added, and the two complexity numbers,
    which also fall when code is split. Each number of the source files is the growth of `after`
    against its merge base less the growth of `before` against the same merge base, file by file. So
    a change of what YesMerge measures between the two rows, such as a folder that it stops
    measuring, moves no number."""

    def source_move(unit: str, count: Callable[[FileTotals], int | None]) -> tuple[int | None, int | None, str]:
        return _source_growth(before, test_paths, count), _source_growth(after, test_paths, count), unit

    moves = [
        *(source_move(unit, count) for unit, count in _FIX_SIZES),
        (before.other_line_growth, after.other_line_growth, "lines in files other than Python"),
        *(source_move(unit, count) for unit, count in _FIX_COMPLEXITY),
    ]
    return ", ".join(
        f"unavailable {unit}" if old is None or new is None else f"{new - old:+d} {unit}" for old, new, unit in moves
    )


def escalation_line(before: ComplexityCheckpoint, after: ComplexityCheckpoint, test_paths: Sequence[str]) -> str | None:
    """The order to escalate the finding of one review fix that raises the source cognitive complexity
    by `ESCALATION_COGNITIVE_GROWTH` or more, file by file against the merge base of both rows."""
    if cognitive_delta(after, test_paths) - cognitive_delta(before, test_paths) < ESCALATION_COGNITIVE_GROWTH:
        return None
    return (
        f"escalate the finding: the fix raises the source cognitive complexity by {ESCALATION_COGNITIVE_GROWTH} or more"
    )


def simplification_pass_line(ladder: Ladder, numbers: AlarmNumbers) -> str | None:
    """The order to run one simplification pass over the review fixes, when the review fixes added
    source lines and more than the feature added, or when the review-fix alarm fires. Only a
    review_round head gets the order, and not one whose label ends in `SIMPLIFIED_SUFFIX`, which
    already follows a pass."""
    label = ladder.head.label
    if ladder.head.kind != "review_round" or label.endswith(SIMPLIFIED_SUFFIX):
        return None
    review, feature = ladder.review_lines, ladder.feature_lines
    outgrown = review is not None and feature is not None and review > max(feature, 0)
    if not outgrown and review_fix_alarm(ladder, numbers) is None:
        return None
    return (
        "run one simplification pass over the review fixes, then run the checkpoint again with "
        f"`--kind review_round --label {label}{SIMPLIFIED_SUFFIX}`"
    )


def high_risk_line(ladder: Ladder) -> str | None:
    """The mark of a high-risk PR, whose round 2 of stage E reviews the fixes of round 1, or None
    for any other PR."""
    if not ladder.high_risk:
        return None
    return (
        f"high-risk PR: the feature raised the source cognitive complexity by {ladder.feature_delta:+d}, "
        f"{HIGH_RISK_FEATURE_DELTA} or more, so round 2 of stage E runs when round 1 holds an accepted finding "
        "of any score"
    )


def is_high_risk(rows: Sequence[ComplexityCheckpoint], test_paths: Sequence[str]) -> bool:
    """Whether the ladder of `rows` marks a high-risk PR. Rows without a feature or review_round row
    mark none."""
    return any(row.kind in GATE_KINDS for row in rows) and Ladder.of(rows, test_paths).high_risk


def review_fix_alarm(ladder: Ladder, numbers: AlarmNumbers) -> str | None:
    """Review fixes at or above the floor that cost more than the ratio of the feature, or any such
    fixes after a feature that added nothing. A cost that cannot be split never alarms."""
    review, feature = ladder.review_total, ladder.feature_delta
    if review is None or feature is None or review < numbers.review_fix_floor:
        return None
    if feature <= 0:
        return (
            f"{WARNING_MARK}review fixes cost {review:+d} cognitive (ratio n/a — the feature added none) — "
            f"at or above the floor of {numbers.review_fix_floor}"
        )
    if review <= numbers.review_fix_ratio * feature:
        return None
    return (
        f"{WARNING_MARK}review fixes cost {review:+d} cognitive ({review / feature:.0%} of the feature) — "
        f"at or above the floor of {numbers.review_fix_floor} and past {numbers.review_fix_ratio:.0%}"
    )


def _size_smell(ladder: Ladder, tier: Tier, numbers: AlarmNumbers) -> str | None:
    """A tier-human PR whose head − baseline reaches the size smell, told at the checkpoint that
    crosses it and not again until the PR drops below it and climbs back."""
    operands = [ladder.delta(row) for row in ladder.gate_rows]
    if tier != "human" or not operands or operands[-1] < numbers.size_smell:
        return None
    if len(operands) > 1 and operands[-2] >= numbers.size_smell:
        return None
    return (
        f"{WARNING_MARK}head − baseline {operands[-1]:+d} cognitive — at or above the size smell "
        f"of {numbers.size_smell} for tier {tier}"
    )
