"""`yesmerge review replay`: the reviewers of a replay, the blind findings of a PR, the clone that a
reviewer run reviews, and the whole replay of a merged PR."""

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest
from conftest import RegisteredCheckout, git, github_sample

from yesmerge.cli import main, review, review_replay
from yesmerge.cli.sql import HIDDEN_TABLES_VARIABLE
from yesmerge.domain.review_launch import ReviewerFinding
from yesmerge.domain.review_replay import (
    BlindFindings,
    ReplayedHead,
    ReplayKey,
    ReplayReviewer,
    ReplayRun,
    blind_findings,
    replay_reviewers,
)
from yesmerge.models import YesMergeError
from yesmerge.models.github import ChangedFile, Comment, Issue, PullRequest
from yesmerge.models.reviews import NewReviewRun
from yesmerge.models.work import NewWorkItem
from yesmerge.names import PLUGIN_ID
from yesmerge.origins import agent_clis, antigravity, claude, command, github
from yesmerge.origins import git as git_origin
from yesmerge.store.connection import open_database
from yesmerge.store.reviews import add_review_run
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.work import add_work_item, set_pr_number

PR = 248
NOW = datetime(2026, 11, 14, 9, tzinfo=UTC)
GIT_TIMEOUT = 10.0
FINDINGS_FILE = re.compile(r"to the file (\S+), with the Write tool")
CLAUDE_REVIEWER = "claude-opus-5-5:high"
CODEX_REVIEWER = "gpt-6.1-sol:high"
CLAUDE_LABEL = "claude-opus-5-5-high-1"
CODEX_LABEL = "gpt-6.1-sol-high-1"
#: The session id that the fake Codex run prints on its standard error.
CODEX_SESSION = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
#: The folder of the plugin that a session of the primary checkout loads.
PLUGIN_FOLDER = Path("/cache/yesmerge/1")
REPLAYED = ReplayedHead(pr=PR, head="b" * 40, base="a" * 40, head_source="round 1")


@pytest.mark.parametrize(
    ("specs", "expected"),
    [
        (["claude-opus-5-5"], [("claude", "claude-opus-5-5", None, "claude-opus-5-5-default-1")]),
        (
            [CODEX_REVIEWER, CODEX_REVIEWER, "gpt-6.1-sol:medium"],
            [
                ("codex", "gpt-6.1-sol", "high", "gpt-6.1-sol-high-1"),
                ("codex", "gpt-6.1-sol", "high", "gpt-6.1-sol-high-2"),
                ("codex", "gpt-6.1-sol", "medium", "gpt-6.1-sol-medium-1"),
            ],
        ),
    ],
    ids=["default-effort", "a-second-run-of-one-reviewer"],
)
def test_each_reviewer_gets_its_vendor_and_a_label_of_its_own(
    specs: list[str], expected: list[tuple[str, str, str | None, str]]
) -> None:
    reviewers = replay_reviewers(specs)
    assert [(item.vendor, item.model, item.effort, item.label) for item in reviewers] == expected


def test_a_reviewer_of_no_vendor_is_refused() -> None:
    with pytest.raises(YesMergeError, match="the model llama-3, which is a model of no vendor"):
        replay_reviewers(["llama-3:high"])


def replay_run(label: str, bodies: Sequence[str], failure: str | None = None) -> ReplayRun:
    model = label.rsplit("-", 2)[0]
    reviewer = ReplayReviewer(
        vendor="codex" if model.startswith("gpt-") else "claude", model=model, effort="high", label=label
    )
    return ReplayRun(
        reviewer=reviewer,
        replayed=REPLAYED,
        started_at=NOW,
        duration_s=1.0,
        exit_status=0 if failure is None else 1,
        session_id=None,
        failure=failure,
        findings=[ReviewerFinding(path="a.py", line=index, body=body) for index, body in enumerate(bodies, start=1)],
    )


