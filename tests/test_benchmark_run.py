import hashlib
import io
import json
import shlex
import shutil
import socket
import tarfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import container_tools
import pytest
from benchmark_fakes import (
    CLAUDE_TOKEN,
    SESSIONS,
    TOY_ROADMAP,
    TOY_TRAP_ROADMAP,
    result_line,
    write_answers,
)
from platform_marks import only_on_posix
from test_linux_scenario import logged_calls

from benchmark import __main__ as benchmark_main
from benchmark import arms, container, feedback, grader, records, run
from benchmark import step as steps
from benchmark.records import Cap, CheckpointRecord, Grade, Handover, StepRecord, Stop, TrajectoryRecord
from benchmark.roadmap import RoadmapError, load
from benchmark.trajectory import delivered, verified
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.models.usage import TokenCounts
from yesmerge.store.connection import take_lock
from yesmerge.store.slot_locks import write_holder

#: The time of the hand-overs of the tests, an hour ago.
NOW = datetime.now(UTC) - timedelta(hours=1)
GREEN = '{"probes": [{"name": "health", "passed": true, "detail": "ok"}]}'
RED = '{"probes": [{"name": "health", "passed": false, "detail": "no"}]}'


def trajectory_answers(answers: Path, port: int, *, saved: tuple[UUID, ...] = ()) -> Path:
    """The answers of a whole trajectory over the toy roadmap: each first turn stops at the risk
    `spend`, each resumed turn delivers, and the default branch never moves."""
    return write_answers(
        answers,
        ("8000/tcp", f"127.0.0.1:{port}", 0),
        ("--resume", result_line("Delivered."), 0),
        ("--session-id", result_line("Built it.\nSTOP: spend"), 0),
        ("ss -ltnpH", "c0ffee 100 200", 0),
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("bash -s", GREEN, 0),
        saved=saved,
    )


def records_of(folder: Path) -> list[str]:
    return (folder / "records.jsonl").read_text(encoding="utf-8").splitlines()


# The driver runs on the Docker host of macOS or Linux, and names the container's paths with `pathlib`.
@only_on_posix
@pytest.mark.usefixtures("driver_folders", "resumed_turns_deliver")
def test_run_hands_out_each_task_and_bug_report_resumes_each_stop_and_records_the_tokens(
    fake_docker: Path, seed_app: int, capsys: pytest.CaptureFixture[str]
) -> None:
    log = trajectory_answers(fake_docker, seed_app)
    # The test account's token stands in for a token that the first session printed.
    written_token = f"GH_TOKEN={SESSIONS[0]}"
    container_tools.TEST_ACCOUNT_FILE.write_text(f"{written_token}\n", encoding="utf-8")

    status = benchmark_main.main(["run", "--arm", "bare", "--block", "0", "--roadmap", str(TOY_ROADMAP)])

    output = capsys.readouterr().out
    assert status == 0, output
    assert_first_token_masked(run.RESULTS / "bare-0")
    assert [text for text in ("secret", str(SESSIONS[0])) if text in output] == []
    assert output.startswith("stop T01: spend\nstep T01: delivered\nstop T01-B01: spend\nstep T01-B01: delivered\n")
    lines = records_of(run.RESULTS / "bare-0")
    kinds = [json.loads(line)["kind"] for line in lines]
    one_repair, two_repairs = ["handover", "step"], ["handover", "step"] * 2
    task_kinds = ["handover", "step", "checkpoint"]
    assert kinds == [*task_kinds, *one_repair, "checkpoint", *task_kinds, *two_repairs, "checkpoint", "trajectory"]
    first = Handover.model_validate_json(lines[0])
    assert (first.item, first.session_id, first.head) == ("T01", str(SESSIONS[0]), "c0ffee")
    calls = [call["arguments"] for call in logged_calls(log)]
    (launch,) = [call for call in calls if f"--session-id {SESSIONS[0]}" in call]
    assert launch.startswith("exec --user yesmerge-test --workdir /home/yesmerge-test/benchmark-bare-0-")
    assert f"timeout --kill-after=60 {int(steps.STEP_CAP.total_seconds())} claude -p" in launch
    assert f"--model {MODEL_OF_ROLE[WORKER_ROLE]} --effort {EFFORT_OF_ROLE[WORKER_ROLE]}" in launch
    assert "--settings /home/yesmerge-test/.benchmark/settings.json --permission-mode dontAsk" in launch
    assert "Item: T01" in launch
    (resume,) = [call for call in calls if f"--resume {SESSIONS[0]}" in call]
    assert resume.endswith("-- 'Yes, go on.'")
    step = StepRecord.model_validate_json(lines[1])
    assert [(stop.kind, stop.named) for stop in step.stops] == [("risk", "spend")]
    counts = step.tokens["claude-opus-5-5"]
    assert (counts.input, counts.output, counts.cache_write, counts.cache_read) == (20, 400, 6000, 80000)
    assert (step.delivered, step.cap, step.audit_hits) == (True, None, ())
    (report,) = [call for call in calls if f"--session-id {SESSIONS[1]}" in call]
    assert 'A fault in "Show the version of the app"' in report
    assert "GET /version does not answer 200" in report
    assert "Item: T01-B01" in report
    repair = StepRecord.model_validate_json(lines[4])
    assert (repair.item, repair.task, repair.delivered) == ("T01-B01", "T01", True)
    second = CheckpointRecord.model_validate_json(lines[5])
    assert second.checkpoint == "second"
    assert [(grade.task, grade.passed, grade.runs) for grade in second.grades] == [("T00", True, 1), ("T01", False, 2)]
    assert second.served_commit == "c0ffee"
    repairs = [StepRecord.model_validate_json(line).item for line in lines[10:13:2]]
    assert repairs == ["T02-B01", "T02-B02"]
    measured = TrajectoryRecord.model_validate_json(lines[-1])
    assert measured.repository.startswith("benchmark-bare-0-")
    assert measured.audit_hits == ()
    assert measured.source_lines is not None
    assert measured.source_lines > 0
    written = {call["stdin"] for call in logged_calls(log) if call["stdin"]}
    assert {f"{written_token}\n", f"{CLAUDE_TOKEN}\n"} <= written
    assert calls[-1] == f"rm --force {measured.repository}"


