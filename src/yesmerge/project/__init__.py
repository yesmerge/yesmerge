"""The project config file `yesmerge.toml`, the plan reader and the runner of configured project
commands.

Phases 1 and 2 use `[project]` and `[setup]`. The complexity commands use `[complexity]`,
`[project] test_paths` and `[tiers]`, and the guard's rules read `[guard]`. The notices use `[attention]`, and the Stop hook
uses `[runner]`. The gate reads `[project]`, `[checks]`,
`[deliver]`, `[guard]` and `[tiers]`, `yesmerge deliver` runs `[deliver]`, the cleanup after the
close of a merged delivery or of an abandoned work item runs `[teardown]`, and `yesmerge runner launch` reads `[project]`,
`[setup]` and `[runner]`. The direction check reads `[direction]`, the health step of the pass reads `[health]`, and the vendor step of the pass reads `[vendors]`. `yesmerge review launch` reads `[review]`. The other sections are parsed and validated only, so a project can write
the whole file today."""

import posixpath
import re
import tomllib
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    PlainSerializer,
    StringConstraints,
    ValidationError,
    model_validator,
)

from yesmerge.config.files import load_toml_model, load_toml_model_without_unknown_keys
from yesmerge.models import DEFAULT_DAILY_CAP, ProjectSettings, YesMergeError
from yesmerge.models.complexity import AlarmNumbers
from yesmerge.models.guard import GuardSection
from yesmerge.models.health import HealthSource
from yesmerge.models.human_list import HumanTiers
from yesmerge.models.notices import NTFY_TOPIC_VARIABLE
from yesmerge.models.reviews import Vendor
from yesmerge.models.toml_file import ConfigTable, ExpandedPath, Text
from yesmerge.names import TOOL_NAME
from yesmerge.origins import git
from yesmerge.store.runner_errors import log_runner_error

#: The name of the config file that `yesmerge init` writes.
PROJECT_CONFIG_FILE = f"{TOOL_NAME}.toml"
_DURATION = re.compile(r"(?P<count>\d+)(?P<unit>[smh])")
_UNIT_SECONDS = {"h": 3600, "m": 60, "s": 1}


def parse_duration(value: object) -> timedelta:
    """A duration written as a whole number and one unit: `90s`, `30m` or `2h`. A positive
    `timedelta`, from code that builds a step, passes as it is."""
    if isinstance(value, timedelta) and value > timedelta(0):
        return value
    match = _DURATION.fullmatch(value) if isinstance(value, str) else None
    if match is None or int(match["count"]) == 0:
        raise ValueError(f"{value!r} is not a duration such as 90s, 30m or 2h")
    return timedelta(seconds=int(match["count"]) * _UNIT_SECONDS[match["unit"]])


def format_duration(duration: timedelta) -> str:
    """The duration in the largest unit that divides it, as `parse_duration` reads it."""
    seconds = int(duration.total_seconds())
    unit = next(unit for unit, size in _UNIT_SECONDS.items() if seconds % size == 0)
    return f"{seconds // _UNIT_SECONDS[unit]}{unit}"


Duration = Annotated[timedelta, BeforeValidator(parse_duration), PlainSerializer(format_duration)]


class Step(ConfigTable):
    """One command of `[setup]` or `[teardown]`, run in a worktree."""

    name: Text
    run: Text
    timeout: Duration


def _unique_names(steps: list[Step]) -> list[Step]:
    names = [step.name for step in steps]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"step names repeat: {', '.join(repeated)}")
    return steps


