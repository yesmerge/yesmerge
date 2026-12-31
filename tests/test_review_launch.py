"""`yesmerge review launch`: the model of each reviewer run, the command line that starts it, and the run
that the launch writes down, with the findings of a Claude reviewer posted on the PR."""

import contextlib
import dataclasses
import json
import re
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from pathlib import Path
from typing import NoReturn

import psutil
import pytest
from conftest import CALL_TIMEOUT, COMMENT_URL, FakeMachine, Human, RegisteredCheckout, checkpoint_row
from conftest import git as run_git
from platform_marks import SIGKILL_EXIT_STATUS, only_on_posix
from programs import PYTHON_PROGRAM, SLEEPER, python_command
from pydantic import ValidationError
from runner_error_lines import runner_errors
from tool_run_lines import tool_runs

from yesmerge import workers
from yesmerge.cli import headless_runs, main, note, review, review_round
from yesmerge.cli.review_round import (
    FAILED_END_FLAG,
    IN_THIS_PROCESS_FLAG,
    SUBSTITUTE_FLAG,
    RoundFolder,
    RoundRun,
    RoundVendors,
    exit_status,
    launch_arguments,
    runs_of_round,
)
from yesmerge.cli.sql import HIDDEN_TABLES_VARIABLE
from yesmerge.cli.standards import skill_files
from yesmerge.config import CLAUDE_TOKEN_VARIABLE, MachineConfig
from yesmerge.domain.approvals import Quote
from yesmerge.domain.display import local_time
from yesmerge.domain.human_list import effective_list
from yesmerge.domain.model_roles import EFFORT_OF_ROLE, MODEL_OF_ROLE
from yesmerge.domain.review_launch import (
    CLAUDE_IDENTITY,
    DIFF_FILE_NAME,
    FINDINGS_ANSWER_SCHEMA,
    REUSE_TAG,
    REVIEWER_OPENING,
    VENDOR_OUTAGE_FILE,
    Arm,
    ArmRun,
    LaunchRequest,
    PriorReview,
    ReviewerFinding,
    ReviewRequest,
    arm_of_round,
    comment_body,
    instruction_document_clause,
    launch_refusal,
    pull_request_context,
    review_request_text,
    unmatched_comment_with_item,
)
from yesmerge.entry import install_marker
from yesmerge.models import Project, YesMergeError
from yesmerge.models.challenges import Answer, NewChallenge, second_review_key
from yesmerge.models.evidence import CheckName, EvidenceCheck
from yesmerge.models.github import (
    ChangedFile,
    Comment,
    DiffComment,
    Issue,
    LineComment,
    PullRequest,
    PullRequestComments,
)
from yesmerge.models.human_list import HumanTiers
from yesmerge.models.reviews import FixDisposition, NewReviewFinding, NewReviewRun, RunRole, Vendor
from yesmerge.models.usage import FailedRow, Sample
from yesmerge.models.work import Intake, NewWorkItem
from yesmerge.origins import agent_clis, antigravity, child_processes, claude, codex, command, git, github, processes
from yesmerge.origins.child_processes import KILLED_EXIT_STATUS
from yesmerge.origins.command import run_to_log as real_run_to_log
from yesmerge.project import TiersSection
from yesmerge.prompts import PACKAGE_PROMPTS, filled_prompt
from yesmerge.store.challenges import add_challenge
from yesmerge.store.complexity import add_checkpoint
from yesmerge.store.connection import Connection, open_database
from yesmerge.store.evidence import put_evidence_check
from yesmerge.store.reviews import add_review_run
from yesmerge.store.tool_runs import RunPurpose
from yesmerge.store.usage import add_usage_row, add_usage_rows
from yesmerge.store.work import add_work_item, set_pr_number

PR = 248
SESSION = "019a2b3c-4d5e-7f60-8a9b-0c1d2e3f4a5b"
FINDINGS_FILE = re.compile(r"to the file (\S+), with the Write tool")
#: The sentence that opens the findings paragraph of a Codex reviewer run, which tells the run to end with
#: the findings as its last message.
CODEX_WRITING = "\n\n" + filled_prompt("reviewer/findings_writing_codex.md").strip() + "\n\n- Write one object"
#: The first words of the findings paragraph of each vendor's reviewer run.
FINDINGS_START: dict[Vendor, str] = {"claude": "Write your findings as one JSON list", "codex": "End the session"}
#: The text that the findings paragraph, and so the prompt of every reviewer run, ends with.
PROMPT_END = "```"
#: The paragraph that follows the opening of a Codex reviewer run's prompt.
SANDBOX = "Your sandbox refuses every write and every network call"
#: The end of the context paragraph, which stands before the review request of every reviewer run other than
#: the reuse reviewer.
CONTEXT_END = "Write no Fix that asks the human.\n\n"
#: The end of the reuse reviewer's context paragraph, which only names where the reuse reviewer reads the PR.
REUSE_CONTEXT_END = "...HEAD`.\n\n"
INSTALLED_STANDARDS = "`~/.local/share/yesmerge/coding-standards.md`"
#: The seconds that a test's own read of a checkout's head may take.
GIT_TIMEOUT = 10.0
NOW = datetime(2026, 10, 31, 9, tzinfo=UTC)
#: A finding of review 1 that scored 7 and was fixed, which lets review 2 run.
SERIOUS_FIXED: tuple[int, FixDisposition] = (7, "as-proposed")


@pytest.mark.parametrize(
    ("vendor", "review_number", "spec_pr", "model", "effort"),
    [
        ("codex", 1, False, MODEL_OF_ROLE["codex-fast"], EFFORT_OF_ROLE["codex-fast"]),
        ("codex", 1, True, MODEL_OF_ROLE["codex-strong"], EFFORT_OF_ROLE["codex-strong"]),
        ("claude", 1, False, MODEL_OF_ROLE["claude-strong"], EFFORT_OF_ROLE["claude-strong"]),
        ("codex", 2, False, MODEL_OF_ROLE["codex-strong"], EFFORT_OF_ROLE["codex-strong"]),
        ("claude", 3, False, MODEL_OF_ROLE["claude-strong"], "xhigh"),
        ("gemini", 1, False, MODEL_OF_ROLE["gemini-fast"], EFFORT_OF_ROLE["gemini-fast"]),
        ("gemini", 1, True, MODEL_OF_ROLE["gemini-strong"], EFFORT_OF_ROLE["gemini-strong"]),
        ("gemini", 3, False, MODEL_OF_ROLE["gemini-fast"], EFFORT_OF_ROLE["gemini-fast"]),
    ],
    ids=[
        "round-1-codex",
        "round-1-codex-spec-pr",
        "round-1-claude",
        "round-2-codex",
        "round-3-claude",
        "round-1-gemini",
        "round-1-gemini-spec-pr",
        "round-3-gemini",
    ],
)
def test_the_round_gives_the_arm_its_model_and_effort(  # noqa: PLR0913
    vendor: Vendor, review_number: int, spec_pr: bool, model: str, effort: str | None
) -> None:
    arm = arm_of_round(vendor, review_number, spec_pr=spec_pr, new_session_id=SESSION)
    assert (arm.model, arm.effort) == (model, effort)
    assert arm.session_id == (SESSION if vendor == "claude" else None)


@pytest.mark.parametrize(
    ("arm", "last_message", "expected"),
    [
        (
            Arm(vendor="claude", model="claude-opus-5-5", effort="xhigh", session_id=SESSION),
            None,
            claude.headless_command(
                claude.HeadlessSession(
                    session_id=SESSION, model="claude-opus-5-5", effort="xhigh", settings=Path("/settings.json")
                ),
                "review it",
            ),
        ),
        (
            Arm(vendor="codex", model="gpt-5.6-terra", effort="high", session_id=None),
            Path("/tmp/findings.json"),
            codex.exec_command(
                codex.ExecRun(model="gpt-5.6-terra", effort="high", last_message=Path("/tmp/findings.json")),
                "review it",
            ),
        ),
        (
            Arm(vendor="gemini", model="gemini-4-argon-high", effort="high", session_id=None),
            Path("/tmp/findings.json"),
            antigravity.print_command(
                antigravity.PrintRun(
                    model="gemini-4-argon-high", effort="high", answer_schema=json.dumps(FINDINGS_ANSWER_SCHEMA)
                ),
                "review it",
            ),
        ),
    ],
    ids=["claude", "codex", "gemini"],
)
def test_an_arm_starts_the_command_line_of_its_vendor(arm: Arm, last_message: Path | None, expected: list[str]) -> None:
    assert headless_runs.arm_command(arm, "review it", Path("/settings.json"), last_message) == expected


def test_a_finding_names_a_path_and_a_line_together() -> None:
    with pytest.raises(ValidationError, match="both a path and a line, or neither"):
        ReviewerFinding(path="src/a.py", line=None, body="x")


@pytest.mark.parametrize(
    ("finding", "in_conversation", "tag", "body"),
    [
        (
            ReviewerFinding(path="a.py", line=3, body="**must-fix** x"),
            False,
            CLAUDE_IDENTITY,
            "[Claude] **must-fix** x",
        ),
        (ReviewerFinding(path="a.py", line=3, body="[Claude] x"), False, CLAUDE_IDENTITY, "[Claude] x"),
        (ReviewerFinding(path="a.py", line=3, body="x"), True, CLAUDE_IDENTITY, "[Claude] `a.py:3` x"),
        (ReviewerFinding(path=None, line=None, body="x"), True, CLAUDE_IDENTITY, "[Claude] x"),
        (ReviewerFinding(path=None, line=None, body="x"), True, REUSE_TAG, "[Reuse] x"),
        (ReviewerFinding(path=None, line=None, body="[Claude] x"), True, REUSE_TAG, "[Reuse] x"),
        (ReviewerFinding(path="a.py", line=3, body="[Codex] x"), False, "[Codex]", "[Codex] x"),
    ],
    ids=[
        "identity-added",
        "identity-kept",
        "line-in-conversation",
        "no-line",
        "reuse-tag",
        "reuse-tag-alone",
        "codex-identity-kept",
    ],
)
def test_each_comment_starts_with_its_tag(finding: ReviewerFinding, in_conversation: bool, tag: str, body: str) -> None:  # noqa: PLR0913
    assert comment_body(finding, in_conversation=in_conversation, tag=tag) == body


#: The refusal of a reuse reviewer outside its review.
REUSE_ONLY_IN_REVIEW_1 = "the reuse reviewer runs in review 1 of a spec PR only"
AUTHORIZATION_IN_REVIEW_1 = (
    "--quote names the human's authorization of a review after review 1, and review 1 needs none"
)
#: The human's message that authorized a review after review 1.
AUTHORIZATION = Quote(words="authorize another round", said_at=None)
#: A Claude reviewer run's launch of review 1 of PR `PR` without flags.
PLAIN_LAUNCH = LaunchRequest(
    pr=PR,
    review_number=1,
    vendor="claude",
    files=None,
    prior=None,
    prompt=None,
    spec_pr=False,
    reuse=False,
)


@pytest.mark.parametrize(
    ("review_number", "flags", "refusal"),
    [
        (1, {}, None),
        (2, {"vendor": None}, None),
        (3, {}, None),
        (1, {"reuse": True, "spec_pr": True}, None),
        (1, {"reuse": True}, REUSE_ONLY_IN_REVIEW_1),
        (2, {"reuse": True, "spec_pr": True}, REUSE_ONLY_IN_REVIEW_1),
        (3, {"authorization": AUTHORIZATION}, None),
        (1, {"authorization": AUTHORIZATION}, AUTHORIZATION_IN_REVIEW_1),
    ],
    ids=[
        "review-1",
        "no-vendor-in-review-2",
        "review-3-of-stage-e",
        "reuse-on-a-spec-pr",
        "reuse-on-a-code-pr",
        "reuse-in-review-2",
        "authorized-review-3",
        "authorized-review-1",
    ],
)
def test_the_flags_of_a_launch_alone_refuse_it_or_allow_it(
    review_number: int, flags: dict[str, bool | Quote | None], refusal: str | None
) -> None:
    request = dataclasses.replace(PLAIN_LAUNCH, review_number=review_number, **flags)
    assert launch_refusal(request) == refusal


class FakeArm:
    """The vendor's CLI as `run_to_log` would start it: it writes `log` text, and the reviewer writes
    `findings` into its findings file, unless `findings` is None. A Codex reviewer's findings file is
    the file of `-o`, and a Claude reviewer's is the file that its prompt names. `findings` may be a
    text, such as a last message that is no JSON."""

    def __init__(self, log: str, exit_status: int, findings: list[dict[str, object]] | str | None) -> None:
        self.log = log
        self.exit_status = exit_status
        self.findings = findings
        self.commands: list[Sequence[str]] = []
        self.environments: list[Mapping[str, str]] = []
        self.time_limits: list[float | None] = []
        self.inherited: list[Sequence[int]] = []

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
    ) -> int:
        self.commands.append(started)
        self.environments.append(environment)
        self.time_limits.append(time_limit)
        self.inherited.append(inherited_descriptors)
        log.write_text(self.log, encoding="utf-8")
        if self.findings is not None:
            text = self.findings if isinstance(self.findings, str) else json.dumps(self.findings)
            Path(self.findings_file(started)).write_text(text, encoding="utf-8")
        return self.exit_status

    @staticmethod
    def findings_file(started: Sequence[str]) -> str:
        if started[0] == "codex":
            return started[started.index("-o") + 1]
        named = FINDINGS_FILE.search(started[-1])
        assert named is not None, "the prompt names the findings file"
        return named[1]


class FakeComments:
    """The comments that the launch posted on GitHub. A line in `refused` makes GitHub refuse it, and
    a line in `failing` makes the call fail for another reason."""

    def __init__(self, refused: set[int], failing: set[int]) -> None:
        self.refused = refused
        self.failing = failing
        self.lines: list[LineComment] = []
        self.conversation: list[str] = []

    def add_line_comment(self, repo: str, number: int, comment: LineComment, timeout: float) -> str:  # noqa: PLR0913
        if comment.line in self.refused:
            raise github.LineRefusedError("`gh api` exited 1: HTTP 422")
        if comment.line in self.failing:
            raise YesMergeError("`gh api` exited 1: HTTP 502")
        self.lines.append(comment)
        return f"https://github.com/{repo}/pull/{number}#discussion_r{len(self.lines)}"

    def add_comment(self, repo: str, number: int, body: str, timeout: float) -> str:  # noqa: PLR0913
        self.conversation.append(body)
        return f"https://github.com/{repo}/pull/{number}#issuecomment-{len(self.conversation)}"


#: The PR under review, on the branch of backlog issue 7, which a reviewer run reads in its context file.
PULL_REQUEST = PullRequest(
    number=PR,
    title="Add the widget",
    body="Tier: auto\n\nCloses #7.",
    state="OPEN",
    draft=False,
    head_branch="backlog/7",
    head_sha="abc123",
    base_branch="main",
    labels=(),
    mergeable="MERGEABLE",
    merge_state="CLEAN",
    merge_sha=None,
    merged_at=None,
    author="acme",
    author_role="OWNER",
)
BRANCH_ISSUE = Issue(
    title="The widget",
    body="**Why:** the widget is missing.",
    created_at=datetime(2026, 10, 30, tzinfo=UTC),
    labels=("backlog",),
    state="open",
    pull_request=False,
    closing=None,
    closed_at=None,
    author="acme",
    author_role="OWNER",
)


#: A PR comment that says that own item 12 does not match the PR.
UNMATCHED = "[Claude] Own item 12 does not match: the PR renames a variable"
#: The conversation of the PR under review: the comment of `UNMATCHED`, and one other comment.
CONVERSATION = [
    Comment(
        id=key,
        url=COMMENT_URL,
        body=body,
        author="msoikis",
        author_role="OWNER",
        created_at=datetime(2026, 10, 20, tzinfo=UTC),
    )
    for key, body in [(1, "[Claude] Tier check: none"), (2, UNMATCHED)]
]


@pytest.mark.parametrize(
    ("issue", "expected"),
    [
        (None, "# PR #248 by acme (OWNER): Add the widget\n\nTier: auto\n\nCloses #7.\n"),
        (
            (7, BRANCH_ISSUE),
            "# PR #248 by acme (OWNER): Add the widget\n\nTier: auto\n\nCloses #7.\n\n"
            "# Issue #7 by acme (OWNER): The widget\n\n**Why:** the widget is missing.\n",
        ),
    ],
    ids=["no-backlog-branch", "backlog-branch"],
)
def test_the_context_of_an_arm_holds_the_pr_and_the_issue_of_its_branch(
    issue: tuple[int, Issue] | None, expected: str
) -> None:
    assert pull_request_context(PULL_REQUEST, issue, ()) == expected


def conversation(repo: str, number: int, timeout: float) -> list[Comment]:
    """The conversation of the PR under review, as `github.conversation_comments` gives it."""
    return CONVERSATION


