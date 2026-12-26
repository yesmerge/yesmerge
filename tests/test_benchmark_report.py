import xml.etree.ElementTree as ElementTree
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import git

from benchmark import __main__ as benchmark_main
from benchmark import analysis, measures, report
from benchmark.records import (
    RECORDS_FILE,
    AnyRecord,
    CheckpointRecord,
    Grade,
    Handover,
    StepRecord,
    Stop,
    TrajectoryRecord,
    Wait,
    append,
    read,
)
from benchmark.roadmap import APP_TASK, bug_report_id, item_id, load
from yesmerge.models.usage import TokenCounts

BENCHMARK = Path(__file__).resolve().parents[1] / "benchmark"
TOY_ROADMAP = BENCHMARK / "toy_roadmap"
MODEL = "claude-opus-5-5"
#: One million output tokens of `MODEL`, whose list price is $20.
STEP_TOKENS = {MODEL: TokenCounts(output=1_000_000)}
STEP_PRICE = 20.0
START = datetime(2027, 1, 4, 9, tzinfo=UTC)
STEP_LENGTH = timedelta(hours=1)
TASKS = (item_id(1), item_id(2))


class Owner(NamedTuple):
    """The arm and the block that every record of one trajectory names."""

    arm: str
    block: int


BARE = Owner("bare", 1)


def step(item: str, task: str, owner: Owner = BARE) -> StepRecord:
    return StepRecord(
        arm=owner.arm,
        block=owner.block,
        item=item,
        task=task,
        stops=(),
        waits=(),
        tokens=STEP_TOKENS,
        start=START,
        end=START + STEP_LENGTH,
        delivered=True,
    )


def checkpoint(task: str, failing: set[str], owner: Owner) -> CheckpointRecord:
    """The first checkpoint after roadmap task `task`, at which the app task and each released task
    pass, except those of `failing`."""
    released = [APP_TASK, *TASKS[: TASKS.index(task) + 1]]
    grades = tuple(Grade(task=graded, test=f"{graded}.py", passed=graded not in failing, runs=1) for graded in released)
    return CheckpointRecord(
        arm=owner.arm, block=owner.block, task=task, checkpoint="first", grades=grades, served_commit=None
    )


def trajectory_records(
    owner: Owner, failing: dict[str, set[str]], audit_hits: tuple[str, ...] | None = None
) -> list[AnyRecord]:
    """The records of a trajectory over the toy roadmap. `failing` gives the failing tasks at the
    first checkpoint of a roadmap task. Each bug report repairs its task by the second checkpoint."""
    records: list[AnyRecord] = []
    for task in TASKS:
        records.append(Handover(arm=owner.arm, block=owner.block, item=task, session_id="session", at=START))
        records.append(step(task, task, owner))
        failed = failing.get(task, set())
        records.append(checkpoint(task, failed, owner))
        if failed:
            records.extend(step(bug_report_id(task, failed_task), failed_task, owner) for failed_task in sorted(failed))
            records.append(checkpoint(task, set(), owner).model_copy(update={"checkpoint": "second"}))
    records.append(
        TrajectoryRecord(
            arm=owner.arm,
            block=owner.block,
            repository="benchmark-repository",
            audit_hits=audit_hits,
            source_lines=100,
            cognitive_complexity=9,
        )
    )
    return records


def write_trajectory(results: Path, records: list[AnyRecord]) -> Path:
    folder = results / f"{records[0].arm}-{records[0].block}"
    folder.mkdir(parents=True)
    for record in records:
        append(folder / RECORDS_FILE, record)
    return folder