def test_the_blind_findings_hide_the_reviewer_and_the_key_names_it() -> None:
    runs = [
        replay_run(CLAUDE_LABEL, ["[Claude] one", "[Claude] two"]),
        replay_run(CODEX_LABEL, ["[Codex] three"]),
        replay_run("gpt-6.1-sol-high-2", [], failure="the run exited 1"),
    ]
    blind, key = blind_findings(REPLAYED, runs)
    assert [finding.id for finding in blind.findings] == ["F01", "F02", "F03"]
    assert sorted(finding.body for finding in blind.findings) == ["one", "three", "two"]
    labels = {finding.body: key.reviewer_of_id[finding.id] for finding in blind.findings}
    assert labels == {"one": CLAUDE_LABEL, "two": CLAUDE_LABEL, "three": CODEX_LABEL}
    assert key.failed_reviewers == ["gpt-6.1-sol-high-2"]
    assert "claude" not in blind.model_dump_json() and "gpt" not in blind.model_dump_json()
    assert blind_findings(REPLAYED, runs) == (blind, key)


@pytest.mark.parametrize(("count", "refused"), [(5, False), (github.COMPARE_FILE_LIMIT, True)])
def test_the_compared_files_read_each_changed_file_and_a_cut_list_is_refused(
    monkeypatch: pytest.MonkeyPatch, count: int, refused: bool
) -> None:
    sample = json.loads(github_sample("compare"))
    sample["files"] = (sample["files"] * github.COMPARE_FILE_LIMIT)[:count]

    def answered(command: list[str], timeout: float, *, environment: Mapping[str, str] | None = None) -> str:
        assert command[-1] == "repos/acme/widget/compare/base...head"
        return json.dumps(sample)

    monkeypatch.setattr(github, "run", answered)
    if refused:
        with pytest.raises(YesMergeError, match=f"GitHub lists only the first {github.COMPARE_FILE_LIMIT} files"):
            github.compared_files("acme/widget", "base", "head", GIT_TIMEOUT)
    else:
        files = github.compared_files("acme/widget", "base", "head", GIT_TIMEOUT)
        assert files[0].path == "docs/superpowers/plans/2026-09-24-yesmerge-plan.md"
        assert len(files) == count


def commit(folder: Path, path: str, text: str) -> str:
    (folder / path).write_text(text)
    git(folder, "add", path)
    git(folder, "commit", "--quiet", "--message", f"write {path}")
    return git(folder, "rev-parse", "HEAD").strip()


def test_a_shared_clone_diffs_against_its_set_branch_and_leaves_the_repository_as_it_was(
    tmp_path: Path, registered_checkout: RegisteredCheckout
) -> None:
    folder = registered_checkout.folder
    base = commit(folder, "a.py", "a\n")
    head = commit(folder, "b.py", "b\n")
    commit(folder, "c.py", "c\n")
    clone = tmp_path / "clone"
    git_origin.shared_clone(folder, clone, head, GIT_TIMEOUT)
    git_origin.set_branch(clone, "main", base, GIT_TIMEOUT)
    assert git(clone, "diff", "--name-only", "origin/main...HEAD").split() == ["b.py"]
    assert git(clone, "remote").strip() == ""
    assert git(folder, "rev-parse", "main").strip() != base


FINDINGS: dict[str, list[dict[str, object]]] = {
    "claude": [{"path": "a.py", "line": 1, "body": "[Claude] the first defect"}],
    "codex": [{"path": None, "line": None, "body": "[Codex] the second defect"}],
    "gemini": [{"path": "a.py", "line": 1, "body": "[Gemini] the third defect"}],
}
#: How a fake reviewer run of a vendor fails: it exits 1, writes no findings file, runs past its time
#: limit, or writes a file into its clone.
type FailedEnd = Literal["exit 1", "no file", "timeout", "written"]
#: The reviewer of the vendor gemini, whose settings deny every command.
GEMINI_REVIEWER = "gemini-4-argon-high:high"
GEMINI_LABEL = "gemini-4-argon-high-high-1"
#: The sentence of the prompt of an `agy` run that names its diff file.
DIFF_FILE = re.compile(r"Read the PR's diff in the file (\S+) in place of")


