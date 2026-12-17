"""The failed launches of one reviewer run: how a launch ended, the second launch, the substitute of
round 2, and the step left for the implementer."""

from datetime import UTC, datetime

import pytest
from platform_marks import SIGKILL_EXIT_STATUS, only_on_posix

from yesmerge.domain.failed_launch import (
    FailedEnd,
    FailedRun,
    failed_end,
    launches_again,
    run_status,
    step_left,
    substitute_vendor,
)
from yesmerge.domain.model_roles import MODEL_OF_ROLE
from yesmerge.domain.review_launch import ArmRun
from yesmerge.models.reviews import Vendor

#: The end of the log of a Codex run that stopped at the usage limit, as Codex 0.169 writes it.
CODEX_USAGE_LIMIT_LOG = (
    "user\nReview PR #248.\n"
    "ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at 11:26 PM.\n"
    "ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at 11:26 PM.\n\n"
)
#: The token count that Codex writes after a run that used tokens, before the answer of a finished run.
CODEX_TOKEN_COUNT = "tokens used\n107,903\n"


@pytest.mark.parametrize(
    ("end", "status"),
    [
        ("timeout", "timeout"),
        ("quota", "quota"),
        ("start", "error"),
        ("no-output", "error"),
        ("memory", "error"),
        ("denied", "error"),
        ("changed-checkout", "error"),
        ("error", "error"),
    ],
)
def test_a_failed_end_records_its_status(end: FailedEnd, status: str) -> None:
    assert run_status(end) == status


def failed_run(  # noqa: PLR0913 -- the fields of `FailedRun` with defaults, so that each case names only its own
    review_number: int = 1, vendor: Vendor = "claude", *, reuse: bool = False, substitute: bool = False
) -> FailedRun:
    return FailedRun(pr=248, review_number=review_number, vendor=vendor, reuse=reuse, substitute=substitute)


def arm_run(  # noqa: PLR0913 -- the fields of `ArmRun` that the cases vary, so that each case names only its own
    vendor: Vendor, exit_status: int, *, timed_out: bool, no_first_output: bool = False
) -> ArmRun:
    """The launch file of a run of `vendor` that ended with `exit_status`."""
    now = datetime(2026, 11, 13, tzinfo=UTC)
    return ArmRun(
        vendor=vendor,
        model="claude-opus-5-5",
        effort=None,
        head_sha="a" * 40,
        review_started_at=now,
        finished_at=now,
        duration_s=0,
        exit_status=exit_status,
        reviewer_session_id=None,
        comment_urls=[],
        timed_out=timed_out,
        no_first_output=no_first_output,
        head_moved=False,
    )


DENIED_LOG = "Permission to use Bash has been denied."


@pytest.mark.parametrize(
    ("run", "log", "expected"),
    [
        (arm_run("claude", SIGKILL_EXIT_STATUS, timed_out=True), "", "timeout"),
        (arm_run("codex", SIGKILL_EXIT_STATUS, timed_out=False, no_first_output=True), "", "no-output"),
        # Windows has no killer under memory pressure, so a kill there never reads as the class `memory`.
        pytest.param(arm_run("codex", SIGKILL_EXIT_STATUS, timed_out=False), "", "memory", marks=only_on_posix),
        (arm_run("claude", 1, timed_out=False), DENIED_LOG, "denied"),
        (arm_run("claude", 0, timed_out=False), DENIED_LOG, "denied"),
        (arm_run("codex", 1, timed_out=False), DENIED_LOG, "error"),
        (arm_run("claude", 1, timed_out=False), "Error: 401", "error"),
        (arm_run("codex", 1, timed_out=False), CODEX_USAGE_LIMIT_LOG, "quota"),
        (arm_run("codex", 1, timed_out=False), CODEX_USAGE_LIMIT_LOG + CODEX_TOKEN_COUNT, "quota"),
        (arm_run("codex", 1, timed_out=False), CODEX_USAGE_LIMIT_LOG + CODEX_TOKEN_COUNT + "[]\n", "error"),
        (arm_run("codex", 1, timed_out=False), CODEX_USAGE_LIMIT_LOG + "tokens used\nno count\n", "error"),
        (arm_run("codex", 1, timed_out=False), CODEX_USAGE_LIMIT_LOG + "exec: other failure\n", "error"),
        (arm_run("claude", 1, timed_out=False), CODEX_USAGE_LIMIT_LOG, "error"),
    ],
    ids=[
        "timeout",
        "no-output",
        "memory",
        "denied",
        "denied-without-a-findings-file",
        "denied-text-in-a-codex-log",
        "error",
        "codex-usage-limit",
        "codex-usage-limit-before-the-token-count",
        "usage-limit-text-before-the-answer-after-the-token-count",
        "tokens-used-text-before-a-line-that-is-no-count",
        "usage-limit-text-before-the-last-line",
        "codex-usage-limit-text-in-a-claude-log",
    ],
)
def test_a_failed_launch_ends_by_its_time_limit_its_signal_or_its_log(
    run: ArmRun, log: str, expected: FailedEnd
) -> None:
    assert failed_end(run, log) == expected