class ProjectSection(ConfigTable):
    """None leaves the value to the tool's default, which the command that needs it derives from
    the repository."""

    default_branch: Text | None = None
    worktrees_root: ExpandedPath | None = None
    #: Relative to the repository's top folder. `yesmerge deliver` reads the plan documents in this
    #: folder and files their tasks as sub-issues, and the History and Usage tabs name the plan of an
    #: old plan branch from it.
    plans_dir: Path | None = None
    #: The folder of the design specs, relative to the repository's top folder, which the skills of
    #: stage B read.
    specs_dir: Path = Path("docs/specs")
    #: Glob patterns of the test files, relative to the repository's top folder. The default
    #: matches the test files of Python, Go, JavaScript, TypeScript, Ruby, Rust, Java and Kotlin.
    #: It leaves out the Python name `*_test.py`, because a source file can have it too, such as
    #: `src/yesmerge/domain/rule_test.py` of YesMerge.
    test_paths: list[Text] = [
        "**/tests/**",
        "**/test/**",
        "**/spec/**",
        "**/__tests__/**",
        "**/test_*.py",
        "**/conftest.py",
        "**/*_test.go",
        "**/*_spec.rb",
        "**/*.test.*",
        "**/*.spec.*",
    ]

    def worktrees_folder(self, primary_checkout: Path) -> Path:
        """The folder of the project's worktrees. Without a configured root, the worktrees sit beside
        the primary checkout, in a folder named after it."""
        return self.worktrees_root or primary_checkout.parent / f"{primary_checkout.name}-worktrees"


def default_branch_of(section: ProjectSection, checkout: Path, timeout: float) -> str:
    """The default branch that `[project]` names, or else the one that git names for `origin`."""
    return section.default_branch or git.default_branch(checkout, timeout)


class StepsSection(ConfigTable):
    """The steps run in order. A retry runs every step again, so every step must survive a rerun."""

    steps: Annotated[list[Step], AfterValidator(_unique_names)] = []


#: The `[checks] min_changed_line_coverage` of a project that leaves the key out, in percent.
DEFAULT_MIN_CHANGED_LINE_COVERAGE = 80.0
#: The value of `[checks] precommit` or `[checks] coverage` that says the project has no such command.
NO_COMMAND = "none"


class ChecksSection(ConfigTable):
    """The whole-suite commands whose results the gate demands for every PR."""

    #: The command that runs the hooks over every file, or `NO_COMMAND`.
    precommit: Text
    tests: Text
    #: The command that prints the changed-line coverage, or `NO_COMMAND`. With `NO_COMMAND`, the
    #: gate demands no changed-line coverage, and `min_changed_line_coverage` has no effect.
    coverage: Text
    #: The lowest changed-line coverage, in percent, that the gate accepts from a `tests` record. A
    #: project that leaves the key out gets `DEFAULT_MIN_CHANGED_LINE_COVERAGE`, and a project that
    #: sets 0 accepts any coverage. Nothing compares this key with the threshold inside the
    #: `coverage` command, so a change to one of the two numbers needs the same change to the other.
    min_changed_line_coverage: Annotated[float, Field(ge=0, le=100)] = DEFAULT_MIN_CHANGED_LINE_COVERAGE
    #: The path prefixes, relative to the repository's top folder, of the documents that a test reads,
    #: such as `docs/architecture.md`. A PR that changes such a document is not documentation-only, so
    #: its tests run.
    tested_documents: list[Text] = []
    #: The names of the GitHub Actions jobs that must end green at a PR's head before the gate lets
    #: the PR merge, such as `tests`. Each run of a matrix job counts, such as `tests (ubuntu-latest)`.
    ci_jobs: list[Text] = []

    def precommit_command(self) -> str | None:
        """The `precommit` command, or None when the project set `NO_COMMAND`."""
        return _command_or_none(self.precommit)

    def coverage_command(self) -> str | None:
        """The `coverage` command, or None when the project set `NO_COMMAND`."""
        return _command_or_none(self.coverage)


def _command_or_none(value: str) -> str | None:
    return None if value == NO_COMMAND else value


class DeliverCommand(ConfigTable):
    """One step of a delivery, run in the primary checkout."""

    run: Text
    timeout: Duration


class MergeResultSection(ConfigTable):
    """The rerun of `[checks] precommit` and `[checks] tests` on the default branch merged with a
    PR's head, in a scratch worktree, before a merge whose head does not contain the default branch."""

    #: The names of the `[setup]` steps that make the scratch worktree ready, run in this order.
    setup: list[Text] = []
    #: The variables added to the environment of the two checks.
    environment: dict[str, str] = {}
    #: How long each of the two checks may run. `yesmerge project trial` gives each `[checks]` command
    #: the same time.
    timeout: Duration = timedelta(minutes=30)