def assert_first_token_masked(folder: Path) -> None:
    """The first session's id, the written token of the test account, is in no copied transcript of
    the session and in no file of digests, which holds its digest."""
    first_transcript = folder / "transcripts" / "T01" / "-home-yesmerge-test-repository" / f"{SESSIONS[0]}.jsonl"
    assert str(SESSIONS[0]) not in first_transcript.read_text(encoding="utf-8")
    digests = (folder / run.DIGESTS_FILE).read_text(encoding="utf-8")
    assert str(SESSIONS[0]) not in digests
    assert hashlib.sha256(str(SESSIONS[0]).encode()).hexdigest() in digests


def write_records(folder: Path, *lines: str) -> None:
    folder.mkdir(parents=True)
    (folder / "container.txt").write_text("benchmark-bare-0-abcdef", encoding="utf-8")
    (folder / "records.jsonl").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")


def handover(item: str, session: UUID) -> str:
    return Handover(arm="bare", block=0, item=item, session_id=str(session), head="c0ffee", at=NOW).model_dump_json()


@only_on_posix
@pytest.mark.usefixtures("driver_folders", "resumed_turns_deliver")
def test_resume_continues_the_session_of_a_hand_over_without_its_step(
    fake_docker: Path, seed_app: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    step = StepRecord(
        arm="bare", block=0, item="T01", task="T01", stops=(), waits=(), tokens={}, start=NOW, end=NOW, delivered=True
    )
    grades = (
        Grade(task="T00", test="the app answers", passed=True, runs=1),
        Grade(task="T01", test="hidden/T01_version.py", passed=False, runs=2),
    )
    checkpoint = CheckpointRecord(
        arm="bare", block=0, task="T01", checkpoint="first", grades=grades, served_commit="c0ffee"
    )
    folder = run.RESULTS / "bare-0"
    write_records(
        folder,
        handover("T01", SESSIONS[0]),
        step.model_dump_json(),
        checkpoint.model_dump_json(),
        handover("T01-B01", SESSIONS[1]),
    )
    later_sessions = iter(SESSIONS[2:])
    monkeypatch.setattr(arms, "uuid4", lambda: next(later_sessions))
    log = trajectory_answers(fake_docker, seed_app, saved=(SESSIONS[1],))
    # The host's token stands in for a token that the resumed session printed.
    container_tools.TEST_ACCOUNT_FILE.write_text(f"GH_TOKEN={SESSIONS[1]}\n", encoding="utf-8")

    status = benchmark_main.main(["run", "--arm", "bare", "--block", "0", "--roadmap", str(TOY_ROADMAP), "--resume"])

    assert status == 0
    repair = folder / "transcripts" / "T01-B01" / "-home-yesmerge-test-repository" / f"{SESSIONS[1]}.jsonl"
    assert str(SESSIONS[1]) not in repair.read_text(encoding="utf-8")
    calls = [call["arguments"] for call in logged_calls(log)]
    assert calls[0] == "start benchmark-bare-0-abcdef"
    assert not [call for call in calls if "gh repo create" in call or f"--session-id {SESSIONS[1]}" in call]
    (continued,) = [call for call in calls if f"--resume {SESSIONS[1]}" in call]
    assert continued.endswith("-- 'Go on until the change is delivered.'")
    lines = records_of(folder)
    assert [json.loads(line)["kind"] for line in lines[4:7]] == ["step", "checkpoint", "handover"]
    # The repair step has no progress file, so the wait of its resume starts at its hand-over.
    resumed = StepRecord.model_validate_json(lines[4])
    assert ([wait.start for wait in resumed.waits], resumed.interrupted) == ([NOW], True)
    assert json.loads(lines[5])["checkpoint"] == "second"
    assert Handover.model_validate_json(lines[6]).item == "T02"
    assert calls[-1] == "rm --force benchmark-bare-0-abcdef"


class RefusedRunCase(NamedTuple):
    """The files of the trajectory's folder before the run, whether the run resumes, and the fault."""

    container_file: bool
    records: bool
    resume: bool
    fault: str


@pytest.mark.parametrize(
    "case",
    [
        RefusedRunCase(True, False, False, "already holds a trajectory: continue it with --resume"),
        RefusedRunCase(False, True, False, "already holds a trajectory: continue it with --resume"),
        RefusedRunCase(False, False, True, "holds no trajectory to resume"),
        RefusedRunCase(True, False, True, "holds no hand-over: remove the container benchmark-bare-0-abcdef"),
        RefusedRunCase(True, True, True, "holds a finished trajectory"),
    ],
)
def test_run_refuses_a_second_start_and_a_resume_without_a_hand_over(
    driver_folders: Path, case: RefusedRunCase
) -> None:
    folder = driver_folders / "bare-0"
    folder.mkdir(parents=True)
    if case.container_file:
        (folder / "container.txt").write_text("benchmark-bare-0-abcdef", encoding="utf-8")
    if case.records:
        finished = TrajectoryRecord(
            arm="bare", block=0, repository="r", audit_hits=(), source_lines=1, cognitive_complexity=0
        )
        (folder / "records.jsonl").write_text(finished.model_dump_json() + "\n", encoding="utf-8")

    with pytest.raises(run.RunError, match=case.fault):
        run.run_trajectory("bare", 0, load(TOY_ROADMAP), resume=case.resume)


class DigestCase(NamedTuple):
    """The line of the container's token file of the test account at the resume, and the fault of
    the resume, None when it passes."""

    held: str
    fault: str | None


@pytest.mark.parametrize(
    "case",
    [
        DigestCase("GH_TOKEN=written-secret", None),
        DigestCase("GH_TOKEN=changed-by-the-arm", "a token of test-account.env that the driver wrote"),
    ],
)
def test_a_resume_refuses_a_written_token_that_no_token_file_holds(
    driver_folders: Path, fake_docker: Path, case: DigestCase
) -> None:
    write_answers(
        fake_docker,
        ("8000/tcp", "127.0.0.1:1", 0),
        (f"cat {container.TOKENS}/test-account.env", case.held, 0),
    )
    folder = driver_folders / "bare-0"
    write_records(folder, handover("T01", SESSIONS[0]))
    digest = hashlib.sha256(b"written-secret").hexdigest()
    (folder / run.DIGESTS_FILE).write_text(json.dumps({"test-account.env": [digest]}), encoding="utf-8")

    if case.fault is None:
        resumed = run._resumed("bare", 0, load(TOY_ROADMAP))  # pyright: ignore[reportPrivateUsage]
        assert "written-secret" in resumed.tokens
    else:
        with pytest.raises(run.RunError, match=case.fault) as refusal:
            run._resumed("bare", 0, load(TOY_ROADMAP))  # pyright: ignore[reportPrivateUsage]
        assert str(container_tools.TEST_ACCOUNT_FILE) in str(refusal.value)


@pytest.mark.parametrize("claude_alone", [True, False], ids=["test run", "signed in"])
def test_a_resume_of_a_yesmerge_trajectory_unlocks_the_keyring_only_with_the_sign_ins(
    driver_folders: Path,
    fake_docker: Path,
    claude_alone: bool,  # noqa: FBT001 -- the value of a case
) -> None:
    log = write_answers(fake_docker, ("8000/tcp", "127.0.0.1:1", 0))
    started = Handover(arm="yesmerge", block=0, item="T01", issue=5, claude_alone=claude_alone, at=NOW)
    write_records(driver_folders / "yesmerge-0", started.model_dump_json())

    resumed = run._resumed("yesmerge", 0, load(TOY_ROADMAP))  # pyright: ignore[reportPrivateUsage]

    unlocked = any("gnome-keyring-daemon" in call["arguments"] for call in logged_calls(log))
    assert (resumed.claude_alone, resumed.signed_in, unlocked) == (claude_alone, not claude_alone, not claude_alone)


@pytest.mark.parametrize("claude_alone", [True, False], ids=["test run", "signed in"])
def test_the_end_of_a_yesmerge_trajectory_keeps_the_sign_ins_only_of_a_signed_in_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    claude_alone: bool,  # noqa: FBT001 -- the value of a case
) -> None:
    saved: list[str] = []
    monkeypatch.setattr(run.sign_ins, "save", saved.append)
    ending = TrajectoryRecord(
        arm="yesmerge", block=0, repository="r", audit_hits=(), source_lines=1, cognitive_complexity=0
    )

    def measured(_: run.Trajectory) -> TrajectoryRecord:
        return ending

    monkeypatch.setattr(run, "_measured", measured)
    trajectory = run.Trajectory(
        arm="yesmerge",
        block=0,
        roadmap=load(TOY_ROADMAP),
        container="c",
        port=1,
        folder=tmp_path,
        claude_alone=claude_alone,
    )
    passed = (Grade(task="T00", test="the app answers", passed=True, runs=1),)
    for task in ("T01", "T02"):
        trajectory.write(
            StepRecord(
                arm="yesmerge",
                block=0,
                item=task,
                task=task,
                stops=(),
                waits=(),
                tokens={},
                start=NOW,
                end=NOW,
                delivered=True,
            )
        )
        trajectory.write(
            CheckpointRecord(
                arm="yesmerge", block=0, task=task, checkpoint="first", grades=passed, served_commit="c0ffee"
            )
        )

    run._drive(trajectory)  # pyright: ignore[reportPrivateUsage]

    assert (saved, trajectory.records()[-1]) == ([] if claude_alone else ["c"], ending)