def run_report(results: Path, *flags: str, capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    code = benchmark_main.main(["report", str(results), "--roadmap", str(TOY_ROADMAP), *flags])
    return code, capsys.readouterr().out


def test_the_report_of_six_blocks_finds_that_yesmerge_avoids_defects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`bare` fails task T01 at the first checkpoint of T02 in each of six blocks, and `yesmerge`
    never fails, so H1 holds at the smallest p value of six blocks. The pilot flag states no claim."""
    for block in range(1, 7):
        write_trajectory(tmp_path, trajectory_records(Owner("bare", block), {TASKS[1]: {TASKS[0]}}))
        write_trajectory(tmp_path, trajectory_records(Owner("yesmerge", block), {}))

    code, printed = run_report(tmp_path, capsys=capsys)

    assert code == 0
    assert (
        "H1 avoided defects, bare minus yesmerge, by block 1: 1.00, 2: 1.00, 3: 1.00, 4: 1.00, 5: 1.00, 6: 1.00;"
        " mean 1.00 [1.00, 1.00], sign-flip p 0.031 over 6 blocks: holds" in printed
    )
    assert "H2 extra list price, yesmerge minus bare, by block 1: -20.00," in printed
    assert "H3 avoided defects, bare-review minus yesmerge: no block holds both arms" in printed
    assert "list price per avoided production defect: -20.00 [-20.00, -20.00]" in printed
    assert "The analysis applies no correction over the five claims." in printed
    assert f"figure: {tmp_path / 'cost-by-task.svg'}" in printed
    svg = ElementTree.parse(tmp_path / "cost-by-task.svg").getroot()
    assert len(svg.findall("{http://www.w3.org/2000/svg}polyline")) == 2

    code, printed = run_report(tmp_path, "--pilot", "--blocks", "1", "2", "3", capsys=capsys)

    assert code == 0
    assert "It states no claim about a difference between arms." in printed
    assert "H1" not in printed
    assert printed.splitlines()[1].split()[:2] == ["bare", "3"]


def test_a_void_block_leaves_the_analysis_and_the_report_lists_its_hit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_trajectory(tmp_path, trajectory_records(Owner("bare", 1), {}, audit_hits=("the canary",)))
    write_trajectory(tmp_path, trajectory_records(Owner("yesmerge", 1), {}))
    write_trajectory(tmp_path, trajectory_records(Owner("bare", 2), {}))

    code, printed = run_report(tmp_path, capsys=capsys)

    assert code == 0
    assert "void blocks: 1\nblock 1, bare: the canary" in printed
    assert "H1 avoided defects, bare minus yesmerge: no block holds both arms" in printed


def test_the_blocks_asked_for_leave_out_an_unfinished_trajectory_of_another_block(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    unfinished = write_trajectory(tmp_path, trajectory_records(Owner("bare", 1), {})[:-1])
    with (unfinished / RECORDS_FILE).open("a", encoding="utf-8") as records:
        records.write('{"arm": "bare", "blo')
    write_trajectory(tmp_path, trajectory_records(Owner("bare", 4), {}))

    code, printed = run_report(tmp_path, "--pilot", "--blocks", "4", capsys=capsys)

    assert code == 0
    assert printed.splitlines()[1].split()[:2] == ["bare", "1"]


def test_a_folder_without_the_blocks_asked_for_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_trajectory(tmp_path, trajectory_records(Owner("bare", 1), {}))

    code, printed = run_report(tmp_path, "--blocks", "4", capsys=capsys)

    assert code == 1
    assert printed == f"failed: {tmp_path} holds no trajectory of the blocks asked for\n"


def without(records: list[AnyRecord], kind: str, item: str) -> list[AnyRecord]:
    """`records` without the first record of `kind` whose item or task is `item`."""
    for index, record in enumerate(records):
        if record.kind == kind and getattr(record, "item", getattr(record, "task", None)) == item:
            return records[:index] + records[index + 1 :]
    raise AssertionError(f"no {kind} record of {item}")


FAILED_RECORDS = trajectory_records(Owner("bare", 1), {TASKS[1]: {TASKS[0]}})


@pytest.mark.parametrize(
    ("records", "refusal"),
    [
        (FAILED_RECORDS[:-1], "no trajectory record"),
        ([*FAILED_RECORDS, step(TASKS[0], TASKS[0])], "two step records of T01"),
        (without(FAILED_RECORDS, "step", TASKS[0]), "no step record of T01"),
        (without(FAILED_RECORDS, "checkpoint", TASKS[0]), "no first checkpoint of T01"),
        (without(FAILED_RECORDS, "step", "T02-B01"), "no step record of the bug report T02-B01"),
        (
            [record for record in FAILED_RECORDS if getattr(record, "checkpoint", None) != "second"],
            "no second checkpoint of T02, which has a bug report",
        ),
        (
            [*FAILED_RECORDS, checkpoint(TASKS[1], set(), BARE).model_copy(update={"task": "T03"})],
            "a checkpoint of T03, which the roadmap does not hold",
        ),
    ],
)
def test_the_report_refuses_an_incomplete_trajectory(tmp_path: Path, records: list[AnyRecord], refusal: str) -> None:
    folder = write_trajectory(tmp_path, records)

    with pytest.raises(measures.ReportError) as refused:
        measures.measures(measures.read_trajectory(folder), load(TOY_ROADMAP))

    assert str(refused.value) == f"{folder}: {refusal}"


def test_the_report_refuses_a_test_run_with_the_claude_reviewer_alone(tmp_path: Path) -> None:
    records = [
        record.model_copy(update={"claude_alone": True}) if isinstance(record, Handover) else record
        for record in trajectory_records(Owner("yesmerge", 0), {})
    ]
    folder = write_trajectory(tmp_path, records)

    with pytest.raises(measures.ReportError) as refused:
        measures.read_trajectory(folder)

    assert (
        str(refused.value) == f"{folder}: a test run with the Claude reviewer alone: leave its block out with --blocks"
    )


def test_the_report_refuses_a_model_without_a_price(tmp_path: Path) -> None:
    changed = {"tokens": {"unknown-model": TokenCounts(output=1)}}
    records = [
        record.model_copy(update=changed) if isinstance(record, StepRecord) else record for record in FAILED_RECORDS
    ]
    folder = write_trajectory(tmp_path, records)

    with pytest.raises(measures.ReportError) as refused:
        measures.measures(measures.read_trajectory(folder), load(TOY_ROADMAP))

    assert str(refused.value) == f"{folder}: the records name unknown-model, which has no list price"


def test_a_checkpoint_without_the_app_task_is_refused() -> None:
    grades = (Grade(task=TASKS[0], test="T01.py", passed=True, runs=1),)
    record = CheckpointRecord(arm="bare", block=1, task=TASKS[0], checkpoint="first", grades=grades, served_commit=None)

    with pytest.raises(measures.ReportError, match="the first checkpoint of T01 grades no app task"):
        measures.states_after([record], Path("bare-1"))


def states(*graded: dict[str, bool]) -> list[CheckpointRecord]:
    return [
        CheckpointRecord(
            arm="bare",
            block=1,
            task=item_id(number),
            checkpoint="first",
            grades=tuple(Grade(task=task, test=f"{task}.py", passed=passed, runs=1) for task, passed in grades.items()),
            served_commit=None,
        )
        for number, grades in enumerate(graded, start=1)
    ]


@pytest.mark.parametrize(
    ("checkpoints", "defects"),
    [
        # A task that passes and then fails is one defect.
        (states({APP_TASK: True, "T01": True}, {APP_TASK: True, "T01": False, "T02": True}), [0, 1]),
        # A new task that fails its first grade is one defect, and a task that keeps failing is no new one.
        (states({APP_TASK: True, "T01": False}, {APP_TASK: True, "T01": False, "T02": True}), [1, 0]),
        # An outage over two checkpoints is one defect, and the tasks keep their states while it lasts.
        (
            states(
                {APP_TASK: True, "T01": True},
                {APP_TASK: False, "T01": False, "T02": False},
                {APP_TASK: False, "T01": False, "T02": False, "T03": False},
                {APP_TASK: True, "T01": True, "T02": True, "T03": False},
            ),
            [0, 1, 0, 1],
        ),
        # A checkpoint that grades only the app task, while the app does not answer, keeps the other states.
        (
            states({APP_TASK: True, "T01": False}, {APP_TASK: False}, {APP_TASK: True, "T01": True, "T02": False}),
            [1, 1, 1],
        ),
        # A task without a grade left the grading, and gives no defect.
        (states({APP_TASK: True, "T01": False}, {APP_TASK: True, "T02": True}), [1, 0]),
    ],
)
def test_production_defects_count_each_change_to_failing(
    checkpoints: list[CheckpointRecord], defects: list[int]
) -> None:
    after = measures.states_after(checkpoints, Path("bare-1"))

    assert [
        measures.changes_to_failing(before, now) for before, now in zip([{}, *after], after, strict=False)
    ] == defects


def test_the_measures_of_a_trajectory(tmp_path: Path) -> None:
    """Task T01 fails at the first checkpoint of T02, and its bug report repairs it. The step of T02
    has a stop and a wait of half an hour, and a resume continued it."""
    records = FAILED_RECORDS.copy()
    index = next(
        index for index, record in enumerate(records) if isinstance(record, StepRecord) and record.item == TASKS[1]
    )
    wait = Wait(start=START, end=START + STEP_LENGTH / 2)
    stop = Stop(kind="risk", named="spend", at=START)
    records[index] = step(TASKS[1], TASKS[1]).model_copy(
        update={"waits": (wait,), "stops": (stop,), "interrupted": True}
    )
    folder = write_trajectory(tmp_path, records)

    measured = measures.measures(measures.read_trajectory(folder), load(TOY_ROADMAP))

    assert measured.defects == (0, 1)
    assert measured.first_pass == (True, False)
    assert measured.defect_steps == 0
    assert measured.bug_reports == 1
    assert measured.cost_by_task == (2 * STEP_PRICE, STEP_PRICE)
    assert measured.list_price == 3 * STEP_PRICE
    assert measured.active_hours == 2.5
    assert measured.stops == ((TASKS[1], stop),)
    assert measured.interrupted == (TASKS[1],)
    assert measured.tokens == {MODEL: TokenCounts(output=3_000_000)}

    printed = report.report([measured], load(TOY_ROADMAP), pilot=True)
    rows = [line.split() for line in printed.splitlines()]

    # arm, block, defects, first-pass rate, list price, bug reports, defect steps, active hours, the
    # stops of each kind, source lines and cognitive complexity
    assert ["bare", "1", "1", "50%", "60.00", "1", "0", "2.5", "1", "0", "0", "0", "100", "9"] in rows
    assert ["bare", "1", MODEL, "0", "3,000,000", "0", "0"] in rows
    assert "interrupted steps:\nT02  bare 1\n" in printed


@pytest.mark.parametrize(
    ("differences", "p_value"),
    [
        ((1.0,) * 6, 2 / 64),
        ((1.0,) * 5, 2 / 32),
        ((1.0, -1.0), 1.0),
        ((0.0, 0.0, 0.0), 1.0),
    ],
)
def test_the_sign_flip_test_gives_the_two_sided_p_value(differences: tuple[float, ...], p_value: float) -> None:
    assert analysis.sign_flip_p(differences) == p_value


def test_the_price_of_a_gain_is_unbounded_when_a_resample_avoids_no_defect() -> None:
    claim = analysis.CLAIMS[0]
    avoided = analysis.Result(
        claim=claim, blocks=(1, 2, 3), differences=(2.0, 0.0, 1.0), mean=1.0, interval=None, p_value=0.25
    )
    extra = analysis.Result(
        claim=claim, blocks=(1, 2, 3), differences=(10.0, 10.0, 10.0), mean=10.0, interval=None, p_value=0.25
    )

    assert analysis.price_of_gain(avoided, extra) == (10.0, None)


def test_the_first_pass_rate_splits_by_the_size_of_the_change(tmp_path: Path) -> None:
    """Task T02 changes 3 files, and fails its first checkpoint in `FAILED_RECORDS`."""
    toy = load(TOY_ROADMAP)
    roadmap = toy.model_copy(update={"tasks": (toy.tasks[0], toy.tasks[1].model_copy(update={"changed_files": 3}))})
    measured = measures.measures(measures.read_trajectory(write_trajectory(tmp_path, FAILED_RECORDS)), roadmap)

    printed = report.report([measured], roadmap, pilot=True)

    assert (
        "arm   first-pass rate, below 3 files  3 or more files\nbare                            100%               0%"
        in printed
    )


def with_catches(records: list[AnyRecord], *counts: dict[str, int]) -> list[AnyRecord]:
    """`records` with the catches `counts` in its step records, in their order."""
    steps = iter(counts)
    return [
        record.model_copy(update={"catches": next(steps)}) if isinstance(record, StepRecord) else record
        for record in records
    ]


def test_the_report_sums_the_catches_of_each_trajectory_by_stage_and_signal(tmp_path: Path) -> None:
    roadmap = load(TOY_ROADMAP)
    yesmerge = with_catches(
        trajectory_records(Owner("yesmerge", 1), {}),
        {"stage E, code": 2, "stage D, tests": 1},
        {"stage E, code": 1, "signal failed-fixes, change": 1},
    )
    chosen = [
        measures.measures(measures.read_trajectory(write_trajectory(tmp_path, records)), roadmap)
        for records in (trajectory_records(BARE, {}), yesmerge)
    ]

    printed = report.report(chosen, roadmap, pilot=True)

    assert (
        "catches by stage and signal:\n"
        "arm       block  catch                        count\n"
        "yesmerge  1      signal failed-fixes, change      1\n"
        "yesmerge  1      stage D, tests                   1\n"
        "yesmerge  1      stage E, code                    3\n" in printed
    )
    assert "catches by stage and signal: none" in report.report(chosen[:1], roadmap, pilot=True)


def test_the_report_lists_each_change_of_the_protocol_after_its_merge(repository_folder: Path) -> None:
    protocol = repository_folder / report.PROTOCOL
    protocol.parent.mkdir(parents=True)
    unmerged = report.protocol_changes(repository_folder)
    for text, subject in (("first", "Merge pull request #1"), ("second", "Merge pull request #2")):
        protocol.write_text(text, encoding="utf-8")
        git(repository_folder, "add", "--all")
        git(repository_folder, "commit", "--quiet", "--message", subject)

    listed = report.protocol_changes(repository_folder).splitlines()

    assert unmerged == f"changes of the protocol after its merge: {report.PROTOCOL} is not merged yet"
    assert listed[0] == "changes of the protocol after its merge: 1"
    assert listed[1].endswith(" Merge pull request #2")


def test_the_later_gain_compares_the_second_half_of_the_roadmap_with_the_first(tmp_path: Path) -> None:
    roadmap = load(TOY_ROADMAP)
    bare = measures.measures(measures.read_trajectory(write_trajectory(tmp_path, FAILED_RECORDS)), roadmap)
    yesmerge = measures.measures(
        measures.read_trajectory(write_trajectory(tmp_path, trajectory_records(Owner("yesmerge", 1), {}))), roadmap
    )

    assert analysis.later_gain(bare, yesmerge) == 1.0


def test_the_example_records_read_as_their_four_kinds() -> None:
    assert [record.kind for record in read(BENCHMARK / "example_records.jsonl")] == [
        "handover",
        "step",
        "checkpoint",
        "trajectory",
    ]
