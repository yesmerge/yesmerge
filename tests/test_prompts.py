import dataclasses
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import an_open_issue, an_open_pull_request, unfilled_slots
from test_challenge import prompt_case
from test_direction import finding

from yesmerge.cli.challenge import PullRequestChallenge, pull_request_prompt
from yesmerge.domain.direction import FindingPlace, SignalEvent, second_review_line
from yesmerge.domain.review_launch import PriorReview, PromptValues, ReviewRequest, coding_standards, reviewer_prompt
from yesmerge.models import YesMergeError
from yesmerge.models.challenges import PullRequestSignal
from yesmerge.models.github import ChangedFile
from yesmerge.models.reviews import Vendor
from yesmerge.project import ProjectConfig
from yesmerge.project.templates import agents_instructions
from yesmerge.prompts import PACKAGE_PROMPTS, SHARED_FOLDER, filled_prompt, filled_template
from yesmerge.workers import backlog_issue_prompt, direction_issue_prompt, resumed_pull_request_prompt

#: The folder that holds the snapshot of each assembled prompt, at the template's path below the prompts.
SNAPSHOTS = Path(__file__).parent / "prompt_snapshots"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / SHARED_FOLDER).mkdir()
    (tmp_path / SHARED_FOLDER / "greeting.md").write_text("Review PR #$pr.\n", encoding="utf-8")
    return tmp_path


def template_file(folder: Path, text: str) -> Path:
    """A template file in `folder` that holds `text`."""
    path = folder / "template.md"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_slot_named_after_a_shared_file_takes_the_shared_text_filled_from_the_values(folder: Path) -> None:
    template = template_file(folder, "$greeting Then stop at $head.")
    assert filled_template(template, folder, {"pr": 7, "head": "abc"}) == "Review PR #7. Then stop at abc."


def test_a_shared_text_takes_the_shared_text_that_it_names(folder: Path) -> None:
    (folder / SHARED_FOLDER / "opening.md").write_text("Hello. $greeting\n", encoding="utf-8")
    assert filled_template(template_file(folder, "$opening"), folder, {"pr": 7}) == "Hello. Review PR #7."


def test_a_value_of_the_caller_wins_over_a_shared_text(folder: Path) -> None:
    assert filled_template(template_file(folder, "$greeting"), folder, {"greeting": "Hello."}) == "Hello."


@pytest.mark.parametrize(
    ("text", "values", "error"),
    [
        ("$greeting", {}, "the shared text {greeting} of the template {template} names the slot $pr"),
        ("$missing", {"pr": 7}, "the template {template} names the slot $missing"),
    ],
    ids=["shared text without its value", "slot without a shared file"],
)
def test_a_slot_that_nothing_fills_raises_an_error_that_names_the_file_and_the_slot(  # noqa: PLR0913
    folder: Path, text: str, values: dict[str, object], error: str
) -> None:
    template = template_file(folder, text)
    with pytest.raises(YesMergeError) as raised:
        filled_template(template, folder, values)
    greeting = folder / SHARED_FOLDER / "greeting.md"
    assert str(raised.value) == error.format(greeting=greeting, template=template) + ", which no value fills"


def test_a_slot_without_a_file_in_the_folder_takes_the_text_that_every_folder_shares(folder: Path) -> None:
    common = (PACKAGE_PROMPTS / SHARED_FOLDER / "reading_list.md").read_text(encoding="utf-8").strip()
    assert filled_template(template_file(folder, "$reading_list"), folder, {}) == common


def test_the_shared_text_of_the_folder_wins_over_the_text_that_every_folder_shares(folder: Path) -> None:
    (folder / SHARED_FOLDER / "reading_list.md").write_text("Read the folder's list.\n", encoding="utf-8")
    assert filled_template(template_file(folder, "$reading_list"), folder, {}) == "Read the folder's list."


def fixed_values(template: Path) -> dict[str, str]:
    """A fixed value, `<slot>`, for each slot of `template` and of its shared texts that no shared text fills."""
    return {slot: f"<{slot}>" for slot in unfilled_slots(template, template.parent)}