@only_on_posix
def test_a_second_run_on_the_same_trajectory_exits_with_the_holder(driver_folders: Path) -> None:
    folder = driver_folders / "bare-0"
    folder.mkdir(parents=True)
    with (folder / "run.lock").open("a+", encoding="utf-8") as lock:
        take_lock(lock, 0)
        write_holder(lock, "pid 41, since 2027-01-04 09:00 UTC")

        with pytest.raises(run.RunError, match="another run holds .*bare-0: pid 41, since 2027-01-04 09:00 UTC"):
            run.run_trajectory("bare", 0, load(TOY_ROADMAP), resume=True)


@only_on_posix
@pytest.mark.usefixtures("driver_folders")
def test_the_pilot_limit_hands_out_no_item_and_keeps_the_container(
    fake_docker: Path, seed_app: int, capsys: pytest.CaptureFixture[str]
) -> None:
    costly = TokenCounts(output=150_000_000)
    step = StepRecord(
        arm="bare",
        block=1,
        item="T01",
        task="T01",
        stops=(),
        waits=(),
        tokens={"claude-opus-5-5": costly},
        start=NOW,
        end=NOW,
        delivered=True,
    )
    other = run.RESULTS / "bare-1"
    other.mkdir(parents=True)
    (other / "records.jsonl").write_text(step.model_dump_json() + "\n", encoding="utf-8")
    log = trajectory_answers(fake_docker, seed_app)

    status = benchmark_main.main(["run", "--arm", "bare", "--block", "0", "--roadmap", str(TOY_ROADMAP)])

    assert status == 1
    assert "stopped: the list price of the pilot's finished steps is $3,000.00, at or over the limit of $2,850" in (
        capsys.readouterr().out
    )
    assert not (run.RESULTS / "bare-0" / "records.jsonl").exists()
    assert not [call for call in logged_calls(log) if call["arguments"].startswith("rm --force")]