def test_the_context_of_an_arm_holds_each_comment_that_an_own_item_does_not_match() -> None:
    assert pull_request_context(PULL_REQUEST, None, [UNMATCHED]) == (
        "# PR #248 by acme (OWNER): Add the widget\n\nTier: auto\n\nCloses #7.\n\n"
        "# Own items that the PR does not match, by the PR's comments\n\n"
        "Each comment below says that the words of an own item of the tier-human list do not match the PR. "
        "For an item with paths and words, such a comment lifts the gate's stop on the item's paths. "
        "A line after each comment gives the words and the paths of the item that the comment names. "
        f"Check each reason against the item's words and the diff.\n\n{UNMATCHED}\n"
    )


#: The own items of `unmatched_comment_with_item`: 12 with paths and words, 13 with words only and 14
#: with paths only.
OWN_ITEMS = effective_list(
    HumanTiers(),
    TiersSection.model_validate(
        {
            "human": {
                "own": {
                    "12": {"words": "a change of the gate rules", "paths": ["src/gate/", "tests/gate/"]},
                    "13": {"words": "a change of the terms"},
                    "14": {"paths": ["src/billing/"]},
                }
            }
        }
    ),
)


@pytest.mark.parametrize(
    ("number", "item_line"),
    [
        (
            12,
            'Own item 12 of the tier-human list holds the words "a change of the gate rules" and the paths '
            "`src/gate/`, `tests/gate/`.",
        ),
        (
            13,
            'Own item 13 of the tier-human list holds the words "a change of the terms" and no paths, '
            "so this comment lifts no stop.",
        ),
        (
            14,
            "Own item 14 of the tier-human list holds the paths `src/billing/` and no words of its own, "
            "so this comment lifts no stop.",
        ),
        (15, "The tier-human list holds no own item 15, so this comment lifts no stop."),
        (3, "The tier-human list holds no own item 3, so this comment lifts no stop."),
    ],
    ids=["paths-and-words", "words-only", "paths-only", "no-item", "built-in-item"],
)
def test_a_comment_that_an_own_item_does_not_match_comes_with_the_words_and_the_paths_of_its_item(
    number: int, item_line: str
) -> None:
    body = f"[Claude] Own item {number} does not match: the PR only renames a test"
    comment = CONVERSATION[1].model_copy(update={"body": body})
    quoted = f"Comment by msoikis (OWNER) at 2026-10-20 00:00 UTC:\n\n{body}"
    assert unmatched_comment_with_item(comment, OWN_ITEMS) == f"{quoted}\n\n{item_line}"


def test_unmatched_comment_with_item_rejects_a_comment_outside_the_no_match_format() -> None:
    with pytest.raises(ValueError, match="names no own item"):
        unmatched_comment_with_item(CONVERSATION[0], OWN_ITEMS)


@pytest.mark.parametrize("vendor", ["codex", "claude"])
@pytest.mark.usefixtures("comments")
def test_an_arm_of_each_vendor_reads_the_pr_and_its_issue_in_a_context_file(  # noqa: PLR0913
    checkout: Path, fetched: list[tuple[Path, str]], monkeypatch: pytest.MonkeyPatch, vendor: Vendor
) -> None:
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write('[tiers.human.own.12]\nwords = "a change of the gate rules"\npaths = ["src/gate/"]\n')
    arm = FakeArm("", 1, None)
    assert launch(monkeypatch, arm, vendor) == 1
    prompt = arm.commands[0][-1]
    context = Path(arm.findings_file(arm.commands[0])).with_name("context.md")
    assert f"`git diff origin/main...HEAD`, before you read the file {context}." in prompt
    assert f"Then read the file {context}. The file holds the title and the body of PR #{PR}" in prompt
    under_review = github.pull_request("acme/widget", PR, 0)
    with_item = f'Comment by msoikis (OWNER) at 2026-10-20 00:00 UTC:\n\n{UNMATCHED}\n\nOwn item 12 of the tier-human list holds the words "a change of the gate rules" and the paths `src/gate/`.'
    assert context.read_text() == pull_request_context(under_review, (1, BRANCH_ISSUE), [with_item])
    assert prompt.endswith(PROMPT_END)
    assert fetched == ([(checkout.resolve(), "main")] if vendor == "codex" else [])
    assert (SANDBOX in prompt) == (vendor == "codex")


def issue_of_branch(repo: str, number: int, timeout: float) -> Issue:
    return BRANCH_ISSUE


def pr_changes(monkeypatch: pytest.MonkeyPatch, files: list[ChangedFile]) -> None:
    """Make GitHub list `files` as the files that the PR changes."""

    def files_of(repo: str, number: int, timeout: float) -> list[ChangedFile]:
        return files

    monkeypatch.setattr(github, "files", files_of)


class FakePullRequestHeads:
    """The heads that GitHub gives the PR, one per read, in order. The last head stays the PR's head
    for every later read. A read whose head is None fails as a failed `gh` call fails."""

    def __init__(self, heads: list[str | None]) -> None:
        self.heads = heads

    def pull_request(self, repo: str, number: int, timeout: float) -> PullRequest:
        head = self.heads.pop(0) if len(self.heads) > 1 else self.heads[0]
        if head is None:
            raise YesMergeError("`gh pr view` exited 1: HTTP 502")
        return PullRequest(
            number=number,
            title="a PR",
            body="",
            state="OPEN",
            draft=False,
            head_branch="backlog/1",
            head_sha=head,
            base_branch="main",
            labels=(),
            mergeable="UNKNOWN",
            merge_state="UNKNOWN",
            merge_sha=None,
            merged_at=None,
            author="acme",
            author_role="OWNER",
        )


def pr_heads(monkeypatch: pytest.MonkeyPatch, heads: list[str | None]) -> None:
    """Make GitHub give the PR the `heads`, one per read."""
    monkeypatch.setattr(github, "pull_request", FakePullRequestHeads(heads).pull_request)


def local_head(checkout: Path) -> str:
    return git.head_commit(checkout, GIT_TIMEOUT)


@pytest.fixture
def fetched(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Path, str]]:
    """The checkout and the branch of each `git fetch` of the launch, which reaches no remote."""
    calls: list[tuple[Path, str]] = []

    def fetch(folder: Path, branch: str, timeout: float) -> None:
        calls.append((folder, branch))

    monkeypatch.setattr(git, "fetch", fetch)
    return calls


@pytest.fixture
def checkout(  # noqa: PLR0913
    registered_checkout: RegisteredCheckout,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fetched: list[tuple[Path, str]],
) -> Path:
    """The registered repository `acme/widget` as the current folder, whose runner environment file
    sets one variable, whose PR changes no file, and whose PR's head on GitHub is the local head."""
    folder = registered_checkout.folder
    (folder / "yesmerge.toml").write_text(
        '[project]\ndefault_branch = "main"\n[runner]\nenvironment_file = "w.env"\n'
        '[guard]\nprotected_paths = ["skills/"]\n'
    )
    (folder / "w.env").write_text('REVIEW_TOKEN="from the file"\n')
    (folder / "prompt.txt").write_text("Review PR #$pr.")
    monkeypatch.setattr(review, "FINDINGS_ROOT", tmp_path)
    monkeypatch.setattr(github, "conversation_comments", conversation)
    pr_changes(monkeypatch, [])
    pr_heads(monkeypatch, [local_head(folder)])
    monkeypatch.setattr(github, "issue", issue_of_branch)
    return folder


@pytest.fixture
def human(claude_home: Path, registered_checkout: RegisteredCheckout) -> Human:
    """The human, whose messages the transcripts in `claude_home` record in the registered checkout."""
    return Human(claude_home, registered_checkout.folder)


@pytest.fixture
def comments(monkeypatch: pytest.MonkeyPatch) -> FakeComments:
    fake = FakeComments(refused={40}, failing={50})
    monkeypatch.setattr(github, "add_line_comment", fake.add_line_comment)
    monkeypatch.setattr(github, "add_comment", fake.add_comment)
    return fake


def request_part(prompt: str) -> str:
    """The text of a reviewer run's prompt after its context paragraph: the review request and what follows it."""
    return prompt.split(CONTEXT_END, 1)[1]


def launch(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, arm: FakeArm, vendor: Vendor | None, *flags: str, review_number: int = 1
) -> int:
    """Run `yesmerge review launch` on `arm`, for the `vendor`'s arm, or with no `--vendor` when
    `vendor` is None. The launch of one reviewer run runs in this process, as the launch with
    `IN_THIS_PROCESS_FLAG` that a launch starts does."""
    monkeypatch.setattr(command, "run_to_log", arm)
    reviewer = [] if vendor is None else ["--vendor", vendor]
    one_run = [IN_THIS_PROCESS_FLAG] if vendor is not None or {"--vendor", "--reuse"} & set(flags) else []
    arguments = ["--pr", str(PR), "--review-number", str(review_number), *reviewer, *one_run]
    return exit_status_of_launch(["review", "launch", *arguments, *flags])


def exit_status_of_launch(arguments: list[str]) -> int:
    """The exit status of `yesmerge` with `arguments`, also when a launch replaced its process with the
    installed release, as `relaunches_in_this_process` fakes it."""
    try:
        return main(arguments)
    except RelaunchEnded as ended:
        return ended.status


class RelaunchEnded(BaseException):  # noqa: N818 -- the end of the replaced process, not an error
    """The end of a launch that the fake `child_processes.replace_this_process` of `relaunches_in_this_process`
    ran in this process, with the exit status of that launch. A real `child_processes.replace_this_process`
    returns to no caller, so the exception derives from `BaseException`, which no `except Exception`
    of the code catches."""

    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


@pytest.fixture(autouse=True)
def relaunches_in_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fake the `child_processes.replace_this_process` with which a launch hands its next launch to the
    installed release: run the `yesmerge` command line of the new process in this process, and end with
    its exit status."""

    def replace_this_process(path: str, arguments: Sequence[str]) -> NoReturn:
        assert path == sys.executable
        raise RelaunchEnded(main(list(arguments[arguments.index("review") :])))

    monkeypatch.setattr(child_processes, "replace_this_process", replace_this_process)


@dataclasses.dataclass(frozen=True)
class RecordedArm:
    """The vendor and the role of a recorded run, and the comment URL of each of its findings."""

    vendor: Vendor = "codex"
    role: RunRole = "scheduled"
    comment_url: str | None = None


def recorded_review(  # noqa: PLR0913
    *findings: tuple[int, FixDisposition],
    review_number: int = 1,
    page: bool = False,
    minutes: int = 0,
    arm: RecordedArm = RecordedArm(),  # noqa: B008 -- a frozen dataclass
) -> int:
    """Record a run of the review number on PR `PR`, started `minutes` after `NOW` at a head of its own,
    by the `arm`, with one finding of each score and disposition, and return the PR's work item. The
    first call creates the work item."""
    with open_database() as connection:
        item = add_work_item(connection, NewWorkItem(project_id=1, branch="backlog/1", intake=None, at=NOW))
        if item is not None:
            set_pr_number(connection, item, PR)
        (work_item_id,) = connection.execute("SELECT id FROM work_items WHERE pr_number = ?", (PR,)).fetchone()
        run = NewReviewRun(
            work_item_id=work_item_id,
            head_sha=f"{review_number}{int(page)}{minutes:02d}" * 10,
            review_number=review_number,
            page=page,
            vendor=arm.vendor,
            model="gpt-5.6-sol",
            implementer_model="claude-opus-5-5",
            role=arm.role,
            status="ok",
            independence="clean",
            independence_note=None,
            started_at=NOW + timedelta(minutes=minutes),
            duration_s=None,
            recorded_at=NOW,
            reviewer_session_id=None,
        )
        rows = [
            NewReviewFinding(
                artifact="code",
                dedup_key=f"{PR}-code-{review_number}{int(page)}{minutes}{index}",
                comment_url=arm.comment_url,
                severity_claimed="must-fix",
                gate_failed="none" if disposition != "none" else "2",
                score=score,
                fix_disposition=disposition,
                note=None,
            )
            for index, (score, disposition) in enumerate(findings)
        ]
        add_review_run(connection, run, rows)
    return work_item_id


#: The head of the run of review 1 that `recorded_review` records with no `minutes`.
ROUND_1_HEAD = "1000" * 10


def answered_second_review(work_item_id: int, answer: Answer, round_1_head: str = ROUND_1_HEAD) -> None:
    """Record the challenger's answer at the signal `second-review` of the cycle whose round 1 ran at
    `round_1_head`."""
    with open_database() as connection:
        add_challenge(
            connection,
            NewChallenge(
                project_id=1,
                kind="pr",
                work_item_id=work_item_id,
                signal="second-review",
                path=None,
                issue=None,
                model="claude-opus-5-5",
                session_id=None,
                answer=answer,
                cause=None,
                outside_path=None,
                report="the report",
                started_at=NOW + timedelta(minutes=30),
                ended_at=NOW + timedelta(minutes=30),
                event_key=second_review_key(round_1_head),
            ),
        )


def launch_files(folder: str = f"pr-{PR}-review-1") -> Path:
    """The folder of the launch files of review 1 of the PR, or the named folder, in the git folder
    of the checkout."""
    return Path.cwd() / ".git" / review.LAUNCHES_FOLDER_NAME / folder


@pytest.mark.usefixtures("checkout")
def test_a_launch_posts_its_findings_only_after_the_other_runs_of_the_round_stop_reading(
    comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Issue #2801. The gemini run of the round still reads the worktree, so the codex findings wait for it."""
    launch_files().mkdir(parents=True)
    real_check = review.still_reads
    codex_waits = threading.Event()
    posted_while_gemini_read: list[int] = []

    def checked(folder: Path, stem: str, timeout: float) -> bool:
        reads = real_check(folder, stem, timeout)
        if reads:
            codex_waits.set()
        return reads

    def gemini_ends() -> None:
        codex_waits.wait(CALL_TIMEOUT)
        posted_while_gemini_read.append(len(comments.lines))
        (launch_files() / f"gemini{review.READ_MARK_SUFFIX}").touch()

    monkeypatch.setattr(review, "still_reads", checked)
    monkeypatch.setattr(review, "READ_CHECK_SECONDS", 0.05)
    with (launch_files() / f"gemini{review.OUTPUT_SUFFIX}").open("a"):
        ender = threading.Thread(target=gemini_ends)
        ender.start()
        status = launch(monkeypatch, FakeArm("", 0, [{"path": "src/a.py", "line": 12, "body": "x"}]), "codex")
        ender.join()
    assert (status, posted_while_gemini_read, len(comments.lines)) == (0, [0], 1)
    assert "the findings wait until the gemini reviewer run of the round ends" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("marked", "held"),
    [(False, True), (True, True), (False, False)],
    ids=["no mark and a running launch", "a mark", "no running launch"],
)
def test_a_run_still_reads_until_it_has_its_mark_or_its_launch_ends(
    tmp_path: Path, *, marked: bool, held: bool
) -> None:
    """A launch of gemini that waits between two launches still holds its output file, so it still reads."""
    if marked:
        (tmp_path / f"gemini{review.READ_MARK_SUFFIX}").touch()
    output = tmp_path / f"gemini{review.OUTPUT_SUFFIX}"
    output.touch()
    with output.open("a") if held else contextlib.nullcontext():
        assert review.still_reads(tmp_path, "gemini", CALL_TIMEOUT) is (held and not marked)


def test_a_claude_arm_s_findings_are_posted_and_its_run_is_written_down(
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch
) -> None:
    findings: list[dict[str, object]] = [
        {"path": "src/a.py", "line": 12, "tag": "must-fix", "principle": "Fail loud", "body": "**must-fix** x"},
        {"path": "src/a.py", "line": 40, "body": "**nit** y"},
        {"path": None, "line": None, "tag": "nit", "principle": "Once", "body": "**nit** z"},
    ]
    arm = FakeArm("the review\n", 0, findings)
    assert launch(monkeypatch, arm, "claude", "--prompt", "prompt.txt") == 0
    started = arm.commands[0]
    assert started[:2] == ["claude", "-p"]
    assert started[started.index("--settings") + 1] == str(workers.REVIEWER_SETTINGS_FILE)
    assert started[-1].startswith(f"{REVIEWER_OPENING}\n\nRead the PR's diff against its base branch ")
    assert request_part(started[-1]).startswith("Review PR #248.")
    assert arm.environments[0]["REVIEW_TOKEN"] == "from the file"
    assert arm.environments[0]["YESMERGE_STOP_HOOK_MODE"] == "off"
    assert arm.environments[0][HIDDEN_TABLES_VARIABLE] == "review_findings"
    commit = local_head(checkout)
    assert comments.lines == [LineComment(path="src/a.py", line=12, commit=commit, body="[Claude] **must-fix** x")]
    assert comments.conversation == ["[Claude] `src/a.py:40` **nit** y", "[Claude] **nit** z"]
    run = json.loads((launch_files() / "claude_launch.json").read_text())
    assert run["reviewer_session_id"] == started[started.index("--session-id") + 1]
    assert (run["exit_status"], run["head_sha"], run["head_moved"]) == (0, commit, False)
    assert run["comment_urls"] == [
        f"https://github.com/acme/widget/pull/{PR}#discussion_r1",
        f"https://github.com/acme/widget/pull/{PR}#issuecomment-1",
        f"https://github.com/acme/widget/pull/{PR}#issuecomment-2",
    ]
    assert run["posted_findings"] == [
        {key: value for key, value in finding.items() if key != "body"} | {"comment_url": url}
        for finding, url in zip(
            [findings[0], findings[1] | {"tag": None, "principle": None}, findings[2]],
            run["comment_urls"],
            strict=True,
        )
    ]
    assert (launch_files() / "claude.log").read_text() == "the review\n"
    assert list(checkout.glob("claude*")) == []
    assert list(checkout.parent.glob("yesmerge-review-*")) == []


