import json
import re
from datetime import timedelta
from pathlib import Path

import pytest
from conftest import MakeRepository, git
from runner_error_lines import runner_errors

from yesmerge.cli import main
from yesmerge.cli.project_instructions import OLD_TEST_PATHS_LINE
from yesmerge.models import YesMergeError
from yesmerge.project import (
    ProjectConfig,
    approve_every_pr_in,
    format_duration,
    load_project_config,
    parse_duration,
    strict_project_config,
)

EVERY_SECTION = """
[project]
default_branch = "master"
worktrees_root = "~/dev/worktrees/widget"
plans_dir = "docs/plans"
specs_dir = "design/specs"
test_paths = ["tests/**"]

[setup]
steps = [
    { name = "sync", run = "uv sync", timeout = "30m" },
    { name = "database", run = "make db", timeout = "90s" },
]

[teardown]
steps = [{ name = "drop", run = "make drop", timeout = "2h" }]

[checks]
precommit = "uv run pre-commit run --all-files"
tests = "uv run pytest"
coverage = "uv run diff-cover coverage.xml --fail-under=90"
min_changed_line_coverage = 90

[deliver]
deploy = { run = "git pull --ff-only", timeout = "2m" }
verify = { run = "make healthcheck", timeout = "5m" }

[deliver.merge_result]
setup = ["database", "sync"]
environment = { SKIP = "lychee" }
timeout = "20m"

[guard]
protected_paths = ["yesmerge.toml"]

[guard.production]
environment = ["APP_ENV=production"]

[runner]
backlog_auto_start = true
job_command_markers = ["pytest"]

[review]
models_by_round = [["model-a", "model-b"], ["model-c"]]
coding_standards = "docs/coding.md"

[review.round1]
all = ["claude"]
code = ["claude", "gemini"]

[tiers]
auto_max_cognitive_delta = 15
auto_daily_cap = 4
forecast_overrun_multiple = 2.0

[complexity]
ruff = "uv run ruff"
complexipy = "uv run complexipy"
timeout = "2m"
review_fix_ratio = 0.25
"""


def write_config(checkout: Path, text: str) -> None:
    (checkout / "yesmerge.toml").write_text(text)


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    return make_repository(tmp_path / "widget", "git@github.com:acme/widget.git")


def test_every_section_is_read(checkout: Path) -> None:
    write_config(checkout, EVERY_SECTION)
    config = load_project_config(checkout)
    assert config.project.worktrees_root == Path.home() / "dev" / "worktrees" / "widget"
    assert [(step.name, step.timeout) for step in config.setup.steps] == [
        ("sync", timedelta(minutes=30)),
        ("database", timedelta(seconds=90)),
    ]
    assert config.checks is not None
    assert (config.checks.tests, config.checks.min_changed_line_coverage) == ("uv run pytest", 90)
    assert config.deliver.migrate is None
    assert config.deliver.time_limit() == timedelta(minutes=7)
    assert [step.name for step in config.merge_result_steps()] == ["database", "sync"]
    assert (config.deliver.merge_result.environment, config.deliver.merge_result.timeout) == (
        {"SKIP": "lychee"},
        timedelta(minutes=20),
    )
    assert config.project.specs_dir == Path("design/specs")
    assert config.review.models_by_round == [["model-a", "model-b"], ["model-c"]]
    assert config.review.coding_standards == Path("docs/coding.md")
    assert config.review.round1.all == ["claude"]
    assert config.review.round1.code == ["claude", "gemini"]
    assert (config.tiers.auto_max_cognitive_delta, config.tiers.auto_daily_cap) == (15, 4)
    assert config.tiers.forecast_overrun_multiple == 2.0
    assert config.complexity is not None
    assert (config.complexity.ruff, config.complexity.timeout) == ("uv run ruff", timedelta(minutes=2))
    assert config.test_paths == ["tests/**"]
    assert (config.complexity.review_fix_floor, config.complexity.review_fix_ratio, config.complexity.size_smell) == (
        8,
        0.25,
        45,
    )
    assert config.guard.production.environment == ["APP_ENV=production"]


def test_an_empty_file_takes_every_default(checkout: Path) -> None:
    write_config(checkout, "")
    assert load_project_config(checkout) == ProjectConfig()


