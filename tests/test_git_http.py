"""The tests of `scripts/git_http.py`, the local server of git's smart HTTP protocol."""

import subprocess
from pathlib import Path

import git_http
import pytest

#: The options of a git call that commits in a test repository.
IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@localhost", "-c", "commit.gpgsign=false")


def git(*arguments: str) -> str:
    return subprocess.run(["git", *arguments], capture_output=True, text=True, check=True).stdout


def test_a_shallow_clone_of_a_tag_passes_through_the_server(tmp_path: Path) -> None:
    """Claude Code clones a marketplace shallow, which git's dumb HTTP protocol refuses."""
    work = tmp_path / "work"
    git("init", "--quiet", str(work))
    (work / "program-version").write_text("0.0.1\n", encoding="utf-8")
    git("-C", str(work), "add", ".")
    git(*IDENTITY, "-C", str(work), "commit", "--quiet", "--message", "Release 0.0.1")
    git("-C", str(work), "tag", "v0.0.1")
    root = tmp_path / "served"
    git("clone", "--quiet", "--bare", str(work), str(root / "market.git"))

    with git_http.served(root) as address:
        assert address.startswith("http://127.0.0.1:")
        clone = tmp_path / "clone"
        git("clone", "--quiet", "--depth", "1", "--branch", "v0.0.1", f"{address}/market.git", str(clone))

    assert (clone / "program-version").read_text(encoding="utf-8") == "0.0.1\n"


@pytest.mark.parametrize(
    ("output", "status", "headers", "payload"),
    [
        (
            b"Content-Type: application/x-git-upload-pack-advertisement\r\n\r\n001e# service",
            200,
            [("Content-Type", "application/x-git-upload-pack-advertisement")],
            b"001e# service",
        ),
        (b"Status: 404 Not Found\r\nExpires: never\r\n\r\n", 404, [("Expires", "never")], b""),
    ],
)
def test_a_cgi_answer_gives_its_status_its_headers_and_its_body(  # noqa: PLR0913 -- pytest passes each fixture and each parameter
    output: bytes, status: int, headers: list[tuple[str, str]], payload: bytes
) -> None:
    assert git_http.cgi_answer(output) == (status, headers, payload)