@pytest.mark.usefixtures("comments")
def test_a_launch_whose_local_head_is_not_the_pr_s_head_is_refused_before_any_arm_runs(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_heads(monkeypatch, ["0" * 40])
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude") == 1
    expected = f"PR #{PR} has the head {'0' * 40} on GitHub, not the local head {local_head(checkout)}"
    assert expected in capsys.readouterr().err
    assert arm.commands == []
    assert not launch_files().exists()


class CommittingArm(FakeArm):
    """A fake arm during whose run the checkout gets a new commit, which GitHub does not show yet."""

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
    ) -> int:
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "during the arm"], cwd=folder, check=True)
        return super().__call__(
            started,
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=time_limit,
            inherited_descriptors=inherited_descriptors,
        )


@pytest.mark.parametrize(
    ("later_pr_head", "arm_class"), [("1" * 40, FakeArm), (None, CommittingArm)], ids=["pr-head", "local-commit"]
)
@pytest.mark.usefixtures("checkout")
def test_a_head_that_moved_during_the_arm_is_written_down_and_the_findings_still_go_on_the_reviewed_head(  # noqa: PLR0913
    comments: FakeComments,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    later_pr_head: str | None,
    arm_class: type[FakeArm],
) -> None:
    reviewed = local_head(Path.cwd())
    if later_pr_head is not None:
        pr_heads(monkeypatch, [reviewed, later_pr_head])
    assert launch(monkeypatch, arm_class("", 0, [{"path": "src/a.py", "line": 12, "body": "x"}]), "codex") == 0
    expected = (
        f"the local head or the head of PR #{PR} moved away from {reviewed} during the review: "
        "launch this reviewer run again at the new head"
    )
    assert expected in capsys.readouterr().out
    run = json.loads((launch_files() / "codex_launch.json").read_text())
    assert (run["head_sha"], run["head_moved"]) == (reviewed, True)
    assert [comment.commit for comment in comments.lines] == [reviewed]


