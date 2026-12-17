from datetime import timedelta
from pathlib import Path

import pytest

from yesmerge.cli import remote_default_branch
from yesmerge.models import YesMergeError
from yesmerge.origins import git
from yesmerge.project import ProjectSection

CHECKOUT = Path("/src/widget")
AGE = timedelta(minutes=2)


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each read of the remote."""
    reads: list[str] = []

    def default_branch(folder: Path, timeout: float) -> str:
        reads.append("default branch")
        return "trunk"

    monkeypatch.setattr(git, "default_branch", default_branch)
    return reads


def test_a_read_is_asked_once_per_age_and_again_at_age_zero(asked: list[str]) -> None:
    section = ProjectSection()
    for _ in range(2):
        assert remote_default_branch.default_branch(section, CHECKOUT, 1.0, AGE) == "trunk"
    assert asked == ["default branch"]
    assert remote_default_branch.default_branch(section, CHECKOUT, 1.0, timedelta(0)) == "trunk"
    assert asked == ["default branch", "default branch"]


def test_a_named_default_branch_asks_the_remote_nothing(asked: list[str]) -> None:
    assert remote_default_branch.default_branch(ProjectSection(default_branch="main"), CHECKOUT, 1.0, AGE) == "main"
    assert asked == []


def test_a_failed_read_keeps_nothing(asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(folder: Path, timeout: float) -> str:
        asked.append("default branch")
        raise YesMergeError("`git remote show` exited 128")

    monkeypatch.setattr(git, "default_branch", unreachable)
    for _ in range(2):
        with pytest.raises(YesMergeError, match="exited 128"):
            remote_default_branch.default_branch(ProjectSection(), CHECKOUT, 1.0, AGE)
    assert asked == ["default branch", "default branch"]
