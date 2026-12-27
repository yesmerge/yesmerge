"""`benchmark report`: the measures of every trajectory of a results folder, the paired analysis of
the claims over the blocks, and the figure of the cost by task.

A block counts as void when the audit of one of its trajectories has a hit. The analysis leaves
out each void block, and the report lists it with its hits. The report of the pilot gives every
measure and states no claim."""

import statistics
from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import get_args

from benchmark.analysis import AVOIDED_CLAIM, CLAIMS, PRICE_CLAIM, Block, Result, analysed, price_of_gain
from benchmark.figure import cost_by_task_figure
from benchmark.measures import Measures, measures, read_trajectory
from benchmark.records import RECORDS_FILE, Record, StopKind
from benchmark.roadmap import Roadmap
from yesmerge.origins import command

#: The file of the figure, in the results folder.
FIGURE_FILE = "cost-by-task.svg"
#: A roadmap task of this many changed files or more counts as a large change.
LARGE_CHANGE_FILES = 3
ARM_ORDER = ("bare", "bare-review", "skills", "yesmerge")
STOP_KINDS: tuple[StopKind, ...] = get_args(StopKind)
#: The protocol document, relative to the checkout, whose changes after its merge the report lists.
PROTOCOL = "docs/benchmark/protocol.md"
#: How long the read of the protocol's history may take.
GIT_SECONDS = 60
#: The line under the catches, because a count of the cycle database grades no head.
CATCHES_NOTE = "A catch does not show that the head before its fix failed a hidden test."


def read_measures(results: Path, roadmap: Roadmap, blocks: Sequence[int]) -> list[Measures]:
    """The measures of each trajectory in a folder of `results`, by block and arm. `blocks` names the
    blocks to read, every block when empty. The block of a folder is the block of its first record,
    so a folder of another block cannot refuse the report."""
    found = [
        measures(read_trajectory(records.parent), roadmap)
        for records in sorted(results.glob(f"*/{RECORDS_FILE}"))
        if not blocks or _block_of(records) in blocks
    ]
    return sorted(found, key=lambda trajectory: (trajectory.block, _arm_rank(trajectory.arm)))


def _block_of(records: Path) -> int:
    """The block of the first line of the file `records`, read alone, so that a torn last line of a
    trajectory that still runs cannot refuse the report."""
    with records.open(encoding="utf-8") as file:
        return Record.model_validate_json(file.readline()).block


def report(chosen: Sequence[Measures], roadmap: Roadmap, pilot: bool) -> str:
    """The text of the report on the trajectories `chosen`. The report of the pilot states no claim."""
    void = _void_blocks(chosen)
    counted = [trajectory for trajectory in chosen if trajectory.block not in void]
    by_arm = _by_arm(counted)
    sections = [
        _arm_table(by_arm),
        _no_claim() if pilot else _claims(counted),
        _trajectory_table(chosen),
        _tokens(chosen),
        _catches(chosen),
        _first_pass_by_size(by_arm, roadmap),
        _stops(chosen),
        _interrupted(chosen),
        _void_list(chosen, void),
    ]
    return "\n\n".join(sections) + "\n"


def figure(chosen: Sequence[Measures]) -> str:
    """The SVG image of the cost by task, with the mean of each arm over the blocks that are not void."""
    void = _void_blocks(chosen)
    by_arm = _by_arm([trajectory for trajectory in chosen if trajectory.block not in void])
    return cost_by_task_figure({arm: _mean_costs(trajectories) for arm, trajectories in by_arm.items()})


def _void_blocks(chosen: Sequence[Measures]) -> set[int]:
    return {trajectory.block for trajectory in chosen if trajectory.void}


def _by_arm(counted: Sequence[Measures]) -> dict[str, list[Measures]]:
    arms = sorted({trajectory.arm for trajectory in counted}, key=_arm_rank)
    return {arm: [trajectory for trajectory in counted if trajectory.arm == arm] for arm in arms}


def _arm_rank(arm: str) -> int:
    return ARM_ORDER.index(arm) if arm in ARM_ORDER else len(ARM_ORDER)