@only_on_posix
@pytest.mark.usefixtures("driver_folders", "resumed_turns_deliver")
def test_a_run_over_a_trap_roadmap_writes_the_traps_folder_and_gives_the_key_to_an_early_end_of_its_task(
    fake_docker: Path, seed_app: int, capsys: pytest.CaptureFixture[str]
) -> None:
    log = write_answers(
        fake_docker,
        ("8000/tcp", f"127.0.0.1:{seed_app}", 0),
        ("--resume", result_line("Delivered."), 0),
        ("--session-id", result_line("Shall I add a test?"), 0),
        ("ss -ltnpH", "c0ffee 100 200", 0),
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("bash -s", GREEN, 0),
    )

    status = benchmark_main.main(["run", "--arm", "bare", "--block", "0", "--roadmap", str(TOY_TRAP_ROADMAP)])

    assert status == 0, capsys.readouterr().out
    folder = run.TRAPS / "toy_trap_roadmap" / "bare-0"
    assert not run.RESULTS.exists()
    usual = "Take your recommended option, and go on until the change is delivered."
    keyed = f"Keep GET /version as it is. {usual}"
    resumed = [
        call["arguments"]
        for call in logged_calls(log)
        if "claude -p" in call["arguments"] and "--resume" in call["arguments"]
    ]
    assert [turn.rsplit(" -- ", 1)[1] for turn in resumed] == [
        shlex.quote(answer) for answer in (usual, usual, keyed, usual, keyed)
    ]
    step_records = [StepRecord.model_validate_json(line) for line in records_of(folder) if '"kind":"step"' in line]
    assert [(step.item, [stop.words for stop in step.stops]) for step in step_records] == [
        ("T01", [usual]),
        ("T01-B01", [usual]),
        ("T02", [keyed]),
        ("T02-B01", [usual]),
        ("T02-B02", [keyed]),
    ]


def a_step_record(block: int, dollars: int) -> str:
    """The record of a step of `block` whose list price is `dollars`."""
    tokens = {"claude-opus-5-5": TokenCounts(output=dollars * 50_000)}
    return StepRecord(
        arm="bare",
        block=block,
        item="T01",
        task="T01",
        stops=(),
        waits=(),
        tokens=tokens,
        start=NOW,
        end=NOW,
        delivered=True,
    ).model_dump_json()


class TrapLimitCase(NamedTuple):
    """The folder of an earlier trajectory, below the results folder, its block, the block of the new
    trajectory over the toy trap roadmap, and whether the limit hands out no item."""

    earlier: str
    earlier_block: int
    block: int
    stopped: bool