class FakeReviewerRun:
    """The vendor's CLI as `run_to_log` would start it: the reviewer writes `FINDINGS` of its vendor into
    its findings file, the file of `-o` for Codex and the file that the prompt names for Claude, and
    exits 0, unless `failed` names how the run of its vendor fails. An `agy` run prints its findings
    in its answer, and the fake keeps the text of its diff file. The fake records the vendor, the head
    and the `origin/main` of the folder of each run, whether the run inherits one descriptor, a
    descriptor of its log, the tables that the run's environment hides from `yesmerge sql`, and the
    plugin folder of the run's command line by vendor, None without one."""

    def __init__(self, failed: Mapping[str, FailedEnd]) -> None:
        self.failed = failed
        self.runs: list[tuple[str, str, str]] = []
        self.diffs: list[str] = []
        self.inherits_its_log: list[bool] = []
        self.hidden_tables: list[str | None] = []
        self.plugin_folders: dict[str, str | None] = {}

    def __call__(  # noqa: PLR0913 -- the signature of `run_to_log`
        self,
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
        error_log: Path | None = None,
    ) -> int:
        vendor = {"codex": "codex", "agy": "gemini"}.get(started[0], "claude")
        option = "--plugin-dir"
        self.plugin_folders[vendor] = started[started.index(option) + 1] if option in started else None
        head = git(folder, "rev-parse", "HEAD").strip()
        self.runs.append((vendor, head, git(folder, "rev-parse", "origin/main").strip()))
        log.write_text("the review\n", encoding="utf-8")
        inodes = [os.fstat(descriptor).st_ino for descriptor in inherited_descriptors]
        self.inherits_its_log.append(inodes == [log.stat().st_ino])
        self.hidden_tables.append(environment.get(HIDDEN_TABLES_VARIABLE))
        if error_log is not None:
            error_log.write_text(f"session id: {CODEX_SESSION}\n" if vendor == "codex" else "")
        failed = self.failed.get(vendor)
        if failed == "timeout":
            raise command.RunTimedOutError("the run timed out", -9)
        if failed == "written":
            (folder / "made.txt").write_text("written by the reviewer\n")
        if vendor == "gemini":
            self.answer(started, log)
        elif failed != "no file":
            Path(self.findings_file(vendor, started)).write_text(json.dumps(FINDINGS[vendor]), encoding="utf-8")
        return 1 if failed == "exit 1" else 0

    def answer(self, started: Sequence[str], log: Path) -> None:
        """Keep the diff file that the prompt of the `agy` run names, and print the run's answer."""
        named = DIFF_FILE.search(started[2])
        assert named is not None, "the prompt names the diff file"
        self.diffs.append(Path(named[1]).read_text(encoding="utf-8"))
        answer = {
            "conversation_id": CODEX_SESSION,
            "status": "SUCCESS",
            "structured_output": {"findings": FINDINGS["gemini"]},
            "usage": {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 5},
        }
        log.write_text(json.dumps(answer) + "\n", encoding="utf-8")

    @staticmethod
    def findings_file(vendor: str, started: Sequence[str]) -> str:
        if vendor == "codex":
            return started[started.index("-o") + 1]
        named = FINDINGS_FILE.search(started[-1])
        assert named is not None, "the prompt names the findings file"
        return named[1]


ISSUE = Issue(
    title="The widget",
    body="**Why:** the widget is missing.",
    created_at=NOW,
    labels=("backlog",),
    state="closed",
    pull_request=False,
    closing=None,
    closed_at=NOW,
    author="acme",
    author_role="OWNER",
)
#: The files that GitHub gives as the files of the round-1 head.
CHANGED = [ChangedFile.model_validate({"filename": "a.py", "additions": 1, "deletions": 0, "status": "added"})]


class FakeGithub:
    """GitHub as the replay reads it: the PR `answer`, the issue `ISSUE` and the files `CHANGED`."""

    def __init__(self, answer: PullRequest) -> None:
        self.answer = answer

    def pull_request(self, repo: str, number: int, timeout: float) -> PullRequest:
        return self.answer

    def issue(self, repo: str, number: int, timeout: float) -> Issue:
        return ISSUE

    def compared_files(self, repo: str, base: str, head: str, timeout: float) -> list[ChangedFile]:  # noqa: PLR0913 -- the signature of `github.compared_files`
        return CHANGED


