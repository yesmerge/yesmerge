import hashlib
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import container_tools
import pytest
from platform_marks import only_on_posix
from test_linux_scenario import FAKE_DOCKER, logged_calls, use_fake_docker

from benchmark import __main__ as benchmark_main
from benchmark import container, feedback, grader, records, run
from benchmark.records import Cap, CheckpointRecord, Grade, Handover, StepRecord, Stop, TrajectoryRecord
from benchmark.roadmap import RoadmapError, load
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE
from yesmerge.models.usage import TokenCounts
from yesmerge.store.connection import take_lock
from yesmerge.store.slot_locks import write_holder

TOY_ROADMAP = Path(__file__).resolve().parents[1] / "benchmark" / "toy_roadmap"
CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN=claude-secret"
GITHUB_TOKEN = "GH_TOKEN=github-secret"
SESSIONS = tuple(UUID(f"00000000-0000-4000-8000-00000000000{number}") for number in range(1, 8))
#: The usage of each response of each session, which the fake Docker writes into the copied transcripts.
USAGE = {
    "input_tokens": 10,
    "output_tokens": 200,
    "cache_creation_input_tokens": 3000,
    "cache_read_input_tokens": 40000,
}
#: The fake Docker of `tests/test_linux_scenario.py`, which also answers three more kinds of call.
#: The search for a session's transcript finds it when the session is in `saved`, or when an earlier
#: call ran `claude -p` on it. A text of `sequences` gets its next answer at each call. A copy of the
#: staged transcripts of a step writes two responses of each session that a call so far named, dated when a call first
#: named it. Any other copy copies the folder of `last_tree`.
FAKE_DOCKER_WITH_COPIES = (
    FAKE_DOCKER
    + """
import datetime, shutil
if "compgen -G" in arguments:
    earlier = open(config["log"], encoding="utf-8").read().splitlines()[:-1]
    named = [session for session in config["sessions"] if session in arguments]
    saved = [session for session in named if session in config["saved"] or any(
        session in line and "claude -p" in line for line in earlier
    )]
    print("SAVED" if saved else "MISSING")
    sys.exit(0)
for text, replies in config["sequences"].items():
    if text in arguments:
        counts = json.load(open(config["counts"], encoding="utf-8")) if os.path.exists(config["counts"]) else {}
        count = counts.get(text, 0)
        counts[text] = count + 1
        json.dump(counts, open(config["counts"], "w", encoding="utf-8"))
        output, status = replies[min(count, len(replies) - 1)]
        print(output)
        sys.exit(status)
if sys.argv[1] == "cp":
    target = sys.argv[3]
    if "/step-transcripts/" not in sys.argv[2]:
        shutil.copytree(config["last_tree"], target)
        sys.exit(0)
    state = json.load(open(config["state"], encoding="utf-8")) if os.path.exists(config["state"]) else {}
    named = open(config["log"], encoding="utf-8").read()
    now = datetime.datetime.now(datetime.UTC).isoformat()
    for session in config["sessions"]:
        if session in named:
            state.setdefault(session, now)
    json.dump(state, open(config["state"], "w", encoding="utf-8"))
    folder = os.path.join(target, "-home-yesmerge-test-repository")
    os.makedirs(folder)
    for session, at in state.items():
        with open(os.path.join(folder, session + ".jsonl"), "w", encoding="utf-8") as transcript:
            for turn in ("first", "resumed"):
                message = {"model": "claude-opus-5-5", "id": session + turn, "content": [], "usage": config["usage"]}
                line = {"type": "assistant", "uuid": session + turn, "timestamp": at, "message": message}
                transcript.write(json.dumps(line) + "\\n")
"""
)


def result_line(text: str) -> str:
    return json.dumps({"type": "result", "result": text})


@pytest.fixture
def fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return point_at_fake_docker(tmp_path, monkeypatch)


def point_at_fake_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the driver at the fake Docker program, and return the file of its answers."""
    return use_fake_docker(FAKE_DOCKER_WITH_COPIES, tmp_path, monkeypatch)


def write_answers(
    answers: Path,
    *replies: tuple[str, str, int],
    saved: tuple[UUID, ...] = (),
    sequences: dict[str, list[tuple[str, int]]] | None = None,
) -> Path:
    """Write the fake Docker's answers and its copies, and return the file of its call log. `saved`
    names the sessions whose transcripts the container already holds."""
    log = answers.with_name("calls.jsonl")
    last_tree = answers.with_name("last-tree")
    last_tree.mkdir()
    (last_tree / "app.py").write_text((TOY_ROADMAP / "seed" / "app.py").read_text(encoding="utf-8"), encoding="utf-8")
    subprocess.run(["git", "init", "--quiet"], cwd=last_tree, check=True)
    subprocess.run(["git", "add", "app.py"], cwd=last_tree, check=True)
    config = {
        "log": str(log),
        "answers": [*replies, ("is-system-running", "running", 0)],
        "last_tree": str(last_tree),
        "state": str(answers.with_name("state.json")),
        "sessions": [str(session) for session in SESSIONS],
        "saved": [str(session) for session in saved],
        "sequences": sequences or {},
        "counts": str(answers.with_name("counts.json")),
        "usage": USAGE,
    }
    answers.write_text(json.dumps(config), encoding="utf-8")
    return log


@pytest.fixture
def seed_app() -> Iterator[int]:
    """The toy roadmap's seed app on a free port of the host, which the fake Docker publishes."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    seed = TOY_ROADMAP / "seed"
    with subprocess.Popen([sys.executable, "app.py"], cwd=seed, env={**os.environ, "PORT": str(port)}) as app:
        for _ in range(100):
            with socket.socket() as client:
                if client.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        yield port
        app.terminate()


