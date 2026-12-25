import json
import sys
from pathlib import Path
from typing import NamedTuple

import container_tools
import pytest
from container_tools import ContainerError
from test_linux_scenario import FAKE_DOCKER

CLAUDE_TOKEN = "CLAUDE_CODE_OAUTH_TOKEN=claude-secret"
GITHUB_TOKEN = "GH_TOKEN=github-secret"


@pytest.fixture
def token_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A config folder with both token files, which the helpers read in place of the machine's own."""
    (tmp_path / "test-account.env").write_text(f"{GITHUB_TOKEN}\n", encoding="utf-8")
    (tmp_path / "worker.env").write_text(f"GH_TOKEN=agents-secret\n{CLAUDE_TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(container_tools, "TEST_ACCOUNT_FILE", tmp_path / "test-account.env")
    monkeypatch.setattr(container_tools, "WORKER_FILE", tmp_path / "worker.env")
    return tmp_path


class CredentialCase(NamedTuple):
    """A token file to remove, a text to write into `worker.env`, and the failure that the error names."""

    missing: str | None
    worker_text: str | None
    failure: str


@pytest.mark.parametrize(
    "case",
    [
        CredentialCase("test-account.env", None, "test-account.env is missing"),
        CredentialCase("worker.env", None, "worker.env is missing"),
        CredentialCase(None, "GH_TOKEN=agents-secret\n", "holds no line CLAUDE_CODE_OAUTH_TOKEN="),
    ],
)
def test_token_files_fails_on_a_missing_file_or_line(token_folder: Path, case: CredentialCase) -> None:
    if case.missing is not None:
        (token_folder / case.missing).unlink()
    if case.worker_text is not None:
        (token_folder / "worker.env").write_text(case.worker_text, encoding="utf-8")

    with pytest.raises(ContainerError, match=case.failure) as raised:
        container_tools.token_files("claude.env")

    assert str(raised.value).startswith("fail credentials: ")


def test_token_files_gives_the_container_only_the_claude_token_line(token_folder: Path) -> None:
    assert container_tools.token_files("claude.env") == {
        "test-account.env": f"{GITHUB_TOKEN}\n",
        "claude.env": f"{CLAUDE_TOKEN}\n",
    }


@pytest.mark.parametrize(
    ("output", "quoted"),
    [("", "no output"), ("a\n\nb\n", "a | b"), ("1\n2\n3\n4\n", "2 | 3 | 4")],
)
def test_the_last_lines_quote_up_to_three_lines_with_a_text(output: str, quoted: str) -> None:
    assert container_tools.last_lines(output) == quoted


@pytest.fixture
def answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the helpers at the fake Docker program, and return the file of its one answer."""
    program = tmp_path / "docker.py"
    program.write_text(FAKE_DOCKER, encoding="utf-8")
    monkeypatch.setattr(container_tools, "DOCKER", (sys.executable, str(program)))
    answers = tmp_path / "answers.json"
    monkeypatch.setenv("FAKE_DOCKER", str(answers))
    return answers


def write_answer(answers: Path, reply: tuple[str, str, int]) -> None:
    """Write the fake Docker's one reply: the text of the arguments, the output and the exit status."""
    log = answers.with_name("calls.jsonl")
    answers.write_text(json.dumps({"log": str(log), "answers": [reply]}), encoding="utf-8")


class BootCase(NamedTuple):
    """The output and the exit status of the wait for systemd, and whether the boot counts as ended."""

    output: str
    status: int
    booted: bool


@pytest.mark.parametrize(
    "case", [BootCase("running", 0, True), BootCase("degraded", 1, True), BootCase("starting", 124, False)]
)
def test_the_boot_ends_in_a_booted_state_whatever_the_exit_status(answer: Path, case: BootCase) -> None:
    write_answer(answer, ("is-system-running", case.output, case.status))

    if case.booted:
        container_tools.wait_for_boot("c")
    else:
        with pytest.raises(ContainerError, match=f"^fail boot: exit {case.status}: {case.output}$"):
            container_tools.wait_for_boot("c")


def test_a_failed_docker_command_names_its_step_and_quotes_its_output(answer: Path) -> None:
    write_answer(answer, ("build", "no space left", 1))

    with pytest.raises(ContainerError, match="^fail image: exit 1: no space left$"):
        container_tools.checked_docker("image", "build")


def test_a_checked_docker_command_returns_its_output(answer: Path) -> None:
    write_answer(answer, ("port", "127.0.0.1:5000", 0))

    assert container_tools.checked_docker("port", "port", "c") == "127.0.0.1:5000\n"


def test_a_missing_docker_program_names_the_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(container_tools, "DOCKER", (str(tmp_path / "no-docker"),))

    with pytest.raises(ContainerError, match="^fail version: "):
        container_tools.docker("version", "version")
