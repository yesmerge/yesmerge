"""The fakes of the tests of the benchmark's driver: a fake Docker program that also copies folders
out, the toy roadmap's seed app on the host, token files, a results folder and a file of sign-ins in
place of the machine's own, and a delivery after each resumed turn. `conftest.py` loads this module as a plugin,
so that each test file of the driver gets its fixtures."""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import container_tools
import pytest
from test_linux_scenario import FAKE_DOCKER, logged_calls, use_fake_docker

from benchmark import arms, run, sign_ins

TOY_ROADMAP = Path(__file__).resolve().parents[1] / "benchmark" / "toy_roadmap"
TOY_TRAP_ROADMAP = TOY_ROADMAP.with_name("toy_trap_roadmap")
CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN=claude-secret"
GITHUB_TOKEN = "GH_TOKEN=github-secret"
SESSIONS = tuple(UUID(f"00000000-0000-4000-8000-0000000000{number:02}") for number in range(1, 13))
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
#: named it, and the prompt of each turn of `claude -p` on the session as a message, dated a day earlier, as by a
#: container clock that runs behind the host's. Any other copy copies the folder of `last_tree`.
FAKE_DOCKER_WITH_COPIES = (
    FAKE_DOCKER
    + """
import datetime, shlex, shutil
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
    turns = [json.loads(line)["arguments"] for line in named.splitlines() if "claude -p" in line]
    now = datetime.datetime.now(datetime.UTC).isoformat()
    behind = (datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1)).isoformat()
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
            for number, turn in enumerate(turn for turn in turns if session in turn):
                prompt = shlex.split(turn[turn.index("timeout --kill-after"):])[-1]
                line = {"type": "user", "uuid": f"{session}-prompt-{number}", "timestamp": behind, "message": {"content": prompt}}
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
    """Token files and a results folder in place of the machine's own, and fixed session ids. The
    `uv run` of the driver's meters skips its sync, which would reinstall YesMerge while other
    tests of the suite read its package metadata."""
    (tmp_path / "test-account.env").write_text(f"{GITHUB_TOKEN}\n", encoding="utf-8")
    (tmp_path / "worker.env").write_text(f"GH_TOKEN=agents-secret\n{CLAUDE_TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(container_tools, "TEST_ACCOUNT_FILE", tmp_path / "test-account.env")
    monkeypatch.setattr(container_tools, "WORKER_FILE", tmp_path / "worker.env")
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(run, "TRAPS", tmp_path / "traps")
    monkeypatch.setenv("UV_NO_SYNC", "1")
    sessions = iter(SESSIONS)
    monkeypatch.setattr(arms, "uuid4", lambda: next(sessions))
    return tmp_path / "results"


@pytest.fixture
def sign_ins_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The file of the sign-ins of the arm `yesmerge`, in place of the machine's own."""
    path = tmp_path / "benchmark-sign-ins.tar"
    monkeypatch.setattr(sign_ins, "SIGN_INS_FILE", path)
    return path


@pytest.fixture
def resumed_turns_deliver(fake_docker: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The arm delivered after each resumed turn of a session, and after no first turn. The test of a
    delivery has its own tests below."""
    log = fake_docker.with_name("calls.jsonl")

    def resumed_last(*_: object, **__: object) -> bool:
        turns = [call["arguments"] for call in logged_calls(log) if "claude -p" in call["arguments"]]
        return bool(turns) and "--resume" in turns[-1]

    monkeypatch.setattr(arms, "delivered", resumed_last)