@pytest.fixture
def driver_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Token files and a results folder in place of the machine's own, and fixed session ids."""
    (tmp_path / "test-account.env").write_text(f"{GITHUB_TOKEN}\n", encoding="utf-8")
    (tmp_path / "worker.env").write_text(f"GH_TOKEN=agents-secret\n{CLAUDE_TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(container_tools, "TEST_ACCOUNT_FILE", tmp_path / "test-account.env")
    monkeypatch.setattr(container_tools, "WORKER_FILE", tmp_path / "worker.env")
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    sessions = iter(SESSIONS)
    monkeypatch.setattr(run, "uuid4", lambda: next(sessions))
    return tmp_path / "results"


#: The time of the hand-overs of the tests, an hour ago, and the last write of a saved session's
#: transcript in seconds since 1970, a minute later.
NOW = datetime.now(UTC) - timedelta(hours=1)
LAST_WRITE = int(NOW.timestamp()) + 60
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
        ("stat --format %Y", str(LAST_WRITE), 0),
        saved=saved,
    )


def records_of(folder: Path) -> list[str]:
    return (folder / "records.jsonl").read_text(encoding="utf-8").splitlines()


# The driver runs on the Docker host of macOS or Linux, and names the container's paths with `pathlib`.
@only_on_posix
@pytest.mark.usefixtures("driver_folders")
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
    assert output.startswith("stop T01: spend\nstep T01: not delivered\nstop T01-B01: spend\nstep T01-B01: delivered\n")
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
    assert f"timeout --kill-after=60 {int(run.STEP_CAP.total_seconds())} claude -p" in launch
    assert f"--model {MODEL_OF_ROLE[WORKER_ROLE]} --effort {EFFORT_OF_ROLE[WORKER_ROLE]}" in launch
    assert "--settings /home/yesmerge-test/.benchmark/settings.json --permission-mode dontAsk" in launch
    assert "Item: T01" in launch
    (resume,) = [call for call in calls if f"--resume {SESSIONS[0]}" in call]
    assert resume.endswith("-- 'Yes, go on.'")
    step = StepRecord.model_validate_json(lines[1])
    assert [(stop.kind, stop.named) for stop in step.stops] == [("risk", "spend")]
    counts = step.tokens["claude-opus-5-5"]
    assert (counts.input, counts.output, counts.cache_write, counts.cache_read) == (20, 400, 6000, 80000)
    assert (step.delivered, step.cap, step.audit_hits) == (False, None, ())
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
@pytest.mark.usefixtures("driver_folders")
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
    monkeypatch.setattr(run, "uuid4", lambda: next(later_sessions))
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
    (downtime,) = StepRecord.model_validate_json(lines[4]).waits
    assert downtime.start == datetime.fromtimestamp(LAST_WRITE, UTC)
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


def session_run(folder: Path, at: datetime | None = None) -> run._SessionRun:  # pyright: ignore[reportPrivateUsage]
    """The session of step T01 over the toy roadmap, whose trajectory keeps its files in `folder`."""
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), at=at or datetime.now(UTC))
    steps = run.Trajectory(arm="bare", block=0, roadmap=load(TOY_ROADMAP), container="c", port=1, folder=folder)
    return run._session_run(steps, started, fresh=True)  # pyright: ignore[reportPrivateUsage]


RATE_LIMITED = json.dumps({"type": "assistant", "error": "rate_limit", "message": {}})


#: The pause of the fake sleep, which stands in for `RATE_LIMIT_PAUSE_SECONDS`.
PAUSE = timedelta(milliseconds=20)