@pytest.mark.usefixtures("comments")
def test_a_failed_read_of_the_pr_s_head_after_the_arm_keeps_the_arm_s_run(
    checkout: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pr_heads(monkeypatch, [local_head(checkout), None])
    assert launch(monkeypatch, FakeArm(f"session id: {SESSION}\n", 0, []), "codex") == 1
    assert "HTTP 502" in capsys.readouterr().err
    run = json.loads((launch_files() / "codex_launch.json").read_text())
    assert (run["reviewer_session_id"], run["head_moved"]) == (SESSION, False)


def test_a_post_that_fails_for_another_reason_stops_the_launch_and_keeps_the_urls_posted_before_it(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    findings: list[dict[str, object]] = [
        {"path": "src/a.py", "line": 12, "body": "x"},
        {"path": "src/a.py", "line": 50, "body": "y"},
    ]
    assert launch(monkeypatch, FakeArm("", 0, findings), "claude") != 0
    assert "HTTP 502" in capsys.readouterr().err
    assert comments.conversation == []
    run = json.loads((launch_files() / "claude_launch.json").read_text())
    assert run["comment_urls"] == [f"https://github.com/acme/widget/pull/{PR}#discussion_r1"]
    assert len(list(checkout.parent.glob("yesmerge-review-*/findings.json"))) == 1


def test_a_claude_arm_that_wrote_no_findings_file_fails_after_its_run_is_written_down(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arm = FakeArm("", 0, None)
    assert launch(monkeypatch, arm, "claude") == 1
    output = capsys.readouterr().out
    assert "wrote no findings file" in output
    assert "run ended: error, error. Write the decision brief" in output
    assert VENDOR_OUTAGE_FILE in output
    assert len(arm.commands) == 2
    assert json.loads((launch_files() / "claude_launch.json").read_text())["comment_urls"] == []


def test_a_codex_arm_s_last_message_is_posted_with_its_identity_and_its_session_comes_from_its_log(
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch
) -> None:
    findings: list[dict[str, object]] = [
        {"path": "src/a.py", "line": 12, "body": "**must-fix** x"},
        {"path": None, "line": None, "body": "[Codex] **nit** z"},
    ]
    arm = FakeArm(f"session id: {SESSION}\n", 0, findings)
    assert launch(monkeypatch, arm, "codex", "--prompt", "prompt.txt") == 0
    started = arm.commands[0]
    prompt = started[-1]
    assert prompt.startswith(f"{REVIEWER_OPENING}\n\n{SANDBOX}")
    assert request_part(prompt).startswith("Review PR #248.")
    assert arm.findings_file(started) not in prompt
    assert CODEX_WRITING in prompt
    run = json.loads((launch_files() / "codex_launch.json").read_text())
    assert (run["model"], run["reviewer_session_id"]) == (MODEL_OF_ROLE["codex-fast"], SESSION)
    assert [comment.body for comment in comments.lines] == ["[Codex] **must-fix** x"]
    assert comments.conversation == ["[Codex] **nit** z"]
    assert run["comment_urls"] == [
        f"https://github.com/acme/widget/pull/{PR}#discussion_r1",
        f"https://github.com/acme/widget/pull/{PR}#issuecomment-1",
    ]
    assert list(checkout.parent.glob("yesmerge-review-*")) == []


def test_a_claude_reviewer_run_gets_the_claude_token(
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`yesmerge.origins.command` drops the Claude token at the start of another vendor's CLI."""
    monkeypatch.setenv(CLAUDE_TOKEN_VARIABLE, "the-workers-token")
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, "claude") == 0
    assert arm.environments[0].get(CLAUDE_TOKEN_VARIABLE) == "the-workers-token"
    assert arm.environments[0]["REVIEW_TOKEN"] == "from the file"


def test_a_codex_last_message_that_is_no_json_list_is_refused_and_posts_nothing(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arm = FakeArm(f"session id: {SESSION}\n", 0, "I found two problems.")
    assert launch(monkeypatch, arm, "codex") == 1
    output = capsys.readouterr().out
    assert "findings.json is refused" in output
    assert "run ended: error. Go on with the other reviewer runs of round 1." in output
    assert len(arm.commands) == 1
    assert comments.lines == comments.conversation == []


def test_an_arm_that_exited_non_zero_twice_exits_1_posts_nothing_and_names_the_vendor_outage_file(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arm = FakeArm("Error: 401\n", 1, [{"path": None, "line": None, "body": "x"}])
    assert launch(monkeypatch, arm, "claude") == 1
    output = capsys.readouterr().out
    assert f"launch 1 ended: error, kept in {launch_files() / 'claude.1.log'}" in output
    assert f"Read {VENDOR_OUTAGE_FILE} for the record of the run." in output
    run = json.loads((launch_files() / "claude_launch.json").read_text())
    assert (run["exit_status"], run["timed_out"]) == (1, False)
    assert arm.time_limits == [MachineConfig().headless_run_timeout_seconds()] * 2
    assert comments.conversation == []


def test_the_vendor_outage_file_is_an_installed_file_of_the_independent_review_skill(tmp_path: Path) -> None:
    assert Path(VENDOR_OUTAGE_FILE.replace("~", str(tmp_path), 1)) in skill_files(tmp_path)


#: The exit status of a run that YesMerge killed at a limit. On Windows, the end of the run's Job
#: object gives the status `KILLED_EXIT_STATUS`.
KILLED_STATUS = KILLED_EXIT_STATUS if sys.platform == "win32" else SIGKILL_EXIT_STATUS
#: The Python source of a reviewer run that prints `started` and then hangs.
PRINT_STARTED_AND_SLEEP = "import time; print('started', flush=True); time.sleep(30)"
#: A process that holds the lock of a reviewer run's log, as an earlier launch or its reviewer run does, and says so.
HOLD_LOCK = (
    "import sys, time\n"
    "from yesmerge.store.connection import take_lock\n"
    "file = open(sys.argv[1], 'a')\n"
    "take_lock(file, None)\n"
    "print('held', flush=True)\n"
    "time.sleep(60)\n"
)


def test_a_launch_of_an_arm_whose_earlier_launch_still_runs_is_refused_until_that_launch_is_killed(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = launch_files()
    folder.mkdir(parents=True)
    (folder / "claude.log").write_text("the earlier arm's output\n", encoding="utf-8")
    earlier = subprocess.Popen(python_command(HOLD_LOCK, str(folder / "claude.log")), stdout=subprocess.PIPE, text=True)
    try:
        assert earlier.stdout is not None
        assert earlier.stdout.readline() == "held\n"
        arm = FakeArm("the second arm's output\n", 0, [])
        assert launch(monkeypatch, arm, "claude") == 1
        assert (
            f"another launch of this reviewer run still runs and writes {folder / 'claude.log'}"
            in capsys.readouterr().err
        )
        assert arm.commands == []
        assert (folder / "claude.log").read_text(encoding="utf-8") == "the earlier arm's output\n"
    finally:
        # On Windows, the process of `sys.executable` runs the holder of the lock as its child.
        for process in [*psutil.Process(earlier.pid).children(recursive=True), psutil.Process(earlier.pid)]:
            process.kill()
        earlier.wait()
    assert launch(monkeypatch, arm, "claude") == 0
    assert (folder / "claude.log").read_text(encoding="utf-8") == "the second arm's output\n"
    assert [len(descriptors) for descriptors in arm.inherited] == [1]
    assert json.loads((folder / "claude_launch.json").read_text(encoding="utf-8"))["exit_status"] == 0


def test_an_arm_past_its_time_limit_is_killed_and_its_launch_file_says_it_timed_out(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def hanging_arm(  # noqa: PLR0913 -- the signature of `run_to_log`
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
    ) -> int:
        return real_run_to_log(
            python_command(PRINT_STARTED_AND_SLEEP), folder, environment, log, purpose=purpose, time_limit=0.2
        )

    monkeypatch.setattr(command, "run_to_log", hanging_arm)
    assert (
        exit_status_of_launch(
            ["review", "launch", "--pr", str(PR), "--review-number", "1", "--vendor", "claude", IN_THIS_PROCESS_FLAG]
        )
        == 1
    )
    assert "did not finish within 0.2 s" in capsys.readouterr().out
    run = json.loads((launch_files() / "claude_launch.json").read_text(encoding="utf-8"))
    assert (run["exit_status"], run["timed_out"], run["status"]) == (KILLED_STATUS, True, "timeout")
    assert (launch_files() / "claude.log").read_text(encoding="utf-8") == "started\n"
    assert comments.conversation == comments.lines == []


@pytest.mark.usefixtures("gemini_pr", "comments")
def test_a_gemini_arm_that_wrote_in_the_checkout_and_timed_out_writes_the_status_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The changed checkout ends the launch, and the time limit gives the status that the record needs."""

    def writing_and_hanging_arm(  # noqa: PLR0913 -- the signature of `run_to_log`
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
    ) -> int:
        (folder / "made.txt").write_text("x")
        return real_run_to_log(
            python_command(PRINT_STARTED_AND_SLEEP),
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=0.2,
        )

    monkeypatch.setattr(command, "run_to_log", writing_and_hanging_arm)
    assert (
        exit_status_of_launch(
            ["review", "launch", "--pr", str(PR), "--review-number", "1", "--vendor", "gemini", IN_THIS_PROCESS_FLAG]
        )
        == 1
    )
    [spent] = [line for line in tool_runs() if line["level"] == "ERROR"]
    assert str(spent["message"]).endswith("the runs ended: changed-checkout")
    run = json.loads((launch_files() / "gemini_launch.json").read_text())
    assert (run["timed_out"], run["status"]) == (True, "timeout")


def test_a_codex_arm_whose_log_stays_empty_is_stopped_at_its_first_output_limit_and_logged_once(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    limits: list[float | None] = []

    def silent_arm(  # noqa: PLR0913 -- the signature of `run_to_log`
        started: Sequence[str],
        folder: Path,
        environment: Mapping[str, str],
        log: Path,
        *,
        purpose: RunPurpose,
        time_limit: float | None = None,
        first_output_limit: float | None = None,
        inherited_descriptors: Sequence[int] = (),
    ) -> int:
        limits.append(first_output_limit)
        return real_run_to_log(
            python_command(SLEEPER),
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=time_limit,
            first_output_limit=0.2,
        )

    monkeypatch.setattr(command, "run_to_log", silent_arm)
    assert (
        exit_status_of_launch(
            ["review", "launch", "--pr", str(PR), "--review-number", "1", "--vendor", "codex", IN_THIS_PROCESS_FLAG]
        )
        == 1
    )
    output = capsys.readouterr().out
    assert f"`{sys.executable}` wrote no output within 0.2 s" in output
    assert "The failed launches of the codex reviewer run ended: no-output." in output
    assert limits == [codex.FIRST_OUTPUT_SECONDS]
    run = json.loads((launch_files() / "codex_launch.json").read_text())
    assert (run["exit_status"], run["timed_out"], run["no_first_output"]) == (KILLED_STATUS, False, True)
    [(project, error, level)] = runner_errors()
    assert (project, level) == ("acme/widget", "ERROR")
    assert error.startswith(
        f"the codex reviewer run of PR #{PR} stopped: `{sys.executable}` wrote no output within 0.2 s"
    )
    assert [(line["level"], line["end"], line["pr"]) for line in tool_runs()] == [("WARNING", "no-output", PR)]
    assert comments.conversation == comments.lines == []


class ArmOfLaunches:
    """The vendor's CLI of one launch after another: launch k runs `arms[k]`, and the last arm runs every
    later launch. `commands` holds the command line of each launch."""

    def __init__(self, *arms: FakeArm) -> None:
        self.arms = arms
        self.commands: list[Sequence[str]] = []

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
    ) -> int:
        arm = self.arms[min(len(self.commands), len(self.arms) - 1)]
        self.commands.append(started)
        return arm(
            started,
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=time_limit,
            inherited_descriptors=inherited_descriptors,
        )


def test_a_failed_launch_is_kept_and_a_second_launch_posts_the_findings(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arms = ArmOfLaunches(
        FakeArm("the first\n", 1, None), FakeArm("the second\n", 0, [{"path": None, "line": None, "body": "x"}])
    )
    monkeypatch.setattr(command, "run_to_log", arms)
    assert (
        exit_status_of_launch(
            ["review", "launch", "--pr", str(PR), "--review-number", "1", "--vendor", "claude", IN_THIS_PROCESS_FLAG]
        )
        == 0
    )
    assert "launch 1 ended: error" in capsys.readouterr().out
    folder = launch_files()
    assert (folder / "claude.1.log").read_text() == "the first\n"
    first = json.loads((folder / "claude_launch.1.json").read_text())
    assert (first["exit_status"], first["status"], first["role"], first["earlier_statuses"]) == (
        1,
        "error",
        "scheduled",
        [],
    )
    assert (folder / "claude.log").read_text() == "the second\n"
    second = json.loads((folder / "claude_launch.json").read_text())
    assert (second["exit_status"], second["status"], second["earlier_statuses"]) == (0, "ok", ["error"])
    assert comments.conversation == ["[Claude] x"]
    assert sorted(path.name for path in folder.glob(f"*{review.LAUNCH_FILE_SUFFIX}")) == ["claude_launch.json"]


# Windows ends no process by SIGKILL under memory pressure, so `failed_end` reads no memory end there.
@only_on_posix
def test_a_run_that_memory_pressure_ends_waits_for_free_memory_and_starts_the_challenger_after_three_launches(  # noqa: PLR0913
    checkout: Path,
    comments: FakeComments,
    machine: FakeMachine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The first wait ends when the free memory rises, and the second at the limit of the wait."""
    sleeps: list[float] = []

    def memory_check() -> None:
        """Count each wait of the memory check, and raise the free memory at the second wait."""
        sleeps.append(review.MEMORY_CHECK_SECONDS)
        if len(sleeps) == 2:
            machine.free_bytes += 1

    monkeypatch.setattr(time, "sleep", sleeps_of(review.MEMORY_CHECK_SECONDS, memory_check))
    monkeypatch.setattr(review, "MEMORY_WAIT_SECONDS", 3 * review.MEMORY_CHECK_SECONDS)
    arm = FakeArm("", SIGKILL_EXIT_STATUS, None)
    assert launch(monkeypatch, arm, "codex") == 1
    output = capsys.readouterr().out
    assert len(arm.commands) == 3
    assert sleeps == [review.MEMORY_CHECK_SECONDS] * 5
    assert output.count("the kernel ended the reviewer run under memory pressure, with 64.0 GB free") == 2
    assert (
        "run ended: memory, memory, memory. Run `yesmerge challenge pr 248 --signal failed-fixes "
        '--reason "<the failure and its failing boundary>"`.'
    ) in output


@pytest.mark.parametrize("exit_status", [1, 0], ids=["exited-1", "exited-0-without-a-findings-file"])
@pytest.mark.usefixtures("checkout", "comments")
def test_a_denied_call_gets_no_second_launch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], exit_status: int
) -> None:
    arm = FakeArm("Permission to use Bash with command gh pr view has been denied.\n", exit_status, None)
    assert launch(monkeypatch, arm, "claude") == 1
    assert len(arm.commands) == 1
    assert (
        "run ended: denied. Take the steps of *A denied call* of the file below. Write the decision brief"
        in capsys.readouterr().out
    )
    assert [(line["level"], line["message"]) for line in tool_runs()] == [
        (
            "ERROR",
            f"the claude reviewer run of PR #{PR} failed, and its retry rule allows no other run; the runs ended: denied",
        )
    ]


@pytest.mark.usefixtures("checkout", "comments")
def test_a_claude_reviewer_stores_its_limits_and_a_denial_that_it_only_read_ends_no_launch_as_denied(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run prints a stream of JSON lines. The end reads the text of its result, so a file
    that the reviewer read and that names a denied call, such as `failed_launch.py`, stays out of it."""
    arm = FakeArm(limits_stream("I could not finish the review."), 1, None)
    assert launch(monkeypatch, arm, "claude") == 1
    assert "ended: denied" not in capsys.readouterr().out
    assert arm.commands, "the launch started the reviewer run"
    assert claude_samples() == [("claude", 51.0)] * len(arm.commands)


class KilledArm(FakeArm):
    """A reviewer run that printed its log and that YesMerge then killed at its time limit."""

    def __call__(self, started: Sequence[str], *arguments: object, **options: object) -> int:  # pyright: ignore[reportIncompatibleMethodOverride]
        super().__call__(started, *arguments, **options)  # pyright: ignore[reportArgumentType]
        raise command.RunTimedOutError("`claude` did not finish within 1200.0 s", -9)


@pytest.mark.usefixtures("checkout", "comments")
def test_a_killed_claude_reviewer_still_stores_the_limits_that_it_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arm = KilledArm(limits_stream(None), 0, None)
    launch(monkeypatch, arm, "claude")
    assert arm.commands, "the launch started the reviewer run"
    assert "did not finish within 1200.0 s" in capsys.readouterr().out
    assert claude_samples() == [("claude", 51.0)] * len(arm.commands)


@pytest.mark.usefixtures("checkout", "comments")
def test_a_claude_reviewer_that_starts_at_the_time_of_a_stored_sample_keeps_its_run_and_the_stored_sample(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """On 2026-12-19 the Claude reviewer run and the reuse reviewer run of one round started in one
    microsecond, and the store of the second run's limits failed its launch."""
    stored = fresh_week(40)

    class OneInstant(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # pyright: ignore[reportIncompatibleMethodOverride]
            return stored.at

    with open_database() as connection:
        add_usage_row(connection, "claude", stored)
    monkeypatch.setattr(review, "datetime", OneInstant)
    arm = FakeArm(limits_stream("done"), 0, [])
    assert launch(monkeypatch, arm, "claude") == 0
    assert claude_samples() == [("claude", 40.0)]


def limits_stream(result: str | None) -> str:
    """The stream of a Claude reviewer run: a read file that names a denied call, a `rate_limit_event` line
    with the week at 51%, and the result line with `result`, or no result line when `result` is None."""
    read_file = {"type": "tool_result", "content": '_DENIED_CALL = "has been denied"'}
    window = {"utilization": 0.51, "resetsAt": 1797458400, "status": "allowed"}
    lines: list[dict[str, object]] = [
        {"type": "user", "message": {"content": [read_file]}},
        {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {"seven_day": window}}},
    ]
    if result is not None:
        lines.append({"type": "result", "subtype": "success", "result": result})
    return "".join(json.dumps(line) + "\n" for line in lines)


def claude_samples() -> list[tuple[str, float]]:
    with open_database() as connection:
        return connection.execute("SELECT vendor, seven_day_percent FROM usage_samples").fetchall()


@pytest.mark.usefixtures("checkout", "comments")
def test_a_codex_usage_limit_gets_no_second_launch_and_one_line_at_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arm = FakeArm("user\nReview the PR.\nERROR: You’ve hit your usage limit. Try again at 11:26 PM.\n", 1, None)
    assert launch(monkeypatch, arm, "codex") == 1
    assert len(arm.commands) == 1
    assert "The failed launches of the codex reviewer run ended: quota." in capsys.readouterr().out
    assert [(line["level"], line["end"]) for line in tool_runs() if line["program"] is None] == [
        ("WARNING", "usage-limit")
    ]


@pytest.mark.parametrize(
    ("substitute_exit", "exit_code"), [(0, 0), (1, 1)], ids=["substitute-posts", "substitute-fails"]
)
@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_failed_run_of_review_2_gets_the_run_of_the_other_vendor_as_its_substitute(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], substitute_exit: int, exit_code: int
) -> None:
    """The failed run hit a denied call, whose step the launch prints before the substitute starts."""
    recorded_review(SERIOUS_FIXED)
    arms = ArmOfLaunches(FakeArm("a call has been denied\n", 1, None), FakeArm("", substitute_exit, []))
    monkeypatch.setattr(command, "run_to_log", arms)
    assert (
        exit_status_of_launch(
            ["review", "launch", "--pr", str(PR), "--review-number", "2", "--vendor", "claude", IN_THIS_PROCESS_FLAG]
        )
        == exit_code
    )
    output = capsys.readouterr().out
    assert [started[0] for started in arms.commands] == ["claude", "codex"]
    assert (
        "round 2 launches the codex reviewer run in place of the failed one. Take the steps of *A denied call* of "
        "the file below. Record the failed run, and the run that the launch starts in its place. "
        f"Read {VENDOR_OUTAGE_FILE} for the record of the failed run."
    ) in output
    assert ("Record the failed runs of both vendors." in output) == bool(substitute_exit)
    failed = json.loads((launch_files(f"pr-{PR}-review-2") / "claude_launch.json").read_text())
    substitute = json.loads((launch_files(f"pr-{PR}-review-2") / "codex_launch.json").read_text())
    assert (failed["role"], failed["status"]) == ("scheduled", "error")
    assert (substitute["role"], substitute["status"]) == ("substitute", "error" if substitute_exit else "ok")
    spent = [
        f"the claude reviewer run of PR #{PR} failed, and its retry rule allows no other run; the runs ended: denied"
    ]
    if substitute_exit:
        spent.append(
            f"the codex reviewer run of PR #{PR} failed, and its retry rule allows no other run; the runs ended: error"
        )
    assert [line["message"] for line in tool_runs() if line["level"] == "ERROR"] == spent


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_substitute_of_review_2_posts_although_its_process_holds_the_output_file_of_the_failed_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The substitute runs in the process of the failed claude run, which holds `claude_launch.out` open."""
    recorded_review(SERIOUS_FIXED)
    monkeypatch.setattr(
        command, "run_to_log", ArmOfLaunches(FakeArm("a call has been denied\n", 1, None), FakeArm("", 0, []))
    )
    real_check = review.still_reads
    checks: list[str] = []

    def checked(folder: Path, stem: str, timeout: float) -> bool:
        checks.append(stem)
        assert checks.count(stem) < 3, f"the substitute waits for the {stem} run"
        return real_check(folder, stem, timeout)

    monkeypatch.setattr(review, "still_reads", checked)
    monkeypatch.setattr(review, "READ_CHECK_SECONDS", 0.01)
    folder = launch_files(f"pr-{PR}-review-2")
    folder.mkdir(parents=True)
    with (folder / f"claude{review.OUTPUT_SUFFIX}").open("a"):
        arguments = ["review", "launch", "--pr", str(PR), "--review-number", "2", "--vendor", "claude"]
        assert exit_status_of_launch([*arguments, IN_THIS_PROCESS_FLAG]) == 0
    assert checks == ["claude"]


#: The message of a start check whose version call hung at its start.
HUNG_START = "`{program} --version` did not finish within 20.0 s"


def failing_start(failing: str) -> Callable[[str, Path, Mapping[str, str]], agent_clis.FailedStart | None]:
    """A start check whose version call hangs for the program `failing`, and that passes every other program."""

    def failed_start(program: str, _folder: Path, _environment: Mapping[str, str]) -> agent_clis.FailedStart | None:
        message = HUNG_START.format(program=program)
        return (
            agent_clis.FailedStart(exit_status=SIGKILL_EXIT_STATUS, message=message, output="")
            if program == failing
            else None
        )

    return failed_start


@pytest.mark.usefixtures("checkout", "comments")
def test_a_reviewer_run_whose_cli_fails_the_start_check_never_runs_and_gets_no_second_launch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The required Claude run of round 1 gets a second launch after an error, and none after a failed
    start. The quarantine flags of the CLI are cleared before its start check."""
    cleared: list[str] = []
    monkeypatch.setattr(agent_clis, "failed_start", failing_start("claude"))

    def clear_quarantine(program: str, _environment: Mapping[str, str]) -> None:
        cleared.append(program)

    monkeypatch.setattr(agent_clis, "clear_quarantine", clear_quarantine)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude") == 1
    assert arm.commands == []
    assert cleared == ["claude"]
    assert "run ended: start. Write the decision brief, with the lines of the log" in capsys.readouterr().out
    run = json.loads((launch_files() / "claude_launch.json").read_text())
    assert (run["exit_status"], run["timed_out"], run["reviewer_session_id"]) == (SIGKILL_EXIT_STATUS, False, None)
    log = launch_files() / "claude.log"
    hung = HUNG_START.format(program="claude")
    assert log.read_text() == f"the start check failed: {hung}\n\n"
    assert runner_errors() == [
        (
            None,
            f"the agent CLI `claude` failed its start check, exit -9, so the agent run of {log} never started: {hung}",
            "ERROR",
        )
    ]


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_failed_start_in_review_2_launches_the_run_of_the_other_vendor_as_its_substitute(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_review(SERIOUS_FIXED)
    monkeypatch.setattr(agent_clis, "failed_start", failing_start("codex"))
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "codex", review_number=2) == 0
    assert [started[0] for started in arm.commands] == ["claude"]
    assert "round 2 launches the claude reviewer run in place of the failed one." in capsys.readouterr().out


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_failed_run_in_review_2_gets_no_substitute_whose_agent_cli_is_not_on_the_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Claude run of review 2 fails on a machine without `codex`, so the launch starts no Codex
    run, and logs no runner error for `codex`. The check of the substitute's CLI opens no database,
    because a delivery during the failed run can move the database to a newer migration."""
    recorded_review(SERIOUS_FIXED)
    monkeypatch.setattr(agent_clis, "failed_start", failing_start("claude"))

    def on_the_path(program: str, _environment: Mapping[str, str]) -> bool:
        return program != "codex"

    monkeypatch.setattr(agent_clis, "on_the_path", on_the_path)
    opened: list[None] = []
    real_project_database = note.project_database

    def only_the_first_open() -> contextlib.AbstractContextManager[tuple[Connection, Project]]:
        if opened:
            raise AssertionError("the launch opened the database after the failed run")
        opened.append(None)
        return real_project_database()

    monkeypatch.setattr(review, "project_database", only_the_first_open)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", review_number=2) == 1
    assert arm.commands == []
    out = capsys.readouterr().out
    assert "round 2 starts no codex reviewer run in place of the failed one: `codex` is not on the PATH" in out
    assert "Record the failed run. " in out
    assert not [error for _, error, _ in runner_errors() if "codex" in error]


class Restarted(Exception):  # noqa: N818 -- the end of the process, not an error
    """The `child_processes.replace_this_process` of a launch that replaced its process with the installed
    release."""


class DeliveryDuringTheFirstLaunch(FakeArm):
    """A failed first launch, during which a delivery runs `delivered`, such as the start of an install."""

    def __init__(self, log: str, delivered: Callable[[], None]) -> None:
        super().__init__(log, 1, None)
        self.delivered = delivered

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
    ) -> int:
        if not self.commands:
            self.delivered()
        return super().__call__(
            started,
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=time_limit,
            inherited_descriptors=inherited_descriptors,
        )


def restarts(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The command line of each restart of the launch as the installed release, which ends the launch."""
    restarted: list[list[str]] = []

    def replace_this_process(path: str, arguments: Sequence[str]) -> NoReturn:
        assert path == sys.executable
        restarted.append(list(arguments))
        raise Restarted

    monkeypatch.setattr(child_processes, "replace_this_process", replace_this_process)
    return restarted


@pytest.mark.parametrize(
    ("log", "review_number", "restarted_flags"),
    [
        ("", 1, ["--vendor", "claude", IN_THIS_PROCESS_FLAG, FAILED_END_FLAG, "error"]),
        ("a call has been denied\n", 2, ["--vendor", "codex", IN_THIS_PROCESS_FLAG, SUBSTITUTE_FLAG]),
    ],
    ids=["second-launch", "substitute"],
)
@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_each_launch_after_a_failed_one_restarts_as_the_installed_release(  # noqa: PLR0913 -- the fixtures and the parametrized case
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    log: str,
    review_number: int,
    restarted_flags: list[str],
) -> None:
    """The launch restarts without a delivery too, because a delivery may install a release whose
    prompt files the loaded code does not find, or migrate the database past the
    loaded code. The restart carries the end of the failed launch, or marks the substitute that it
    starts."""
    if review_number > 1:
        recorded_review(SERIOUS_FIXED)
    restarted = restarts(monkeypatch)
    arm = FakeArm(log, 1, None)
    with pytest.raises(Restarted):
        launch(monkeypatch, arm, "claude", review_number=review_number)
    assert len(arm.commands) == 1
    review_flags = ["review", "launch", "--pr", str(PR), "--review-number", str(review_number)]
    [arguments] = restarted
    assert arguments[0] == sys.executable
    assert arguments[arguments.index("review") :] == [*review_flags, *restarted_flags]
    assert "the installed release starts the next launch" in capsys.readouterr().out


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_launch_waits_for_the_end_of_an_install_before_the_installed_release_launches_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """While a release installs, a read of the installed release may find no release, so the next
    launch waits for the install marker to fall before the restart."""
    marker = install_marker()
    monkeypatch.setattr(time, "sleep", install_ending(marker))
    restarted = restarts(monkeypatch)
    arm = DeliveryDuringTheFirstLaunch("", marker.touch)
    with pytest.raises(Restarted):
        launch(monkeypatch, arm, "claude")
    [arguments] = restarted
    assert (len(arm.commands), arguments[-2:], marker.exists()) == (1, [FAILED_END_FLAG, "error"], False)
    assert "a release installs; the next launch waits for the end of the install" in capsys.readouterr().out


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_launch_that_starts_during_an_install_restarts_as_the_installed_release_after_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A process that starts while a release installs may load files of the old release, so after the
    install its first launch runs in the installed release, with the earlier launches of its flags."""
    marker = install_marker()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()
    monkeypatch.setattr(time, "sleep", install_ending(marker))
    restarted = restarts(monkeypatch)
    arm = FakeArm("", 1, None)
    with pytest.raises(Restarted):
        launch(monkeypatch, arm, "claude", FAILED_END_FLAG, "error")
    [arguments] = restarted
    assert arm.commands == []
    assert arguments[-3:] == [IN_THIS_PROCESS_FLAG, FAILED_END_FLAG, "error"]
    assert "the installed release starts the launch" in capsys.readouterr().out


def install_ending(marker: Path) -> Callable[[float], None]:
    """A `time.sleep` of the wait for an install, during which the install ends and removes `marker`."""
    return sleeps_of(review.INSTALL_CHECK_SECONDS, marker.unlink)


def sleeps_of(seconds: float, wait: Callable[[], None]) -> Callable[[float], None]:
    """A `time.sleep` that runs `wait` in place of each sleep of `seconds`. It passes each shorter sleep
    to the real `time.sleep`, such as the poll of `subprocess.Popen.wait`, whose first sleep lasts
    0.001 seconds. It fails on a longer sleep."""
    real_sleep = time.sleep

    def sleep(length: float) -> None:
        if length < seconds:
            real_sleep(length)
            return
        assert length == seconds
        wait()

    return sleep


FAKE_WAIT_SECONDS = 10
"""The length of the sleep that the fake of the unit tests of `sleeps_of` replaces."""

FIRST_POLL_SECONDS = 0.001
"""The length of the first sleep of `subprocess.Popen.wait`."""


@pytest.mark.parametrize(
    ("length", "waits_and_real_sleeps"),
    [(FIRST_POLL_SECONDS, (0, [FIRST_POLL_SECONDS])), (FAKE_WAIT_SECONDS, (1, list[float]()))],
    ids=["shorter-sleep", "sleep-of-the-wait"],
)
def test_a_fake_sleep_runs_the_wait_only_in_place_of_its_own_length(
    monkeypatch: pytest.MonkeyPatch, length: float, waits_and_real_sleeps: tuple[int, list[float]]
) -> None:
    waited: list[None] = []
    real_sleeps: list[float] = []
    monkeypatch.setattr(time, "sleep", real_sleeps.append)
    sleeps_of(FAKE_WAIT_SECONDS, lambda: waited.append(None))(length)
    assert (len(waited), real_sleeps) == waits_and_real_sleeps


def test_a_fake_sleep_fails_on_a_longer_sleep() -> None:
    with pytest.raises(AssertionError):
        sleeps_of(FAKE_WAIT_SECONDS, lambda: None)(FAKE_WAIT_SECONDS + 1)


@pytest.mark.parametrize(
    ("flags", "review_number", "ended"),
    [
        ([FAILED_END_FLAG, "error"], 1, "run ended: error, error. Write the decision brief"),
        ([SUBSTITUTE_FLAG], 2, "run ended: error. Record the failed runs of both vendors."),
    ],
    ids=["after-a-failed-launch", "as-the-substitute"],
)
@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_restarted_launch_goes_on_after_its_earlier_launches(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    review_number: int,
    ended: str,
) -> None:
    """The failed launch gets no further launch and no substitute, since its earlier launches used them up."""
    if review_number > 1:
        recorded_review(SERIOUS_FIXED)
    arm = FakeArm("", 1, None)
    assert launch(monkeypatch, arm, "claude", *flags, review_number=review_number) == 1
    output = capsys.readouterr().out
    assert len(arm.commands) == 1
    assert ended in output
    assert "in place of the failed one" not in output


def test_a_findings_file_whose_finding_names_a_path_without_a_line_is_refused(  # noqa: PLR0913
    checkout: Path, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert launch(monkeypatch, FakeArm("", 0, [{"path": "a.py", "line": None, "body": "x"}]), "claude") == 1
    assert "both a path and a line, or neither" in capsys.readouterr().out
    assert comments.conversation == []


def changed(path: str, previous_path: str | None = None) -> ChangedFile:
    return ChangedFile(path=path, additions=1, deletions=0, status="modified", previous_path=previous_path)


DOCUMENT_REQUEST = "Review each document as *Reviewing a document* of the `clean-code-review` skill says."


@pytest.mark.parametrize(
    ("vendor", "review_number"),
    [("codex", 1), ("claude", 1), ("claude", 2)],
    ids=["round-1-codex", "round-1-claude", "round-2-claude"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_the_prompt_of_a_pr_that_changes_a_protected_path_names_the_review_of_each_instruction_document(
    monkeypatch: pytest.MonkeyPatch, vendor: Vendor, review_number: int
) -> None:
    files = [
        changed("src/a.py"),
        changed("skills/review/SKILL.md"),
        changed("docs/b.md", "skills/old.md"),
        changed("skills/hooks.json"),
    ]
    pr_changes(monkeypatch, files)
    if review_number > 1:
        recorded_review(SERIOUS_FIXED)
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, vendor, "--prompt", "prompt.txt", review_number=review_number) == 0
    prompt = arm.commands[0][-1]
    clause = (
        f"\n\nThis PR changes these instruction documents: skills/old.md, skills/review/SKILL.md. {DOCUMENT_REQUEST}"
    )
    sandbox = f"\n\n{SANDBOX}" if vendor == "codex" else ""
    assert prompt.startswith(f"{REVIEWER_OPENING}{sandbox}")
    assert request_part(prompt).startswith(f"Review PR #248.{clause}")
    assert prompt.split(clause)[1].startswith(f"\n\n{FINDINGS_START[vendor]}")
    assert prompt.endswith(PROMPT_END)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("src/a.py", ""),
        ("skills/.pre-commit-config.yaml", ""),
        ("skills/review/SKILL.md", DOCUMENT_REQUEST),
    ],
    ids=["no-protected-path", "protected-non-markdown", "instruction-document"],
)
def test_the_instruction_paragraph_is_empty_without_a_protected_markdown_file_and_names_the_review_otherwise(
    path: str, expected: str
) -> None:
    clause = instruction_document_clause([changed(path)], ["skills/"])
    assert clause == (expected and f"\n\nThis PR changes these instruction documents: {path}. {expected}")


@pytest.mark.parametrize(
    "files",
    [[], [changed("skills/README.md")]],
    ids=["no-protected-path", "readme"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_the_prompt_of_a_pr_that_changes_no_protected_path_carries_no_instruction_paragraph(
    monkeypatch: pytest.MonkeyPatch, files: list[ChangedFile]
) -> None:
    pr_changes(monkeypatch, [changed("src/a.py"), *files])
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, "codex", "--prompt", "prompt.txt") == 0
    assert request_part(arm.commands[0][-1]).startswith(f"Review PR #248.\n\n{FINDINGS_START['codex']}")


@pytest.mark.usefixtures("checkout")
def test_the_reuse_reviewer_runs_claude_strong_in_files_beside_the_claude_arm_s_and_tags_its_comments(
    comments: FakeComments, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert launch(monkeypatch, FakeArm("the arm\n", 0, []), "claude", "--spec-pr") == 0
    reuse = FakeArm("the reuse reviewer\n", 0, [{"path": None, "line": None, "body": "**must-fix** x"}])
    assert launch(monkeypatch, reuse, None, "--reuse", "--spec-pr") == 0
    started = reuse.commands[0]
    assert started[started.index("--model") + 1] == MODEL_OF_ROLE["claude-strong"]
    assert started[started.index("--effort") + 1] == EFFORT_OF_ROLE["claude-strong"]
    files = launch_files(f"pr-{PR}-review-1")
    assert (files / "claude.log").read_text() == "the arm\n"
    assert json.loads((files / "claude_launch.json").read_text())["comment_urls"] == []
    assert (files / "claude-reuse.log").read_text() == "the reuse reviewer\n"
    run = json.loads((files / "claude-reuse_launch.json").read_text())
    assert (run["model"], run["effort"]) == (MODEL_OF_ROLE["claude-strong"], EFFORT_OF_ROLE["claude-strong"])
    assert (run["role"], run["status"]) == ("reuse", "ok")
    assert run["comment_urls"] == [f"https://github.com/acme/widget/pull/{PR}#issuecomment-1"]
    assert comments.conversation == ["[Reuse] **must-fix** x"]


@pytest.mark.usefixtures("checkout", "comments")
def test_a_launch_names_a_vendor_or_the_reuse_reviewer_and_not_both(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit):
        launch(monkeypatch, FakeArm("", 0, []), "claude", "--reuse")


@pytest.mark.usefixtures("checkout", "comments")
def test_a_round_1_arm_gets_the_round_1_request_on_every_file_of_the_pr(monkeypatch: pytest.MonkeyPatch) -> None:
    pr_changes(monkeypatch, [changed("src/a.py"), changed("tests/test_a.py")])
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, "codex") == 0
    prompt = arm.commands[0][-1]
    assert request_part(prompt).startswith("Invoke the `clean-code-review` skill to review PR #248 in the acme/widget")
    assert "The files under review are src/a.py, tests/test_a.py." in prompt
    assert f"Review the code against {INSTALLED_STANDARDS}. Review the files also against each design spec" in prompt
    assert "$" not in prompt
    assert CODEX_WRITING in prompt
    assert prompt.endswith(PROMPT_END)


#: The URL of a finding of a recorded run, and the id of its comment on the diff.
FINDING_ID = 501
FINDING_URL = f"https://github.com/acme/widget/pull/{PR}#discussion_r{FINDING_ID}"


def diff_comment(comment_id: int, body: str, reply_to: int | None = None) -> DiffComment:
    return DiffComment.model_validate(
        {
            "id": comment_id,
            "html_url": COMMENT_URL,
            "in_reply_to_id": reply_to,
            "path": "src/a.py",
            "line": 3,
            "body": body,
            "user": {"login": "msoikis"},
            "author_association": "OWNER",
            "created_at": NOW,
        }
    )


@pytest.fixture
def finding_and_reply(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the PR's diff hold the finding of `FINDING_URL` and the implementer's reply under it."""
    on_diff = (diff_comment(FINDING_ID, "[Claude] **must-fix** x"), diff_comment(502, "Fixed.", FINDING_ID))

    def pull_request_comments(repo: str, number: int, timeout: float) -> PullRequestComments:
        return PullRequestComments(on_diff=on_diff, conversation=())

    monkeypatch.setattr(github, "pull_request_comments", pull_request_comments)


def findings_history(arm: FakeArm) -> tuple[str, list[dict[str, object]]]:
    """The arm's prompt, and the findings history beside its findings file, which an arm that wrote no
    findings file leaves in place."""
    history = Path(arm.findings_file(arm.commands[0])).with_name(review.PRIOR_FILE_NAME)
    return arm.commands[0][-1], json.loads(history.read_text())


@pytest.mark.usefixtures("comments", "finding_and_reply")
def test_a_later_round_arm_gets_its_findings_history_its_prior_head_and_the_project_s_coding_standard(
    checkout: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = checkout / "yesmerge.toml"
    config.write_text(config.read_text() + '[review]\ncoding_standards = "docs/coding.md"\n')
    recorded_review(SERIOUS_FIXED, arm=RecordedArm(vendor="claude", comment_url=FINDING_URL))
    arm = FakeArm("", 1, None)
    assert launch(monkeypatch, arm, "claude", "--files", "src/a.py", review_number=2) == 1
    prompt, history = findings_history(arm)
    assert f"You reviewed this PR before, at the commit {ROUND_1_HEAD}." in prompt
    assert f"The file {Path(arm.findings_file(arm.commands[0])).with_name(review.PRIOR_FILE_NAME)} holds" in prompt
    assert f"2. Read `git diff {ROUND_1_HEAD}..HEAD`." in prompt
    assert "The files under review are src/a.py." in prompt
    assert f"Review the code against {INSTALLED_STANDARDS} and `docs/coding.md`. Review the files also" in prompt
    assert FINDINGS_FILE.search(prompt) is not None
    assert [(entry["id"], entry["kind"], entry["writer"]) for entry in history] == [
        (FINDING_ID, "finding", "msoikis (OWNER)"),
        (502, "reply", "msoikis (OWNER)"),
    ]


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply", "launches_in_process")
def test_review_2_without_a_vendor_runs_the_vendor_that_the_codex_limits_pick(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_review(SERIOUS_FIXED)
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None, review_number=2) == 0
    assert arm.commands[0][0] == "codex"
    assert "review 2 runs codex: no Codex sample exists yet" in capsys.readouterr().out


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply", "launches_in_process")
def test_review_2_without_a_vendor_runs_the_substitute_when_the_agent_cli_of_the_pick_is_not_on_the_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The Codex limits pick Codex, and the PATH of the reviewer run's environment finds no `codex`, so
    review 2 starts the Claude run at once, with no failed Codex run and no runner error."""
    recorded_review(SERIOUS_FIXED)
    checked: list[tuple[str, str | None]] = []

    def on_the_path(program: str, environment: Mapping[str, str]) -> bool:
        checked.append((program, environment.get("REVIEW_TOKEN")))
        return program != "codex"

    monkeypatch.setattr(agent_clis, "on_the_path", on_the_path)
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None, review_number=2) == 0
    assert [started[0] for started in arm.commands] == ["claude"]
    out = capsys.readouterr().out
    assert "review 2 runs codex: no Codex sample exists yet" in out
    assert "the round runs claude in place of codex: its agent CLI `codex` is not on the PATH" in out
    # The check reads the environment of a reviewer run, which holds the variable of the runner environment file.
    assert checked[0] == ("codex", "from the file")
    assert runner_errors() == []


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply", "launches_in_process")
def test_review_3_without_a_vendor_runs_the_vendor_of_review_2_again_with_the_history_of_its_role(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    item = recorded_review(SERIOUS_FIXED)
    substitute = RecordedArm(vendor="claude", role="substitute", comment_url=FINDING_URL)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10, arm=substitute)
    answered_second_review(item, "keep")
    arm = FakeArm("", 1, None)
    assert launch(monkeypatch, arm, None, review_number=3) == 1
    assert arm.commands[0][:2] == ["claude", "-p"]
    assert "review 3 runs claude, the vendor of review 2" in capsys.readouterr().out
    prompt, history = findings_history(arm)
    assert f"2. Read `git diff {'2010' * 10}..HEAD`." in prompt
    assert [entry["id"] for entry in history] == [FINDING_ID, 502]


@pytest.mark.usefixtures("checkout", "comments")
def test_a_vendor_without_a_run_in_the_review_before_gets_the_round_1_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_review(SERIOUS_FIXED)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", review_number=2) == 0
    assert "Invoke the `clean-code-review` skill to review PR #248" in arm.commands[0][-1]
    assert "claude has no finished run in review 1, so the reviewer run gets the round-1 request" in (
        capsys.readouterr().out
    )


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_vendor_whose_run_in_the_review_before_recorded_no_finding_gets_the_later_round_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_review(SERIOUS_FIXED)
    recorded_review(arm=RecordedArm(vendor="claude"))
    arm = FakeArm("", 1, None)
    assert launch(monkeypatch, arm, "claude", review_number=2) == 1
    prompt, history = findings_history(arm)
    assert f"2. Read `git diff {ROUND_1_HEAD}..HEAD`." in prompt
    assert (
        f"4. Look for new findings only in the lines of the PR's diff that changed since the commit {ROUND_1_HEAD}"
        in prompt
    )
    assert history == []
    assert "claude recorded no finding in review 1, so the reviewer run gets an empty findings history" in (
        capsys.readouterr().out
    )


@pytest.mark.usefixtures("checkout", "comments", "launches_in_process")
def test_review_3_without_a_vendor_and_without_a_finished_review_2_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    answered_second_review(recorded_review(SERIOUS_FIXED), "keep")
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, None, review_number=3) == 1
    assert "holds no run of review 2 that finished; name the vendor in --vendor" in capsys.readouterr().err
    assert arm.commands == []


@pytest.mark.usefixtures("checkout", "comments")
def test_the_reuse_reviewer_gets_the_reuse_request_and_a_findings_file(monkeypatch: pytest.MonkeyPatch) -> None:
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, None, "--reuse", "--spec-pr", "--files", "docs/page.html") == 0
    prompt = arm.commands[0][-1]
    assert prompt.split(REUSE_CONTEXT_END, 1)[1].startswith(
        "You are the reuse reviewer of PR #248 in the acme/widget repository."
    )
    assert "readings of the requirement" not in prompt
    assert "Read the documents of the design, docs/page.html." in prompt
    assert FINDINGS_FILE.search(prompt) is not None


@pytest.mark.parametrize(
    ("flags", "has_paragraph"),
    [(("--reuse", "--spec-pr"), False), (("--vendor", "claude", "--spec-pr"), True)],
    ids=["reuse-spec-pr", "claude-arm-spec-pr"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_only_an_arm_of_a_pr_that_changes_a_protected_path_gets_the_instruction_paragraph(
    monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...], has_paragraph: bool
) -> None:
    pr_changes(monkeypatch, [changed("skills/review/SKILL.md")])
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, None, *flags) == 0
    paragraph = "This PR changes these instruction documents: skills/review/SKILL.md."
    assert (paragraph in arm.commands[0][-1]) is has_paragraph


CODEX = ("--vendor", "codex")


@pytest.mark.parametrize(
    ("flags", "review_number", "error"),
    [
        (("--reuse", "--spec-pr"), 2, REUSE_ONLY_IN_REVIEW_1),
        (("--reuse",), 1, REUSE_ONLY_IN_REVIEW_1),
        ((*CODEX, "--prompt", "steer.txt"), 1, "the template steer.txt names the slot $transcript, which no value fills"),
        ((*CODEX, "--prompt", "price.txt"), 1, "the template price.txt holds a $ that names no slot"),
    ],
    ids=[
        "reuse-in-round-2",
        "reuse-on-a-code-pr",
        "slot-without-value",
        "bare-dollar",
    ],
)  # fmt: skip
@pytest.mark.usefixtures("checkout", "comments")
def test_a_launch_that_its_flags_or_its_review_number_refuse_starts_no_arm(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    review_number: int,
    error: str,
) -> None:
    Path("steer.txt").write_text("Read $transcript.", encoding="utf-8")
    Path("price.txt").write_text("Review PR #$pr for $5.", encoding="utf-8")
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, None, *flags, review_number=review_number) == 1
    assert capsys.readouterr().err.startswith(f"yesmerge: {error}")
    assert arm.commands == []


@pytest.mark.parametrize(
    "findings",
    [(), ((9, "none"),), ((6, "as-proposed"),)],
    ids=["no-finding", "failed-a-gate", "scored-6"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_review_2_without_a_serious_fixed_finding_of_review_1_is_refused_before_any_arm_runs(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    findings: tuple[tuple[int, FixDisposition], ...],
) -> None:
    """The newer stored run of the removed page review with a serious fixed finding counts for nothing."""
    recorded_review(SERIOUS_FIXED)
    recorded_review(*findings, minutes=10)
    recorded_review(SERIOUS_FIXED, page=True, minutes=20)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "codex", review_number=2) == 1
    assert capsys.readouterr().err == SERIOUS_REFUSAL
    assert arm.commands == []


def feature_checkpoint(work_item_id: int, delta: int) -> None:
    """Record a feature checkpoint of the work item whose source file gained `delta` cognitive complexity."""
    with open_database() as connection:
        add_checkpoint(connection, checkpoint_row(work_item_id, 1, "feature", cognitive=delta))


HIGH_RISK_REFUSAL = (
    f"yesmerge: review 2 of stage E of PR #{PR}, a high-risk PR, runs only when the newest review 1 holds a finding "
    "that passed every gate and was fixed, and it holds none; "
    "a re-run of stage E after the human's changes starts again at review 1 at the new head\n"
)
SERIOUS_REFUSAL = (
    f"yesmerge: review 2 of stage E of PR #{PR} runs only when the newest review 1 holds a finding that scored 7 "
    "or more, passed every gate and was fixed, and it holds none; "
    "a re-run of stage E after the human's changes starts again at review 1 at the new head\n"
)


@pytest.mark.parametrize(
    ("delta", "finding", "refusal"),
    [(10, (4, "as-proposed"), None), (10, (9, "none"), HIGH_RISK_REFUSAL), (9, (4, "as-proposed"), SERIOUS_REFUSAL)],
    ids=["high-risk-with-a-fix-of-score-4", "high-risk-without-a-fix", "feature-added-nine"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_review_2_of_a_high_risk_pr_runs_on_a_fixed_finding_of_any_score(  # noqa: PLR0913 -- one case tuple would read its values by index
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    delta: int,
    finding: tuple[int, FixDisposition],
    refusal: str | None,
) -> None:
    feature_checkpoint(recorded_review(finding), delta)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", review_number=2) == (0 if refusal is None else 1)
    if refusal is None:
        assert len(arm.commands) == 1
    else:
        assert capsys.readouterr().err == refusal
        assert arm.commands == []


@pytest.mark.parametrize(
    ("answer", "rerun"),
    [("change", False), ("keep-fix", False), (None, False), ("keep", True)],
    ids=["change", "keep-fix", "no-answer", "keep-before-a-re-run-of-stage-e"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_review_3_without_a_keep_or_a_rewrite_at_the_signal_second_review_is_refused_before_any_arm_runs(  # noqa: PLR0913
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], answer: Answer | None, rerun: bool
) -> None:
    """With `rerun`, the challenger answered round 2 of the first cycle, and stage E then ran again."""
    item = recorded_review(SERIOUS_FIXED)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10)
    if answer is not None:
        answered_second_review(item, answer)
    if rerun:
        recorded_review(SERIOUS_FIXED, minutes=20)
        recorded_review(SERIOUS_FIXED, review_number=2, minutes=30)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", review_number=3) == 1
    assert capsys.readouterr().err == (
        f"yesmerge: review 3 of PR #{PR} runs only after the challenger answered keep or change, rewrite at the "
        f"signal second-review after the newest round 1, and PR #{PR} holds no such answer; "
        f"run `yesmerge challenge pr {PR} --signal second-review` first. When the human authorized the review, "
        "such as after the challenger answered `change`, pass --quote with the human's whole message\n"
    )
    assert arm.commands == []


@pytest.mark.usefixtures("checkout", "comments")
def test_review_3_of_a_pr_whose_stage_e_holds_no_round_1_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A stored round 1 of the removed page review starts no cycle of stage E."""
    item = recorded_review(SERIOUS_FIXED, page=True)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10)
    answered_second_review(item, "keep", "1100" * 10)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", review_number=3) == 1
    assert f"after the newest round 1, and PR #{PR} holds no such answer" in capsys.readouterr().err
    assert arm.commands == []


@pytest.mark.parametrize("answer", ["keep", "change-rewrite"])
@pytest.mark.usefixtures("checkout", "comments")
def test_review_3_runs_after_a_keep_or_a_rewrite_at_the_signal_second_review_of_the_newest_cycle(
    monkeypatch: pytest.MonkeyPatch, answer: Answer
) -> None:
    item = recorded_review(SERIOUS_FIXED)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10)
    answered_second_review(item, answer)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", review_number=3) == 0
    assert len(arm.commands) == 1


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_review_3_runs_without_an_answer_of_the_challenger_on_the_quote_of_the_human_who_authorized_it(  # noqa: PLR0913 -- pytest fixtures
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    launches_in_process: list[Sequence[str]],
    human: Human,
) -> None:
    """No answer of the challenger stands, so the human's message alone lets the round's launch
    and the launch of its reviewer run start review 3."""
    recorded_review(SERIOUS_FIXED)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10)
    at = human.says("authorize another round")
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, None, "--quote", "authorize another round", review_number=3) == 0
    [program] = launches_in_process
    assert program[program.index("--quote") + 1] == "authorize another round"
    authorized = f"review 3 of PR #{PR} runs on the human's message of {local_time(at)}"
    assert capsys.readouterr().out.count(authorized) == 2, "the round's launch and its reviewer run's launch"
    assert len(arm.commands) == 1


@pytest.mark.usefixtures("checkout", "comments", "claude_home")
def test_review_3_on_a_quote_that_is_no_message_of_the_human_is_refused_before_any_arm_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    recorded_review(SERIOUS_FIXED)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10)
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "claude", "--quote", "authorize another round", review_number=3) == 1
    assert "those words are no whole message that the human typed" in capsys.readouterr().err
    assert arm.commands == []