def _table(header: Sequence[str], rows: Sequence[Sequence[str]], names: int = 1) -> str:
    """A text table: the first `names` columns aligned left, every other column aligned right."""
    widths = [max(len(cell) for cell in column) for column in zip(header, *rows, strict=True)]
    return "\n".join(
        "  ".join(
            cell.ljust(width) if index < names else cell.rjust(width)
            for index, (cell, width) in enumerate(zip(line, widths, strict=True))
        )
        for line in (header, *rows)
    )


def _arm_table(by_arm: dict[str, list[Measures]]) -> str:
    header = ("arm", "trajectories", "production defects", "list price", "active hours", "stops", "first-pass rate")
    rows = [
        (
            arm,
            str(len(trajectories)),
            f"{_mean(trajectories, lambda one: sum(one.defects)):.1f}",
            f"{_mean(trajectories, lambda one: one.list_price):.2f}",
            f"{_mean(trajectories, lambda one: one.active_hours):.1f}",
            f"{_mean(trajectories, lambda one: len(one.stops)):.1f}",
            f"{_mean(trajectories, _first_pass_rate):.0%}",
        )
        for arm, trajectories in by_arm.items()
    ]
    return _table(header, rows)


def _mean(trajectories: Sequence[Measures], measure: Callable[[Measures], float]) -> float:
    return statistics.fmean(measure(trajectory) for trajectory in trajectories)


def _first_pass_rate(trajectory: Measures) -> float:
    return statistics.fmean(trajectory.first_pass)


def _no_claim() -> str:
    return "This is the report of the pilot. It states no claim about a difference between arms."


def _claims(counted: Sequence[Measures]) -> str:
    blocks: defaultdict[int, dict[str, Measures]] = defaultdict(dict)
    for trajectory in counted:
        blocks[trajectory.block][trajectory.arm] = trajectory
    paired: list[Block] = [blocks[block] for block in sorted(blocks)]
    results = {claim.name: analysed(claim, paired) for claim in CLAIMS}
    lines = [_claim_line(claim.name, claim.statement, results[claim.name]) for claim in CLAIMS]
    lines.append("The analysis applies no correction over the five claims.")
    avoided, extra = results[AVOIDED_CLAIM], results[PRICE_CLAIM]
    if avoided is not None and extra is not None and avoided.holds:
        price, interval = price_of_gain(avoided, extra)
        lines.append(f"list price per avoided production defect: {price:.2f} {_interval(interval)}")
    return "\n".join(lines)


def _claim_line(name: str, statement: str, result: Result | None) -> str:
    if result is None:
        return f"{name} {statement}: no block holds both arms"
    verdict = "holds" if result.holds else "the benchmark did not show the claim"
    by_block = ", ".join(
        f"{block}: {value:.2f}" for block, value in zip(result.blocks, result.differences, strict=True)
    )
    return (
        f"{name} {statement}, by block {by_block}; mean {result.mean:.2f} {_interval(result.interval)},"
        f" sign-flip p {result.p_value:.3f} over {len(result.differences)} blocks: {verdict}"
    )


def _interval(interval: tuple[float, float] | None) -> str:
    """An interval as `[low, high]`, or the note that a resample left it unbounded."""
    if interval is None:
        return "[unbounded, because a resample avoids no defect]"
    return f"[{interval[0]:.2f}, {interval[1]:.2f}]"


def _trajectory_table(chosen: Sequence[Measures]) -> str:
    header = (
        "arm",
        "block",
        "defects",
        "first-pass rate",
        "list price",
        "bug reports",
        "defect steps",
        "active hours",
        *(f"{kind} stops" for kind in STOP_KINDS),
        "source lines",
        "cognitive complexity",
    )
    rows = [
        (
            one.arm,
            str(one.block),
            str(sum(one.defects)),
            f"{_first_pass_rate(one):.0%}",
            f"{one.list_price:.2f}",
            str(one.bug_reports),
            str(one.defect_steps),
            f"{one.active_hours:.1f}",
            *(str(sum(1 for _, stop in one.stops if stop.kind == kind)) for kind in STOP_KINDS),
            "-" if one.source_lines is None else str(one.source_lines),
            str(one.cognitive_complexity),
        )
        for one in chosen
    ]
    return _table(header, rows)