#: Each template below the prompts, by its path below the prompts. A shared text is no template.
TEMPLATES = sorted(
    path.relative_to(PACKAGE_PROMPTS).as_posix()
    for path in PACKAGE_PROMPTS.rglob("*.md")
    if SHARED_FOLDER not in path.relative_to(PACKAGE_PROMPTS).parts
)


#: The files of a sample PR that changes code alone.
CODE_FILES = ("src/yesmerge/cli/review.py", "tests/test_review.py")
#: The files of a sample PR that changes an instruction document too.
INSTRUCTION_FILES = ("plugin/skills/escape-line/SKILL.md", "src/yesmerge/cli/review.py")
#: The files of a sample spec PR.
SPEC_FILES = ("docs/specs/<spec>.md", "docs/plans/<plan>.md")
#: The protected path that holds the instruction document of `INSTRUCTION_FILES`.
PROTECTED_PREFIX = "plugin/skills/"


def sample_prompt_values(vendor: Vendor, review_number: int, paths: tuple[str, ...]) -> PromptValues:
    """The values of the prompt of the reviewer run of `vendor` in review `review_number` of a sample PR
    that changes `paths`. A review after the first has a prior review."""
    prior = None if review_number == 1 else PriorReview(transcript=Path("<folder>/prior.json"), head="<prior_head>")
    slots = ReviewRequest(
        pr=7,
        repository="<repository>",
        review_number=review_number,
        files=", ".join(paths),
        coding_standards=coding_standards(None),
        prior=prior,
    )
    return PromptValues(
        vendor=vendor,
        slots=slots,
        reuse=False,
        template=None,
        changed_files=[ChangedFile(path=path, additions=1, deletions=0, status="modified") for path in paths],
        protected_prefixes=[PROTECTED_PREFIX],
        findings_file=Path("<folder>/findings.json"),
        context_file=Path("<folder>/context.md"),
        base_branch="<base_branch>",
    )


#: The folder of the sample files of a reviewer run.
SAMPLE_FOLDER = "<folder>"
#: The material folder of a sample challenger.
MATERIAL = Path("<material>")
#: The config of the project of a sample challenger, with a folder of plans and one protected path.
SAMPLE_CONFIG = ProjectConfig.model_validate(
    {"project": {"plans_dir": "docs/plans"}, "guard": {"protected_paths": [PROTECTED_PREFIX]}}
)


def sample_challenger_prompt(signal: PullRequestSignal, line: str | None) -> str:
    """The prompt of the challenger of a sample PR at `signal`, whose event reads `line`. Without a line, the
    signal has no event, as `failed-fixes`, and the implementer's reason takes the event's place."""
    event = (
        None
        if line is None
        else SignalEvent(signal=signal, finding_id=None, checkpoint_id=None, score=None, line=line, key="<key>")
    )
    reason = "<reason>" if line is None else None
    request = PullRequestChallenge(pr=7, signal=signal, reason=reason, finding=None)
    return pull_request_prompt(request, prompt_case(event, SAMPLE_CONFIG, signal), MATERIAL)


#: The event line of a sample event of the signal `second-review`, with one finding on a fix of round 1.
SECOND_REVIEW_LINE = second_review_line(
    [FindingPlace(finding=finding(12, "as-proposed"), head_sha="<head>", path="src/yesmerge/cli/review.py", line=40)],
    [],
)


