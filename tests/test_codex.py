"""`origins.codex`: the command line of a `codex exec` run, the session id and the tokens that its
log names, the usage parse over rollout lines recorded on this machine, the read of a session's
rollout, and the contract tests against this machine's rollouts and its `codex exec`."""

import re
import time
from datetime import timedelta
from pathlib import Path

import pytest

from yesmerge.models import YesMergeError
from yesmerge.models.usage import TokenCounts
from yesmerge.origins import codex, command
from yesmerge.origins.jsonl import read_records

SESSION = "01a0d3b6-6efd-73f2-9d16-add816d2166d"
#: The id that the log of a `codex exec` run names.
CODEX_SESSION = "9a3c5e1f-0b2d-4c6e-8f1a-3b5d7f9a1c2e"

#: Lines of the rollout of session 01a0d3b6, recorded on this machine on 2026-09-24 with Codex
#: 0.146.0 and trimmed. The second turn context names another model, as one rollout of
#: 2026-08-22 does, and a token count of Codex 0.144 leaves the cache writes out.
META = '{"timestamp":"2026-09-24T13:59:03.745Z","type":"session_meta","payload":{"id":"01a0d3b6-6efd-73f2-9d16-add816d2166d","cwd":"/Users/alex/dev/acme/shop-app-worktrees/dev-infra-repo","originator":"codex_exec","cli_version":"0.146.0","source":"exec","model_provider":"openai"}}'
SOL_TURN = '{"timestamp":"2026-09-24T13:59:03.748Z","type":"turn_context","payload":{"turn_id":"01a0d3b6-7006","cwd":"/Users/alex/dev/acme/shop-app-worktrees/dev-infra-repo","model":"gpt-5.6-sol","effort":"high"}}'
LIMITS_ONLY = '{"timestamp":"2026-09-24T13:59:05.201Z","type":"event_msg","payload":{"type":"token_count","info":null,"rate_limits":{"limit_id":"codex","primary":{"used_percent":0.0,"window_minutes":300},"plan_type":"plus"}}}'
FIRST_COUNT = '{"timestamp":"2026-09-24T13:59:24.767Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":15855,"cached_input_tokens":11264,"cache_write_input_tokens":0,"output_tokens":363,"reasoning_output_tokens":94,"total_tokens":16218},"last_token_usage":{"input_tokens":15855,"cached_input_tokens":11264,"cache_write_input_tokens":0,"output_tokens":363,"reasoning_output_tokens":94,"total_tokens":16218},"model_context_window":258400},"rate_limits":{"limit_id":"codex","plan_type":"plus"}}}'
MESSAGE = '{"timestamp":"2026-09-24T13:59:30.001Z","type":"response_item","payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Reviewing the diff."}]}}'
LUNA_TURN = SOL_TURN.replace("gpt-5.6-sol", "gpt-5.6-luna")
SECOND_COUNT = '{"timestamp":"2026-09-24T13:59:38.866Z","type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":41727,"cached_input_tokens":26880,"output_tokens":1032,"reasoning_output_tokens":375,"total_tokens":42759},"last_token_usage":{"input_tokens":25872,"cached_input_tokens":15616,"output_tokens":669,"reasoning_output_tokens":281,"total_tokens":26541},"model_context_window":258400},"rate_limits":{"limit_id":"codex","plan_type":"plus"}}}'

FIRST_TOTAL = TokenCounts(input=15855 - 11264, output=363, cache_read=11264)
SECOND_TURN = TokenCounts(input=(41727 - 26880) - (15855 - 11264), output=1032 - 363, cache_read=26880 - 11264)


def lines(*recorded: str) -> list[codex.RolloutLine]:
    return [codex.RolloutLine.model_validate_json(line) for line in recorded]


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        ((META, SOL_TURN, LIMITS_ONLY, FIRST_COUNT, MESSAGE), {"gpt-5.6-sol": FIRST_TOTAL}),
        ((META, SOL_TURN, FIRST_COUNT, LIMITS_ONLY, FIRST_COUNT), {"gpt-5.6-sol": FIRST_TOTAL}),
        ((META, SOL_TURN, FIRST_COUNT, SECOND_COUNT), {"gpt-5.6-sol": FIRST_TOTAL + SECOND_TURN}),
        (
            (META, SOL_TURN, FIRST_COUNT, LUNA_TURN, SECOND_COUNT),
            {"gpt-5.6-sol": FIRST_TOTAL, "gpt-5.6-luna": SECOND_TURN},
        ),
        ((META, SOL_TURN, LIMITS_ONLY), {}),
        ((META,), {}),
    ],
    ids=["one-count", "a-repeated-total", "two-counts", "two-models", "limits-only", "no-turn"],
)
def test_each_rise_of_the_total_counts_for_the_model_of_its_turn(
    recorded: tuple[str, ...], expected: dict[str, TokenCounts]
) -> None:
    assert codex.parse_usage(lines(*recorded)) == expected


@pytest.mark.parametrize(
    ("recorded", "error"),
    [
        ((META, FIRST_COUNT), "counts tokens before any turn names its model"),
        ((META, SOL_TURN, SECOND_COUNT, FIRST_COUNT), "a Codex token total fell from"),
    ],
    ids=["a-count-before-any-turn", "a-falling-total"],
)
def test_a_rollout_that_breaks_the_running_total_raises(recorded: tuple[str, ...], error: str) -> None:
    with pytest.raises(YesMergeError, match=error):
        codex.parse_usage(lines(*recorded))


