import shutil
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from conftest import CALL_TIMEOUT, WORKTREE_CALL_TIMED_OUT, MakeRepository, git, timed_out_worktree_call

from yesmerge.config.github_apps import app_variables
from yesmerge.domain import gate
from yesmerge.domain.direction import changed_lines
from yesmerge.models import YesMergeError
from yesmerge.origins import git as origin_git
from yesmerge.origins.command import answer_or_none, run


def commit(folder: Path, message: str) -> str:
    git(folder, "commit", "--quiet", "--allow-empty", "--message", message)
    return git(folder, "rev-parse", "HEAD")


@pytest.fixture
def writer_and_reader(tmp_path: Path, make_repository: MakeRepository) -> tuple[Path, Path]:
    """Two clones of one bare `origin` whose `main` has one commit: the writer pushes, the reader
    fetches."""
    writer = make_repository(tmp_path / "writer", None)
    origin = tmp_path / "origin.git"
    git(tmp_path, "clone", "--quiet", "--bare", str(writer), str(origin))
    git(writer, "remote", "add", "origin", str(origin))
    reader = tmp_path / "reader"
    git(tmp_path, "clone", "--quiet", str(origin), str(reader))
    return writer, reader.resolve()


@pytest.mark.parametrize(
    ("porcelain", "expected"),
    [
        (
            "worktree /src/yesmerge\nHEAD 1884159\nbranch refs/heads/main\n\n"
            "worktree /src/worktrees/T3\nHEAD 1884159\nbranch refs/heads/yesmerge/T3\n",
            {"main": Path("/src/yesmerge"), "yesmerge/T3": Path("/src/worktrees/T3")},
        ),
        (
            "worktree /src/app\nHEAD 794a1d8\nbranch refs/heads/master\n\n"
            "worktree /tmp/scratch/mr-600\nHEAD 892e603\ndetached\n\n"
            "worktree /src/app/.claude/worktrees/bridge\nHEAD c22fe62\nbranch refs/heads/worktree-bridge\n"
            "prunable gitdir file points to non-existent location\n",
            {"master": Path("/src/app"), "worktree-bridge": Path("/src/app/.claude/worktrees/bridge")},
        ),
        ("worktree /srv/app.git\nbare\n", {}),
        ("", {}),
    ],
    ids=["two-branches", "detached-and-prunable", "bare", "empty"],
)
def test_each_branch_maps_to_its_worktree(porcelain: str, expected: dict[str, Path]) -> None:
    assert origin_git.worktrees_by_branch(porcelain) == expected