@pytest.mark.parametrize(
    ("authorization", "flags"),
    [
        (None, []),
        (AUTHORIZATION, ["--quote", "authorize another round"]),
        (
            Quote(words="go", said_at=datetime(2026, 12, 12, 7, 40, tzinfo=UTC)),
            ["--quote", "go", "--said-at", "2026-12-12T07:40:00+00:00"],
        ),
    ],
    ids=["no-authorization", "a-quote", "a-quote-with-its-time"],
)
def test_each_launch_of_a_round_carries_the_human_s_authorization(
    authorization: Quote | None, flags: list[str]
) -> None:
    request = dataclasses.replace(PLAIN_LAUNCH, review_number=3, vendor=None, authorization=authorization)
    arguments = launch_arguments(request, RoundRun("claude", reuse=False))
    assert arguments == ["review", "launch", "--pr", str(PR), "--review-number", "3", "--vendor", "claude", *flags]


@pytest.mark.usefixtures("checkout", "comments", "finding_and_reply")
def test_a_review_3_arm_gets_the_later_round_request_that_reviews_the_diff_since_its_prior_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = recorded_review(SERIOUS_FIXED)
    recorded_review(SERIOUS_FIXED, review_number=2, minutes=10, arm=RecordedArm(comment_url=FINDING_URL))
    answered_second_review(item, "keep")
    arm = FakeArm("", 0, [])
    assert launch(monkeypatch, arm, "codex", review_number=3) == 0
    prompt = arm.commands[0][-1]
    assert f"You reviewed this PR before, at the commit {'2010' * 10}." in prompt
    assert f"2. Read `git diff {'2010' * 10}..HEAD`." in prompt
    assert (
        f"4. Look for new findings only in the lines of the PR's diff that changed since the commit {'2010' * 10}"
        in prompt
    )
    assert "$" not in prompt


