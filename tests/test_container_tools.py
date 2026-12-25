from pathlib import Path
from typing import NamedTuple

import container_tools
import pytest
from container_tools import ContainerError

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