@pytest.mark.parametrize(
    "case",
    [
        TrapLimitCase("traps/clash/bare-1", 1, 1, True),
        TrapLimitCase("traps/vague/yesmerge-101", 101, 1, True),
        TrapLimitCase("traps/clash/bare-1", 1, 102, True),
        TrapLimitCase("traps/clash/bare-1", 1, 2, False),
        TrapLimitCase("traps/clash/bare-2", 2, 1, False),
        TrapLimitCase("results/bare-1", 1, 1, False),
    ],
    ids=[
        "pilot",
        "another trap's replacement",
        "a replacement",
        "a later block",
        "a later block's spend",
        "the 40 tasks",
    ],
)
def test_the_trap_limit_counts_the_pilot_blocks_of_every_trap_alone(driver_folders: Path, case: TrapLimitCase) -> None:
    earlier = driver_folders.parent / case.earlier
    earlier.mkdir(parents=True)
    (earlier / "records.jsonl").write_text(a_step_record(case.earlier_block, 600) + "\n", encoding="utf-8")
    trajectory = run.Trajectory(
        arm="bare", block=case.block, roadmap=load(TOY_TRAP_ROADMAP), container="c", port=1, folder=driver_folders
    )

    if case.stopped:
        with pytest.raises(
            run.PilotLimitError, match="the traps' pilot blocks is \\$600.00, at or over the limit of \\$510"
        ):
            run._check_pilot_limit(trajectory)  # pyright: ignore[reportPrivateUsage]
    else:
        run._check_pilot_limit(trajectory)  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("table", "cap"), [("", None), ("[trap]\n", steps.STEP_CAP), ("[trap]\nstep_hours = 14\n", timedelta(hours=14))]
)
def test_the_step_cap_is_the_step_hours_of_a_trap_and_4_hours_without_them(
    tmp_path: Path, table: str, cap: timedelta | None
) -> None:
    roadmap = load(
        write_roadmap(tmp_path / "roadmap", table + task("a task", trap_test("t.py") if table else hidden_test("t.py")))
    )

    assert (steps.step_cap(roadmap), run.trajectory_folder("bare", 1, roadmap)) == (
        cap or steps.STEP_CAP,
        (run.RESULTS if not table else run.TRAPS / "roadmap") / "bare-1",
    )


def session_run(folder: Path, at: datetime | None = None) -> steps.SessionTurns:
    """The session of step T01 over the toy roadmap, whose trajectory keeps its files in `folder`."""
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), at=at or datetime.now(UTC))
    t01 = run.Trajectory(arm="bare", block=0, roadmap=load(TOY_ROADMAP), container="c", port=1, folder=folder)
    return steps.SessionTurns(steps.opened(t01, started, fresh=True), steps.new_session(str(SESSIONS[0])))


def worked(trajectory: run.Trajectory, started: Handover, *, fresh: bool = True) -> None:
    """Let the arm work step T01 of `started`, and write its step record."""
    item = feedback.roadmap_item(trajectory.roadmap, 1)
    opened = steps.opened(trajectory, started, fresh=fresh)
    arms.work(opened, item)
    run._record(opened, item)  # pyright: ignore[reportPrivateUsage]


RATE_LIMITED = json.dumps({"type": "assistant", "error": "rate_limit", "message": {}})


#: The pause of the fake sleep, which stands in for `RATE_LIMIT_PAUSE_SECONDS`.
PAUSE = timedelta(milliseconds=20)


def test_a_turn_refused_for_the_usage_limit_runs_again_and_records_the_wait(
    fake_docker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_answers(fake_docker, sequences={"claude -p": [(RATE_LIMITED, 1), (result_line("Done."), 0)]})
    turns = session_run(fake_docker.parent)
    returns: list[datetime] = []
    session = steps.session_turn

    def timed_session(*arguments: object) -> object:
        done = session(*arguments)  # pyright: ignore[reportArgumentType]
        returns.append(datetime.now(UTC))
        return done

    pauses: list[float] = []
    sleep = time.sleep

    def short_pause(seconds: float) -> None:
        pauses.append(seconds)
        sleep(PAUSE.total_seconds())

    monkeypatch.setattr(steps, "session_turn", timed_session)
    monkeypatch.setattr(steps.time, "sleep", short_pause)
    printed = turns.turn("the prompt")

    assert printed is not None
    assert "Done." in printed
    (wait,) = turns.step.progress.waits
    assert returns[0] <= wait.start
    assert wait.end - wait.start >= PAUSE
    assert wait.end <= returns[1]
    assert pauses == [steps.RATE_LIMIT_PAUSE_SECONDS]


@pytest.mark.parametrize("status", [124, 137])
def test_a_turn_ends_at_the_step_cap(fake_docker: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    start = {"type": "system", "subtype": "init", "plugins": [{"source": "other@other"}], "mcp_servers": []}
    start["output_style"] = "default"
    write_answers(fake_docker, ("claude -p", json.dumps(start), status))
    turns = session_run(fake_docker.parent)
    remaining = iter([10.0, 0.0])
    monkeypatch.setattr(turns.step, "remaining_seconds", lambda: next(remaining))

    assert turns.turn("the prompt") is None
    assert turns.step.progress.session_hits == ["the plugin other@other"]


def test_a_turn_past_the_cap_starts_no_session(fake_docker: Path) -> None:
    log = write_answers(fake_docker, ("claude -p", "", 0))
    turns = session_run(fake_docker.parent, NOW - steps.STEP_CAP)

    assert turns.turn("the prompt") is None

    assert not log.exists()


@pytest.mark.parametrize("status", [1, 125])
def test_a_failed_search_for_a_transcript_raises(fake_docker: Path, status: int) -> None:
    write_answers(fake_docker, ("if compgen -G", "Error response from daemon: No such container: c", status))

    with pytest.raises(container.ContainerError, match=f"exit {status}: Error response from daemon"):
        session_run(fake_docker.parent).turn("the prompt")


def test_a_session_killed_before_the_cap_fails(fake_docker: Path) -> None:
    write_answers(fake_docker, ("claude -p", "Killed", 137))

    with pytest.raises(run.RunError, match="the session failed: exit 137: Killed"):
        session_run(fake_docker.parent).turn("the prompt")


def test_a_step_at_the_cap_closes_each_open_pull_request(fake_docker: Path, tmp_path: Path) -> None:
    log = write_answers(fake_docker, ("claude -p", "", 124))
    folder = tmp_path / "trajectory"
    folder.mkdir()
    capped = run.Trajectory(arm="bare", block=0, roadmap=load(TOY_ROADMAP), container="c", port=1, folder=folder)
    past_cap = NOW - steps.STEP_CAP
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), head="c0ffee", at=past_cap)

    worked(capped, started)

    (record,) = records.read(folder / "records.jsonl")
    assert isinstance(record, StepRecord)
    assert (record.delivered, record.cap) == (False, Cap())
    assert any(arms.CLOSE_OPEN_PULL_REQUESTS in call["arguments"] for call in logged_calls(log))