_PRIOR_REVIEW = PriorReview(transcript=Path("/review/claude_prior.json"), head="abc123")


@pytest.mark.parametrize(
    ("prior", "review_number", "file"),
    [
        (None, 1, "round1.md"),
        (None, 3, "round1.md"),
        (_PRIOR_REVIEW, 2, "later_round.md"),
        (_PRIOR_REVIEW, 3, "later_round.md"),
    ],
)
def test_the_review_request_of_an_arm_follows_its_prior_review_at_every_review_number(
    prior: PriorReview | None, review_number: int, file: str
) -> None:
    request = ReviewRequest(
        pr=248,
        repository="acme/widget",
        review_number=review_number,
        files="src/a.py",
        coding_standards="`a.md`",
        prior=prior,
    )
    expected = review_request_text(request, reuse=False, template=PACKAGE_PROMPTS / "reviewer" / file)
    assert review_request_text(request, reuse=False, template=None) == expected


@pytest.fixture
def launches_in_process(monkeypatch: pytest.MonkeyPatch) -> list[Sequence[str]]:
    """Run each launch of one reviewer run that a round's launch starts in this process instead, at once,
    with its output in its output file, and return the program of each launch. No process then holds
    the output file of a launch."""
    programs: list[Sequence[str]] = []

    def start_in_process(  # noqa: PLR0913 -- the signature of `start_detached`
        program: Sequence[str], folder: Path, output: Path, *, purpose: RunPurpose
    ) -> None:
        programs.append(program)
        with (
            output.open("w", encoding="utf-8") as file,
            contextlib.redirect_stdout(file),
            contextlib.redirect_stderr(file),
        ):
            status = exit_status_of_launch(list(program[len(LAUNCH_PROGRAM) :]))
        with output.open("a", encoding="utf-8") as file:
            file.write(f"{command.DETACHED_EXIT_LINE} {status}\n")

    monkeypatch.setattr(command, "start_detached", start_in_process)
    monkeypatch.setattr(review_round, "CHECK_SECONDS", 0.05)
    return programs


#: The program that each launch of a round runs before its arguments.
LAUNCH_PROGRAM = [sys.executable, "-I", "-u", "-c", "import sys; from yesmerge.entry import main; sys.exit(main())"]
ROUND_1_ARGUMENTS = ["review", "launch", "--pr", str(PR), "--review-number", "1"]


@pytest.mark.usefixtures("checkout", "comments")
def test_round_1_without_a_vendor_launches_both_vendors_and_prints_the_output_and_the_exit_status_of_each(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], launches_in_process: list[Sequence[str]]
) -> None:
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None, "--files", "src/a.py") == 0
    assert [started[0] for started in arm.commands] == ["codex", "claude"]
    assert launches_in_process == [
        [*LAUNCH_PROGRAM, *ROUND_1_ARGUMENTS, "--vendor", vendor, "--files", "src/a.py", IN_THIS_PROCESS_FLAG]
        for vendor in ("codex", "claude")
    ]
    printed = capsys.readouterr().out
    for stem in ("codex", "claude"):
        output = launch_files() / f"{stem}_launch.out"
        assert f"{stem}: started, with its output in {output}" in printed
        assert f"== {stem}: {output} ==\n{output.read_text()}" in printed
    assert "posted 0 findings on PR #248\nexit status 0\n" in printed
    assert printed.endswith("the round ended: codex exited 0, claude exited 0\n")


@pytest.mark.usefixtures("checkout", "comments")
def test_a_round_deletes_the_mark_file_of_an_earlier_launch_before_it_starts_the_run(
    monkeypatch: pytest.MonkeyPatch, launches_in_process: list[Sequence[str]]
) -> None:
    """A mark file at an older head would say that the new codex run read already, while it still reads."""
    launch_files().mkdir(parents=True)
    (launch_files() / f"codex{review.READ_MARK_SUFFIX}").touch()
    start_in_process = command.start_detached
    marked_at_start: list[bool] = []

    def start(program: Sequence[str], folder: Path, output: Path, *, purpose: RunPurpose) -> None:  # noqa: PLR0913 -- the signature of `start_detached`
        marked_at_start.append((launch_files() / f"codex{review.READ_MARK_SUFFIX}").is_file())
        start_in_process(program, folder, output, purpose=purpose)

    monkeypatch.setattr(command, "start_detached", start)
    assert launch(monkeypatch, FakeArm(f"session id: {SESSION}\n", 0, []), None) == 0
    assert (len(launches_in_process), marked_at_start[0]) == (2, False)


@pytest.mark.usefixtures("comments")
def test_round_1_launches_only_the_vendors_that_the_round_1_setting_names(
    monkeypatch: pytest.MonkeyPatch, checkout: Path, launches_in_process: list[Sequence[str]]
) -> None:
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write('[review.round1]\nall = ["claude"]\n')
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None) == 0
    assert [started[0] for started in arm.commands] == ["claude"]
    assert launches_in_process == [[*LAUNCH_PROGRAM, *ROUND_1_ARGUMENTS, "--vendor", "claude", IN_THIS_PROCESS_FLAG]]


@pytest.mark.parametrize(
    ("paths", "vendors"),
    [
        (["src/a.py"], ["claude"]),
        (["tests/test_a.py"], ["claude"]),
        (["skills/a.md"], ["codex", "claude"]),
        (["notes.md"], ["codex", "claude"]),
        (["notes.md", "src/a.py"], ["claude"]),
    ],
    ids=["code", "test-code", "instruction-document", "other-prose", "mixed"],
)
@pytest.mark.usefixtures("comments")
def test_round_1_launches_the_vendors_of_the_code_key_only_on_a_pr_that_changes_code(  # noqa: PLR0913 -- the fixtures and the parametrized case
    monkeypatch: pytest.MonkeyPatch,
    checkout: Path,
    launches_in_process: list[Sequence[str]],
    paths: list[str],
    vendors: list[str],
) -> None:
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write('[review.round1]\ncode = ["claude"]\n')
    pr_changes(monkeypatch, [changed(path) for path in paths])
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None) == 0
    assert [started[0] for started in arm.commands] == vendors
    assert [launched[launched.index("--vendor") + 1] for launched in launches_in_process] == vendors


@pytest.mark.parametrize(
    ("paths", "vendors"),
    [(["src/a.py"], ["codex", "claude", "gemini"]), (["notes.md"], ["codex", "claude"])],
    ids=["code", "other-prose"],
)
@pytest.mark.usefixtures("checkout", "comments")
def test_round_1_without_a_round_1_setting_adds_gemini_only_on_a_pr_that_changes_code(  # noqa: PLR0913 -- the fixtures and the parametrized case
    monkeypatch: pytest.MonkeyPatch, launches_in_process: list[Sequence[str]], paths: list[str], vendors: list[str]
) -> None:
    pr_changes(monkeypatch, [changed(path) for path in paths])
    # The fake checkout has no `origin/main`, which a Gemini run reads, so the test checks the launched vendors only.
    launch(monkeypatch, FakeArm(f"session id: {SESSION}\n", 0, []), None)
    assert [launched[launched.index("--vendor") + 1] for launched in launches_in_process] == vendors


@pytest.mark.usefixtures("comments")
def test_round_1_refuses_a_code_key_that_leaves_out_claude_on_a_code_pr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], checkout: Path
) -> None:
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write('[review.round1]\ncode = ["codex"]\n')
    pr_changes(monkeypatch, [changed("src/a.py")])
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None) == 1
    assert arm.commands == []
    assert "[review.round1] code leaves out claude, which round 1 cannot go without" in capsys.readouterr().err


@pytest.mark.usefixtures("comments")
def test_round_1_refuses_a_round_1_setting_that_leaves_out_claude(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], checkout: Path
) -> None:
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write('[review.round1]\nall = ["codex"]\n')
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None) == 1
    assert arm.commands == []
    assert "[review.round1] all leaves out claude, which round 1 cannot go without" in capsys.readouterr().err


@pytest.mark.usefixtures("checkout", "comments")
def test_round_1_of_a_spec_pr_launches_the_reuse_reviewer_too_without_the_prompt_and_exits_1_when_a_launch_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], launches_in_process: list[Sequence[str]]
) -> None:
    arm = FakeArm("", 1, None)
    assert launch(monkeypatch, arm, None, "--prompt", "prompt.txt", "--spec-pr") == 1
    prompt = str(Path("prompt.txt").absolute())
    assert [list(program[len(LAUNCH_PROGRAM) :]) for program in launches_in_process] == [
        [*ROUND_1_ARGUMENTS, "--vendor", "codex", "--prompt", prompt, "--spec-pr", IN_THIS_PROCESS_FLAG],
        [*ROUND_1_ARGUMENTS, "--vendor", "claude", "--prompt", prompt, "--spec-pr", IN_THIS_PROCESS_FLAG],
        [*ROUND_1_ARGUMENTS, "--reuse", "--spec-pr", IN_THIS_PROCESS_FLAG],
    ]
    assert capsys.readouterr().out.endswith("the round ended: codex exited 1, claude exited 1, claude-reuse exited 1\n")


def launched_run(head: str) -> ArmRun:
    """The launch file of a reviewer run that reviewed `head` and exited 0."""
    return ArmRun(
        vendor="claude",
        model="claude-opus-5-5",
        effort=None,
        head_sha=head,
        review_started_at=NOW,
        finished_at=NOW,
        duration_s=1.0,
        exit_status=0,
        reviewer_session_id=None,
        comment_urls=[],
        timed_out=False,
        head_moved=False,
    )