def no_conversation(repo: str, number: int, timeout: float) -> list[Comment]:
    """A PR conversation without comments."""
    return []


def no_fetch(folder: Path, commit: str, timeout: float) -> None:
    """A fetch that reaches no remote, because the registered checkout already holds every commit."""


@dataclass(frozen=True)
class Merged:
    """The commits of the merged PR `PR`, and the GitHub that gives the PR."""

    commits: dict[str, str]
    github: FakeGithub


def plugin_row(project: Path | None, folder: Path, *, enabled: bool = True) -> claude.PluginRow:
    """The row of the plugin list for the install in `project`, or at user scope for None, whose version
    is in `folder`."""
    scope = "user" if project is None else "project"
    fields = {"id": PLUGIN_ID, "enabled": enabled, "scope": scope, "projectPath": project, "installPath": folder}
    return claude.PluginRow.model_validate(fields)


class PluginList:
    """The rows that `claude plugin list --json` prints, and the folder and the environment of each read."""

    def __init__(self, rows: list[claude.PluginRow]) -> None:
        self.rows = rows
        self.reads: list[Path] = []
        self.environments: list[Mapping[str, str]] = []

    def plugin_rows(self, folder: Path, environment: Mapping[str, str], _timeout: float) -> list[claude.PluginRow]:
        self.reads.append(folder)
        self.environments.append(environment)
        return self.rows


@pytest.fixture
def plugin_list(registered_checkout: RegisteredCheckout, monkeypatch: pytest.MonkeyPatch) -> PluginList:
    """The plugin list of a machine with an install in another project before the one of the checkout."""
    other = plugin_row(Path("/another/project"), Path("/cache/yesmerge/older"))
    fake = PluginList([other, plugin_row(registered_checkout.folder, PLUGIN_FOLDER)])
    monkeypatch.setattr(claude, "plugin_rows", fake.plugin_rows)
    return fake


@pytest.fixture
def merged(  # noqa: PLR0913 -- the fixtures of the merged PR
    registered_checkout: RegisteredCheckout,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    plugin_list: PluginList,
) -> Merged:
    """The registered checkout with PR `PR` merged: the branch `backlog/7` from the commit `base` of
    main, whose commit `round 1` round 1 reviewed and whose commit `final` merged as the commit `merge`. A
    session of the checkout loads the plugin of `PLUGIN_FOLDER`."""
    folder = registered_checkout.folder
    base = commit(folder, "yesmerge.toml", '[project]\ndefault_branch = "main"\n')
    git(folder, "checkout", "--quiet", "-b", "backlog/7")
    round_1 = commit(folder, "a.py", "a\n")
    final = commit(folder, "b.py", "b\n")
    git(folder, "checkout", "--quiet", "main")
    git(folder, "merge", "--quiet", "--no-ff", "--message", "merge", "backlog/7")
    merge = git(folder, "rev-parse", "HEAD").strip()
    with open_database() as connection:
        item = add_work_item(connection, NewWorkItem(project_id=1, branch="backlog/7", intake=None, at=NOW))
        assert item is not None
        set_pr_number(connection, item, PR)
        add_review_run(connection, round_1_run(item.id, round_1), [])
    fake = FakeGithub(
        PullRequest(
            number=PR,
            title="Add the widget",
            body="Closes #7.",
            state="MERGED",
            draft=False,
            head_branch="backlog/7",
            head_sha=final,
            base_branch="main",
            labels=(),
            mergeable="UNKNOWN",
            merge_state="UNKNOWN",
            merge_sha=merge,
            merged_at=NOW,
            author="acme",
            author_role="OWNER",
        )
    )
    monkeypatch.setattr(github, "pull_request", fake.pull_request)
    monkeypatch.setattr(github, "issue", fake.issue)
    monkeypatch.setattr(github, "compared_files", fake.compared_files)
    monkeypatch.setattr(github, "conversation_comments", no_conversation)
    monkeypatch.setattr(git_origin, "fetch_commit", no_fetch)
    monkeypatch.setattr(review_replay, "FINDINGS_ROOT", tmp_path)
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", tmp_path / "answers")
    return Merged({"base": base, "round 1": round_1, "final": final, "merge": merge}, fake)