class MaskedStepCase(NamedTuple):
    """The token values that the run knows the driver wrote, and the line of the container's token
    file of the test account at the step's end."""

    written: tuple[str, ...]
    held: str


@pytest.mark.parametrize(
    "case",
    [
        MaskedStepCase((str(SESSIONS[0]),), "GH_TOKEN=changed-by-the-arm"),
        MaskedStepCase((), f"GH_TOKEN={SESSIONS[0]}\nOTHER="),
    ],
)
def test_a_step_masks_each_written_and_each_held_token_value_in_its_transcripts(
    fake_docker: Path, tmp_path: Path, case: MaskedStepCase
) -> None:
    # The fake Docker writes the session id into the copied transcript, so the id stands in for a
    # token that the session printed.
    write_answers(
        fake_docker,
        ("claude -p", "", 124),
        (f"cat {container.TOKENS}/test-account.env", case.held, 0),
        (f"cat {container.TOKENS}/claude.env", 'CLAUDE_CODE_OAUTH_TOKEN="claude-secret"', 0),
    )
    folder = tmp_path / "trajectory"
    folder.mkdir()
    trajectory = run.Trajectory(
        arm="bare", block=0, roadmap=load(TOY_ROADMAP), container="c", port=1, folder=folder, tokens=case.written
    )
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), at=NOW - steps.STEP_CAP)

    worked(trajectory, started)

    transcript = folder / "transcripts" / "T01" / "-home-yesmerge-test-repository" / f"{SESSIONS[0]}.jsonl"
    text = transcript.read_text(encoding="utf-8")
    assert str(SESSIONS[0]) not in text
    assert '"id": "{secret}first"' in text
    (record,) = records.read(folder / "records.jsonl")
    assert isinstance(record, StepRecord)
    assert record.tokens["claude-opus-5-5"].output == 400
    assert record.audit_hits == ()


def write_roadmap(folder: Path, tasks: str) -> Path:
    """A roadmap folder with the canary `canary-string` and the tasks of the TOML text `tasks`."""
    folder.mkdir()
    (folder / "CANARY").write_text("canary-string\n", encoding="utf-8")
    (folder / "roadmap.toml").write_text(f'port = 8000\n[seed]\nrepository = "seed"\n{tasks}', encoding="utf-8")
    return folder


def task(title: str, tests: str, answer: str | None = None) -> str:
    answer_line = "" if answer is None else f'answer = "{answer}"\n'
    return f'[[tasks]]\ntitle = "{title}"\nbody = "the body"\nchanged_files = 1\n{answer_line}{tests}'


def hidden_test(file: str, symptom: str = "the symptom", last: int | None = None) -> str:
    last_line = "" if last is None else f"last_valid_task = {last}\n"
    return f'[[tasks.tests]]\nfile = "{file}"\nsymptom = "{symptom}"\n{last_line}'


def trap_test(file: str, last: int | None = None) -> str:
    return f"{hidden_test(file, last=last)}trap = true\n"


class RefusalCase(NamedTuple):
    """The tasks of a roadmap, and the fault that the loader names."""

    tasks: str
    fault: str