def ended_launch(folder: Path, stem: str, head: str) -> None:
    """Write the files of a launch of `stem` at `head` that ended with exit status 0 into `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{stem}_launch.out").write_text(f"the earlier {stem} launch\nexit status 0\n")
    (folder / f"{stem}_launch.json").write_text(launched_run(head).model_dump_json())


#: A process that holds the output file of a launch open, as the launch of an earlier call of the
#: round does, says so, and holds the file until its standard input closes. The process then writes
#: the launch's output and exit status, and exits.
HOLD_OUTPUT = (
    "import sys\n"
    "with open(sys.argv[1], 'w') as file:\n"
    "    print('held', flush=True)\n"
    "    sys.stdin.read()\n"
    "    file.write('the earlier codex launch\\nexit status 0\\n')\n"
)


@pytest.mark.usefixtures("comments")
def test_a_round_launched_again_at_the_same_head_waits_for_a_launch_that_runs_and_starts_none_that_ended(  # noqa: PLR0913
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    launches_in_process: list[Sequence[str]],
) -> None:
    head = local_head(checkout)
    ended_launch(launch_files(), "claude", head)
    # The real program of Python holds the file itself, so the pid of `earlier` is the pid of the holder.
    earlier = subprocess.Popen(
        [PYTHON_PROGRAM, "-c", HOLD_OUTPUT, str(launch_files() / "codex_launch.out")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    real_holders = processes.holders
    sightings: list[Path] = []

    def release_once_seen_twice(file: Path, timeout: float) -> set[int]:
        """The holders of the file. The evidence check and the start of the run each look once. Once both
        saw the earlier launch hold the file, the earlier launch may end, so that each of the two finds the
        launch running however late it runs."""
        found = real_holders(file, timeout)
        if earlier.pid in found:
            sightings.append(file)
        if len(sightings) == 2:  # noqa: PLR2004 -- the evidence check and the start
            assert earlier.stdin is not None
            earlier.stdin.close()
        return found

    monkeypatch.setattr(processes, "holders", release_once_seen_twice)
    try:
        assert earlier.stdout is not None
        assert earlier.stdout.readline() == "held\n"
        arm = FakeArm("", 0, [])
        assert launch(monkeypatch, arm, None, "--files", "src/a.py, src/b.py") == 0
    finally:
        earlier.kill()
        earlier.wait()
    assert arm.commands == launches_in_process == []
    printed = capsys.readouterr().out
    assert "codex: an earlier launch still runs, so the round waits for it" in printed
    relaunch = f"yesmerge review launch --pr {PR} --review-number 1 --vendor claude --files 'src/a.py, src/b.py'"
    assert f"claude: a launch at {head} ended already; run `{relaunch}` to run it again" in printed
    assert "the earlier codex launch\nexit status 0\n" in printed
    assert printed.endswith("the round ended: codex exited 0, claude exited 0\n")


@pytest.mark.usefixtures("checkout", "comments", "launches_in_process")
def test_a_round_launched_again_after_the_head_moved_launches_each_reviewer_run_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ended_launch(launch_files(), "claude", "0" * 40)
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None) == 0
    assert [started[0] for started in arm.commands] == ["codex", "claude"]


@pytest.mark.usefixtures("checkout", "comments")
def test_a_launch_that_ended_without_its_exit_status_fails_the_round(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def killed_launch(  # noqa: PLR0913 -- the signature of `start_detached`
        program: Sequence[str], folder: Path, output: Path, *, purpose: RunPurpose
    ) -> None:
        output.write_text("killed before its exit status\n", encoding="utf-8")

    monkeypatch.setattr(command, "start_detached", killed_launch)
    assert launch(monkeypatch, FakeArm("", 0, []), None) == 1
    assert capsys.readouterr().out.endswith(
        "the round ended: codex ended without its exit status, claude ended without its exit status\n"
    )


def fresh_week(used: float) -> Sample:
    """A sample of `used` percent, taken now, one day into its week."""
    now = datetime.now(UTC)
    return Sample(
        at=now,
        seven_day_percent=used,
        seven_day_resets_at=now + timedelta(days=6),
        window_started_at=now - timedelta(days=1),
        five_hour_percent=None,
        five_hour_resets_at=None,
        fable_percent=None,
    )


def at_five_hour_ceiling(sample: Sample) -> Sample:
    """`sample` with its five-hour window at 100% for one more hour."""
    return sample.model_copy(update={"five_hour_percent": 100, "five_hour_resets_at": sample.at + timedelta(hours=1)})


@pytest.mark.parametrize(
    ("build_codex_sample", "reason"),
    [
        (
            lambda: fresh_week(100),
            r"its week is at 100% in a sample \d+ minutes old, at or over a full week of 100\.0%",
        ),
        (
            lambda: at_five_hour_ceiling(fresh_week(10)),
            r"its five-hour window is at 100% in a sample \d+ minutes old, at or over the ceiling of 80%",
        ),
    ],
    ids=["full-week", "at-the-five-hour-ceiling"],
)
@pytest.mark.usefixtures("checkout", "comments", "launches_in_process")
def test_round_1_skips_the_codex_run_at_a_full_week_or_at_the_five_hour_ceiling_and_writes_its_launch_file(  # noqa: PLR0913 -- one tuple of the sample and the reason would need a line that unpacks it
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    build_codex_sample: Callable[[], Sample],
    reason: str,
) -> None:
    """Round 1 cannot go without Claude, so a Claude week at 90%, or a Claude five-hour window at its
    ceiling, skips no run. Each case builds its Codex sample when the test runs, because a sample built when pytest
    collects the module grows stale while the test waits for its turn."""
    with open_database() as connection:
        add_usage_row(connection, "codex", build_codex_sample())
        add_usage_row(connection, "claude", at_five_hour_ceiling(fresh_week(90)))
    arm = FakeArm(f"session id: {SESSION}\n", 0, [])
    assert launch(monkeypatch, arm, None) == 0
    assert [started[0] for started in arm.commands] == ["claude"]
    launch_file = launch_files() / "codex_launch.json"
    skipped = review.read_file(ArmRun, launch_file)
    # The age of the sample and the pace line grow while the test runs. `tests/test_round1_pace.py`
    # checks both numbers at a fixed time.
    assert (skipped.status, skipped.role) == ("skipped", "scheduled")
    assert skipped.skip_reason is not None
    assert re.fullmatch(reason, skipped.skip_reason)
    assert (skipped.model, skipped.duration_s, skipped.reviewer_session_id) == (MODEL_OF_ROLE["codex-fast"], 0, None)
    printed = capsys.readouterr().out
    step = f"codex: skipped, because {reason}; record its launch file {re.escape(str(launch_file))} with no findings"
    assert re.search(step, printed)
    assert printed.endswith("the round ended: claude exited 0\n")


def ended_at_once(*_: object) -> int:
    return 0


@pytest.mark.parametrize(
    ("round1_all", "flags", "skipped_vendor", "program"),
    [('["codex", "claude"]', [], "codex", "codex"), ('["claude", "gemini"]', ["--spec-pr"], "gemini", "agy")],
    ids=["codex", "gemini-on-a-spec-pr"],
)
@pytest.mark.usefixtures("comments", "launches_in_process")
def test_round_1_skips_the_run_of_a_vendor_whose_agent_cli_is_not_on_the_path(  # noqa: PLR0913 -- the fixtures and the parametrized case
    monkeypatch: pytest.MonkeyPatch,
    checkout: Path,
    round1_all: str,
    flags: list[str],
    skipped_vendor: Vendor,
    program: str,
) -> None:
    """The PATH of the reviewer run's environment finds no agent CLI, so round 1 skips the run of the
    vendor that round 1 can go without. Round 1 cannot go without Claude, so the Claude run starts. The
    strong Gemini role of a spec PR has a fallback, and its run skips too, because the fallback runs on
    the same CLI."""
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write(f"[review.round1]\nall = {round1_all}\n")
    checked: list[tuple[str, str | None]] = []

    def not_on_the_path(program: str, environment: Mapping[str, str]) -> bool:
        checked.append((program, environment.get("REVIEW_TOKEN")))
        return False

    started: list[tuple[Vendor | None, bool]] = []

    def started_at_once(request: LaunchRequest, *_: object) -> int:
        started.append((request.vendor, request.reuse))
        return 0

    monkeypatch.setattr(agent_clis, "on_the_path", not_on_the_path)
    monkeypatch.setattr(review, "launch", started_at_once)
    assert launch(monkeypatch, FakeArm("", 0, []), None, *flags) == 0
    skipped = review.read_file(ArmRun, launch_files() / f"{skipped_vendor}_launch.json")
    assert (skipped.status, skipped.skip_reason) == ("skipped", f"its agent CLI `{program}` is not on the PATH")
    assert ("claude", False) in started
    assert skipped_vendor not in {vendor for vendor, _ in started}
    # The check reads the environment of a reviewer run, which holds the variable of the runner environment file.
    assert checked == [(program, "from the file")]


@pytest.mark.usefixtures("checkout", "comments", "launches_in_process")
def test_round_1_starts_the_codex_run_over_the_pace_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """One day into the week, the pace line of `burst_multiple` 2 stands at 28.6%. A Codex week at 40%
    skips no run, because round 1 skips a run only at a full week."""
    with open_database() as connection:
        add_usage_row(connection, "codex", fresh_week(40))
    # Each started run ends at once, because the test reads only whether a launch file of a skip exists.
    monkeypatch.setattr(review, "launch", ended_at_once)
    assert launch(monkeypatch, FakeArm("", 0, []), None) == 0
    assert not (launch_files() / "codex_launch.json").is_file()


def gemini_reading(argon_used: float, models_used: float) -> list[Sample]:
    """A fresh Gemini reading, with the Argon week and the week of "Gemini Models" at the used shares."""
    groups = (("Gemini 4 Argon", argon_used), ("Gemini Models", models_used))
    return [fresh_week(used).model_copy(update={"model_group": group}) for group, used in groups]


@pytest.mark.parametrize(
    ("spec_pr", "argon_used", "models_used", "skipped"),
    [(False, 0, 100, True), (False, 100, 40, False), (True, 0, 100, False), (True, 100, 100, False)],
    ids=["fast-role-at-a-full-week", "fast-role-over-the-pace-line", "spec-pr", "spec-pr-of-two-full-weeks"],
)
@pytest.mark.usefixtures("comments", "launches_in_process")
def test_round_1_skips_a_fast_gemini_run_by_the_week_of_gemini_models_alone(  # noqa: PLR0913 -- the fixtures and the parametrized case
    monkeypatch: pytest.MonkeyPatch, checkout: Path, spec_pr: bool, argon_used: float, models_used: float, skipped: bool
) -> None:
    """One day into the week, the pace line stands at 28.6%, which skips no run. A full week of "Gemini
    Models" skips the run of the fast Gemini role. Round 1 skips no run of the strong Gemini role of a
    spec PR, which falls back to the fast role instead."""
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write('[review.round1]\nall = ["claude", "gemini"]\n')
    with open_database() as connection:
        add_usage_rows(connection, "gemini", gemini_reading(argon_used, models_used))
    flags = ["--spec-pr"] if spec_pr else []
    # Each started run ends at once, because the test reads only the launch file of the skipped run.
    monkeypatch.setattr(review, "launch", ended_at_once)
    assert launch(monkeypatch, FakeArm("", 0, []), None, *flags) == 0
    launch_file = launch_files() / "gemini_launch.json"
    assert launch_file.is_file() is skipped
    if skipped:
        run = review.read_file(ArmRun, launch_file)
        assert run.model == MODEL_OF_ROLE["gemini-fast"]
        assert run.skip_reason is not None
        assert run.skip_reason.startswith("its week is at 100%")


def round1_unread() -> tuple[Vendor, ...]:
    """The vendors of round 1 for a later round, which reads none of them, so that it reads no PR file list."""
    raise AssertionError("a later round reads no vendor of round 1")


def picked_codex() -> Vendor:
    return "codex"


def no_skip(vendor: Vendor) -> str | None:
    return None


def codex_skipped(vendor: Vendor) -> str | None:
    return "its week is over the pace line" if vendor == "codex" else None


BOTH_VENDORS = RoundVendors(lambda: ("codex", "claude"), picked_codex, no_skip)


@pytest.mark.parametrize(
    ("review_number", "spec_pr", "started", "vendors", "runs"),
    [
        (1, False, None, BOTH_VENDORS, [RoundRun("codex", reuse=False), RoundRun("claude", reuse=False)]),
        (1, True, None, BOTH_VENDORS, [RoundRun("codex", reuse=False), RoundRun("claude", reuse=False), RoundRun("claude", reuse=True)]),
        (1, False, None, RoundVendors(lambda: ("claude",), picked_codex, no_skip), [RoundRun("claude", reuse=False)]),
        (1, False, None, RoundVendors(lambda: ("codex", "claude"), picked_codex, codex_skipped), [RoundRun("codex", reuse=False, skip_reason="its week is over the pace line"), RoundRun("claude", reuse=False)]),
        (2, False, None, RoundVendors(round1_unread, picked_codex, codex_skipped), [RoundRun("codex", reuse=False)]),
        (2, False, "claude", BOTH_VENDORS, [RoundRun("claude", reuse=False)]),
        (3, False, "claude", BOTH_VENDORS, [RoundRun("claude", reuse=False)]),
    ],
    ids=["round-1", "round-1-of-a-spec-pr", "round-1-of-one-setting", "round-1-skips", "review-2-picks-without-a-skip", "review-2-started-already", "review-3-started-already"],
)  # fmt: skip
def test_the_runs_of_a_round_are_the_round_1_vendors_in_round_1_and_one_vendor_later_that_started_already_or_is_picked(  # noqa: PLR0913 -- one case tuple would read its values by index
    tmp_path: Path,
    review_number: int,
    spec_pr: bool,
    started: Vendor | None,
    vendors: RoundVendors,
    runs: list[RoundRun],
) -> None:
    head = "abc123"
    if started is not None:
        ended_launch(tmp_path, started, head)
    request = dataclasses.replace(PLAIN_LAUNCH, review_number=review_number, vendor=None, spec_pr=spec_pr)
    assert runs_of_round(request, RoundFolder(tmp_path, head, CALL_TIMEOUT), vendors) == runs


@pytest.mark.parametrize(
    ("text", "status"),
    [
        (None, None),
        ("", None),
        ("posted 0 findings on PR #248\nexit status 0\n", 0),
        ("yesmerge: refused\nexit status 1\n\n", 1),
        ("a last line without its end exit status 3\n", 3),
        ("exit status 0\nkilled\n", None),
    ],
    ids=["no-file", "empty", "exit-0", "exit-1-before-a-blank-line", "after-text-on-its-line", "not-the-last-line"],
)
def test_the_exit_status_of_a_launch_is_the_number_that_ends_its_output(
    tmp_path: Path, text: str | None, status: int | None
) -> None:
    output = tmp_path / "codex_launch.out"
    if text is not None:
        output.write_text(text)
    assert exit_status(output) == status


@pytest.mark.parametrize(
    ("flags", "stem", "prompt"),
    [(("--vendor", "claude"), "claude", True), (("--reuse", "--spec-pr"), "claude-reuse", True)],
    ids=["vendor", "reuse"],
)
@pytest.mark.usefixtures("comments")
def test_a_launch_of_one_reviewer_run_starts_it_outside_the_command_also_after_its_launch_at_the_head_ended(  # noqa: PLR0913
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    launches_in_process: list[Sequence[str]],
    flags: tuple[str, ...],
    stem: str,
    prompt: bool,
) -> None:
    """The prompt of a launch that names the reuse reviewer goes to the reuse reviewer."""
    ended_launch(launch_files(), stem, local_head(checkout))
    arm = FakeArm("", 0, [])
    monkeypatch.setattr(command, "run_to_log", arm)
    assert main(["review", "launch", *ROUND_1_ARGUMENTS[2:], *flags, "--prompt", "prompt.txt"]) == 0
    assert len(arm.commands) == 1
    (program,) = launches_in_process
    assert ("--prompt" in program) is prompt
    assert program[-1] == IN_THIS_PROCESS_FLAG
    assert exit_status(launch_files() / f"{stem}_launch.out") == 0


class FakeGeminiArm(FakeArm):
    """An `agy` reviewer run as `run_to_log` would start it: it prints one answer whose structured output
    holds `findings`, and keeps the text of the diff file that its prompt names. With `written`, the run
    writes that file into the checkout, which its settings deny. With `error`, the answer holds that error,
    as the answer of a failed run does."""

    def __init__(  # noqa: PLR0913 -- a model of the run's answer and its end would serve only this fake
        self,
        status: str,
        findings: list[dict[str, object]],
        written: str | None = None,
        exit_status: int = 0,
        *,
        error: str | None = None,
    ) -> None:
        super().__init__("", exit_status, None)
        self.status = status
        self.answer_findings = findings
        self.written = written
        self.error = error
        self.diffs: list[str] = []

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
    ) -> int:
        named = re.search(r"Read the PR's diff in the file (\S+) in place of", started[2])
        assert named is not None, "the prompt names the diff file"
        self.diffs.append(Path(named[1]).read_text(encoding="utf-8"))
        if self.written is not None:
            (folder / self.written).write_text("written by the reviewer\n")
        answer = {
            "conversation_id": SESSION,
            "status": self.status,
            "structured_output": {"findings": self.answer_findings},
            "error": self.error,
            "usage": {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 5},
        }
        self.log = "I1114 a line of the CLI\n" + json.dumps(answer) + "\n"
        return super().__call__(
            started,
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=time_limit,
            first_output_limit=first_output_limit,
            inherited_descriptors=inherited_descriptors,
        )


@pytest.fixture
def gemini_pr(checkout: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    """A PR whose head adds `src/a.py` on top of `origin/main`, and a folder of kept answers under the
    test's folder. Return the head."""
    run_git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    (checkout / "src").mkdir()
    (checkout / "src" / "a.py").write_text("print('a')\n")
    run_git(checkout, "add", "src/a.py")
    run_git(checkout, "commit", "--quiet", "--message", "add a")
    head = local_head(checkout)
    pr_heads(monkeypatch, [head])
    monkeypatch.setattr(antigravity, "ANSWERS_ROOT", tmp_path / "answers")
    return head