@pytest.mark.parametrize(
    ("checkout", "expected"),
    [(["checkout", "--quiet", "-b", "feature"], "feature"), (["checkout", "--quiet", "--detach"], None)],
    ids=["branch", "detached"],
)
def test_the_current_branch_is_the_checked_out_branch_or_none_when_detached(  # noqa: PLR0913
    tmp_path: Path, make_repository: MakeRepository, checkout: list[str], expected: str | None
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    git(repository, *checkout)
    assert origin_git.current_branch(repository, CALL_TIMEOUT) == expected


@pytest.mark.parametrize(
    ("folder", "expected"), [("widget/docs", "widget"), ("plain", None)], ids=["inside", "outside"]
)
def test_the_nearest_top_folder_is_the_checkout_at_or_above_a_folder_or_none_outside_every_repository(  # noqa: PLR0913
    tmp_path: Path, make_repository: MakeRepository, folder: str, expected: str | None
) -> None:
    make_repository(tmp_path / "widget", None)
    (tmp_path / folder).mkdir()
    assert origin_git.nearest_top_folder(tmp_path / folder) == (tmp_path / expected if expected else None)


@pytest.mark.parametrize(
    ("branch", "expected"),
    [("main", "widget"), ("feature", "feature"), ("absent", None)],
    ids=["primary-checkout", "linked-worktree", "no-worktree"],
)
def test_the_worktree_of_a_branch_is_found_from_any_checkout(  # noqa: PLR0913
    tmp_path: Path, make_repository: MakeRepository, branch: str, expected: str | None
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    git(repository, "worktree", "add", "--quiet", "-b", "feature", str(tmp_path / "feature"))
    found = origin_git.worktree_of_branch(tmp_path / "feature", branch, CALL_TIMEOUT)
    assert found == (tmp_path / expected if expected else None)


def test_the_merge_base_is_the_commit_where_the_branches_forked(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    fork = git(repository, "rev-parse", "HEAD")
    git(repository, "checkout", "--quiet", "-b", "feature")
    commit(repository, "on the feature")
    git(repository, "checkout", "--quiet", "main")
    commit(repository, "on main")
    assert origin_git.merge_base(repository, "main", "feature", CALL_TIMEOUT) == fork


def test_the_diff_between_two_commits_reads_as_github_s_whatever_the_configuration(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    (repository / "old.png").write_bytes(b"\x89PNG\0\0old")
    git(repository, "add", ".")
    base = commit(repository, "an old image")
    git(repository, "mv", "old.png", "moved.png")
    (repository / "logo.png").write_bytes(b"\x89PNG\0\0")
    (repository / "notes.txt").write_text("a note\n", encoding="utf-8")
    git(repository, "add", ".")
    head = commit(repository, "a moved image, a logo and a note")
    for setting in ("diff.noprefix=true", "color.diff=always", "diff.external=false", "diff.renames=false"):
        git(repository, "config", *setting.split("="))
    changed = origin_git.diff(repository, base, head, CALL_TIMEOUT)
    assert "diff --git a/notes.txt b/notes.txt" in changed
    assert gate.binary_paths(changed) == ["logo.png"]


def test_the_diff_keeps_its_last_line_when_that_line_is_a_blank_context_line(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    (repository / "a.py").write_text("one\ntwo\nthree\nfour\n\n", encoding="utf-8")
    git(repository, "add", ".")
    base = commit(repository, "five lines, the last one blank")
    (repository / "a.py").write_text("one\ntwo\nnew\nthree\nfour\n\n", encoding="utf-8")
    git(repository, "add", ".")
    head = commit(repository, "a line before the last three")
    changed = origin_git.diff(repository, base, head, CALL_TIMEOUT)
    assert changed.endswith("\n \n")
    assert changed_lines(changed) == {"a.py": {3}}


def test_a_fetch_of_a_branch_origin_lacks_raises_an_error_that_names_the_command(
    writer_and_reader: tuple[Path, Path],
) -> None:
    _, reader = writer_and_reader
    with pytest.raises(YesMergeError, match="`git -C .* fetch origin absent` exited"):
        origin_git.fetch(reader, "absent", CALL_TIMEOUT)


def test_a_commit_fetch_asks_origin_only_for_a_commit_the_repository_lacks(
    writer_and_reader: tuple[Path, Path],
) -> None:
    writer, reader = writer_and_reader
    pushed = commit(writer, "a PR's head")
    git(writer, "push", "--quiet", "origin", "main:feature")
    origin_git.fetch_commit(reader, pushed, CALL_TIMEOUT)
    assert git(reader, "cat-file", "-t", pushed) == "commit"
    (writer.parent / "origin.git").rename(writer.parent / "gone.git")
    origin_git.fetch_commit(reader, pushed, CALL_TIMEOUT)
    with pytest.raises(YesMergeError, match="`git -C .* fetch --quiet origin .*` exited"):
        origin_git.fetch_commit(reader, commit(writer, "never pushed"), CALL_TIMEOUT)


def test_a_new_branch_gets_a_worktree_at_its_start_point_and_loses_it_on_removal(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    start = git(repository, "rev-parse", "HEAD")
    commit(repository, "after the start point")
    worktree = tmp_path / "worktrees" / "feature"
    origin_git.add_worktree_on_new_branch(repository, worktree, "feature", start, CALL_TIMEOUT)
    assert (git(worktree, "branch", "--show-current"), git(worktree, "rev-parse", "HEAD")) == ("feature", start)
    origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert not worktree.exists()
    assert origin_git.worktree_of_branch(repository, "feature", CALL_TIMEOUT) is None


def test_a_local_branch_wins_over_a_newer_push(writer_and_reader: tuple[Path, Path]) -> None:
    writer, reader = writer_and_reader
    git(writer, "checkout", "--quiet", "-b", "feature")
    local = commit(writer, "first push")
    git(writer, "push", "--quiet", "origin", "feature")
    origin_git.fetch(reader, "feature", CALL_TIMEOUT)
    worktree = reader.parent / "worktrees" / "feature"
    origin_git.add_worktree(reader, worktree, "feature", CALL_TIMEOUT)
    origin_git.remove_worktree(reader, worktree, CALL_TIMEOUT)
    commit(writer, "second push")
    git(writer, "push", "--quiet", "origin", "feature")
    origin_git.fetch(reader, "feature", CALL_TIMEOUT)
    origin_git.add_worktree(reader, worktree, "feature", CALL_TIMEOUT)
    assert git(worktree, "rev-parse", "HEAD") == local


@pytest.fixture
def feature_worktree(tmp_path: Path, make_repository: MakeRepository) -> tuple[Path, Path]:
    """A repository and the worktree of its new branch `feature`, alone in its folder `worktrees`."""
    repository = make_repository(tmp_path / "widget", None)
    worktree = tmp_path / "worktrees" / "feature"
    origin_git.add_worktree_on_new_branch(repository, worktree, "feature", "main", CALL_TIMEOUT)
    return repository, worktree


def test_a_removed_worktree_leaves_no_folder_beside_it(feature_worktree: tuple[Path, Path]) -> None:
    repository, worktree = feature_worktree
    origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert list(worktree.parent.iterdir()) == []


def write_untracked_file(worktree: Path) -> None:
    (worktree / "notes.txt").write_text("work in progress\n", encoding="utf-8")


def lock(worktree: Path) -> None:
    git(worktree, "worktree", "lock", str(worktree))


@pytest.mark.parametrize(
    ("hold", "refusal"),
    [(write_untracked_file, "has changed or untracked files"), (lock, "cannot remove a locked working tree")],
)
def test_a_held_worktree_stays_whole_at_its_path(
    feature_worktree: tuple[Path, Path], hold: Callable[[Path], None], refusal: str
) -> None:
    repository, worktree = feature_worktree
    hold(worktree)
    with pytest.raises(YesMergeError, match=refusal):
        origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert list(worktree.parent.iterdir()) == [worktree]
    assert origin_git.worktree_of_branch(repository, "feature", CALL_TIMEOUT) == worktree


def test_a_worktree_that_cannot_move_stays_and_leaves_no_hidden_folder(
    feature_worktree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Windows refuses the move of a folder in which another process works, such as an idle session."""
    repository, worktree = feature_worktree

    def refuse(folder: Path, target: Path) -> Path:
        raise PermissionError(f"the process cannot access {folder}")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", refuse)
        with pytest.raises(YesMergeError, match=r"the worktree .*feature cannot move: the process cannot access"):
            origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert list(worktree.parent.iterdir()) == [worktree]
    assert origin_git.worktree_of_branch(repository, "feature", CALL_TIMEOUT) == worktree


def test_git_forgets_a_worktree_whose_folder_is_gone(feature_worktree: tuple[Path, Path]) -> None:
    repository, worktree = feature_worktree
    shutil.rmtree(worktree)
    origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert origin_git.worktree_of_branch(repository, "feature", CALL_TIMEOUT) is None


def test_files_that_cannot_go_fail_loud_after_git_forgot_the_worktree(
    feature_worktree: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, worktree = feature_worktree

    def refuse(folder: Path) -> None:
        raise PermissionError(f"cannot delete {folder}")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", refuse)
        with pytest.raises(YesMergeError, match=r"the files of a removed worktree stay in .*\.feature\.removing-"):
            origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert origin_git.worktree_of_branch(repository, "feature", CALL_TIMEOUT) is None
    later = worktree.parent / "later"
    origin_git.add_worktree_on_new_branch(repository, later, "later", "main", CALL_TIMEOUT)
    origin_git.remove_worktree(repository, later, CALL_TIMEOUT)
    assert list(worktree.parent.iterdir()) == []


def test_a_parked_worktree_that_git_lists_stays_until_git_forgets_it(feature_worktree: tuple[Path, Path]) -> None:
    repository, worktree = feature_worktree
    stopped = worktree.parent / "stopped"
    origin_git.add_worktree_on_new_branch(repository, stopped, "stopped", "main", CALL_TIMEOUT)
    parking = worktree.parent / ".stopped.removing-left"
    parking.mkdir()
    stopped.rename(parking / "stopped")
    origin_git.remove_worktree(repository, worktree, CALL_TIMEOUT)
    assert list(worktree.parent.iterdir()) == [parking]
    origin_git.remove_worktree(repository, stopped, CALL_TIMEOUT)
    assert list(worktree.parent.iterdir()) == []


@pytest.mark.parametrize(
    ("branch", "expected"),
    [("dev/T1", True), ("dev", False), ("absent", False)],
    ids=["branch", "prefix-of-a-branch", "absent"],
)
def test_a_local_branch_is_found_by_its_whole_name(  # noqa: PLR0913
    tmp_path: Path, make_repository: MakeRepository, branch: str, expected: bool
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    git(repository, "branch", "dev/T1")
    assert origin_git.has_local_branch(repository, branch, CALL_TIMEOUT) is expected


@pytest.mark.parametrize(("branch", "expected"), [("feature", True), ("feat", False)], ids=["pushed", "prefix"])
def test_a_remote_branch_is_found_on_the_remote_before_any_fetch(
    writer_and_reader: tuple[Path, Path], branch: str, expected: bool
) -> None:
    writer, reader = writer_and_reader
    git(writer, "push", "--quiet", "origin", "main:feature")
    assert origin_git.has_remote_branch(reader, branch, CALL_TIMEOUT) is expected


def test_the_default_branch_is_the_one_the_remote_head_names(writer_and_reader: tuple[Path, Path]) -> None:
    writer, reader = writer_and_reader
    git(writer, "push", "--quiet", "origin", "main:trunk")
    git(writer.parent / "origin.git", "symbolic-ref", "HEAD", "refs/heads/trunk")
    assert origin_git.default_branch(reader, CALL_TIMEOUT) == "trunk"


@pytest.fixture
def python_repository(tmp_path: Path, make_repository: MakeRepository) -> tuple[Path, str]:
    """A repository whose first commit holds `app/kept.py`, `app/edited.py`, `app/gone.py` and
    `app/moved.py`, and ignores `build/`. Returns the folder and the commit."""
    repository = make_repository(tmp_path / "widget", None)
    for name in ("kept", "edited", "gone", "moved"):
        (repository / "app").mkdir(exist_ok=True)
        (repository / "app" / f"{name}.py").write_text(f"{name} = 1\n", encoding="utf-8")
    (repository / ".gitignore").write_text("build/\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "python files")
    return repository, git(repository, "rev-parse", "HEAD")


def test_a_discard_reverts_each_change_removes_each_untracked_file_and_keeps_the_ignored_ones(
    python_repository: tuple[Path, str],
) -> None:
    repository, commit = python_repository
    (repository / "app" / "edited.py").write_text("edited = 2\n", encoding="utf-8")
    git(repository, "rm", "--cached", "--quiet", "app/edited.py")
    git(repository, "rm", "--quiet", "app/gone.py")
    git(repository, "mv", "app/moved.py", "app/renamed.py")
    (repository / "app" / "kept.py").write_text("kept = 2\n", encoding="utf-8")
    git(repository, "add", "app/kept.py")
    (repository / "app" / "kept.py").write_text("kept = 1\n", encoding="utf-8")
    (repository / "app" / "staged.py").write_text("staged = 1\n", encoding="utf-8")
    git(repository, "add", "app/staged.py")
    (repository / "notes").mkdir()
    (repository / "notes" / "draft.md").write_text("draft\n", encoding="utf-8")
    (repository / "build").mkdir()
    (repository / "build" / "generated.py").write_text("generated = 1\n", encoding="utf-8")
    assert sorted(origin_git.discard_changes(repository, CALL_TIMEOUT)) == [
        "app/edited.py",
        "app/gone.py",
        "app/kept.py",
        "app/moved.py",
        "app/renamed.py",
        "app/staged.py",
        "notes/draft.md",
    ]
    assert origin_git.is_clean(repository, CALL_TIMEOUT)
    assert git(repository, "rev-parse", "HEAD") == commit
    assert (repository / "app" / "edited.py").read_text(encoding="utf-8") == "edited = 1\n"
    assert not (repository / "notes").exists()
    assert (repository / "build" / "generated.py").exists()


def _a_new_folder(repository: Path) -> Path:
    return repository / "clone"


def _the_path_of_a_deleted_tracked_file(repository: Path) -> Path:
    (repository / "app" / "moved.py").unlink()
    return repository / "app" / "moved.py"


def _a_folder_whose_ignore_rule_the_worker_removed(repository: Path) -> Path:
    """`HEAD` ignores `build/`, and the worker's edit of `.gitignore` removes that rule."""
    (repository / ".gitignore").write_text("", encoding="utf-8")
    return repository / "build"


@pytest.mark.parametrize(
    "place",
    [_a_new_folder, _the_path_of_a_deleted_tracked_file, _a_folder_whose_ignore_rule_the_worker_removed],
    ids=["new-folder", "deleted-tracked-file", "removed-ignore-rule"],
)
def test_a_discard_keeps_a_nested_repository_with_its_commit_and_every_edit(
    python_repository: tuple[Path, str], place: Callable[[Path], Path]
) -> None:
    """A worker cloned a repository into the worktree and committed in it."""
    repository, _ = python_repository
    (repository / "app" / "edited.py").write_text("edited = 2\n", encoding="utf-8")
    nested = place(repository)
    git(repository, "init", "--quiet", str(nested))
    (nested / "work.txt").write_text("work\n", encoding="utf-8")
    git(nested, "add", "work.txt")
    git(nested, "-c", "user.name=worker", "-c", "user.email=worker@example.com", "commit", "--quiet", "-m", "work")
    with pytest.raises(YesMergeError, match="holds the nested repository .*, so the discard keeps every edit"):
        origin_git.discard_changes(repository, CALL_TIMEOUT)
    assert git(nested, "log", "--format=%s") == "work"
    assert (repository / "app" / "edited.py").read_text(encoding="utf-8") == "edited = 2\n"


def test_a_discard_keeps_a_file_that_only_the_discarded_ignore_rule_ignores_and_raises(
    python_repository: tuple[Path, str],
) -> None:
    """The worker's edit of `.gitignore` ignores `scratch/`, which the rule of `HEAD` does not."""
    repository, _ = python_repository
    (repository / ".gitignore").write_text("build/\nscratch/\n", encoding="utf-8")
    (repository / "scratch").mkdir()
    (repository / "scratch" / "kept.txt").write_text("kept\n", encoding="utf-8")
    with pytest.raises(YesMergeError, match="still has changed or untracked files after the discard"):
        origin_git.discard_changes(repository, CALL_TIMEOUT)
    assert (repository / "scratch" / "kept.txt").exists()


def test_the_python_files_and_the_changed_ones_count_untracked_files_and_skip_ignored_ones_and_dated_records(
    python_repository: tuple[Path, str],
) -> None:
    repository, commit = python_repository
    assert origin_git.is_clean(repository, CALL_TIMEOUT)
    (repository / "app" / "edited.py").write_text("edited = 2\n", encoding="utf-8")
    git(repository, "rm", "--quiet", "app/gone.py")
    git(repository, "mv", "app/moved.py", "app/renamed.py")
    (repository / "docs" / "history" / "report").mkdir(parents=True)
    (repository / "docs" / "history" / "report" / "committed.py").write_text("committed = 1\n", encoding="utf-8")
    git(repository, "add", "docs/history/report/committed.py")
    git(repository, "commit", "--quiet", "--message", "a change")
    (repository / "app" / "new file.py").write_text("new = 1\n", encoding="utf-8")
    (repository / "build").mkdir()
    (repository / "build" / "generated.py").write_text("generated = 1\n", encoding="utf-8")
    (repository / "docs" / "history" / "report" / "script.py").write_text("script = 1\n", encoding="utf-8")
    (repository / "docs" / "guide.py").write_text("guide = 1\n", encoding="utf-8")
    assert not origin_git.is_clean(repository, CALL_TIMEOUT)
    assert sorted(origin_git.python_files(repository, CALL_TIMEOUT)) == [
        "app/edited.py",
        "app/kept.py",
        "app/new file.py",
        "app/renamed.py",
        "docs/guide.py",
    ]
    assert origin_git.changed_python_files(repository, commit, CALL_TIMEOUT) == [
        "app/edited.py",
        "app/gone.py",
        "app/moved.py",
        "app/new file.py",
        "app/renamed.py",
        "docs/guide.py",
    ]


def test_the_line_growth_of_the_other_files_counts_untracked_text_and_skips_python_binary_and_ignored_files(
    python_repository: tuple[Path, str],
) -> None:
    repository, _ = python_repository
    (repository / "README.md").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (repository / "logo.png").write_bytes(b"\x89PNG\0\1")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "a readme and a logo")
    base = git(repository, "rev-parse", "HEAD")
    (repository / "docs").mkdir()
    (repository / "docs" / "guide.md").write_text("a\nb\nc\nd\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "a guide")
    (repository / "README.md").write_text("one\n", encoding="utf-8")
    (repository / "logo.png").write_bytes(b"\x89PNG\0\2\3")
    (repository / "app" / "kept.py").write_text("kept = 1\nmore = 2\n", encoding="utf-8")
    (repository / "app" / "new.py").write_text("new = 1\n", encoding="utf-8")
    (repository / "docs" / "new notes.md").write_text("x\ny", encoding="utf-8")
    (repository / "docs" / "blob.bin").write_bytes(b"a\0b\n")
    (repository / "build").mkdir()
    (repository / "build" / "out.txt").write_text("1\n2\n", encoding="utf-8")
    assert origin_git.other_line_growth(repository, base, CALL_TIMEOUT) == 4 - 2 + 2


def test_the_files_of_a_merge_commit_are_the_files_that_the_merge_brought(
    python_repository: tuple[Path, str],
) -> None:
    repository, _ = python_repository
    git(repository, "switch", "--quiet", "--create", "feature")
    (repository / "docs").mkdir()
    (repository / "docs" / "new notes.md").write_text("notes\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "the notes")
    git(repository, "switch", "--quiet", "-")
    (repository / "README.md").write_text("main moved\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "main moves")
    main_commit = git(repository, "rev-parse", "HEAD")
    git(repository, "merge", "--quiet", "--no-ff", "--no-edit", "feature")
    merge = git(repository, "rev-parse", "HEAD")
    missing = "0" * 40
    files = origin_git.files_of_commits(repository, [merge, main_commit, missing, "no-commit"], CALL_TIMEOUT)
    assert files == {merge: ["docs/new notes.md"], main_commit: ["README.md"]}
    assert origin_git.files_of_commits(repository, [], CALL_TIMEOUT) == {}


@pytest.mark.parametrize(
    ("own_change", "merges", "clean"),
    [(False, True, True), (True, True, False), (True, False, False)],
    ids=["a-merge-as-git-made-it", "a-merge-with-a-change-of-its-own", "a-commit-of-one-parent"],
)
def test_a_clean_merge_holds_the_tree_of_gits_merge_of_its_two_parents(  # noqa: PLR0913 -- one tuple of the case would read its values by index
    tmp_path: Path, make_repository: MakeRepository, own_change: bool, merges: bool, clean: bool
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    git(repository, "switch", "--quiet", "--create", "feature")
    (repository / "feature.md").write_text("feature\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "the feature")
    git(repository, "switch", "--quiet", "-")
    (repository / "main.md").write_text("main\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "main moves")
    if merges:
        git(repository, "merge", "--quiet", "--no-ff", "--no-edit", "--no-commit", "feature")
    if own_change:
        (repository / "main.md").write_text("main, resolved by hand\n", encoding="utf-8")
        git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--no-edit", "--message", "the merge")
    assert origin_git.is_clean_merge(repository, git(repository, "rev-parse", "HEAD"), CALL_TIMEOUT) is clean


def test_a_detached_worktree_holds_the_commit_and_is_removed_after_the_block(
    python_repository: tuple[Path, str],
) -> None:
    repository, commit = python_repository
    (repository / "app" / "edited.py").write_text("edited = 2\n", encoding="utf-8")
    git(repository, "commit", "--quiet", "--all", "--message", "a change")
    with origin_git.detached_worktree(repository, commit, CALL_TIMEOUT) as worktree:
        assert (worktree / "app" / "edited.py").read_text(encoding="utf-8") == "edited = 1\n"
        assert origin_git.head_commit(worktree, CALL_TIMEOUT) == commit
        worktree_git_folder = origin_git.git_folder(worktree / "app", CALL_TIMEOUT)
        assert worktree_git_folder.parent == (repository / ".git" / "worktrees").resolve()
    assert not worktree.exists()
    assert not worktree_git_folder.exists()
    assert str(worktree) not in git(repository, "worktree", "list")


def test_the_files_of_a_detached_worktree_are_gone_before_git_drops_its_record(
    python_repository: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A `git worktree remove` of a scratch tree full of files ran past the git call's
    timeout on a busy machine. Git now removes only the record of a worktree whose files are gone."""
    repository, commit = python_repository
    folder_present_at_removal: list[bool] = []

    def watching_run(command: Sequence[str], timeout: float) -> str:
        if "worktree" in command and "remove" in command:
            folder_present_at_removal.append(Path(command[-1]).exists())
        return run(command, timeout)

    monkeypatch.setattr(origin_git, "run", watching_run)
    with origin_git.detached_worktree(repository, commit, CALL_TIMEOUT) as worktree:
        assert worktree.exists()
    assert folder_present_at_removal == [False]


def test_a_failed_removal_of_the_record_warns_and_the_next_scratch_worktree_prunes_it(
    python_repository: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A `git worktree remove` that ran past its timeout closed a delivery whose
    checks had passed."""
    repository, commit = python_repository
    monkeypatch.setattr(origin_git, "run", timed_out_worktree_call("remove"))
    with origin_git.detached_worktree(repository, commit, CALL_TIMEOUT) as first:
        pass
    assert capsys.readouterr().err == (
        "warning: a cleanup of scratch worktree records failed, and the next prune retries it: "
        f"worktree remove {WORKTREE_CALL_TIMED_OUT}\n"
    )
    # Git prints each path with forward slashes, also on Windows.
    assert first.as_posix() in git(repository, "worktree", "list")
    monkeypatch.undo()
    with origin_git.detached_worktree(repository, commit, CALL_TIMEOUT):
        assert first.as_posix() not in git(repository, "worktree", "list")


def test_a_failed_prune_warns_and_the_block_runs_in_its_scratch_worktree(
    python_repository: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repository, commit = python_repository
    monkeypatch.setattr(origin_git, "run", timed_out_worktree_call("prune"))
    with origin_git.detached_worktree(repository, commit, CALL_TIMEOUT) as worktree:
        assert origin_git.head_commit(worktree, CALL_TIMEOUT) == commit
    assert capsys.readouterr().err.endswith(f"worktree prune {WORKTREE_CALL_TIMED_OUT}\n")
    assert str(worktree) not in git(repository, "worktree", "list")


def test_a_failed_delete_of_the_files_still_removes_the_record(
    python_repository: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    repository, commit = python_repository

    real_rmtree = shutil.rmtree

    def failed_delete_of_the_tree(path: Path, **options: object) -> None:
        """Fail on the worktree, and hand every other folder with its options to the real call. The
        cleanup of a temporary folder passes options that change with the release of Python, such as
        `dir_fd`."""
        if Path(path).name == "tree":
            raise PermissionError(f"cannot delete {path}")
        real_rmtree(path, **options)  # pyright: ignore[reportCallIssue, reportArgumentType] - the options come from the real caller

    monkeypatch.setattr(shutil, "rmtree", failed_delete_of_the_tree)
    with pytest.raises(PermissionError), origin_git.detached_worktree(repository, commit, CALL_TIMEOUT) as worktree:
        pass
    assert str(worktree) not in git(repository, "worktree", "list")


def test_a_prefix_of_one_commit_expands_to_its_full_id(tmp_path: Path, make_repository: MakeRepository) -> None:
    repository = make_repository(tmp_path / "widget", None)
    head = commit(repository, "second")
    tree = git(repository, "rev-parse", "HEAD^{tree}")
    assert origin_git.commit_of_prefix(repository, head[:8], CALL_TIMEOUT) == head
    assert origin_git.commit_of_prefix(repository, tree[:8], CALL_TIMEOUT) is None
    assert origin_git.commit_of_prefix(repository, "31ec6236aabb", CALL_TIMEOUT) is None


def test_the_changed_files_that_a_glob_matches_count_staged_deleted_and_untracked_ones(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    folder = repository / "db" / "migrations"
    folder.mkdir(parents=True)
    for name in ("0001_start.py", "0002_edit.py", "0003_gone.py", "notes.md"):
        (folder / name).write_text("", encoding="utf-8")
    (repository / ".gitignore").write_text("db/migrations/0009_ignored.py\n", encoding="utf-8")
    git(repository, "add", ".")
    git(repository, "commit", "--quiet", "--message", "migrations")
    glob = "db/migrations/*.py"
    assert origin_git.changed_files_matching(repository, glob, CALL_TIMEOUT) == []
    (folder / "0002_edit.py").write_text("edited = 1\n", encoding="utf-8")
    (folder / "0003_gone.py").unlink()
    (folder / "0004_staged.py").write_text("", encoding="utf-8")
    git(repository, "add", "db/migrations/0004_staged.py")
    for name in ("0005_untracked.py", "0009_ignored.py", "later.md"):
        (folder / name).write_text("", encoding="utf-8")
    assert origin_git.changed_files_matching(repository, glob, CALL_TIMEOUT) == [
        "db/migrations/0002_edit.py",
        "db/migrations/0003_gone.py",
        "db/migrations/0004_staged.py",
        "db/migrations/0005_untracked.py",
    ]


def test_a_revision_names_its_commit_and_one_that_names_none_raises(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    first = git(repository, "rev-parse", "HEAD")
    second = commit(repository, "second")
    assert origin_git.commit_of(repository, "main", CALL_TIMEOUT) == second
    assert origin_git.commit_of(repository, f"{second}^1", CALL_TIMEOUT) == first
    with pytest.raises(YesMergeError, match=r"rev-parse --verify origin/main\^\{commit\}` exited 128"):
        origin_git.commit_of(repository, "origin/main", CALL_TIMEOUT)


def test_a_merge_without_a_commit_leaves_the_merge_result_and_a_conflict_raises(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    repository = make_repository(tmp_path / "widget", None)
    (repository / "shared.txt").write_text("start\n", encoding="utf-8")
    git(repository, "add", ".")
    base = commit(repository, "shared")
    for branch, text in (("left", "left\n"), ("right", "right\n")):
        git(repository, "checkout", "--quiet", "-b", branch, base)
        (repository / "shared.txt").write_text(text, encoding="utf-8")
        (repository / f"{branch}.txt").write_text(text, encoding="utf-8")
        git(repository, "add", ".")
        commit(repository, branch)
    git(repository, "checkout", "--quiet", "--detach", base)
    (repository / "main.txt").write_text("main\n", encoding="utf-8")
    git(repository, "add", ".")
    main_head = commit(repository, "main")
    origin_git.merge_without_commit(repository, "left", CALL_TIMEOUT)
    assert (repository / "left.txt").is_file()
    assert (
        origin_git.head_commit(repository, CALL_TIMEOUT),
        (repository / "shared.txt").read_text(encoding="utf-8"),
    ) == (
        main_head,
        "left\n",
    )
    git(repository, "commit", "--quiet", "--message", "merged left")
    with pytest.raises(YesMergeError, match="merge --no-commit --no-ff --quiet right` exited 1: "):
        origin_git.merge_without_commit(repository, "right", CALL_TIMEOUT)


def test_the_top_folder_comes_with_the_branch_and_a_detached_head_has_no_branch(
    python_repository: tuple[Path, str],
) -> None:
    repository, commit = python_repository
    assert origin_git.top_folder_and_branch(repository / "app", CALL_TIMEOUT) == (repository, "main")
    git(repository, "checkout", "--quiet", "--detach", commit)
    assert origin_git.top_folder_and_branch(repository, CALL_TIMEOUT) == (repository, None)


def test_a_repository_without_a_commit_names_its_unborn_branch(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet", "--initial-branch", "fresh")
    assert origin_git.top_folder_and_branch(tmp_path, CALL_TIMEOUT) == (tmp_path.resolve(), "fresh")


def test_a_repository_that_git_cannot_read_has_no_top_folder_and_no_branch(tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("not a gitfile\n", encoding="utf-8")
    assert origin_git.top_folder_and_branch(tmp_path, CALL_TIMEOUT) is None


def test_the_push_target_is_the_upstream_branch_or_none(writer_and_reader: tuple[Path, Path]) -> None:
    _, reader = writer_and_reader
    assert origin_git.push_target(reader, CALL_TIMEOUT) == "main"
    git(reader, "checkout", "--quiet", "-b", "local-only")
    assert origin_git.push_target(reader, CALL_TIMEOUT) is None


def test_the_fetched_default_branch_is_read_from_the_clones_own_refs(writer_and_reader: tuple[Path, Path]) -> None:
    _, reader = writer_and_reader
    assert origin_git.fetched_default_branch(reader, CALL_TIMEOUT) == "main"


def test_a_clone_that_only_pushed_takes_its_origin_head_from_the_remote_once(
    writer_and_reader: tuple[Path, Path],
) -> None:
    """The route of the quick start, `gh repo create --source . --push`, leaves no `origin/HEAD`."""
    writer, _ = writer_and_reader
    git(writer, "push", "--quiet", "--set-upstream", "origin", "main")
    origin_head = ["git", "-C", str(writer), "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"]
    assert answer_or_none(origin_head, CALL_TIMEOUT) is None
    assert origin_git.fetched_default_branch(writer, CALL_TIMEOUT) == "main"
    assert git(writer, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") == "origin/main"


def test_a_set_head_that_loses_the_lock_to_a_second_writer_still_reads_the_ref(
    writer_and_reader: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second guard run writes `origin/HEAD` while it holds git's lock, so this run's `set-head` fails."""
    writer, _ = writer_and_reader
    git(writer, "push", "--quiet", "--set-upstream", "origin", "main")

    def locked_out(command: list[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        if "set-head" in command:
            git(writer, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
            raise YesMergeError("cannot lock ref 'refs/remotes/origin/HEAD'")
        return run(command, timeout, environment=environment)

    monkeypatch.setattr(origin_git, "run", locked_out)
    assert origin_git.fetched_default_branch(writer, CALL_TIMEOUT) == "main"


def test_a_repository_without_origin_has_no_fetched_default_branch(tmp_path: Path) -> None:
    git(tmp_path, "init", "--quiet", "--initial-branch", "main")
    with pytest.raises(YesMergeError, match="remote set-head origin --auto` exited"):
        origin_git.fetched_default_branch(tmp_path, CALL_TIMEOUT)


def dated_commit(folder: Path, monkeypatch: pytest.MonkeyPatch, days_ago: int, *arguments: str) -> None:
    """A commit whose author and committer date lie `days_ago` days back."""
    with monkeypatch.context() as dated:
        when = f"{datetime.now(UTC) - timedelta(days=days_ago):%Y-%m-%dT%H:%M:%S%z}"
        dated.setenv("GIT_COMMITTER_DATE", when)
        dated.setenv("GIT_AUTHOR_DATE", when)
        git(folder, "commit", "--quiet", *arguments)


@pytest.mark.parametrize(
    ("days_ago", "expected"),
    [(30, "the old text"), (45, None), (60, None)],
    ids=["the file at a commit before the date", "no file at the commit before the date", "no commit before the date"],
)
def test_the_file_before_a_date_is_its_text_at_the_newest_commit_before_the_date(  # noqa: PLR0913
    tmp_path: Path,
    make_repository: MakeRepository,
    monkeypatch: pytest.MonkeyPatch,
    days_ago: int,
    expected: str | None,
) -> None:
    """A commit of 50 days ago holds no file, a commit of 40 days ago adds the file, and a commit of
    today changes the file."""
    folder = make_repository(tmp_path / "repository", None)
    dated_commit(folder, monkeypatch, 50, "--allow-empty", "--message", "empty")
    (folder / "file.md").write_text("the old text\n", encoding="utf-8")
    git(folder, "add", "file.md")
    dated_commit(folder, monkeypatch, 40, "--message", "add the file")
    (folder / "file.md").write_text("the new text\n", encoding="utf-8")
    git(folder, "commit", "--quiet", "--all", "--message", "change the file")
    before = datetime.now(UTC) - timedelta(days=days_ago)
    assert origin_git.file_before(folder, "file.md", before, CALL_TIMEOUT) == expected


def test_the_commits_of_a_file_are_those_of_the_first_parent_line_since_the_date_oldest_first(
    tmp_path: Path, make_repository: MakeRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file changes 50 days ago, 40 days ago and in a side branch 35 days ago. The merge of the side
    branch 30 days ago carries that change, and a commit of 20 days ago leaves the file as it is."""
    folder = make_repository(tmp_path / "repository", None)
    for days_ago, text in [(50, "first\n"), (40, "second\n")]:
        (folder / "file.md").write_text(text, encoding="utf-8")
        git(folder, "add", "file.md")
        dated_commit(folder, monkeypatch, days_ago, "--message", f"the file {days_ago} days ago")
    git(folder, "switch", "--quiet", "--create", "side")
    (folder / "file.md").write_text("third\n", encoding="utf-8")
    dated_commit(folder, monkeypatch, 35, "--all", "--message", "the side change")
    git(folder, "switch", "--quiet", "-")
    git(folder, "merge", "--quiet", "--no-ff", "--no-commit", "side")
    dated_commit(folder, monkeypatch, 30, "--message", "the merge")
    dated_commit(folder, monkeypatch, 20, "--allow-empty", "--message", "no change of the file")
    since = datetime.now(UTC) - timedelta(days=45)
    expected = [
        (commit, datetime.fromisoformat(git(folder, "log", "-1", "--format=%cI", commit)))
        for commit in (git(folder, "rev-parse", "HEAD~2"), git(folder, "rev-parse", "HEAD~1"))
    ]
    assert origin_git.commits_of_file(folder, "file.md", since, CALL_TIMEOUT) == expected


def test_the_tree_of_a_worktree_changes_with_a_file_and_leaves_the_index_as_it_is(
    tmp_path: Path, make_repository: MakeRepository
) -> None:
    folder = make_repository(tmp_path / "widget", None)
    before = origin_git.worktree_tree(folder, CALL_TIMEOUT)
    assert origin_git.worktree_tree(folder, CALL_TIMEOUT) == before
    (folder / "new.txt").write_text("written during the run\n", encoding="utf-8")
    assert origin_git.worktree_tree(folder, CALL_TIMEOUT) != before
    assert git(folder, "status", "--porcelain") == "?? new.txt"


@pytest.mark.parametrize(
    ("remote", "by_the_app"),
    [
        ("git@github.com:Acme/widget.git", True),
        ("https://github.com/other/widget.git", False),
        (None, False),
        ("/tmp/a-local-remote.git", False),
    ],
    ids=["owner-with-an-app", "owner-without-an-app", "no-origin", "local-remote"],
)
def test_a_push_runs_as_the_app_of_the_owner_of_the_origin_remote(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    register_app: Callable[[str], Path],
    remote: str | None,
    by_the_app: bool,
) -> None:
    gh_folder = register_app("acme")
    folder = tmp_path / "widget"
    folder.mkdir()
    git(folder, "init", "--quiet")
    if remote is not None:
        git(folder, "remote", "add", "origin", remote)
    environments: list[Mapping[str, str] | None] = []

    def recorded(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        environments.append(environment)
        return ""

    monkeypatch.setattr(origin_git, "run", recorded)
    origin_git.push(folder, "backlog/1", CALL_TIMEOUT)
    (environment,) = environments
    assert environment is not None
    assert (environment.get("GH_CONFIG_DIR") == str(gh_folder)) is by_the_app
    assert (environment.get("GIT_CONFIG_KEY_0") == "url.https://github.com/.insteadOf") is by_the_app


#: Each read of `origins.git` that asks the `origin` remote, by its test id.
ORIGIN_READS: dict[str, Callable[[Path], object]] = {
    "has-remote-branch": lambda folder: origin_git.has_remote_branch(folder, "main", CALL_TIMEOUT),
    "default-branch": lambda folder: origin_git.default_branch(folder, CALL_TIMEOUT),
    "fetched-default-branch": lambda folder: origin_git.fetched_default_branch(folder, CALL_TIMEOUT),
    "fetch": lambda folder: origin_git.fetch(folder, "main", CALL_TIMEOUT),
    "fetch-commit": lambda folder: origin_git.fetch_commit(folder, "0" * 40, CALL_TIMEOUT),
}


@pytest.mark.parametrize("read", ORIGIN_READS.values(), ids=ORIGIN_READS.keys())
def test_a_read_of_the_origin_remote_drops_the_app_of_the_session(  # noqa: PLR0913 -- the fixtures and the case
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    register_app: Callable[[str], Path],
    read: Callable[[Path], object],
) -> None:
    """A session of `acme` reads a private repository of `other`, which the App of `acme` cannot reach.
    The stand-in refuses each command that asks the remote as GitHub refuses that App."""
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "remote", "add", "origin", "git@github.com:other/widget.git")
    # After the git calls: on Windows a `setenv` of an empty value, such as the App's empty credential
    # helper, removes the variable from the process, and git then refuses the incomplete settings.
    for name, value in app_variables(register_app("acme")).items():
        monkeypatch.setenv(name, value)
    environments: list[Mapping[str, str] | None] = []

    def refused(command: Sequence[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        environments.append(environment)
        raise YesMergeError("remote: Repository not found.")

    monkeypatch.setattr(origin_git, "run", refused)
    with pytest.raises(YesMergeError, match="Repository not found"):
        read(tmp_path)
    (environment,) = environments
    assert environment is not None
    assert "GH_CONFIG_DIR" not in environment
    assert "GIT_CONFIG_KEY_0" not in environment


@pytest.mark.parametrize("state", ["no commit", "untracked", "committed", "committed folder"])
def test_head_holds_only_a_committed_file_and_a_repository_without_a_commit_holds_none(
    tmp_path: Path, make_repository: MakeRepository, state: str
) -> None:
    folder = tmp_path / "widget"
    if state == "no commit":
        folder.mkdir()
        git(folder, "init", "--quiet")
    else:
        make_repository(folder, None)
    if state == "committed folder":
        (folder / "yesmerge.toml").mkdir()
        (folder / "yesmerge.toml" / "file").write_text("")
    else:
        (folder / "yesmerge.toml").write_text("")
    if state.startswith("committed"):
        git(folder, "add", "yesmerge.toml")
        commit(folder, "Set up YesMerge")
    assert origin_git.head_holds_file(folder, "yesmerge.toml", CALL_TIMEOUT) == (state == "committed")