@pytest.mark.parametrize(
    ("text", "patterns"),
    [
        ("", ["**/tests/**", "**/test_*.py", "**/conftest.py"]),
        ('[project]\ntest_paths = ["spec/**"]\n', ["spec/**"]),
        ('[complexity]\nruff = "r"\ncomplexipy = "c"\ntest_paths = ["old/**"]\n', ["old/**"]),
    ],
)
def test_the_test_paths_come_from_the_project_or_from_the_old_key(
    checkout: Path, text: str, patterns: list[str]
) -> None:
    write_config(checkout, text)
    assert load_project_config(checkout).test_paths == patterns


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        ("[projects]\n", "projects: Extra inputs are not permitted"),
        ('[project]\ncolour = "blue"\n', "project.colour: Extra inputs are not permitted"),
        ('[tiers]\nauto_daily_cap = "five"\n', "tiers.auto_daily_cap: Input should be a valid integer"),
        (
            '[setup]\nsteps = [{ name = "sync", run = "uv sync", timeout = 30 }]\n',
            "setup.steps.0.timeout: Value error, 30 is not a duration",
        ),
        (
            '[setup]\nsteps = [{ name = "a", run = "x", timeout = "1m" }, { name = "a", run = "y", timeout = "1m" }]\n',
            "setup.steps: Value error, step names repeat: a",
        ),
        ('[checks]\nprecommit = "p"\ntests = "t"\n', "checks.coverage: Field required"),
        (
            '[checks]\nprecommit = "p"\ntests = "t"\ncoverage = "c"\nmin_changed_line_coverage = 101\n',
            "checks.min_changed_line_coverage: Input should be less than or equal to 100",
        ),
        ('[[setup.steps]]\nname = "sync"\nrun = "  "\n', "setup.steps.0.run: String should have at least 1 character"),
        ("[review]\nmodels_by_round = [[]]\n", "review.models_by_round.0: List should have at least 1 item"),
        ("[review.round1]\nall = []\n", "review.round1.all: List should have at least 1 item"),
        ('[review.round1]\nall = ["mistral"]\n', "review.round1.all.0: Input should be 'codex', 'claude' or 'gemini'"),
        (
            '[review.round1]\nall = ["codex", "codex"]\n',
            "review.round1.all: Value error, a vendor repeats: codex, codex",
        ),
        ("[review.round1]\ncode = []\n", "review.round1.code: List should have at least 1 item"),
        (
            '[direction]\ninventors = ["gemini", "gemini"]\n',
            "direction.inventors: Value error, a vendor repeats: gemini, gemini",
        ),
        ('[complexity]\nruff = "ruff"\n', "complexity.complexipy: Field required"),
        (
            '[complexity]\nruff = "ruff"\ncomplexipy = "complexipy"\nreview_fix_ratio = 0\n',
            "complexity.review_fix_ratio: Input should be greater than 0",
        ),
        (
            '[project]\ntest_paths = ["t/**"]\n[complexity]\nruff = "r"\ncomplexipy = "c"\ntest_paths = ["t/**"]\n',
            "Value error, [project] test_paths and [complexity] test_paths are both set; keep only [project]",
        ),
        (
            '[deliver.merge_result]\nsetup = ["sync"]\n',
            "Value error, deliver.merge_result.setup names no [setup] step: sync",
        ),
        ('[guard.production]\nallowed_commands = ["make status"]\n', "guard.production.allowed_commands: Extra inputs"),
        ('[project]\nproposals_dir = "docs/proposals"\n', "project.proposals_dir: Extra inputs are not permitted"),
    ],
    ids=[
        "unknown-section",
        "unknown-key",
        "wrong-type",
        "bad-duration",
        "repeated-step",
        "missing-key",
        "coverage-above-100",
        "blank-command",
        "empty-round",
        "no-round-1-vendor",
        "unknown-round-1-vendor",
        "repeated-round-1-vendor",
        "no-round-1-code-vendor",
        "repeated-inventor-seat",
        "missing-measuring-command",
        "zero-ratio",
        "test-paths-in-two-places",
        "unknown-merge-result-step",
        "dropped-guard-key",
        "dropped-proposals-dir",
    ],
)
def test_a_refusal_names_the_file_and_the_key(checkout: Path, text: str, refusal: str) -> None:
    write_config(checkout, text)
    with pytest.raises(YesMergeError, match=re.escape(f"{checkout / 'yesmerge.toml'} is refused: {refusal}")):
        strict_project_config(checkout)


