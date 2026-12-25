"""The fakes of the benchmark's tests: a fake Docker program that also copies folders out, the toy
roadmap's seed app on the host, and token files and a results folder in place of the machine's own.
`conftest.py` loads this module as a plugin, so each test file gets the fixtures `fake_docker`,
`seed_app` and `driver_folders`."""

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import pytest
from test_linux_scenario import FAKE_DOCKER

from benchmark import arms, container, run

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


def write_answers(answers: Path, *replies: tuple[str, str | list[str], int]) -> Path:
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
    monkeypatch.setattr(arms, "uuid4", lambda: next(sessions))
    return tmp_path / "results"