@pytest.mark.parametrize(
    ("run", "ends", "expected"),
    [
        (failed_run(), ["error"], True),
        (failed_run(), ["timeout"], True),
        (failed_run(), ["denied"], False),
        (failed_run(), ["timeout", "error"], False),
        (failed_run(vendor="codex"), ["timeout"], True),
        (failed_run(3, "codex"), ["no-output"], False),
        (failed_run(vendor="codex"), ["error"], False),
        (failed_run(2, "codex"), ["error"], False),
        (failed_run(3), ["error"], True),
        (failed_run(3, "gemini"), ["changed-checkout"], False),
        (failed_run(reuse=True), ["error"], True),
        (failed_run(vendor="codex"), ["memory", "memory"], True),
        (failed_run(), ["memory", "error", "memory", "memory"], False),
        (failed_run(), ["memory", "error"], True),
        (failed_run(), ["start"], False),
        (failed_run(3), ["start"], False),
        (failed_run(), ["memory", "start"], False),
        (failed_run(3, "codex"), ["quota"], False),
        (failed_run(vendor="gemini"), ["quota"], True),
        (failed_run(vendor="gemini"), ["timeout", "quota"], True),
        (failed_run(vendor="gemini"), ["quota", "quota"], False),
    ],
    ids=[
        "round-1-claude-error",
        "round-1-claude-timeout",
        "denied",
        "second-failure",
        "round-1-codex-timeout",
        "no-output",
        "round-1-codex-error",
        "round-2-error",
        "round-3-error",
        "round-3-changed-checkout",
        "reuse-error",
        "second-memory-end",
        "third-memory-end",
        "error-after-a-memory-end",
        "round-1-claude-start",
        "round-3-start",
        "start-after-a-memory-end",
        "round-3-quota",
        "argon-quota",
        "argon-quota-after-a-timeout",
        "second-argon-quota",
    ],
)
def test_a_failed_run_starts_again_once_or_until_its_third_memory_end(
    run: FailedRun, ends: list[FailedEnd], expected: bool
) -> None:
    model = MODEL_OF_ROLE["gemini-strong"] if run.vendor == "gemini" else "claude-opus-5-5"
    assert launches_again(run, ends, model) is expected


def test_a_run_of_a_model_without_a_fallback_gets_no_second_launch_after_the_usage_limit() -> None:
    assert launches_again(failed_run(vendor="gemini"), ["quota"], MODEL_OF_ROLE["gemini-fast"]) is False


@pytest.mark.parametrize(
    ("run", "ends", "expected"),
    [
        (failed_run(2, "codex"), ["error"], "claude"),
        (failed_run(2, "claude"), ["timeout", "timeout"], "codex"),
        (failed_run(2, "claude", substitute=True), ["error"], None),
        (failed_run(2, "codex"), ["memory"] * 3, None),
        (failed_run(1, "codex"), ["error"], None),
        (failed_run(3, "codex"), ["error"], None),
    ],
    ids=["round-2", "round-2-timeouts", "substitute", "memory", "round-1", "round-3"],
)
def test_only_a_failed_run_of_round_2_gets_a_substitute(
    run: FailedRun, ends: list[FailedEnd], expected: Vendor | None
) -> None:
    assert substitute_vendor(run, ends) == expected


@pytest.mark.parametrize(
    ("run", "ends", "step"),
    [
        (failed_run(), ["memory"] * 3, "Run `yesmerge challenge pr 248 --signal failed-fixes"),
        (
            failed_run(),
            ["denied"],
            "Take the steps of *A denied call* of the file below. Write the decision brief, with",
        ),
        (failed_run(), ["error", "error"], "Write the decision brief, with the lines of the log"),
        (failed_run(vendor="codex"), ["error"], "Go on with the other reviewer runs of round 1."),
        (failed_run(2), ["error"], "Record the failed run, and the run that the launch starts in its place."),
        (failed_run(2, substitute=True), ["error"], "Record the failed runs of both vendors."),
        (failed_run(3), ["error", "error"], "Write the decision brief, with the finding of round 2"),
        (failed_run(3), ["denied"], "Take the steps of *A denied call* of the file below."),
        (failed_run(reuse=True), ["timeout", "error"], "Say on the PR that the reuse reviewer failed"),
    ],
    ids=[
        "memory",
        "denied",
        "round-1-claude",
        "round-1-codex",
        "round-2",
        "round-2-substitute",
        "round-3",
        "round-3-denied",
        "reuse",
    ],
)
def test_the_last_failed_launch_leaves_the_step_of_its_round(run: FailedRun, ends: list[FailedEnd], step: str) -> None:
    assert step_left(run, ends).startswith(step)


@pytest.mark.parametrize(
    ("ends", "start"),
    [(["error"], "Record the failed run."), (["denied"], "Take the steps of *A denied call*")],
    ids=["error", "denied"],
)
def test_a_failed_run_of_round_2_without_a_substitute_leaves_the_record_of_the_failed_run(
    ends: list[FailedEnd], start: str
) -> None:
    """A denied run keeps the steps of the denied call before the record."""
    step = step_left(failed_run(2), ends, substitute_starts=False)
    assert step.startswith(start)
    assert step.endswith("Record the failed run.")


def test_a_denied_run_of_round_3_leaves_only_the_steps_of_the_denied_call() -> None:
    assert step_left(failed_run(3), ["denied"]) == "Take the steps of *A denied call* of the file below."