def test_the_run_time_read_leaves_out_each_unknown_key_with_a_warning(checkout: Path) -> None:
    """A merged PR may add a key to `yesmerge.toml` before its release installs, decision D20."""
    write_config(
        checkout,
        "[future]\nkey = 1\n[tiers]\nauto_daily_cap = 4\nnew_cap = 2\n"
        '[[setup.steps]]\nname = "sync"\nrun = "uv sync"\ntimeout = "1m"\nretries = 3\n',
    )
    config = load_project_config(checkout)
    assert (config.tiers.auto_daily_cap, [step.name for step in config.setup.steps]) == (4, ["sync"])
    path = checkout / "yesmerge.toml"
    assert runner_errors() == [
        (None, f"{path} sets {key}, which this release of YesMerge does not define and ignores", "WARNING")
        for key in ("setup.steps.0.retries", "tiers.new_cap", "future")
    ]


def test_the_run_time_read_refuses_a_wrong_value_beside_an_unknown_key(checkout: Path) -> None:
    write_config(checkout, '[tiers]\nauto_daily_cap = "five"\nnew_cap = 2\n')
    refusal = "tiers.auto_daily_cap: Input should be a valid integer"
    with pytest.raises(YesMergeError, match=re.escape(f"{checkout / 'yesmerge.toml'} is refused: {refusal}")):
        load_project_config(checkout)
    assert runner_errors() == []


def test_a_file_that_is_not_toml_is_refused(checkout: Path) -> None:
    write_config(checkout, "[project\n")
    with pytest.raises(YesMergeError, match="yesmerge.toml is not valid TOML"):
        load_project_config(checkout)


def test_a_missing_file_names_the_init_command(checkout: Path) -> None:
    with pytest.raises(YesMergeError, match=re.escape(f"{checkout} has no yesmerge.toml; `yesmerge init`")):
        load_project_config(checkout)


def test_a_linked_worktree_is_refused(tmp_path: Path, checkout: Path) -> None:
    worktree = tmp_path / "feature"
    git(checkout, "worktree", "add", "--quiet", "-b", "feature", str(worktree))
    write_config(worktree, "")
    with pytest.raises(YesMergeError, match=re.escape(f"{worktree} is not a primary checkout")):
        load_project_config(worktree)


@pytest.mark.parametrize(
    ("text", "duration"),
    [("90s", timedelta(seconds=90)), ("30m", timedelta(minutes=30)), ("2h", timedelta(hours=2))],
)
def test_a_duration_reads_and_prints_the_same(text: str, duration: timedelta) -> None:
    assert parse_duration(text) == duration
    assert format_duration(duration) == text


@pytest.mark.parametrize("value", ["0m", "30", "1d", "-5m", "1h30m", 30])
def test_a_duration_without_one_unit_or_zero_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="is not a duration such as 90s, 30m or 2h"):
        parse_duration(value)


HEALTH = """
[health]

"""
#: One source of each kind with every key the kind requires, and the keys a validation reads beside them.
HEALTH_SOURCES = {
    "jsonl": 'glob = "logs/*.jsonl"\ntime = "json:at"\nlevel = "json:level"\nmessage = "json:error"\n',
    "text": 'path = "runner.err.log"\n',
    "loki": 'url = "http://localhost:3100"\nselector = "{env=\\"prod\\"}"\ntime = "entry"\nlevel = "label:level"\n'
    'message = "json:msg"\n',
    "command": 'run = "make error-lines"\n',
}


def health_text(kind: str, keys: str) -> str:
    return f'{HEALTH}[[health.sources]]\nname = "app"\nkind = "{kind}"\n{keys}'