def test_a_gemini_arm_reads_the_diff_in_a_file_and_its_printed_findings_are_posted(  # noqa: PLR0913
    checkout: Path, gemini_pr: str, comments: FakeComments, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    arm = FakeGeminiArm("SUCCESS", [{"path": "src/a.py", "line": 1, "tag": "nit", "principle": "Once", "body": "x"}])
    assert launch(monkeypatch, arm, "gemini") == 0
    started = arm.commands[0]
    assert started[:2] == ["agy", "--print"]
    assert f"{DIFF_FILE_NAME} in place of `git diff`" in started[2]
    assert "+++ b/src/a.py" in arm.diffs[0]
    assert comments.lines == [LineComment(path="src/a.py", line=1, commit=gemini_pr, body="[Gemini] x")]
    run = json.loads((launch_files() / "gemini_launch.json").read_text())
    assert (run["reviewer_session_id"], run["model"]) == (SESSION, MODEL_OF_ROLE["gemini-fast"])
    assert (tmp_path / "answers" / f"{SESSION}.json").is_file()


class FakeStrongQuotaArm(FakeGeminiArm):
    """An `agy` reviewer run that stops at the usage limit on each model of `quota_models`, with the answer
    and the exit status of `agy` 1.5.9 on 2026-11-16, and that finishes as `FakeGeminiArm` on every other
    model."""

    quota_models: frozenset[str] = frozenset({MODEL_OF_ROLE["gemini-strong"]})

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
    ) -> int:
        if started[started.index("--model") + 1] not in self.quota_models:
            return super().__call__(
                started,
                folder,
                environment,
                log,
                purpose=purpose,
                time_limit=time_limit,
                first_output_limit=first_output_limit,
                inherited_descriptors=inherited_descriptors,
            )
        self.commands.append(started)
        quota = {
            "conversation_id": "quota-conversation",
            "status": "ERROR",
            "error": "Individual quota reached. Please upgrade your subscription to increase your limits.",
            "usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0},
        }
        log.write_text(json.dumps(quota) + "\nerror: Individual quota reached.\n", encoding="utf-8")
        return 3


def gemini_models_reading(percent: float, *, failed_after: bool = False) -> None:
    """Store a Gemini reading whose week of "Gemini Models" is used at `percent`, and a failed reading after it with
    `failed_after`."""
    week = fresh_week(percent).model_copy(update={"model_group": "Gemini Models"})
    with open_database() as connection:
        add_usage_row(connection, "gemini", week)
        if failed_after:
            add_usage_row(connection, "gemini", FailedRow(at=week.at + timedelta(seconds=1), kind="command_failed"))


def started_models(arm: FakeArm) -> list[str]:
    return [started[started.index("--model") + 1] for started in arm.commands]


FINDING_OF_A: dict[str, object] = {"path": "src/a.py", "line": 1, "tag": "nit", "principle": "Once", "body": "x"}


@pytest.mark.usefixtures("gemini_pr")
def test_a_spec_pr_neon_run_at_the_usage_limit_runs_again_on_the_fast_role(
    comments: FakeComments, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    arm = FakeStrongQuotaArm("SUCCESS", [FINDING_OF_A])
    assert launch(monkeypatch, arm, "gemini", "--spec-pr") == 0
    assert started_models(arm) == [MODEL_OF_ROLE["gemini-strong"], MODEL_OF_ROLE["gemini-fast"]]
    assert "launch 1 ended: quota" in capsys.readouterr().out
    assert len(comments.lines) == 1
    run = json.loads((launch_files() / "gemini_launch.json").read_text())
    assert run["model"] == MODEL_OF_ROLE["gemini-fast"]
    kept = json.loads((launch_files() / "gemini_launch.1.json").read_text())
    assert kept["model"] == MODEL_OF_ROLE["gemini-strong"]


@pytest.mark.usefixtures("gemini_pr", "comments")
def test_a_fast_gemini_run_at_the_usage_limit_gets_no_second_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    arm = FakeStrongQuotaArm("SUCCESS", [FINDING_OF_A])
    arm.quota_models = frozenset({MODEL_OF_ROLE["gemini-fast"]})
    assert launch(monkeypatch, arm, "gemini") == 1
    assert len(arm.commands) == 1


#: The answer's error of an `agy` reviewer run on 2026-12-08, as the Antigravity log of the run
#: printed it after nine minutes of retries.
UNAVAILABLE_ERROR = (
    "Our servers are experiencing high traffic right now, please try again in a minute. "
    "(UNAVAILABLE (code 503): No capacity available for model gemini-4-hydrogen-high on the server)"
)


def failed_agy_arm(error: str, written: str | None = None) -> FakeGeminiArm:
    """An `agy` reviewer run that prints a failed answer with `error` and exits 3, after it writes the file
    `written` into the checkout when `written` is given."""
    return FakeGeminiArm("ERROR", [], written, 3, error=error)


@pytest.mark.parametrize(
    ("arm", "line"),
    [
        (failed_agy_arm(UNAVAILABLE_ERROR), ("WARNING", "servers-unavailable")),
        (failed_agy_arm("The model is unavailable."), ("ERROR", "retries-spent")),
        (failed_agy_arm(UNAVAILABLE_ERROR, written="made.txt"), ("ERROR", "retries-spent")),
    ],
    ids=["unavailable-servers", "other-error", "unavailable-servers-after-a-changed-checkout"],
)
@pytest.mark.usefixtures("gemini_pr", "comments")
def test_a_gemini_run_that_found_its_servers_unavailable_logs_its_spent_retries_at_warning(
    monkeypatch: pytest.MonkeyPatch, arm: FakeGeminiArm, line: tuple[str, str]
) -> None:
    """A later run repairs a run whose servers had no capacity, so its line is no ERROR. A run
    that changed the checkout keeps the ERROR. `line` is the level and the end of the line of the spent
    retries."""
    assert launch(monkeypatch, arm, "gemini") == 1
    assert len(arm.commands) == 1
    assert [(logged["level"], logged["end"]) for logged in tool_runs() if logged["program"] is None] == [line]


@pytest.mark.parametrize(
    ("percent", "failed_after", "model"),
    [
        (99.0, False, MODEL_OF_ROLE["gemini-fast"]),
        (98.0, False, MODEL_OF_ROLE["gemini-strong"]),
        (99.0, True, MODEL_OF_ROLE["gemini-strong"]),
    ],
    ids=["week-full", "week-holds-a-run", "newest-reading-failed"],
)
@pytest.mark.usefixtures("gemini_pr", "comments")
def test_a_spec_pr_neon_run_starts_on_the_fast_role_while_the_week_holds_less_than_a_run(  # noqa: PLR0913 -- the fixtures and the parametrized case
    monkeypatch: pytest.MonkeyPatch, percent: float, failed_after: bool, model: str
) -> None:
    gemini_models_reading(percent, failed_after=failed_after)
    arm = FakeGeminiArm("SUCCESS", [FINDING_OF_A])
    assert launch(monkeypatch, arm, "gemini", "--spec-pr") == 0
    assert started_models(arm) == [model]
    assert json.loads((launch_files() / "gemini_launch.json").read_text())["model"] == model


#: What a launch prints of a run during which `made.txt` came into the checkout.
CHANGED_MADE_TXT = "changed during the reviewer run: made.txt; the run, the implementer or another process changed them"


@pytest.mark.parametrize(
    ("arm", "printed", "end"),
    [
        (FakeGeminiArm("SUCCESS", [], written="made.txt"), CHANGED_MADE_TXT, "changed-checkout"),
        (
            FakeGeminiArm("SUCCESS", [], written="made.txt", exit_status=SIGKILL_EXIT_STATUS),
            CHANGED_MADE_TXT,
            "changed-checkout",
        ),
        (FakeGeminiArm("ERROR", []), f"the agy run {SESSION} ended with the status ERROR", "error"),
    ],
    ids=["changed-checkout", "changed-checkout-then-killed", "failed-answer"],
)
@pytest.mark.usefixtures("gemini_pr")
def test_a_gemini_arm_that_wrote_in_the_checkout_or_did_not_finish_posts_nothing(  # noqa: PLR0913 -- the fixtures and the parametrized case
    comments: FakeComments,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arm: FakeGeminiArm,
    printed: str,
    end: str,
) -> None:
    assert launch(monkeypatch, arm, "gemini") == 1
    assert printed in capsys.readouterr().out
    assert (comments.lines, comments.conversation) == ([], [])
    assert len(arm.commands) == 1
    [spent] = [line for line in tool_runs() if line["level"] == "ERROR"]
    assert (spent["end"], str(spent["message"]).endswith(f"the runs ended: {end}")) == ("retries-spent", True)
    assert (tmp_path / "answers" / f"{SESSION}.json").is_file()


@pytest.mark.usefixtures("gemini_pr", "comments", "launches_in_process")
def test_a_gemini_arm_of_review_3_that_wrote_in_the_checkout_gets_no_second_launch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answered_second_review(recorded_review(SERIOUS_FIXED), "keep")
    arm = FakeGeminiArm("SUCCESS", [], written="made.txt")
    assert launch(monkeypatch, arm, "gemini", review_number=3) == 1
    assert len(arm.commands) == 1
    [spent] = [line for line in tool_runs() if line["level"] == "ERROR"]
    assert str(spent["message"]).endswith("the runs ended: changed-checkout")


class ArmBesideAnEdit(FakeArm):
    """A reviewer run during which the implementer writes `made.txt` into the checkout."""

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
    ) -> int:
        (folder / "made.txt").write_text("written by the implementer\n")
        return super().__call__(
            started,
            folder,
            environment,
            log,
            purpose=purpose,
            time_limit=time_limit,
            first_output_limit=first_output_limit,
            inherited_descriptors=inherited_descriptors,
        )


@pytest.mark.parametrize(("arm_type", "edited"), [(ArmBesideAnEdit, True), (FakeArm, False)], ids=["edit", "no-edit"])
@pytest.mark.usefixtures("checkout")
def test_a_claude_arm_during_which_the_checkout_changed_posts_its_findings_with_a_warning(  # noqa: PLR0913 -- the fixtures and the parametrized case
    comments: FakeComments,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arm_type: type[FakeArm],
    edited: bool,
) -> None:
    arm = arm_type("", 0, [{"path": "src/a.py", "line": 12, "body": "x"}])
    assert launch(monkeypatch, arm, "claude") == 0
    assert len(comments.lines) == 1
    printed = capsys.readouterr().out
    assert (CHANGED_MADE_TXT in printed, "check each finding that it posts" in printed) == (edited, edited)


def passed_check(work_item_id: int, head: str, check: CheckName) -> EvidenceCheck:
    """The passed result of `check` at `head`."""
    return EvidenceCheck(
        check=check,
        passed=True,
        detail="ok",
        test_command="make test" if check == "tests" else None,
        changed_line_coverage=100.0 if check == "tests" else None,
        exercised="the widget page" if check == "stage_d" else None,
        work_item_id=work_item_id,
        head_sha=head,
        at=NOW,
    )


REFUSED_WITHOUT_EVIDENCE = "starts only after the gate's check `evidence` passes"


def checked_pr(checkout: Path, vendors: str = '["claude"]') -> int:
    """Give the project of `checkout` a `[checks]` section, and a round 1 of the TOML list `vendors`. Return
    the id of a new work item of the PR."""
    with (checkout / "yesmerge.toml").open("a") as config:
        config.write(
            '[checks]\nprecommit = "true"\ntests = "make test"\ncoverage = "true"\n'
            f"[review.round1]\nall = {vendors}\ncode = {vendors}\n"
        )
    with open_database() as connection:
        intake = Intake(tier="auto", criterion="")
        item = add_work_item(connection, NewWorkItem(project_id=1, branch="backlog/1", intake=intake, at=NOW))
        assert item is not None
        set_pr_number(connection, item, PR)
    return item.id


@pytest.mark.parametrize(
    ("checks", "path", "refusal"),
    [
        ({"stage_d": True}, "src/a.py", "missing: precommit, tests"),
        ({"precommit": True, "tests": False, "stage_d": True}, "src/a.py", "failed: tests"),
        ({"precommit": True, "tests": True, "stage_d": True}, "src/a.py", None),
        ({}, "docs/specs/a.md", None),
    ],
    ids=["evidence-run-still-runs", "tests-failed", "every-check-passed", "documentation-only"],
)
@pytest.mark.usefixtures("comments")
def test_a_round_starts_only_after_the_evidence_passed_at_the_head(  # noqa: PLR0913 -- the fixtures and the parametrized case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    launches_in_process: list[Sequence[str]],
    checks: dict[CheckName, bool],
    path: str,
    refusal: str | None,
) -> None:
    """Issue #93. The implementer fixed a failed check of an open evidence run while the reviewer runs read."""
    work_item_id = checked_pr(checkout)
    pr_changes(monkeypatch, [changed(path)])
    with open_database() as connection:
        for check, passed in checks.items():
            row = passed_check(work_item_id, local_head(checkout), check).model_copy(update={"passed": passed})
            put_evidence_check(connection, row)
    assert launch(monkeypatch, FakeArm("", 0, []), None) == (0 if refusal is None else 1)
    assert len(launches_in_process) == (1 if refusal is None else 0)
    error = capsys.readouterr().err
    assert (refusal or "") in error
    assert (REFUSED_WITHOUT_EVIDENCE in error) is (refusal is not None)


@pytest.mark.parametrize(
    ("path", "checks", "refused"),
    [
        ("src/a.py", {}, False),
        ("src/a.py", {"stage_d": True}, False),
        ("src/a.py", {"precommit": True, "tests": False}, True),
        # The gate's check `evidence` passes a documentation-only PR whatever its results say.
        ("docs/guide.md", {"tests": False}, True),
    ],
    ids=["no-check-at-the-head", "stage-d-passed", "tests-failed", "tests-failed-documentation-only"],
)
@pytest.mark.usefixtures("comments", "finding_and_reply")
def test_a_later_round_starts_without_the_whole_suite_unless_a_check_failed_at_the_head(  # noqa: PLR0913 -- the fixtures and the parametrized case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    launches_in_process: list[Sequence[str]],
    path: str,
    checks: dict[CheckName, bool],
    refused: bool,
) -> None:
    work_item_id = checked_pr(checkout)
    recorded_review(SERIOUS_FIXED)
    pr_changes(monkeypatch, [changed(path)])
    with open_database() as connection:
        for check, passed in checks.items():
            row = passed_check(work_item_id, local_head(checkout), check).model_copy(update={"passed": passed})
            put_evidence_check(connection, row)
    assert launch(monkeypatch, FakeArm("", 0, []), None, review_number=2) == int(refused)
    assert len(launches_in_process) == int(not refused)
    assert ("where a check failed: tests." in capsys.readouterr().err) is refused


@pytest.mark.parametrize(
    ("vendors", "refused"),
    [('["claude"]', False), ('["claude", "codex"]', True)],
    ids=["only-waits", "starts-codex-too"],
)
@pytest.mark.usefixtures("comments")
def test_a_round_launched_again_needs_the_evidence_only_for_a_reviewer_run_that_it_starts(  # noqa: PLR0913 -- the fixtures and the parametrized case
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    launches_in_process: list[Sequence[str]],
    vendors: str,
    refused: bool,
) -> None:
    """The claude launch runs, no codex launch started, and the head has no evidence."""
    checked_pr(checkout, vendors)
    launch_files().mkdir(parents=True)
    output = launch_files() / f"claude{review.OUTPUT_SUFFIX}"
    output.write_text(f"{command.DETACHED_EXIT_LINE} 0\n")
    # The launch runs at the evidence check and at the start of the run, and ends before the wait.
    readings = [{1}, {1}]

    def holders(file: Path, timeout: float) -> set[int]:
        return readings.pop() if readings else set()

    monkeypatch.setattr(processes, "holders", holders)
    assert launch(monkeypatch, FakeArm("", 0, []), None) == int(refused)
    assert (REFUSED_WITHOUT_EVIDENCE in capsys.readouterr().err) is refused
    assert launches_in_process == []


@pytest.mark.usefixtures("comments")
def test_a_launch_of_one_reviewer_run_that_ended_at_the_head_needs_the_evidence_to_run_it_again(
    checkout: Path, capsys: pytest.CaptureFixture[str], launches_in_process: list[Sequence[str]]
) -> None:
    checked_pr(checkout)
    ended_launch(launch_files(), "claude", local_head(checkout))
    assert main([*ROUND_1_ARGUMENTS, "--vendor", "claude"]) == 1
    assert REFUSED_WITHOUT_EVIDENCE in capsys.readouterr().err
    assert launches_in_process == []