#: Each prompt that code joins from two or more templates, by its snapshot's path, with fixed values.
COMPOSED: dict[str, Callable[[], str]] = {
    "composed/reviewer_review_1_claude.md": lambda: reviewer_prompt(sample_prompt_values("claude", 1, CODE_FILES)),
    "composed/reviewer_review_1_claude_instruction_document.md": lambda: reviewer_prompt(
        sample_prompt_values("claude", 1, INSTRUCTION_FILES)
    ),
    "composed/reviewer_review_1_codex_instruction_document.md": lambda: reviewer_prompt(
        sample_prompt_values("codex", 1, INSTRUCTION_FILES)
    ),
    "composed/reviewer_review_2_claude_instruction_document.md": lambda: reviewer_prompt(
        sample_prompt_values("claude", 2, INSTRUCTION_FILES)
    ),
    "composed/reviewer_review_3_codex.md": lambda: reviewer_prompt(sample_prompt_values("codex", 3, CODE_FILES)),
    "composed/reviewer_reuse.md": lambda: reviewer_prompt(
        dataclasses.replace(sample_prompt_values("claude", 1, SPEC_FILES), reuse=True)
    ),
    "composed/backlog_issue.md": lambda: backlog_issue_prompt(7, an_open_issue("<title>"), "backlog/7", {}),
    "composed/backlog_issue_with_after_line.md": lambda: backlog_issue_prompt(
        7, an_open_issue("<title>"), "backlog/7", {3: "open"}
    ),
    "composed/backlog_issue_of_a_parent.md": lambda: backlog_issue_prompt(
        7, an_open_issue("<title>", parent=5), "backlog/7", {3: "open"}
    ),
    "composed/backlog_issue_of_a_production_check.md": lambda: backlog_issue_prompt(
        7, an_open_issue("Check the delivery of #5 in production"), "backlog/7", {}
    ),
    "composed/backlog_issue_of_the_checkup.md": lambda: backlog_issue_prompt(
        7, an_open_issue("Checkup of the project"), "backlog/7", {}
    ),
    "composed/resumed_pull_request.md": lambda: resumed_pull_request_prompt(
        an_open_pull_request("<title>"), "<branch>"
    ),
    "composed/direction_issue.md": lambda: direction_issue_prompt(7, an_open_issue("<title>"), "direction/7"),
    "composed/agents_instructions.md": agents_instructions,
    "composed/challenger_escalation.md": lambda: sample_challenger_prompt("escalation", "<event_line>"),
    "composed/challenger_failed_fixes.md": lambda: sample_challenger_prompt("failed-fixes", None),
    "composed/challenger_contradiction.md": lambda: sample_challenger_prompt("contradiction", None),
    "composed/challenger_second_review.md": lambda: sample_challenger_prompt("second-review", SECOND_REVIEW_LINE),
    "composed/challenger_forecast.md": lambda: sample_challenger_prompt("forecast", "<event_line>"),
    "composed/challenger_complexity.md": lambda: sample_challenger_prompt("complexity", "<event_line>"),
    "composed/challenger_review_fixes.md": lambda: sample_challenger_prompt("review-fixes", "<event_line>"),
    "composed/challenger_protected_change.md": lambda: sample_challenger_prompt(
        "protected-change",
        "markdown changes to protected paths at tier auto, over the limits of a small change: "
        "plugin/skills/escape-line/SKILL.md",
    ),
}


def assert_matches_snapshot(name: str, prompt: str) -> None:
    """The snapshot shows in a PR's diff every prompt that a change to a template or a shared text
    changes. A stale snapshot takes the new text, and the test fails, so the next run passes once
    the snapshot is committed."""
    snapshot = SNAPSHOTS / name
    # A prompt names each sample file in the path form of this platform, and a snapshot holds the form
    # with forward slashes.
    prompt = prompt.replace(f"{SAMPLE_FOLDER}{os.sep}", f"{SAMPLE_FOLDER}/")
    if snapshot.is_file() and snapshot.read_text(encoding="utf-8") == prompt:
        return
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    # A snapshot ends each line with `\n` alone on every platform, as git holds it.
    snapshot.write_text(prompt, encoding="utf-8", newline="\n")
    pytest.fail(f"wrote the new snapshot {snapshot}; review its diff and commit it")


@pytest.mark.parametrize("name", TEMPLATES)
def test_each_filled_template_matches_its_snapshot(name: str) -> None:
    assert_matches_snapshot(name, filled_prompt(name, **fixed_values(PACKAGE_PROMPTS / name)))


@pytest.mark.parametrize("name", sorted(COMPOSED))
def test_each_composed_prompt_matches_its_snapshot(name: str) -> None:
    assert_matches_snapshot(name, COMPOSED[name]())


def test_each_snapshot_has_its_prompt() -> None:
    snapshots = sorted(path.relative_to(SNAPSHOTS).as_posix() for path in SNAPSHOTS.rglob("*.md"))
    assert snapshots == sorted([*TEMPLATES, *COMPOSED])