def test_a_turn_refused_for_the_usage_limit_runs_again_and_records_the_wait(
    fake_docker: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_answers(fake_docker, sequences={"claude -p": [(RATE_LIMITED, 1), (result_line("Done."), 0)]})
    turns = session_run(fake_docker.parent)
    returns: list[datetime] = []
    session = run._session  # pyright: ignore[reportPrivateUsage]

    def timed_session(*arguments: object) -> object:
        done = session(*arguments)  # pyright: ignore[reportArgumentType]
        returns.append(datetime.now(UTC))
        return done

    pauses: list[float] = []
    sleep = time.sleep

    def short_pause(seconds: float) -> None:
        pauses.append(seconds)
        sleep(PAUSE.total_seconds())

    monkeypatch.setattr(run, "_session", timed_session)
    monkeypatch.setattr(run.time, "sleep", short_pause)
    printed = turns.turn("the prompt")

    assert printed is not None
    assert "Done." in printed
    (wait,) = turns.progress.waits
    assert returns[0] <= wait.start
    assert wait.end - wait.start >= PAUSE
    assert wait.end <= returns[1]
    assert pauses == [run.RATE_LIMIT_PAUSE_SECONDS]


@pytest.mark.parametrize("status", [124, 137])
def test_a_turn_ends_at_the_step_cap(fake_docker: Path, monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    write_answers(fake_docker, ("claude -p", "", status))
    turns = session_run(fake_docker.parent)
    remaining = iter([10.0, 0.0])
    monkeypatch.setattr(turns, "remaining_seconds", lambda: next(remaining))

    assert turns.turn("the prompt") is None


def test_a_turn_past_the_cap_starts_no_session(fake_docker: Path) -> None:
    log = write_answers(fake_docker, ("claude -p", "", 0))
    turns = session_run(fake_docker.parent, NOW - run.STEP_CAP)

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
    item = feedback.roadmap_item(capped.roadmap, 1)
    past_cap = NOW - run.STEP_CAP
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), head="c0ffee", at=past_cap)

    run._session_step(item, run._session_run(capped, started, fresh=True))  # pyright: ignore[reportPrivateUsage]

    (record,) = records.read(folder / "records.jsonl")
    assert isinstance(record, StepRecord)
    assert (record.delivered, record.cap) == (False, Cap())
    assert any(run.CLOSE_OPEN_PULL_REQUESTS in call["arguments"] for call in logged_calls(log))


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
    started = Handover(arm="bare", block=0, item="T01", session_id=str(SESSIONS[0]), at=NOW - run.STEP_CAP)

    run._session_step(feedback.roadmap_item(trajectory.roadmap, 1), run._session_run(trajectory, started, fresh=True))  # pyright: ignore[reportPrivateUsage]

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


def task(title: str, tests: str) -> str:
    return f'[[tasks]]\ntitle = "{title}"\nbody = "the body"\nchanged_files = 1\n{tests}'


def hidden_test(file: str, symptom: str = "the symptom", last: int | None = None) -> str:
    last_line = "" if last is None else f"last_valid_task = {last}\n"
    return f'[[tasks.tests]]\nfile = "{file}"\nsymptom = "{symptom}"\n{last_line}'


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
    ],
)
def test_load_refuses_a_task_without_a_test_and_a_text_with_the_canary(tmp_path: Path, case: RefusalCase) -> None:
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

    assert run.verified(trajectory(TOY_ROADMAP)) is True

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

    delivered = run._delivered(trajectory(TOY_ROADMAP), case.before, needs_commit=case.needs_commit)  # pyright: ignore[reportPrivateUsage]

    assert delivered is case.delivered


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
    ResumeCase({"turns_ended": True, "capped": True}, saved=True, wait_start=LAST_SIGN, turns=False, capped=True),
    ResumeCase({"turns_ended": True}, saved=True, wait_start=LAST_SIGN, turns=False, capped=False),
    ResumeCase(
        {"saved_at": NOW.isoformat()},
        saved=True,
        wait_start=datetime.fromtimestamp(LAST_WRITE, UTC),
        turns=True,
        capped=False,
    ),
    ResumeCase(None, saved=False, wait_start=NOW, turns=True, capped=False),
]


@pytest.mark.parametrize(
    "case",
    RESUME_CASES,
    ids=["capped", "turns ended", "in its turns", "without a progress file or a transcript"],
)
def test_a_resumed_step_keeps_its_progress_and_counts_the_downtime_as_a_wait(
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

    turns = run._session_run(resumed_step, started, fresh=False)  # pyright: ignore[reportPrivateUsage]
    run._session_step(feedback.roadmap_item(resumed_step.roadmap, 1), turns)  # pyright: ignore[reportPrivateUsage]

    (record,) = records.read(folder / "records.jsonl")
    assert isinstance(record, StepRecord)
    assert (record.stops[:1] == (stop,)) is (case.progress is not None)
    assert [wait.start for wait in record.waits] == [case.wait_start]
    assert (record.cap is not None) is case.capped
    calls = [call["arguments"] for call in logged_calls(log)]
    assert bool([call for call in calls if "claude -p" in call]) is case.turns
    assert any(run.CLOSE_OPEN_PULL_REQUESTS in call for call in calls) is case.capped
    assert not (folder / "steps" / "T01.json").exists()