def write_rollout(root: Path, session_id: str, *recorded: str) -> None:
    folder = root / "2026" / "09" / "24"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"rollout-2026-09-24T16-59-03-{session_id}.jsonl").write_text("".join(f"{line}\n" for line in recorded))


def test_the_usage_of_a_session_is_read_from_its_rollout(tmp_path: Path) -> None:
    write_rollout(tmp_path, SESSION, META, SOL_TURN, FIRST_COUNT)
    write_rollout(tmp_path, "01a0d3b6-0000-0000-0000-000000000000", META, SOL_TURN, SECOND_COUNT)
    assert codex.usage_by_model(SESSION, tmp_path) == {"gpt-5.6-sol": FIRST_TOTAL}


def test_a_session_without_a_rollout_raises_an_error_that_names_it(tmp_path: Path) -> None:
    with pytest.raises(
        YesMergeError, match=re.escape(f"0 Codex rollouts under {tmp_path} carry the session id {SESSION}")
    ):
        codex.usage_by_model(SESSION, tmp_path)


@pytest.mark.contract
def test_every_rollout_of_the_last_week_reads() -> None:
    since = time.time() - timedelta(days=7).total_seconds()
    rollouts = [path for path in codex.all_rollouts() if path.stat().st_mtime >= since]
    assert rollouts
    for rollout in rollouts:
        codex.parse_usage(read_records(rollout, codex.RolloutLine.model_validate_json))


#: A model id that names no model, so that the API refuses the run's first request and the run
#: spends no quota.
NO_MODEL = "yesmerge-contract-no-model"
#: What `codex exec` 0.177.4 prints, before any model call, for a `-c` key that it no longer takes.
UNKNOWN_KEY_REFUSAL = "unknown configuration field"


@pytest.mark.contract
def test_codex_exec_takes_the_config_keys_of_a_codex_run() -> None:
    run = codex.ExecRun(model=NO_MODEL, effort="high", last_message=None)
    repository = Path(__file__).resolve().parents[1]
    # The run ends right after its start, because the API refuses the model.
    ended = command.run_to_its_end(codex.exec_command(run, "Reply with OK"), codex.FIRST_OUTPUT_SECONDS, repository)
    output = ended.stdout + ended.stderr
    assert UNKNOWN_KEY_REFUSAL not in output, output
    # The header that Codex prints after it read its configuration, and before its first request.
    assert f"reasoning effort: {run.effort}" in output, output


@pytest.mark.parametrize(
    ("log", "session_id"),
    [
        (f"OpenAI Codex v0.50\nworkdir: /w\nsession id: {CODEX_SESSION}\nuser\n", CODEX_SESSION),
        ("error: the usage limit was reached\n", None),
    ],
    ids=["named", "failed-first"],
)
def test_the_session_id_of_a_codex_run_comes_from_its_log(log: str, session_id: str | None) -> None:
    assert codex.session_id_of_log(log) == session_id


#: The file of the last message of a Codex run.
LAST_MESSAGE = Path("/tmp/findings.json")


@pytest.mark.parametrize(
    ("effort", "effort_options", "last_message", "output"),
    [
        (None, [], None, []),
        ("high", ["-c", "model_reasoning_effort=high"], None, []),
        ("high", ["-c", "model_reasoning_effort=high"], LAST_MESSAGE, ["-o", str(LAST_MESSAGE)]),
    ],
    ids=["default-effort", "pinned-effort", "last-message-file"],
)
def test_a_codex_run_runs_codex_exec_on_its_model_and_effort_in_the_read_only_sandbox(  # noqa: PLR0913
    effort: str | None, effort_options: list[str], last_message: Path | None, output: list[str]
) -> None:
    run = codex.ExecRun(model="gpt-5.6-terra", effort=effort, last_message=last_message)
    assert codex.exec_command(run, "review it") == [
        "codex",
        "exec",
        "-m",
        "gpt-5.6-terra",
        *effort_options,
        "-s",
        "read-only",
        "-c",
        'web_search="live"',
        *output,
        "review it",
    ]


#: The end of the log of a Codex run that stopped at the usage limit, as Codex 0.169 writes it.
USAGE_LIMIT_LOG = (
    "user\nReview PR #248.\n"
    "ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at 11:26 PM.\n"
    "ERROR: You’ve hit your usage limit. Upgrade to Pro or try again at 11:26 PM.\n\n"
)
#: The token count that Codex writes after a run that used tokens, before the answer of a finished run.
TOKEN_COUNT = "tokens used\n107,903\n"


@pytest.mark.parametrize(
    ("log", "expected"),
    [
        (USAGE_LIMIT_LOG, True),
        (USAGE_LIMIT_LOG + TOKEN_COUNT, True),
        (USAGE_LIMIT_LOG + TOKEN_COUNT + "[]\n", False),
        (USAGE_LIMIT_LOG + "tokens used\nno count\n", False),
        (USAGE_LIMIT_LOG + "exec: other failure\n", False),
        ("", False),
    ],
    ids=[
        "usage-limit",
        "usage-limit-before-the-token-count",
        "usage-limit-text-before-the-answer-after-the-token-count",
        "tokens-used-text-before-a-line-that-is-no-count",
        "usage-limit-text-before-the-last-line",
        "empty",
    ],
)
def test_a_run_stopped_at_the_usage_limit_when_its_last_line_before_the_token_count_says_so(
    log: str, expected: bool
) -> None:
    assert codex.at_usage_limit(log) is expected