class DeliverSection(ConfigTable):
    """The steps of a delivery after the merge. A step the section leaves out passes at once."""

    deploy: DeliverCommand | None = None
    migrate: DeliverCommand | None = None
    #: The glob of the migration files, relative to the repository's top folder, such as
    #: `db/migrations/*.py`. `migrate` applies them.
    migrations: Text | None = None
    verify: DeliverCommand | None = None
    merge_result: MergeResultSection = MergeResultSection()

    @model_validator(mode="after")
    def _migrate_and_migrations_go_together(self) -> DeliverSection:
        if (self.migrate is None) != (self.migrations is None):
            raise ValueError("migrate and migrations require each other")
        return self

    def time_limit(self) -> timedelta:
        """The sum of the steps' timeouts. A delivery that blocks longer than this is stuck."""
        return sum((step.timeout for step in (self.deploy, self.migrate, self.verify) if step), timedelta())


class RunnerSection(ConfigTable):
    #: The keys `enabled` and `backlog_auto_start` moved to the project's row in the database, as
    #: `ProjectSettings` says. Only the carry of `settings_of` reads them, once, for a row that
    #: the migration of the settings found. `yesmerge doctor` leaves them out.
    enabled: bool = Field(default=ProjectSettings().runner_enabled, exclude=True)
    backlog_auto_start: bool = Field(default=ProjectSettings().backlog_auto_start, exclude=True)
    #: Command-line fragments that mean a session waits on a job it started, beside the tool's own.
    job_command_markers: list[Text] = []
    #: A dotenv file of the project's own variables, relative to the primary checkout, which the
    #: runner adds to the environment of stage A and of the dispatch over the machine config's
    #: `[usage] worker_environment_file`.
    environment_file: ExpandedPath | None = None
    #: A command that prints the model id of every worker, run in the primary checkout, decision Q5.
    #: Without it a worker starts on the model of the `claude-strong` role, which `yesmerge model` prints.
    worker_model: Text | None = None


def _no_repeated_vendor(vendors: list[Vendor]) -> list[Vendor]:
    if len(set(vendors)) < len(vendors):
        raise ValueError(f"a vendor repeats: {', '.join(vendors)}")
    return vendors


class Round1Section(ConfigTable):
    """The reviewer vendors of round 1, keyed by the category of a PR's files. A later key per
    category, such as one for the instruction documents, can stand beside `code`."""

    #: The vendors whose reviewer runs round 1 starts on every PR that `code` leaves to it, in this order.
    all: Annotated[list[Vendor], Field(min_length=1), AfterValidator(_no_repeated_vendor)] = ["codex", "claude"]
    #: The vendors of round 1 on a PR that changes a file of code or test code, in this order. Gemini
    #: joins Codex and Claude by the benchmark of the three vendors of 2026-11-21.
    code: Annotated[list[Vendor], Field(min_length=1), AfterValidator(_no_repeated_vendor)] = [
        "codex",
        "claude",
        "gemini",
    ]


class ReviewSection(ConfigTable):
    #: The reviewer models of each round, the first list for round 1.
    models_by_round: list[Annotated[list[Text], Field(min_length=1)]] = []
    #: The project's own coding standard, relative to the repository's top folder, which a review
    #: reads beside the installed one. The file is a process document of item 8, as
    #: `ProjectConfig.process_document_paths` says, and the key is a protecting key.
    coding_standards: Path | None = None
    round1: Round1Section = Round1Section()