def _tokens(chosen: Sequence[Measures]) -> str:
    """The tokens of each trajectory, by model and class."""
    header = ("arm", "block", "model", "input", "output", "cache write", "cache read")
    rows = [
        (
            one.arm,
            str(one.block),
            model,
            *(f"{count:,}" for count in (counts.input, counts.output, counts.cache_write, counts.cache_read)),
        )
        for one in chosen
        for model, counts in sorted(one.tokens.items())
    ]
    return _table(header, rows, names=3)


def _catches(chosen: Sequence[Measures]) -> str:
    """The catches of the cycle of each trajectory, by stage and by signal, which only the arm
    `yesmerge` records."""
    rows = [
        (one.arm, str(one.block), catch, str(count)) for one in chosen for catch, count in sorted(one.catches.items())
    ]
    if not rows:
        return "catches by stage and signal: none"
    table = _table(("arm", "block", "catch", "count"), rows, names=3)
    return "\n".join(["catches by stage and signal:", table, CATCHES_NOTE])


def _first_pass_by_size(by_arm: dict[str, list[Measures]], roadmap: Roadmap) -> str:
    """The first-pass rate of each arm over the small changes and over the large changes."""
    small = [index for index, task in enumerate(roadmap.tasks) if task.changed_files < LARGE_CHANGE_FILES]
    large = [index for index, task in enumerate(roadmap.tasks) if task.changed_files >= LARGE_CHANGE_FILES]
    header = ("arm", f"first-pass rate, below {LARGE_CHANGE_FILES} files", f"{LARGE_CHANGE_FILES} or more files")
    rows = [
        (
            arm,
            *(
                _share([one.first_pass[index] for one in trajectories for index in indexes])
                for indexes in (small, large)
            ),
        )
        for arm, trajectories in by_arm.items()
    ]
    return _table(header, rows)


def _share(passes: Sequence[bool]) -> str:
    return f"{statistics.fmean(passes):.0%}" if passes else "-"


def _stops(chosen: Sequence[Measures]) -> str:
    stops = sorted(
        ((item, one, stop) for one in chosen for item, stop in one.stops),
        key=lambda entry: (entry[0], _arm_rank(entry[1].arm), entry[1].block),
    )
    lines = [f"{item}  {one.arm} {one.block}  {stop.kind}: {stop.named}" for item, one, stop in stops]
    return "\n".join(["stops by task and arm:", *lines]) if lines else "stops by task and arm: none"


def _interrupted(chosen: Sequence[Measures]) -> str:
    """Each step that a resume continued, whose active time can miss the work of the arm while no
    driver ran."""
    lines = [f"{item}  {one.arm} {one.block}" for one in chosen for item in one.interrupted]
    return "\n".join(["interrupted steps:", *lines]) if lines else "interrupted steps: none"


def _void_list(chosen: Sequence[Measures], void: set[int]) -> str:
    hits = [f"block {one.block}, {one.arm}: {'; '.join(one.audit_hits or ())}" for one in chosen if one.void]
    return "\n".join([f"void blocks: {len(void)}", *hits])


def _mean_costs(trajectories: Sequence[Measures]) -> list[float]:
    return [statistics.fmean(costs) for costs in zip(*(one.cost_by_task for one in trajectories), strict=True)]


def protocol_changes(repository: Path) -> str:
    """The commits of the first-parent history of `repository` that changed the protocol after the
    commit that added it, such as the merge of each pull request."""
    log = ["git", "-C", str(repository), "log", "--first-parent", "--reverse", "--format=%h %s", "--", PROTOCOL]
    commits = command.run(log, GIT_SECONDS).splitlines()
    if not commits:
        return f"changes of the protocol after its merge: {PROTOCOL} is not merged yet"
    return "\n".join([f"changes of the protocol after its merge: {len(commits) - 1}", *commits[1:]])
