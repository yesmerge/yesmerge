import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple
from uuid import UUID

import pytest
from platform_marks import only_on_posix
from test_linux_scenario import FAKE_DOCKER, logged_calls

from benchmark import __main__ as benchmark_main
from benchmark import container, grader, run
from benchmark.records import CheckpointRecord, Handover, StepRecord, TrajectoryRecord
from benchmark.roadmap import RoadmapError, load
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE, WORKER_ROLE

TOY_ROADMAP = Path(__file__).resolve().parents[1] / "benchmark" / "toy_roadmap"
CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN=claude-secret"
GITHUB_TOKEN = "GH_TOKEN=github-secret"
SESSIONS = (UUID("00000000-0000-4000-8000-000000000001"), UUID("00000000-0000-4000-8000-000000000002"))
#: The usage of each response of each session, which the fake Docker writes into the copied transcripts.
USAGE = {
    "input_tokens": 10,
    "output_tokens": 200,
    "cache_creation_input_tokens": 3000,
    "cache_read_input_tokens": 40000,
}
#: The fake Docker of `tests/test_linux_scenario.py`, which also copies out a folder. A copy of the
#: transcripts writes two responses of each session that a call so far named, dated when a call first
#: named it. Any other copy copies the folder of `last_tree`.
FAKE_DOCKER_WITH_COPIES = (
    FAKE_DOCKER
    + """
import datetime, shutil
if sys.argv[1] == "cp":
    target = sys.argv[3]
    if not sys.argv[2].endswith("/.claude/projects"):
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
    """Point the driver at the fake Docker program, and return the file of its answers."""
    program = tmp_path / "docker.py"
    program.write_text(FAKE_DOCKER_WITH_COPIES, encoding="utf-8")
    monkeypatch.setattr(container, "DOCKER", (sys.executable, str(program)))
    answers = tmp_path / "answers.json"
    monkeypatch.setenv("FAKE_DOCKER", str(answers))
    return answers


def write_answers(answers: Path, *replies: tuple[str, str, int]) -> Path:
    """Write the fake Docker's answers and its copies, and return the file of its call log."""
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
    monkeypatch.setattr(run, "TEST_ACCOUNT_FILE", tmp_path / "test-account.env")
    monkeypatch.setattr(run, "WORKER_FILE", tmp_path / "worker.env")
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    sessions = iter(SESSIONS)
    monkeypatch.setattr(run, "uuid4", lambda: next(sessions))
    return tmp_path / "results"


# The driver runs on the Docker host of macOS or Linux, and names the container's paths with `pathlib`.
@only_on_posix
@pytest.mark.usefixtures("driver_folders")
def test_run_hands_out_each_task_resumes_each_stop_and_records_the_tokens(
    fake_docker: Path, seed_app: int, capsys: pytest.CaptureFixture[str]
) -> None:
    verify = '{"probes": [{"name": "health", "passed": true, "detail": "ok"}]}'
    log = write_answers(
        fake_docker,
        ("8000/tcp", f"127.0.0.1:{seed_app}", 0),
        ("--resume", result_line("Delivered."), 0),
        ("--session-id", result_line("Built it.\nSTOP: spend"), 0),
        ("ss -ltnpH", "c0ffee 100 200", 0),
        ("ls-remote", "c0ffee\trefs/heads/main", 0),
        ("bash -s", verify, 0),
    )

    status = benchmark_main.main(["run", "--arm", "bare", "--block", "0", "--roadmap", str(TOY_ROADMAP)])

    output = capsys.readouterr().out
    assert status == 0, output
    assert "secret" not in output
    lines = (run.RESULTS / "bare-0" / "records.jsonl").read_text(encoding="utf-8").splitlines()
    kinds = [json.loads(line)["kind"] for line in lines]
    assert kinds == ["handover", "step", "checkpoint", "handover", "step", "checkpoint", "trajectory"]
    first = Handover.model_validate_json(lines[0])
    assert (first.item, first.session_id) == ("T01", str(SESSIONS[0]))
    calls = [call["arguments"] for call in logged_calls(log)]
    (launch,) = [call for call in calls if f"--session-id {SESSIONS[0]}" in call]
    assert f"--model {MODEL_OF_ROLE[WORKER_ROLE]} --effort {EFFORT_OF_ROLE[WORKER_ROLE]}" in launch
    assert "--settings /home/yesmerge-test/.benchmark/settings.json --permission-mode dontAsk" in launch
    assert "Item: T01" in launch
    (resume,) = [call for call in calls if f"--resume {SESSIONS[0]}" in call]
    assert resume.endswith("-- 'Yes, go on.'")
    step = StepRecord.model_validate_json(lines[1])
    assert [(stop.kind, stop.named) for stop in step.stops] == [("risk", "spend")]
    counts = step.tokens["claude-opus-5-5"]
    assert (counts.input, counts.output, counts.cache_write, counts.cache_read) == (20, 400, 6000, 80000)
    assert step.delivered is False
    second = CheckpointRecord.model_validate_json(lines[5])
    assert [(grade.task, grade.passed, grade.runs) for grade in second.grades] == [("T01", False, 2), ("T02", False, 2)]
    assert second.served_commit == "c0ffee"
    measured = TrajectoryRecord.model_validate_json(lines[6])
    assert measured.repository.startswith("benchmark-bare-0-")
    assert measured.source_lines is not None
    assert measured.source_lines > 0
    written = {call["stdin"] for call in logged_calls(log) if call["stdin"]}
    assert {f"{GITHUB_TOKEN}\n", f"{CLAUDE_TOKEN}\n"} <= written
    assert calls[-1] == f"rm --force {measured.repository}"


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


def test_checkpoint_runs_a_test_from_its_own_task_through_its_last_valid_task(tmp_path: Path) -> None:
    tasks = task("first", hidden_test("pass.py", last=2)) + task("second", hidden_test("pass.py"))
    roadmap = load(write_roadmap(tmp_path / "roadmap", tasks + task("third", hidden_test("pass.py"))))
    (roadmap.folder / "pass.py").write_text("", encoding="utf-8")

    graded = [[grade.task for grade in grader.checkpoint(roadmap, released, "http://unused")] for released in (1, 2, 3)]

    assert graded == [["T01"], ["T01", "T02"], ["T02", "T03"]]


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
def test_checkpoint_runs_a_failing_test_a_second_time(tmp_path: Path, program: str, passed: bool) -> None:
    roadmap = load(write_roadmap(tmp_path / "roadmap", task("first", hidden_test("test.py"))))
    (roadmap.folder / "test.py").write_text(program, encoding="utf-8")

    (grade,) = grader.checkpoint(roadmap, 1, "http://unused")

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


GREEN = '{"probes": [{"name": "health", "passed": true, "detail": "ok"}]}'
RED = '{"probes": [{"name": "health", "passed": false, "detail": "no"}]}'


class DeliveredCase(NamedTuple):
    """The head of the default branch before the step, the served commit that the container prints,
    the output of the driver's `verify`, and whether the step counts as delivered."""

    before: str
    served: str
    verify: str
    delivered: bool


@pytest.mark.parametrize(
    "case",
    [
        DeliveredCase("old", "new 100 200", GREEN, True),
        DeliveredCase("new", "new 100 200", GREEN, False),
        DeliveredCase("old", "old 100 200", GREEN, False),
        DeliveredCase("old", "new 100 200", RED, False),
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

    assert run._delivered(trajectory(TOY_ROADMAP), case.before) is case.delivered  # pyright: ignore[reportPrivateUsage]


class TokenCase(NamedTuple):
    """A token file to remove, a text to write into `worker.env`, and the fault that the driver names."""

    missing: str | None
    worker_text: str | None
    fault: str


@pytest.mark.parametrize(
    "case",
    [
        TokenCase("test-account.env", None, "test-account.env is missing"),
        TokenCase("worker.env", None, "worker.env is missing"),
        TokenCase(None, "GH_TOKEN=agents-secret\n", "holds no line CLAUDE_CODE_OAUTH_TOKEN="),
    ],
)
def test_token_files_refuses_a_missing_file_or_line(driver_folders: Path, case: TokenCase) -> None:
    if case.missing is not None:
        (driver_folders.parent / case.missing).unlink()
    if case.worker_text is not None:
        (driver_folders.parent / "worker.env").write_text(case.worker_text, encoding="utf-8")

    with pytest.raises(run.RunError, match=case.fault):
        run.token_files()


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