class TiersSection(ConfigTable):
    auto_max_cognitive_delta: Annotated[int, Field(ge=0)] = 30
    #: The key moved to the project's row in the database, as `RunnerSection` says of its keys.
    auto_daily_cap: Annotated[int, Field(ge=0)] = Field(default=DEFAULT_DAILY_CAP, exclude=True)
    forecast_overrun_multiple: Annotated[float, Field(gt=1, allow_inf_nan=False)] = 2.0
    #: Path prefixes of protected markdown files that a tier-auto PR may change by a small change.
    small_change_paths: list[Text] = []
    #: A small change grows the file by at most this many bytes.
    small_change_max_growth_bytes: Annotated[int, Field(ge=0)] = 300
    #: The switches and the own items of the tier-human list for this project. Each switch that this
    #: table sets overrides the switch of the machine config.
    human: HumanTiers = HumanTiers()
    #: Every PR waits for the human's yes on the PR, and a yes on an issue covers no PR.
    approve_every_pr: bool = False


class DirectionSection(ConfigTable):
    """The numbers of the signals on a file."""

    #: The new issues of a sequence after its first agent-filed issue at which the signal `sequence` fires.
    sequence_issues: Annotated[int, Field(ge=1)] = 1
    #: The challengers that named one file as the cause within `same_cause_days` at which the signal `same-cause` fires.
    same_cause_answers: Annotated[int, Field(ge=1)] = 2
    same_cause_days: Annotated[float, Field(gt=0, allow_inf_nan=False)] = 7
    #: The problems of one report week on one file at which the signal `repeated-problems` fires.
    repeated_problems: Annotated[int, Field(ge=1)] = 3
    #: The files that most pull requests change, which the signals `sequence` and `repeated-problems` ignore.
    ignored_paths: list[Text] = ["pyproject.toml", "uv.lock"]
    #: The files, relative to the repository's top folder, that a run reads as evidence from real use.
    evidence: list[Text] = []
    #: The inventor seats of `yesmerge challenge designs`: the vendors whose inventor runs, each on the
    #: inventor role of its row in `yesmerge.domain.vendors.VENDORS`.
    inventors: Annotated[list[Vendor], Field(min_length=1), AfterValidator(_no_repeated_vendor)] = ["claude"]


class ComplexitySection(AlarmNumbers):
    """The commands that measure a tree and the numbers of the alarms. YesMerge adds the arguments of
    each measuring command itself."""

    #: The command that starts ruff in the project's environment, such as `uv run ruff`.
    ruff: Text
    #: The command that starts complexipy in the project's environment, such as `uv run complexipy`.
    complexipy: Text
    #: The old place of `[project] test_paths`. The read of `ProjectConfig` copies the patterns of a
    #: file that still sets this key into `[project] test_paths`. `yesmerge doctor` warns while the
    #: file sets this key, and leaves the key out of its print of `[complexity]`.
    test_paths: list[Text] | None = Field(default=None, exclude=True)
    #: How long each measuring command may run.
    timeout: Duration = timedelta(minutes=5)


class AttentionSection(ConfigTable):
    """The project's override of the machine's `[notices] environment_file`: where a notice finds its
    Slack webhook when `YESMERGE_SLACK_WEBHOOK_URL` is unset, and its ntfy topic when
    `YESMERGE_NTFY_TOPIC_URL` is unset."""

    #: A dotenv file, relative to the primary checkout.
    webhook_env_file: Path | None = None
    #: The variables of that file that may hold the webhook's URL. The first one set wins. The
    #: variable of a class's Slack channel, such as `SLACK_YESMERGE_WEBHOOK_URL`, wins over them, in
    #: that file and in the machine's file.
    webhook_variables: list[Text] = []
    #: The variables of that file that may hold the URL of the ntfy topic, such as
    #: `https://ntfy.sh/<the topic>`. The first one set wins.
    ntfy_variables: list[Text] = [NTFY_TOPIC_VARIABLE]


#: A log level, in capitals whatever the file writes.
Level = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, to_upper=True)]


def _unique_source_names(sources: list[HealthSource]) -> list[HealthSource]:
    names = [source.name for source in sources]
    if repeated := sorted({name for name in names if names.count(name) > 1}):
        raise ValueError(f"source names repeat: {', '.join(repeated)}")
    return sources