@pytest.mark.parametrize("kind", sorted(HEALTH_SOURCES))
def test_a_health_source_of_each_kind_reads_with_its_required_keys_and_its_labels(checkout: Path, kind: str) -> None:
    write_config(checkout, health_text(kind, f'{HEALTH_SOURCES[kind]}labels = ["human-action"]\n'))
    health = load_project_config(checkout).health
    assert health is not None
    source = health.sources[0]
    assert (source.kind, source.labels, health.error_levels, health.urgent_levels, health.warning_levels) == (
        kind,
        ("human-action",),
        ["ERROR", "CRITICAL"],
        ["CRITICAL"],
        ["WARNING"],
    )


@pytest.mark.parametrize(
    ("kind", "keys", "refusal"),
    [
        ("jsonl", 'glob = "logs/*.jsonl"\ntime = "json:at"\nlevel = "json:level"\n', "a jsonl source requires message"),
        ("text", f'{HEALTH_SOURCES["text"]}where = ["a=b"]\n', "a text source takes no where"),
        (
            "loki",
            HEALTH_SOURCES["loki"].replace('"entry"', '"label:ts"').replace("label:level", "entry"),
            "level: entry",
        ),
        ("command", f'{HEALTH_SOURCES["command"]}time = "json:at"\n', "a command source takes no time"),
    ],
    ids=["jsonl-missing-message", "text-with-where", "loki-entry-as-level", "command-with-time"],
)
def test_a_health_source_is_refused_a_key_its_kind_does_not_take_or_needs(  # noqa: PLR0913
    checkout: Path, kind: str, keys: str, refusal: str
) -> None:
    write_config(checkout, health_text(kind, keys))
    with pytest.raises(YesMergeError, match=re.escape(f"health.sources.0: Value error, {refusal}")):
        load_project_config(checkout)


@pytest.mark.parametrize(
    ("keys", "refusal"),
    [
        (f'{HEALTH_SOURCES["jsonl"]}service = "label:app"\n', "label:<key> reads a Loki stream label"),
        (f'{HEALTH_SOURCES["jsonl"]}where = ["level"]\n', "health.sources.0.where.0: Value error, 'level' is not a"),
        (f'{HEALTH_SOURCES["jsonl"]}message_pattern = "(a)(b)"\n', "must hold exactly one group"),
        (HEALTH_SOURCES["jsonl"].replace("json:at", "at"), "health.sources.0.time: Value error, 'at' is not a field"),
    ],
    ids=["label-outside-loki", "condition-without-operator", "two-groups", "bare-key"],
)
def test_a_jsonl_source_is_refused_a_wrong_reference_condition_or_pattern(
    checkout: Path, keys: str, refusal: str
) -> None:
    write_config(checkout, health_text("jsonl", keys))
    with pytest.raises(YesMergeError, match=re.escape(refusal)):
        load_project_config(checkout)


def test_the_health_section_refuses_repeated_names_and_levels_that_do_not_fit_together(checkout: Path) -> None:
    source = f'[[health.sources]]\nname = "app"\nkind = "text"\n{HEALTH_SOURCES["text"]}'
    write_config(checkout, f"{HEALTH}{source}{source}")
    with pytest.raises(YesMergeError, match=re.escape("health.sources: Value error, source names repeat: app")):
        load_project_config(checkout)
    write_config(checkout, f'{HEALTH}urgent_levels = ["FATAL"]\n{source}')
    with pytest.raises(YesMergeError, match="urgent_levels names levels that error_levels leaves out: FATAL"):
        load_project_config(checkout)
    write_config(checkout, f'{HEALTH}warning_levels = ["WARNING", "error"]\n{source}')
    with pytest.raises(YesMergeError, match="error_levels and warning_levels both name: ERROR"):
        load_project_config(checkout)


@pytest.mark.parametrize(
    "key", ['notes = "docs/notes.md"', 'environment_file = "~/x.env"', 'mcp_config = ".mcp.json"', "daily_cap = 3"]
)
def test_the_health_section_refuses_the_keys_of_the_investigator(checkout: Path, key: str) -> None:
    write_config(checkout, f"{HEALTH}{key}\n" + health_text("text", HEALTH_SOURCES["text"]).removeprefix(HEALTH))
    with pytest.raises(YesMergeError, match=f"health.{key.split()[0]}: Extra inputs are not permitted"):
        strict_project_config(checkout)