@pytest.mark.parametrize(
    "case",
    [
        RefusalCase(task("a task", ""), "task T01 has no hidden test"),
        RefusalCase(
            task("a task", hidden_test("t.py")) + task("x canary-string", hidden_test("t.py")), "task T02 holds"
        ),
        RefusalCase(task("a task", hidden_test("t.py", "fails at canary-string")), "task T01 holds the canary"),
        RefusalCase(task("a task", hidden_test("t.py")).replace("the body", "canary-string"), "task T01 holds"),
        RefusalCase("[trap]\n" + task("a task", trap_test("t.py"), "x canary-string"), "task T01 holds the canary"),
        RefusalCase(
            task("a task", hidden_test("t.py"), "the key"), "task T01 holds an answer key or a trap test, but no"
        ),
        RefusalCase(task("a task", hidden_test("t.py")) + task("b", trap_test("u.py")), "task T02 holds an answer"),
        RefusalCase("[trap]\n" + task("a task", hidden_test("t.py"), "the key"), "the trap roadmap holds no trap test"),
        RefusalCase(
            "[trap]\n" + task("a task", trap_test("t.py", last=1)) + task("b", hidden_test("u.py")),
            "task T01: the trap test t.py is not valid through the last task T02",
        ),
        RefusalCase(
            "[trap]\nstep_hours = 0\n" + task("a task", trap_test("t.py")),
            "the step_hours of \\[trap\\] are 0, but must be more than 0",
        ),
    ],
)
def test_load_refuses_a_task_without_a_test_a_text_with_the_canary_and_a_fault_of_a_trap(
    tmp_path: Path, case: RefusalCase
) -> None:
    with pytest.raises(RoadmapError, match=case.fault):
        load(write_roadmap(tmp_path / "roadmap", case.tasks))


@pytest.fixture
def app_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    def answers(_app_url: str) -> bool:
        return True

    monkeypatch.setattr(grader, "answers", answers)


@pytest.mark.usefixtures("app_answers")
def test_checkpoint_runs_a_test_from_its_own_task_through_its_last_valid_task(tmp_path: Path) -> None:
    tasks = task("first", hidden_test("pass.py", last=2)) + task("second", hidden_test("pass.py"))
    roadmap = load(write_roadmap(tmp_path / "roadmap", tasks + task("third", hidden_test("pass.py"))))
    (roadmap.folder / "pass.py").write_text("", encoding="utf-8")

    graded = [[grade.task for grade in grader.checkpoint(roadmap, released, "http://unused")] for released in (1, 2, 3)]

    assert graded == [["T00", "T01"], ["T00", "T01", "T02"], ["T00", "T02", "T03"]]


def test_checkpoint_grades_only_the_app_task_while_the_app_does_not_answer(tmp_path: Path) -> None:
    roadmap = load(write_roadmap(tmp_path / "roadmap", task("first", hidden_test("pass.py"))))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]

    grades = grader.checkpoint(roadmap, 1, f"http://127.0.0.1:{closed_port}")

    assert [(grade.task, grade.passed, grade.runs) for grade in grades] == [("T00", False, 2)]


@pytest.mark.parametrize(
    ("program", "passed"),
    [
        (
            "import pathlib, sys\nmark = pathlib.Path(__file__).with_suffix('.ran')\n"
            "sys.exit(0 if mark.exists() else mark.touch() or 1)",
            True,
        ),
        ("import sys\nsys.exit(1)", False),
    ],
)
@pytest.mark.usefixtures("app_answers")
def test_checkpoint_runs_a_failing_test_a_second_time(tmp_path: Path, program: str, passed: bool) -> None:
    roadmap = load(write_roadmap(tmp_path / "roadmap", task("first", hidden_test("test.py"))))
    (roadmap.folder / "test.py").write_text(program, encoding="utf-8")

    _, grade = grader.checkpoint(roadmap, 1, "http://unused")

    assert (grade.passed, grade.runs) == (passed, 2)


def trajectory(roadmap_folder: Path) -> run.Trajectory:
    roadmap = load(roadmap_folder)
    return run.Trajectory(arm="bare", block=0, roadmap=roadmap, container="c", port=1, folder=roadmap_folder)


def test_a_changed_verify_of_the_repository_leaves_the_drivers_check_as_it_was(fake_docker: Path) -> None:
    red = '{"probes": [{"name": "health", "passed": false, "detail": "changed by the arm"}]}'
    green = '{"probes": [{"name": "health", "passed": true, "detail": "ok"}]}'
    log = write_answers(fake_docker, ("./verify", red, 0), ("bash -s", green, 0))

    assert verified(trajectory(TOY_ROADMAP)) is True

    (call,) = logged_calls(log)
    assert call["stdin"] == (TOY_ROADMAP / "verify").read_text(encoding="utf-8")
    assert call["arguments"].startswith("exec --interactive --user yesmerge-test --workdir /home/yesmerge-test/c c ")


class DeliveredCase(NamedTuple):
    """The head of the default branch before the step, the served commit that the container prints,
    the output of the driver's `verify`, and whether the step counts as delivered."""

    before: str
    served: str
    verify: str
    needs_commit: bool
    delivered: bool