class HealthSection(ConfigTable):
    """The health monitor's sources and settings. Without the section the project gets no health
    step."""

    #: The levels whose signatures get an issue, in capitals, as the readers give a record's level.
    error_levels: list[Level] = ["ERROR", "CRITICAL"]
    #: The levels whose issue carries the label `urgent` and whose line posts at once. Each is one
    #: of `error_levels`.
    urgent_levels: list[Level] = ["CRITICAL"]
    #: The levels whose lines are only counted, for the weekly report.
    warning_levels: list[Level] = ["WARNING"]
    sources: Annotated[list[HealthSource], Field(min_length=1), AfterValidator(_unique_source_names)]

    @model_validator(mode="after")
    def _levels_fit_together(self) -> HealthSection:
        if outside := sorted(set(self.urgent_levels) - set(self.error_levels)):
            raise ValueError(f"urgent_levels names levels that error_levels leaves out: {', '.join(outside)}")
        if both := sorted(set(self.warning_levels) & set(self.error_levels)):
            raise ValueError(f"error_levels and warning_levels both name: {', '.join(both)}")
        return self


class VendorsSection(ConfigTable):
    """The opt-in of the weekly check of the AI vendors that the project uses. Without the section the
    project gets no vendor step."""

    #: The files that pin the project's model ids, effort levels, prices and CLI versions, relative
    #: to the repository's top folder. The check finds the pins of a project that names none.
    pin_files: list[Path] = []


class ReleaseSection(ConfigTable):
    """The opt-in of the weekly release. Without the section the project gets no release step."""

    #: The document of the project's release steps, relative to the repository's top folder, which the
    #: worker of the week's release issue follows.
    steps: Path


def _table(value: object) -> dict[str, Any] | None:
    """The raw table of a TOML file, or None when the value is no table."""
    return cast("dict[str, Any]", value) if isinstance(value, dict) else None


class ProjectConfig(ConfigTable):
    """The whole of `yesmerge.toml`. A table the file leaves out takes its defaults. `[checks]`,
    `[complexity]`, `[health]`, `[vendors]` and `[release]` have no defaults, so each is None when the
    file leaves it out."""

    project: ProjectSection = ProjectSection()
    setup: StepsSection = StepsSection()
    teardown: StepsSection = StepsSection()
    checks: ChecksSection | None = None
    deliver: DeliverSection = DeliverSection()
    guard: GuardSection = GuardSection()
    runner: RunnerSection = RunnerSection()
    review: ReviewSection = ReviewSection()
    tiers: TiersSection = TiersSection()
    direction: DirectionSection = DirectionSection()
    attention: AttentionSection = AttentionSection()
    complexity: ComplexitySection | None = None
    health: HealthSection | None = None
    vendors: VendorsSection | None = None
    release: ReleaseSection | None = None

    @model_validator(mode="after")
    def _merge_result_names_setup_steps(self) -> ProjectConfig:
        known = {step.name for step in self.setup.steps}
        if unknown := [name for name in self.deliver.merge_result.setup if name not in known]:
            raise ValueError(f"deliver.merge_result.setup names no [setup] step: {', '.join(unknown)}")
        return self

    @model_validator(mode="before")
    @classmethod
    def _carry_old_test_paths(cls, data: object) -> object:
        """Copy the patterns of the old key `[complexity] test_paths` into `[project] test_paths` of the
        raw file, so that `[project] test_paths` holds the patterns in use. A file that sets both keys
        is refused."""
        raw = _table(data)
        if raw is None:
            return data
        complexity, project = _table(raw.get("complexity", {})), _table(raw.get("project", {}))
        if complexity is None or project is None or "test_paths" not in complexity:
            return data
        if "test_paths" in project:
            raise ValueError("[project] test_paths and [complexity] test_paths are both set; keep only [project]")
        return {**raw, "project": {**project, "test_paths": complexity["test_paths"]}}

    @property
    def old_test_paths(self) -> list[str] | None:
        """The patterns of the old key `[complexity] test_paths`, or None when the file leaves it out."""
        return None if self.complexity is None else self.complexity.test_paths

    @property
    def test_paths(self) -> list[str]:
        """The glob patterns of `[project] test_paths`, which hold the patterns of the old key
        `[complexity] test_paths` when the file still sets the old key."""
        return self.project.test_paths

    @property
    def process_document_paths(self) -> list[str]:
        """The path prefixes of the process documents of item 8: `[guard] protected_paths`, and the
        file that `[review] coding_standards` names."""
        standards = self.coding_standards_file
        return [*self.guard.protected_paths, *([] if standards is None else [standards])]

    @property
    def coding_standards_file(self) -> str | None:
        """The POSIX path of the file that `[review] coding_standards` names, as git spells the path
        of a changed file, without `..`, or None when the key is not set."""
        standards = self.review.coding_standards
        return None if standards is None else posixpath.normpath(standards.as_posix())

    def merge_result_steps(self) -> list[Step]:
        """The `[setup]` steps that `[deliver.merge_result]` names, in the order it names them."""
        steps = {step.name: step for step in self.setup.steps}
        return [steps[name] for name in self.deliver.merge_result.setup]