def test_the_health_levels_read_in_capitals(checkout: Path) -> None:
    write_config(
        checkout,
        f'{HEALTH}error_levels = ["error", "Fatal"]\nurgent_levels = ["fatal"]\n'
        + health_text("text", HEALTH_SOURCES["text"]).removeprefix(HEALTH),
    )
    health = load_project_config(checkout).health
    assert health is not None
    assert (health.error_levels, health.urgent_levels) == (["ERROR", "FATAL"], ["FATAL"])


def test_doctor_refuses_an_unknown_key(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(checkout, "[tiers]\nnew_cap = 2\n")
    assert main(["doctor", "--project", str(checkout)]) != 0
    assert "tiers.new_cap: Extra inputs are not permitted" in capsys.readouterr().err
    assert runner_errors() == []


def test_doctor_prints_the_health_section_with_its_defaults(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(checkout, health_text("text", HEALTH_SOURCES["text"]))
    assert main(["doctor", "--project", str(checkout)]) == 0
    health = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("[health] "))
    printed = json.loads(health.removeprefix("[health] "))
    assert (printed["warning_levels"], printed["sources"][0]["path"], printed["sources"][0]["where"]) == (
        ["WARNING"],
        "runner.err.log",
        [],
    )


COMPLEXITY_TEXT = '[complexity]\nruff = "uv run ruff"\ncomplexipy = "uv run complexipy"\n'


@pytest.mark.parametrize(
    ("text", "source_file", "warnings"),
    [
        ("", "main.go", ["warning: the checkout holds no Python file, and ruff and complexipy measure only Python."]),
        (
            COMPLEXITY_TEXT,
            "main.go",
            ["warning: the checkout holds no Python file, and ruff and complexipy measure only Python."],
        ),
        ("", "app.py", []),
        (COMPLEXITY_TEXT, "app.py", []),
    ],
    ids=["go-without-complexity", "go-with-complexity", "python-without-complexity", "measured"],
)
def test_doctor_warns_while_the_checkout_holds_no_python_file(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path, capsys: pytest.CaptureFixture[str], text: str, source_file: str, warnings: list[str]
) -> None:
    write_config(checkout, text)
    (checkout / source_file).write_text("x\n")
    assert main(["doctor", "--project", str(checkout)]) == 0
    printed = [line for line in capsys.readouterr().out.splitlines() if "ruff and complexipy" in line]
    assert [line[: len(warning)] for line, warning in zip(printed, warnings, strict=False)] == warnings
    assert len(printed) == len(warnings)


@pytest.mark.parametrize(
    ("text", "warned", "printed_project"),
    [
        ('[project]\ntest_paths = ["spec/**"]\n', False, ["spec/**"]),
        (COMPLEXITY_TEXT + 'test_paths = ["spec/**"]\n', True, ["**/tests/**", "**/test_*.py", "**/conftest.py"]),
    ],
    ids=["new-key", "old-key"],
)
def test_doctor_warns_while_the_file_sets_the_old_test_paths(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path, capsys: pytest.CaptureFixture[str], text: str, warned: bool, printed_project: list[str]
) -> None:
    write_config(checkout, text)
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert (OLD_TEST_PATHS_LINE in lines) is warned
    project = next(line for line in lines if line.startswith("[project] "))
    assert json.loads(project.removeprefix("[project] "))["test_paths"] == printed_project
    assert all("test_paths" not in line for line in lines if line.startswith("[complexity] "))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('[project]\ndefault_branch = "main"\n', False),
        ("[tiers]\napprove_every_pr = true\n", True),
        ("[tiers]\nremoved_key = 1\napprove_every_pr = true\n[gone]\nkey = 2\n", True),
    ],
    ids=["left-out", "on", "with-keys-of-another-release"],
)
def test_approve_every_pr_in_reads_the_one_key_from_a_text_of_the_file(text: str, expected: bool) -> None:
    assert approve_every_pr_in(text, "yesmerge.toml at abc") is expected


@pytest.mark.parametrize("text", ["[tiers\n", '[tiers]\napprove_every_pr = "maybe"\n'], ids=["not-toml", "not-boolean"])
def test_approve_every_pr_in_refuses_a_text_without_a_readable_value(text: str) -> None:
    with pytest.raises(YesMergeError, match="^yesmerge.toml at abc holds no readable"):
        approve_every_pr_in(text, "yesmerge.toml at abc")