def round_1_run(work_item_id: int, head: str) -> NewReviewRun:
    return NewReviewRun(
        work_item_id=work_item_id,
        head_sha=head,
        review_number=1,
        page=False,
        vendor="codex",
        model="gpt-6.1-terra",
        implementer_model="claude-opus-5-5",
        role="scheduled",
        status="ok",
        independence="clean",
        independence_note=None,
        started_at=NOW,
        duration_s=None,
        recorded_at=NOW,
        reviewer_session_id=None,
    )


def replay(out: Path) -> int:
    return main(
        [
            "review",
            "replay",
            "--pr",
            str(PR),
            "--reviewer",
            CLAUDE_REVIEWER,
            "--reviewer",
            CODEX_REVIEWER,
            "--out",
            str(out),
        ]
    )


def test_a_replay_reviews_the_round_1_head_posts_nothing_and_writes_blind_findings(
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def no_post(*_arguments: object) -> str:
        raise AssertionError("the replay posts nothing")

    monkeypatch.setattr(github, "add_comment", no_post)
    monkeypatch.setattr(github, "add_line_comment", no_post)
    fake = FakeReviewerRun({})
    monkeypatch.setattr(command, "run_to_log", fake)
    out = tmp_path / "replay"
    assert replay(out) == 0
    assert sorted(fake.runs) == [
        ("claude", merged.commits["round 1"], merged.commits["base"]),
        ("codex", merged.commits["round 1"], merged.commits["base"]),
    ]
    assert fake.inherits_its_log == [True, True], "each reviewer inherits the lock on its log"
    assert fake.hidden_tables == ["review_findings", "review_findings"]
    folder = out / f"pr-{PR}"
    blind = BlindFindings.model_validate_json((folder / "findings.json").read_text())
    assert blind.replayed == ReplayedHead(
        pr=PR, head=merged.commits["round 1"], base=merged.commits["base"], head_source="round 1"
    )
    assert sorted(finding.body for finding in blind.findings) == ["the first defect", "the second defect"]
    key = ReplayKey.model_validate_json((folder / "key.json").read_text())
    assert sorted(key.reviewer_of_id.values()) == [CLAUDE_LABEL, CODEX_LABEL]
    assert key.failed_reviewers == []
    assert (folder / f"{CODEX_LABEL}.log").read_text() == "the review\n"
    codex_run = ReplayRun.model_validate_json((folder / f"{CODEX_LABEL}.json").read_text())
    assert codex_run.session_id == CODEX_SESSION
    assert replay(out) == 0
    assert len(fake.runs) == 2, "a second replay keeps the findings of the first and runs nothing"


@pytest.mark.parametrize(
    ("failed", "failure"),
    [
        ("exit 1", "the run exited 1"),
        ("no file", "the reviewer wrote no findings file"),
        ("timeout", "yesmerge stopped the run at its timeout limit"),
    ],
)
def test_a_failed_run_is_named_in_the_key_runs_again_and_exits_1(  # noqa: PLR0913
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failed: FailedEnd, failure: str
) -> None:
    fake = FakeReviewerRun({"codex": failed})
    monkeypatch.setattr(command, "run_to_log", fake)
    out = tmp_path / "replay"
    assert replay(out) == 1
    folder = out / f"pr-{PR}"
    key = ReplayKey.model_validate_json((folder / "key.json").read_text())
    assert key.failed_reviewers == [CODEX_LABEL]
    assert list(key.reviewer_of_id.values()) == [CLAUDE_LABEL]
    run = ReplayRun.model_validate_json((folder / f"{CODEX_LABEL}.json").read_text())
    assert run.failure is not None and run.failure.startswith(failure)
    fake.failed = {}
    assert replay(out) == 0
    assert [vendor for vendor, _, _ in fake.runs[2:]] == ["codex"]


def test_a_run_whose_agent_cli_fails_its_start_check_fails(
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def failed_start(_program: str, _folder: Path, _environment: Mapping[str, str]) -> agent_clis.FailedStart:
        return agent_clis.FailedStart(exit_status=127, message="no such program", output="")

    monkeypatch.setattr(agent_clis, "failed_start", failed_start)
    out = tmp_path / "replay"
    assert replay(out) == 1
    folder = out / f"pr-{PR}"
    run = ReplayRun.model_validate_json((folder / f"{CLAUDE_LABEL}.json").read_text())
    assert run.failure is not None and run.failure.startswith("the run exited 127")
    assert (folder / f"{CLAUDE_LABEL}.log").read_text().startswith("the start check failed: no such program")


@pytest.mark.parametrize(
    ("fetch_error", "exit_status", "head"),
    [
        ("fatal: remote error: upload-pack: not our ref", 0, "final"),
        ("fatal: unable to access 'https://github.com/': Operation timed out", 1, None),
    ],
    ids=["gone", "timed-out"],
)
def test_a_round_1_head_that_github_no_longer_gives_replays_the_final_head_and_another_fetch_failure_stops(  # noqa: PLR0913
    merged: Merged,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    fetch_error: str,
    exit_status: int,
    head: str | None,
) -> None:
    def fetch_commit(folder: Path, commit: str, timeout: float) -> None:
        if commit == merged.commits["round 1"]:
            raise YesMergeError(f"`git fetch` exited 128: {fetch_error}")

    monkeypatch.setattr(git_origin, "fetch_commit", fetch_commit)
    fake = FakeReviewerRun({})
    monkeypatch.setattr(command, "run_to_log", fake)
    assert replay(tmp_path / "replay") == exit_status
    assert {seen for _, seen, _ in fake.runs} == (set() if head is None else {merged.commits[head]})
    if head is not None:
        blind = BlindFindings.model_validate_json((tmp_path / "replay" / f"pr-{PR}" / "findings.json").read_text())
        assert blind.replayed.head_source == head


@pytest.mark.parametrize("user_scope", [False, True], ids=["install-of-the-checkout", "user-scope-listed-first"])
def test_a_claude_run_loads_the_plugin_of_the_primary_checkout_in_its_clone(  # noqa: PLR0913 -- the fixtures and the case
    merged: Merged,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    registered_checkout: RegisteredCheckout,
    plugin_list: PluginList,
    user_scope: bool,
) -> None:
    if user_scope:
        later = plugin_row(registered_checkout.folder, Path("/cache/yesmerge/later"))
        plugin_list.rows[-1:] = [plugin_row(None, PLUGIN_FOLDER), later]
    fake = FakeReviewerRun({})
    monkeypatch.setattr(command, "run_to_log", fake)
    assert replay(tmp_path / "replay") == 0
    assert fake.plugin_folders == {"claude": str(PLUGIN_FOLDER), "codex": None}
    assert plugin_list.reads == [registered_checkout.folder]


@pytest.mark.parametrize("enabled", [False, None], ids=["not-enabled", "installed-in-another-project-only"])
def test_a_replay_whose_claude_run_would_lack_the_plugin_is_refused_before_its_first_run(  # noqa: PLR0913 -- the fixtures and the case
    merged: Merged,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    registered_checkout: RegisteredCheckout,
    plugin_list: PluginList,
    capsys: pytest.CaptureFixture[str],
    enabled: bool | None,
) -> None:
    del plugin_list.rows[-1]
    if enabled is not None:
        plugin_list.rows.append(plugin_row(registered_checkout.folder, PLUGIN_FOLDER, enabled=enabled))
    fake = FakeReviewerRun({})
    monkeypatch.setattr(command, "run_to_log", fake)
    assert replay(tmp_path / "replay") == 1
    assert f"no enabled install of {PLUGIN_ID} covers {registered_checkout.folder}" in capsys.readouterr().err
    assert fake.runs == []


def test_the_plugin_list_gets_the_config_folder_and_no_other_variable_of_the_project(  # noqa: PLR0913 -- the fixtures of the case
    merged: Merged,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    registered_checkout: RegisteredCheckout,
    plugin_list: PluginList,
) -> None:
    folder = registered_checkout.folder
    (folder / "project.env").write_text("SHOP_SECRET=hidden\nCLAUDE_CONFIG_DIR=/config\n")
    (folder / "yesmerge.toml").write_text(
        '[project]\ndefault_branch = "main"\n[runner]\nenvironment_file = "project.env"\n'
    )
    monkeypatch.setattr(command, "run_to_log", FakeReviewerRun({}))
    assert replay(tmp_path / "replay") == 0
    environment = plugin_list.environments[0]
    assert environment["CLAUDE_CONFIG_DIR"] == "/config"
    assert "SHOP_SECRET" not in environment


def test_a_replay_without_a_claude_reviewer_reads_no_plugin_list(  # noqa: PLR0913 -- the fixtures of the case
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, plugin_list: PluginList
) -> None:
    monkeypatch.setattr(command, "run_to_log", FakeReviewerRun({}))
    arguments = ["review", "replay", "--pr", str(PR), "--reviewer", CODEX_REVIEWER]
    assert main([*arguments, "--out", str(tmp_path / "replay")]) == 0
    assert plugin_list.reads == []


def test_a_pr_without_a_round_1_replays_its_final_head(
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with open_database() as connection:
        connection.execute("DELETE FROM review_runs")
    fake = FakeReviewerRun({})
    monkeypatch.setattr(command, "run_to_log", fake)
    assert replay(tmp_path / "replay") == 0
    assert {head for _, head, _ in fake.runs} == {merged.commits["final"]}


def test_an_open_pr_is_refused(merged: Merged, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    merged.github.answer = merged.github.answer.model_copy(update={"merge_sha": None, "state": "OPEN"})
    assert replay(tmp_path / "replay") == 1
    assert f"PR #{PR} has not merged" in capsys.readouterr().err


def test_a_replay_refuses_a_run_whose_log_another_replay_holds(  # noqa: PLR0913
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeReviewerRun({})
    monkeypatch.setattr(command, "run_to_log", fake)
    out = tmp_path / "replay"
    (out / f"pr-{PR}").mkdir(parents=True)
    with review.sole_launch(out / f"pr-{PR}" / f"{CODEX_LABEL}.log"):
        assert replay(out) == 1
    assert "another launch of this reviewer run still runs" in capsys.readouterr().err
    assert all(vendor != "codex" for vendor, _, _ in fake.runs)


@pytest.mark.parametrize(
    ("failed", "failure"), [(None, None), ("written", "the reviewer run changed the files of its clone")]
)
def test_a_gemini_reviewer_reads_its_diff_in_a_file_and_may_not_write_in_its_clone(  # noqa: PLR0913
    merged: Merged, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failed: FailedEnd | None, failure: str | None
) -> None:
    fake = FakeReviewerRun({} if failed is None else {"gemini": failed})
    monkeypatch.setattr(command, "run_to_log", fake)
    out = tmp_path / "replay"
    arguments = ["review", "replay", "--pr", str(PR), "--reviewer", GEMINI_REVIEWER, "--reviewer", CLAUDE_REVIEWER]
    assert main([*arguments, "--out", str(out)]) == (0 if failed is None else 1)
    assert "+++ b/a.py" in fake.diffs[0]
    assert "b.py" not in fake.diffs[0], "the diff ends at the round-1 head"
    run = ReplayRun.model_validate_json((out / f"pr-{PR}" / f"{GEMINI_LABEL}.json").read_text())
    if failure is None:
        assert [finding.body for finding in run.findings] == ["[Gemini] the third defect"]
        assert run.session_id == CODEX_SESSION, "the run names the conversation id of its answer"
    else:
        assert run.failure is not None and run.failure.startswith(failure)
    claude = ReplayRun.model_validate_json((out / f"pr-{PR}" / f"{CLAUDE_LABEL}.json").read_text())
    assert claude.failure is None, "the file of the gemini run stays in the gemini run's own clone"