def load_project_config(primary_checkout: Path) -> ProjectConfig:
    """The `yesmerge.toml` of a primary checkout, as the runner, the guard and every
    other command read it. A key that the installed tool does not define, such as a key that a merged
    PR adds before its release installs, is left out, with one WARNING line per key in the runner's
    error log, decision D20 of the project review of 2026-10-30. Every other value that the model
    refuses raises `YesMergeError` naming the file and the dotted key."""
    path = _config_path(primary_checkout)
    project_config, unknown_keys = load_toml_model_without_unknown_keys(path, ProjectConfig)
    for key in unknown_keys:
        log_runner_error(
            None, f"{path} sets {key}, which this release of YesMerge does not define and ignores", "WARNING"
        )
    return project_config


class _TiersSwitch(BaseModel):
    """The one key of `[tiers]` that `approve_every_pr_in` reads. The model ignores every other key."""

    approve_every_pr: bool = TiersSection().approve_every_pr


class _ConfigSwitch(BaseModel):
    """The one table of `yesmerge.toml` that `approve_every_pr_in` reads. The model ignores every other
    table."""

    tiers: _TiersSwitch = _TiersSwitch()


def approve_every_pr_in(text: str, source: str) -> bool:
    """The value of `[tiers] approve_every_pr` in a text of `yesmerge.toml`, such as the file at a past
    commit, or the setting's default when the text leaves the key out. The read ignores every other key,
    so the text of an older release reads too. A text that is not TOML, and a value that is not a
    boolean, raise `YesMergeError` naming `source`."""
    try:
        return _ConfigSwitch.model_validate(tomllib.loads(text)).tiers.approve_every_pr
    except (tomllib.TOMLDecodeError, ValidationError) as error:
        raise YesMergeError(f"{source} holds no readable [tiers] approve_every_pr: {error}") from error


def strict_project_config(primary_checkout: Path) -> ProjectConfig:
    """The `yesmerge.toml` of a primary checkout, for `yesmerge doctor --project` and `yesmerge project
    add`. Every value that the model refuses, an unknown key among them, raises `YesMergeError`
    naming the file and the dotted key."""
    return load_toml_model(_config_path(primary_checkout), ProjectConfig)


def _config_path(primary_checkout: Path) -> Path:
    """The path of the primary checkout's config file, as `project_config_path` finds it. A linked
    worktree is refused, because its copy of the file is not yet merged. Git marks a linked worktree
    with a `.git` file, and a primary checkout with a `.git` folder."""
    if not (primary_checkout / ".git").is_dir():
        raise YesMergeError(
            f"{primary_checkout} is not a primary checkout; YesMerge reads {PROJECT_CONFIG_FILE} only there"
        )
    return project_config_path(primary_checkout)


def project_config_path(checkout: Path) -> Path:
    """The checkout's `yesmerge.toml`. A checkout without the file is refused."""
    path = checkout / PROJECT_CONFIG_FILE
    if not path.is_file():
        raise YesMergeError(f"{checkout} has no {PROJECT_CONFIG_FILE}; `yesmerge init` writes a template")
    return path