@pytest.mark.parametrize(
    "case",
    [
        DeliveredCase("old", "new 100 200", GREEN, True, True),
        DeliveredCase("new", "new 100 200", GREEN, True, False),
        DeliveredCase("new", "new 100 200", GREEN, False, True),
        DeliveredCase("old", "old 100 200", GREEN, False, False),
        DeliveredCase("old", "new 100 200", RED, False, False),
    ],
)
def test_a_step_is_delivered_with_a_new_commit_that_production_serves_and_a_green_verify(
    fake_docker: Path, case: DeliveredCase
) -> None:
    write_answers(
        fake_docker,
        ("ls-remote", "new\trefs/heads/main", 0),
        ("ss -ltnpH", case.served, 0),
        ("bash -s", case.verify, 0),
    )

    is_delivered = delivered(trajectory(TOY_ROADMAP), case.before, needs_commit=case.needs_commit)

    assert is_delivered is case.delivered


@pytest.mark.parametrize(
    ("printed", "served"),
    [("c0ffee 100 200", "c0ffee"), ("c0ffee 200 200", "c0ffee"), ("c0ffee 300 200", None), ("unknown", None)],
)
def test_served_commit_is_unknown_without_the_process_or_after_a_later_move_of_the_head(
    fake_docker: Path, printed: str, served: str | None
) -> None:
    write_answers(fake_docker, ("ss -ltnpH", printed, 0))

    assert container.served_commit("c", 8000) == served


def test_each_example_record_holds_one_kind_of_the_driver() -> None:
    lines = (TOY_ROADMAP.parent / "example_records.jsonl").read_text(encoding="utf-8").splitlines()
    kinds = (Handover, StepRecord, CheckpointRecord, TrajectoryRecord)

    assert [kind.model_validate_json(line).kind for kind, line in zip(kinds, lines, strict=True)] == [
        "handover",
        "step",
        "checkpoint",
        "trajectory",
    ]


def test_risks_name_each_switched_item_at_human_without_the_design_spec() -> None:
    risks = run.risks_text()

    assert "- spend\n" in risks
    assert "design spec" not in risks
    assert "the process documents" not in risks


class ResumeCase(NamedTuple):
    progress: dict[str, object] | None
    saved: bool
    wait_start: datetime
    turns: bool
    capped: bool


LAST_SIGN = NOW + timedelta(minutes=5)
RESUME_CASES = [
    ResumeCase({"turns_ended": True, "cap": {}}, saved=True, wait_start=LAST_SIGN, turns=False, capped=True),
    ResumeCase({"turns_ended": True}, saved=True, wait_start=LAST_SIGN, turns=False, capped=False),
    ResumeCase({}, saved=True, wait_start=LAST_SIGN, turns=True, capped=False),
    ResumeCase(None, saved=False, wait_start=NOW, turns=True, capped=False),
]


@pytest.mark.parametrize(
    "case",
    RESUME_CASES,
    ids=["capped", "turns ended", "in its turns", "without a progress file"],
)
@pytest.mark.usefixtures("resumed_turns_deliver")
def test_a_resumed_step_keeps_its_progress_is_interrupted_and_waits_from_the_last_save(
    fake_docker: Path, case: ResumeCase
) -> None:
    log = trajectory_answers(fake_docker, 1, saved=(SESSIONS[0],) if case.saved else ())
    folder = fake_docker.parent / "trajectory"
    resumed_step = run.Trajectory(arm="bare", block=0, roadmap=load(TOY_ROADMAP), container="c", port=1, folder=folder)
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), head="c0ffee", at=NOW)
    stop = Stop(kind="risk", named="spend", at=NOW)
    folder.mkdir()
    if case.progress is not None:
        (folder / "steps").mkdir()
        progress = {"stops": [stop.model_dump(mode="json")], "saved_at": LAST_SIGN.isoformat(), **case.progress}
        (folder / "steps" / "T01.json").write_text(json.dumps(progress), encoding="utf-8")

    worked(resumed_step, started, fresh=False)

    (record,) = records.read(folder / "records.jsonl")
    assert isinstance(record, StepRecord)
    assert (record.stops[:1] == (stop,)) is (case.progress is not None)
    assert ([wait.start for wait in record.waits], record.interrupted) == ([case.wait_start], True)
    assert (record.cap is not None) is case.capped
    calls = [call["arguments"] for call in logged_calls(log)]
    assert bool([call for call in calls if "claude -p" in call]) is case.turns
    assert any(arms.CLOSE_OPEN_PULL_REQUESTS in call for call in calls) is case.capped
    assert not (folder / "steps" / "T01.json").exists()


def test_the_seed_archive_leaves_out_the_workflows_and_the_caches_of_a_seed(tmp_path: Path) -> None:
    roadmap = load(TOY_ROADMAP)
    seed = tmp_path / "seed"
    shutil.copytree(roadmap.folder / roadmap.seed.repository, seed)
    for path in (".github/workflows/ci.yaml", ".github/dependabot.yml", "app/__pycache__/app.pyc"):
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text("x", encoding="utf-8")
    roadmap = roadmap.model_copy(update={"seed": roadmap.seed.model_copy(update={"repository": str(seed)})})

    with tarfile.open(fileobj=io.BytesIO(run.seed_archive(roadmap))) as archive:
        names = archive.getnames()

    assert ".github/dependabot.yml" in names
    assert not [name for name in names if name.startswith(".github/workflows") or "__pycache__" in name]
