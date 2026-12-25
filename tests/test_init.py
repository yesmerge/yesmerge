import json
import re
import shlex
import tomllib
from pathlib import Path

import pytest
from conftest import MakeRepository, git, unfilled_slots
from platform_marks import only_on_posix
from test_service import write_definition_files

from yesmerge import config
from yesmerge.claude_config import CLAUDE_CONFIG_VARIABLE
from yesmerge.cli import main, service
from yesmerge.cli.doctor import (
    APPROVE_EVERY_PR_LINE,
    MISSING_WORKTREES_ENTRY_LINE,
    NO_DEFAULT_BRANCH_LINE,
    NOTICES_COMMAND_LINE,
    PYTHON_CONVENTIONS_LINE,
    UNMEASURED_LINE,
)
from yesmerge.cli.init import SET_UP_HERE_FILE
from yesmerge.cli.project_instructions import NO_CHECKS_LINE
from yesmerge.cli.setup_steps import JOBS_LEFT_OUT_LINE, SETUP_GUIDE_URL
from yesmerge.domain.review_launch import REVIEWER_OPENING
from yesmerge.models import YesMergeError
from yesmerge.project import ProjectConfig, load_project_config
from yesmerge.project.templates import (
    BUILDING_BLOCKS_PLACEHOLDER,
    PYTHON_CONVENTIONS_TEMPLATE,
    TEMPLATE_TARGETS,
    _Merge,  # pyright: ignore[reportPrivateUsage]
    _refuse_shared_files,  # pyright: ignore[reportPrivateUsage]
    agents_instructions,
)
from yesmerge.prompts import PACKAGE_PROMPTS, SHARED_FOLDER, filled_prompt

#: The standards that a reviewer, a challenger, an inventor and the judge read.
READER_STANDARDS = ("writing-standards.md", "coding-standards.md")
_REPOSITORY = Path(__file__).parent.parent
#: The action of the setup step of `[checks]`.
CHECKS_ACTION = (
    "find the project's lint, test and coverage commands, check that each one passes on the default branch, and "
    "write them as precommit, tests and coverage in [checks] of yesmerge.toml"
)
#: The part of the setup step of the project that the readiness trial sets up.
TRIAL_STEP_PART = "the readiness trial of the [setup] steps and the [checks] commands"


def filled_challenger_prompt(name: str) -> str:
    """The challenger prompt `name` with its shared texts filled in, and each other slot empty."""
    folder = PACKAGE_PROMPTS / "challenger"
    return filled_prompt(f"challenger/{name}", **dict.fromkeys(unfilled_slots(folder / name, folder), ""))


#: The prompts of the two judges of a rule test, which run in an empty folder and read no reading list.
RULE_JUDGE_PROMPTS = frozenset({"rule_judge.md", "rule_screen_judge.md"})
#: Each challenger prompt that runs in a checkout, and the opening that the launcher puts before a reviewer's prompt.
READER_PROMPTS = [
    pytest.param(REVIEWER_OPENING, id="reviewer"),
    *(
        pytest.param(filled_challenger_prompt(name), id=name)
        for name in sorted(path.name for path in (PACKAGE_PROMPTS / "challenger").glob("*.md"))
        if name not in RULE_JUDGE_PROMPTS
    ),
]


def template_text(target: Path) -> str:
    """The text of the template that `yesmerge init` writes to `target`."""
    return next(template for template, path in TEMPLATE_TARGETS.items() if path == target).read_text()


@pytest.fixture
def checkout(tmp_path: Path, make_repository: MakeRepository) -> Path:
    return make_repository(tmp_path / "widget", "git@github.com:acme/widget.git")


def test_init_writes_every_template_and_the_config_is_valid(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["init", str(checkout)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"wrote: {checkout / target}" for target in TEMPLATE_TARGETS.values()
    ]
    every_pr = ProjectConfig().tiers.model_copy(update={"approve_every_pr": True})
    assert load_project_config(checkout) == ProjectConfig(tiers=every_pr)


def test_init_writes_the_load_list_without_an_import_from_outside_the_project(checkout: Path) -> None:
    assert main(["init", str(checkout)]) == 0
    assert (checkout / "CLAUDE.md").read_text() == "@AGENTS.md\n"
    other_vendors, intro, _, full_list, _, missing_file, building_blocks = (
        (checkout / "AGENTS.md").read_text().split("\n\n")
    )
    assert intro == "Before any task, read each file of your reading list."
    assert full_list.splitlines() == [
        f"- `~/.local/share/yesmerge/{name}`" for name in ("cycle-standards.md", *READER_STANDARDS)
    ]
    assert other_vendors.startswith("When you run in Codex or in the Antigravity CLI")
    assert "`yesmerge standards install`" in missing_file
    assert building_blocks == f"The list of this project's building blocks is {BUILDING_BLOCKS_PLACEHOLDER}.\n"
    settings = json.loads((checkout / ".claude" / "settings.json").read_text())
    assert settings["outputStyle"] == "yesmerge:yesmerge-standards"


def test_yesmerges_own_claude_md_is_its_template() -> None:
    assert (_REPOSITORY / "CLAUDE.md").read_text() == template_text(Path("CLAUDE.md"))


def test_yesmerges_own_agents_md_starts_with_its_template() -> None:
    template = agents_instructions().replace(BUILDING_BLOCKS_PLACEHOLDER, "`docs/architecture.md`")
    assert (_REPOSITORY / "AGENTS.md").read_text().startswith(template)


@pytest.mark.parametrize("prompt", READER_PROMPTS)
def test_every_reader_prompt_names_its_reading_list_in_its_opening(prompt: str) -> None:
    reading_list = (PACKAGE_PROMPTS / SHARED_FOLDER / "reading_list.md").read_text().strip()
    assert reading_list in prompt.splitlines()[0]


def test_the_reading_list_names_the_writing_and_the_coding_standards() -> None:
    reading_list = (PACKAGE_PROMPTS / SHARED_FOLDER / "reading_list.md").read_text()
    assert all(f"`~/.local/share/yesmerge/{name}`" in reading_list for name in READER_STANDARDS)


OWN_TEXT = "# Widget\n\nRun `make test` before you push.\n"


@pytest.mark.parametrize(
    "case",
    [
        ("AGENTS.md", OWN_TEXT, agents_instructions() + "\n" + OWN_TEXT, "merged the template into"),
        ("AGENTS.md", "- `~/.local/share/yesmerge/cycle-standards.md`\n", None, "kept, it exists"),
        (
            "AGENTS.md",
            "Logs: `~/.local/share/yesmerge/`\n",
            agents_instructions() + "\nLogs: `~/.local/share/yesmerge/`\n",
            "merged the template into",
        ),
        ("CLAUDE.md", OWN_TEXT, "@AGENTS.md\n\n" + OWN_TEXT, "merged the template into"),
        ("CLAUDE.md", OWN_TEXT + "@AGENTS.md\n", None, "kept, it exists"),
        ("yesmerge.toml", "[project]\n", None, "kept, it exists"),
    ],
    ids=["agents-own", "agents-reading-list", "agents-folder-only", "claude-own", "claude-import", "config"],
)
def test_init_merges_the_template_into_an_existing_file(
    checkout: Path, capsys: pytest.CaptureFixture[str], case: tuple[str, str, str | None, str]
) -> None:
    """`case` is the target, its text before `yesmerge init`, its text after, `None` for the same text,
    and the outcome that `yesmerge init` prints."""
    target, before, after, outcome = case
    (checkout / target).write_text(before)
    assert main(["init", str(checkout)]) == 0
    assert f"{outcome}: {checkout / target}" in capsys.readouterr().out.splitlines()
    assert (checkout / target).read_text() == (before if after is None else after)


def test_init_adds_each_missing_key_to_existing_settings_and_keeps_every_own_value(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings_path = checkout / ".claude" / "settings.json"
    settings_path.parent.mkdir()
    own = {
        "permissions": {"allow": ["Bash(make test)"]},
        "enabledPlugins": {"other@market": True, "yesmerge@yesmerge": False},
        "outputStyle": "Explanatory",
        "env": {"PROJECT_MODE": "dev"},
    }
    settings_path.write_text(json.dumps(own))
    assert main(["init", str(checkout)]) == 0
    assert json.loads(settings_path.read_text()) == {
        **own,
        "env": {"PROJECT_MODE": "dev", "CLAUDE_CODE_USE_POWERSHELL_TOOL": "0"},
    }
    lines = capsys.readouterr().out.splitlines()
    assert f"merged the template into: {settings_path}" in lines
    assert [line for line in lines if line.startswith("warning:")] == [
        f"warning: {settings_path} keeps its own enabledPlugins.yesmerge@yesmerge; "
        "the template of `yesmerge init` sets true",
        f"warning: {settings_path} keeps its own outputStyle; "
        'the template of `yesmerge init` sets "yesmerge:yesmerge-standards"',
    ]


def test_init_refuses_settings_that_it_cannot_read_and_writes_no_file(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings_path = checkout / ".claude" / "settings.json"
    settings_path.parent.mkdir()
    settings_path.write_text("{not json")
    assert main(["init", str(checkout)]) == 1
    assert f"{settings_path} is not a settings file" in capsys.readouterr().err
    assert not any(
        (checkout / target).exists() for target in TEMPLATE_TARGETS.values() if target != Path(".claude/settings.json")
    )


@only_on_posix
@pytest.mark.parametrize(
    "case",
    [(OWN_TEXT, agents_instructions() + "\n" + OWN_TEXT), (None, agents_instructions())],
    ids=["own-agents", "no-agents"],
)
def test_init_adds_no_import_to_a_claude_md_that_is_a_link_to_agents_md(
    checkout: Path, capsys: pytest.CaptureFixture[str], case: tuple[str | None, str]
) -> None:
    """`case` is the text of `AGENTS.md` before `yesmerge init`, `None` when the file does not exist,
    and its text after."""
    before, after = case
    if before is not None:
        (checkout / "AGENTS.md").write_text(before)
    (checkout / "CLAUDE.md").symlink_to("AGENTS.md")
    assert main(["init", str(checkout)]) == 0
    assert f"kept, it exists: {checkout / 'CLAUDE.md'}" in capsys.readouterr().out.splitlines()
    assert (checkout / "CLAUDE.md").is_symlink()
    assert (checkout / "AGENTS.md").read_text() == after


@only_on_posix
@pytest.mark.parametrize(
    "case",
    [
        ({"AGENTS.md": "CLAUDE.md"}, "CLAUDE.md", agents_instructions()),
        ({"CLAUDE.md": "shared.md", "AGENTS.md": "shared.md"}, "shared.md", agents_instructions()),
        ({"yesmerge.toml": "config/yesmerge.toml"}, "config/yesmerge.toml", template_text(Path("yesmerge.toml"))),
        ({".claude": "claude-config"}, "claude-config/settings.json", template_text(Path(".claude/settings.json"))),
    ],
    ids=["agents-to-missing-claude", "both-to-missing-shared", "config", "claude-folder"],
)
def test_init_writes_a_template_at_the_missing_target_of_a_link(
    checkout: Path, case: tuple[dict[str, str], str, str]
) -> None:
    """`case` holds a map of each link to its missing target, the file that `yesmerge init` creates
    through a link, and the text of that file."""
    links, new_file, text = case
    for link, target in links.items():
        (checkout / link).symlink_to(target)
    assert main(["init", str(checkout)]) == 0
    assert all((checkout / link).is_symlink() for link in links)
    assert (checkout / new_file).read_text() == text


@only_on_posix
def test_init_refuses_two_templates_that_a_link_sends_to_one_file(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").symlink_to("AGENTS.md")
    assert main(["init", str(checkout)]) == 1
    assert (
        f"would go to one file through a link: {checkout / 'yesmerge.toml'} and {checkout / 'AGENTS.md'}"
        in capsys.readouterr().err
    )
    assert not any((checkout / target).exists() for target in TEMPLATE_TARGETS.values())


@only_on_posix
@pytest.mark.parametrize(
    "case",
    [
        ({"yesmerge.toml": "TEXT", "AGENTS.md": "TEXT"}, ()),
        ({"link.md": "TEXT", "AGENTS.md": "TEXT"}, ("link.md", "AGENTS.md")),
        ({"link.md": None, "AGENTS.md": "TEXT"}, ()),
        ({"agents.md": "TEXT", "AGENTS.md": "TEXT"}, ("agents.md", "AGENTS.md")),
    ],
    ids=["two-files", "one-file", "one-merge-keeps-its-file", "one-file-in-two-cases"],
)
def test_refuse_shared_files(tmp_path: Path, case: tuple[dict[str, str | None], tuple[str, ...]]) -> None:
    """`case` holds the text of each merge by its target, `None` for a merge that keeps its file, and
    the targets that the refusal names, none for no refusal. `link.md` links to `AGENTS.md`."""
    texts, refused = case
    (tmp_path / "link.md").symlink_to("AGENTS.md")
    merges = {tmp_path / target: _Merge(text, {}) for target, text in texts.items()}
    if not refused:
        _refuse_shared_files(merges)
        return
    with pytest.raises(YesMergeError, match=re.escape(" and ".join(str(tmp_path / target) for target in refused))):
        _refuse_shared_files(merges)


def test_a_second_init_changes_no_file(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (checkout / "CLAUDE.md").write_text(OWN_TEXT)
    (checkout / "AGENTS.md").write_text(OWN_TEXT)
    assert main(["init", str(checkout)]) == 0
    assert capsys.readouterr().out.count("merged the template into") == 2
    written = {path: path.read_text() for path in checkout.rglob("*") if path.is_file() and ".git" not in path.parts}
    assert main(["init", str(checkout)]) == 0
    assert capsys.readouterr().out.count("kept, it exists") == len(TEMPLATE_TARGETS)
    assert {path: path.read_text() for path in written} == written


def test_init_refuses_a_folder_that_is_not_the_top_of_a_working_tree(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    subfolder = checkout / "src"
    subfolder.mkdir()
    assert main(["init", str(subfolder)]) == 1
    assert capsys.readouterr().err.strip() == f"yesmerge: {subfolder} is not the top folder of a git working tree"


def test_doctor_project_reads_the_primary_checkout_from_a_linked_worktree(
    tmp_path: Path, checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text('[setup]\nsteps = [{ name = "sync", run = "uv sync", timeout = "30m" }]\n')
    worktree = tmp_path / "feature"
    git(checkout, "worktree", "add", "--quiet", "-b", "feature", str(worktree))
    (worktree / "yesmerge.toml").write_text("[unmerged]\n")
    assert main(["doctor", "--project", str(worktree)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"{checkout / 'yesmerge.toml'}: valid"
    assert '[setup] {"steps": [{"name": "sync", "run": "uv sync", "timeout": "30m"}]}' in lines
    assert "[checks] not set" in lines
    assert "Slack SLACK_YESMERGE_WEBHOOK_URL: none, so its notices reach no Slack channel" in lines
    assert "ntfy topic: none, so no notice reaches the ntfy app" in lines
    assert NOTICES_COMMAND_LINE in lines


def test_doctor_project_says_which_channel_the_project_and_the_machine_give_a_webhook(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / ".env").write_text("SLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/yesmerge\n")
    (checkout / "yesmerge.toml").write_text('[attention]\nwebhook_env_file = ".env"\n')
    machine_file = config.MACHINE_CONFIG_PATH.parent / "notices.env"
    machine_file.write_text("NTFY_TOPIC_URL=https://ntfy.example/t\n")
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert f"notices file of the machine: {machine_file}" in lines
    assert "Slack SLACK_YESMERGE_WEBHOOK_URL: found" in lines
    assert "Slack SLACK_YESMERGE_REPORTS_WEBHOOK_URL: none, so its notices reach no Slack channel" in lines
    assert "ntfy topic: found" in lines


def test_doctor_project_names_no_notices_command_when_each_channel_finds_an_address(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    (config.MACHINE_CONFIG_PATH.parent / "notices.env").write_text(
        "NTFY_TOPIC_URL=https://ntfy.example/t\nSLACK_YESMERGE_WEBHOOK_URL=https://hooks.example/m\n"
        "SLACK_YESMERGE_REPORTS_WEBHOOK_URL=https://hooks.example/r\n"
    )
    assert main(["doctor", "--project", str(checkout)]) == 0
    assert NOTICES_COMMAND_LINE not in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    "case",
    [
        ("", False, True),
        ("", True, False),
        ('[project]\ndefault_branch = "main"\n', False, False),
    ],
    ids=["neither", "origin-head", "configured"],
)
def test_doctor_project_warns_when_the_guard_must_ask_origin_for_the_default_branch(
    checkout: Path, capsys: pytest.CaptureFixture[str], case: tuple[str, bool, bool]
) -> None:
    """`case` is the text of `yesmerge.toml`, whether the clone has `origin/HEAD`, and whether the doctor warns."""
    config_text, origin_head, warned = case
    (checkout / "yesmerge.toml").write_text(config_text)
    if origin_head:
        git(checkout, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    assert main(["doctor", "--project", str(checkout)]) == 0
    assert (NO_DEFAULT_BRANCH_LINE.format(checkout=checkout) in capsys.readouterr().out.splitlines()) == warned


@pytest.mark.parametrize(
    "case",
    [
        (None, "", UNMEASURED_LINE),
        ("app.py", "", PYTHON_CONVENTIONS_LINE.format(template=PYTHON_CONVENTIONS_TEMPLATE)),
        ("app.py", '[review]\ncoding_standards = "docs/conventions.md"\n', None),
    ],
    ids=["no-python-file", "python-without-conventions", "python-with-conventions"],
)
def test_doctor_project_warns_on_python_code_without_a_conventions_file(
    checkout: Path, capsys: pytest.CaptureFixture[str], case: tuple[str | None, str, str | None]
) -> None:
    """`case` is the Python file of the checkout, the text of `yesmerge.toml`, and the one warning of the
    doctor on the Python code."""
    python_file, config_text, warning = case
    if python_file is not None:
        (checkout / python_file).write_text("print('hello')\n")
    (checkout / "yesmerge.toml").write_text(config_text)
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    python_lines = {UNMEASURED_LINE, PYTHON_CONVENTIONS_LINE.format(template=PYTHON_CONVENTIONS_TEMPLATE)}
    assert [line for line in lines if line in python_lines] == ([] if warning is None else [warning])


def test_the_python_conventions_template_holds_the_python_rules_of_yesmerge() -> None:
    """The template is also YesMerge's own conventions file, so a session on YesMerge follows the rules
    that a project with Python code copies."""
    top = Path(__file__).parents[1]
    named = tomllib.loads((top / "yesmerge.toml").read_text(encoding="utf-8"))["review"]["coding_standards"]
    assert (top / named).resolve() == PYTHON_CONVENTIONS_TEMPLATE.resolve()
    assert PYTHON_CONVENTIONS_TEMPLATE.read_text(encoding="utf-8").startswith("## Python code\n")


def worktrees_entry_lines(checkout: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The warnings of `yesmerge doctor --project` about the worktrees folder."""
    assert main(["doctor", "--project", str(checkout)]) == 0
    return [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("warning:") and "worktrees folder" in line
    ]


def write_additional_directories(settings_path: Path, entries: object) -> None:
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"], "additionalDirectories": entries}}))


@pytest.mark.parametrize("entries", [None, [], ["~/other-worktrees", "../widget-worktrees/feature"]])
def test_doctor_project_prints_the_worktrees_entry_that_the_settings_miss(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path, user_settings: Path, capsys: pytest.CaptureFixture[str], entries: list[str] | None
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    if entries is not None:
        write_additional_directories(user_settings, entries)
    worktrees = checkout.parent.resolve() / "widget-worktrees"
    assert worktrees_entry_lines(checkout, capsys) == [
        MISSING_WORKTREES_ENTRY_LINE.format(
            worktrees=worktrees,
            checkout=checkout,
            command=f"yesmerge project worktrees-entry {shlex.quote(str(checkout))}",
        )
    ]


@pytest.mark.parametrize("settings_file", ["user", ".claude/settings.json", ".claude/settings.local.json"])
@pytest.mark.parametrize("entry", ["~/widget-worktrees", "../widget-worktrees", "{parent}/widget-worktrees", "~"])
def test_doctor_project_accepts_each_entry_that_holds_the_worktrees_folder(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path,
    user_settings: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    settings_file: str,
    entry: str,
) -> None:
    monkeypatch.setenv("HOME", str(checkout.parent))
    # `Path.expanduser` reads `USERPROFILE` on Windows, not `HOME`.
    monkeypatch.setenv("USERPROFILE", str(checkout.parent))
    (checkout / "yesmerge.toml").write_text("")
    assert len(worktrees_entry_lines(checkout, capsys)) == 1
    settings_path = user_settings if settings_file == "user" else checkout / settings_file
    write_additional_directories(settings_path, [entry.format(parent=checkout.parent)])
    assert worktrees_entry_lines(checkout, capsys) == []


def test_doctor_project_asks_for_no_entry_for_worktrees_inside_the_checkout(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    assert len(worktrees_entry_lines(checkout, capsys)) == 1
    root = json.dumps(str(checkout / ".claude" / "worktrees"))
    (checkout / "yesmerge.toml").write_text(f"[project]\nworktrees_root = {root}\n")
    assert worktrees_entry_lines(checkout, capsys) == []


def test_doctor_project_names_settings_that_it_cannot_read(
    checkout: Path, user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    write_additional_directories(user_settings, "~/widget-worktrees")
    (line,) = worktrees_entry_lines(checkout, capsys)
    assert line.startswith(
        f"warning: the check of the worktrees folder failed: {user_settings} is not a settings file: "
    )


def test_doctor_project_names_a_settings_file_whose_read_fails(
    checkout: Path, user_settings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    # The read of a folder as a file raises an `OSError` on every platform.
    user_settings.mkdir(parents=True)
    (line,) = worktrees_entry_lines(checkout, capsys)
    assert line.startswith("warning: the check of the worktrees folder failed: ")
    assert user_settings.name in line


def test_doctor_project_names_the_refused_key(checkout: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (checkout / "yesmerge.toml").write_text("[runner]\nbacklog_autostart = true\n")
    assert main(["doctor", "--project", str(checkout)]) == 1
    assert "runner.backlog_autostart: Extra inputs are not permitted" in capsys.readouterr().err


def test_doctor_project_prints_the_effective_tier_human_list_and_warns_on_secrets_at_auto(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    config.MACHINE_CONFIG_PATH.write_text(
        '[tiers.human]\nsecrets = "auto"\nllm_prompts = "human"\ncontradictions = "auto"\n[tiers.human.own.13]\nwords = "a change of the terms"\n'
    )
    (checkout / "yesmerge.toml").write_text(
        '[tiers.human]\nllm_prompts = "auto"\n'
        '[tiers.human.own.12]\nwords = "a change of the billing code"\npaths = ["src/billing/"]\n'
        '[tiers.human.own.14]\npaths = ["src/tax/"]\n'
    )
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    start = lines.index("tier-human list, from the built-in table, your file and yesmerge.toml:")
    assert lines[start + 1 : start + 18] == [
        'item 1 "significant changes in the UI": human (built-in); a yes on an issue covers it by default',
        'item 2 "LLM prompts and model choices": auto (yesmerge.toml); a yes on an issue covers it by default',
        'item 3 "spend": human (built-in); a yes on an issue covers it by default',
        'item 4 "a design spec that meets a condition of the stop for the human at stage B": human (built-in); '
        "a yes on an issue never covers it",
        'item 5 "schema migrations, backfills and other one-off writes to production data": human (built-in); '
        "a yes on an issue covers it by default",
        'item 6 "destructive or irreversible operations": human (built-in); a yes on an issue covers it when named',
        'item 7 "the value of a secret sent to a new place": auto (your file); a yes on an issue covers it when named',
        'item 8 "the process documents": human, no switch; [guard] protected_paths and [review] coding_standards set its files; '
        "a yes on an issue covers it by default",
        'item 9 "a disagreement between two sources that survives verification": human, no switch; '
        "a yes on an issue never covers it",
        'item 10 "anything demoted out of auto": human, no switch; a yes on an issue never covers it',
        'item 11 "a binary file": human (built-in); a yes on an issue covers it by default',
        'item 12 "a change of the billing code": human, own item of yesmerge.toml; the gate stops a PR under '
        "src/billing/ only when the agent judges that the words match; a yes on an issue that covers an item covers it",
        'item 13 "a change of the terms": human, own item of your file; the agent judges it; the gate cannot check it; '
        "a yes on an issue that covers an item covers it",
        'item 14 "a change under src/tax": human, own item of yesmerge.toml; the gate stops every PR under src/tax/; '
        "a yes on an issue that covers an item covers it",
        "item 10 trigger contradiction: auto (your file); [tiers.human] contradictions sets it",
        "item 10 triggers without a switch: escalation, forecast-overrun, failed-fixes, challenge",
        'warning: item 7 "the value of a secret sent to a new place" is at auto; no PR waits for the human on it',
    ]
    assert not any(line.startswith('warning: item 6 "') for line in lines)


@pytest.mark.parametrize(
    ("toml", "expected"),
    [
        (
            '[guard]\nprotected_paths = ["CLAUDE.md", "docs/"]\n[tiers]\nsmall_change_paths = ["skills/"]\n'
            '[review]\ncoding_standards = "rules/python.md"\n',
            [
                "item 8 process documents: CLAUDE.md, docs/, rules/python.md",
                "item 8 small change: skills/, rules/python.md",
            ],
        ),
        (
            '[guard]\nprotected_paths = ["docs/"]\n[review]\ncoding_standards = "docs/python.md"\n',
            ["item 8 process documents: docs/, docs/python.md", "item 8 small change: none"],
        ),
    ],
    ids=["coding-standards-outside-the-guard", "coding-standards-under-the-guard"],
)
def test_doctor_project_prints_the_paths_and_the_protecting_keys_of_item_8(  # noqa: PLR0913 -- pytest gives each fixture and the case as one parameter
    toml: str, expected: list[str], checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text(toml)
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("item 8 ") and not line.startswith('item 8 "')
    ]
    assert lines == [
        *expected,
        "item 8 protecting keys: guard, tiers.human, tiers.small_change_paths, "
        "tiers.small_change_max_growth_bytes, tiers.approve_every_pr, review.coding_standards",
    ]


def test_doctor_project_refuses_an_own_number_that_both_files_define(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    own_item = '[tiers.human.own.12]\nwords = "a change of the billing code"\n'
    config.MACHINE_CONFIG_PATH.write_text(own_item)
    (checkout / "yesmerge.toml").write_text(own_item)
    assert main(["doctor", "--project", str(checkout)]) == 1
    assert "both define the own tier-human items 12" in capsys.readouterr().err


@pytest.mark.parametrize("initialized", [False, True], ids=["no-key", "init"])
def test_doctor_project_prints_the_line_of_approve_every_pr_only_while_it_is_true(
    checkout: Path, capsys: pytest.CaptureFixture[str], initialized: bool
) -> None:
    """`yesmerge init` writes `approve_every_pr = true`, and the doctor prints its line only then."""
    if initialized:
        assert main(["init", str(checkout)]) == 0
    else:
        (checkout / "yesmerge.toml").write_text("[tiers]\n")
    assert main(["doctor", "--project", str(checkout)]) == 0
    assert (APPROVE_EVERY_PR_LINE in capsys.readouterr().out.splitlines()) == initialized


def test_doctor_project_without_a_config_prints_every_setup_step_and_init_as_the_next_step(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["doctor", "--project", str(checkout)]) == 1
    quoted = shlex.quote(str(checkout))
    assert capsys.readouterr().out.splitlines() == [
        f"{checkout / 'yesmerge.toml'}: missing",
        "setup steps of the project, in order:",
        f"1. missing: yesmerge.toml and the instruction files of the project; the tool: run `yesmerge init {quoted}`",
        f"2. missing: the commands of [checks] in yesmerge.toml; Claude: {CHECKS_ACTION}",
        f"3. missing: {TRIAL_STEP_PART}; the tool: run `yesmerge project trial {quoted}`; it runs the full tests "
        "up to three times. On a failure, fix the [setup] step or the [checks] command that it names, and run it again",
        "4. missing: the project map, and the path of its list of building blocks in AGENTS.md; Claude: write the "
        f"project map as steps 4 and 5 of section 3 of {SETUP_GUIDE_URL} say, and write the path of the project's "
        f"list of building blocks in place of {BUILDING_BLOCKS_PLACEHOLDER} in AGENTS.md",
        f"5. missing: the registration of the project; the tool: run `yesmerge project add {quoted}`",
        "6. missing: the worktrees folder in the Claude Code settings; the human: run "
        f"`yesmerge project worktrees-entry {quoted}` in a terminal of your own",
        "7. missing: the trust of Claude Code in the primary checkout; the human: run "
        f"`cd {quoted} && claude` in a terminal, accept the trust prompt, then quit",
        "8. missing: the scheduled jobs of the runner, the dashboard and the backup; the tool: run "
        f"`yesmerge service install {quoted}` in a terminal of the desktop session",
        f"next step: 1, the tool: run `yesmerge init {quoted}`",
    ]


def jobs_step_states(checkout: Path, capsys: pytest.CaptureFixture[str]) -> tuple[list[str], bool]:
    """The number and the state of each setup step of the scheduled jobs that `yesmerge doctor --project`
    prints for `checkout`, and whether it prints `JOBS_LEFT_OUT_LINE`."""
    capsys.readouterr()
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    steps = lines[lines.index("setup steps of the project, in order:") + 1 : -1]
    return [step.partition(":")[0] for step in steps if "scheduled jobs" in step], JOBS_LEFT_OUT_LINE in lines


@pytest.mark.parametrize("installed", [False, True], ids=["second machine", "machine of the runner"])
def test_doctor_project_on_a_clone_leaves_out_the_jobs_step_until_the_machine_installed_the_jobs(
    checkout: Path, capsys: pytest.CaptureFixture[str], installed: bool
) -> None:
    """The commit of HEAD holds yesmerge.toml in a clone of a project that another machine set up, and
    only one machine runs the runner of a project. The machine that installed the jobs keeps the step."""
    (checkout / "yesmerge.toml").write_text("")
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "Set up YesMerge")
    if installed:
        write_definition_files([job.name for job in service.JOBS])
    assert jobs_step_states(checkout, capsys) == ((["8. done"], False) if installed else ([], True))


def test_doctor_project_keeps_the_jobs_step_after_the_setup_commits_the_yesmerge_toml_of_init(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The machine that ran `yesmerge init` set up the project, so the commit of step 8 of docs/setup.md
    leaves its jobs step missing, as after a `yesmerge service install` that failed at step 7."""
    assert main(["init", str(checkout)]) == 0
    git(checkout, "add", ".")
    git(checkout, "commit", "--quiet", "--message", "Set up YesMerge")
    assert jobs_step_states(checkout, capsys) == (["8. missing"], False)


@pytest.mark.parametrize("own_config", [False, True], ids=["new yesmerge.toml", "existing yesmerge.toml"])
def test_init_records_the_setup_on_this_machine_only_when_it_writes_yesmerge_toml(
    checkout: Path, own_config: bool
) -> None:
    if own_config:
        (checkout / "yesmerge.toml").write_text("")
    assert main(["init", str(checkout)]) == 0
    assert (checkout / ".git" / SET_UP_HERE_FILE).is_file() != own_config


def test_init_merges_into_a_project_with_yesmerge_toml_beside_a_machine_config_that_it_cannot_read(
    checkout: Path,
) -> None:
    """Only the record of a new `yesmerge.toml` reads the machine config."""
    (checkout / "yesmerge.toml").write_text("")
    config.MACHINE_CONFIG_PATH.write_text("call_timeout_seconds = -1\n")
    assert main(["init", str(checkout)]) == 0
    assert (checkout / "AGENTS.md").is_file()


def test_init_records_the_setup_when_a_later_write_fails_after_the_write_of_yesmerge_toml(checkout: Path) -> None:
    """A second run of `yesmerge init` keeps the `yesmerge.toml` of the failed run, so only the failed run
    can record the setup."""
    (checkout / ".claude").write_text("")
    with pytest.raises(OSError):  # noqa: PT011 -- the error of the operating system depends on the platform
        main(["init", str(checkout)])
    assert (checkout / "yesmerge.toml").is_file()
    assert (checkout / ".git" / SET_UP_HERE_FILE).is_file()


#: The part of the setup step of the project that the trust of Claude Code in the primary checkout sets up.
TRUST_STEP_PART = "the trust of Claude Code in the primary checkout"


def trust_step_lines(checkout: Path, capsys: pytest.CaptureFixture[str]) -> list[str]:
    """The lines of `yesmerge doctor --project` on `checkout` that are about the trust of the checkout."""
    capsys.readouterr()
    assert main(["doctor", "--project", str(checkout)]) == 0
    return [line for line in capsys.readouterr().out.splitlines() if "trust of" in line]


def write_trust(global_config: Path, trusted: dict[Path, object]) -> None:
    """Write a global config file of Claude Code whose `projects` give each folder the value of its trust."""
    global_config.parent.mkdir(parents=True, exist_ok=True)
    projects = {
        str(folder): {"allowedTools": ["Bash(ls)"], "hasTrustDialogAccepted": value}
        for folder, value in trusted.items()
    }
    global_config.write_text(json.dumps({"numStartups": 3, "projects": projects}))


@pytest.mark.parametrize(
    ("trusted_folder", "value", "state"),
    [
        (None, None, "missing"),
        (".", True, "done"),
        ("..", True, "done"),
        (".", False, "missing"),
        (".", None, "missing"),
        ("sub", True, "missing"),
        ("../other", True, "missing"),
    ],
    ids=["no file", "checkout", "folder above", "declined", "not asked", "folder below", "other folder"],
)
def test_doctor_project_reads_the_trust_of_the_checkout_and_of_each_folder_above_it(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path,
    claude_global_config: Path,
    capsys: pytest.CaptureFixture[str],
    trusted_folder: str | None,
    value: bool | None,
    state: str,
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    if trusted_folder is not None:
        write_trust(claude_global_config, {(checkout.resolve() / trusted_folder).resolve(): value})
    (line,) = trust_step_lines(checkout, capsys)
    assert line.startswith(f"7. {state}: {TRUST_STEP_PART}; the human: ")


def test_doctor_project_reads_the_trust_from_the_folder_of_claude_config_dir(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path, claude_global_config: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    write_trust(claude_global_config, {checkout.resolve(): True})
    config_folder = claude_global_config.parent / "worker-claude"
    monkeypatch.setenv(CLAUDE_CONFIG_VARIABLE, str(config_folder))
    (line,) = trust_step_lines(checkout, capsys)
    assert line.startswith(f"7. missing: {TRUST_STEP_PART}")
    write_trust(config_folder / ".claude.json", {checkout.resolve(): True})
    (line,) = trust_step_lines(checkout, capsys)
    assert line.startswith(f"7. done: {TRUST_STEP_PART}")


@pytest.mark.parametrize("variable_file", ["worker.env", "widget/project.env"], ids=["machine", "project"])
def test_doctor_project_reads_the_trust_from_the_config_folder_of_a_worker(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path, claude_global_config: Path, capsys: pytest.CaptureFixture[str], variable_file: str
) -> None:
    """The worker's `CLAUDE_CONFIG_DIR` comes from the machine's worker environment file or from the
    project's `[runner] environment_file`, and the step's command gives the trust to that folder."""
    (checkout / "yesmerge.toml").write_text('[runner]\nenvironment_file = "project.env"\n')
    (checkout / "project.env").write_text("")
    write_trust(claude_global_config, {checkout.resolve(): True})
    config_folder = claude_global_config.parent / "worker claude"
    (claude_global_config.parent / variable_file).write_text(f"{CLAUDE_CONFIG_VARIABLE}={config_folder}\n")
    (line,) = trust_step_lines(checkout, capsys)
    command = f"cd {shlex.quote(str(checkout))} && {CLAUDE_CONFIG_VARIABLE}={shlex.quote(str(config_folder))} claude"
    assert line == (
        f"7. missing: {TRUST_STEP_PART}; the human: run `{command}` in a terminal, accept the trust prompt, then quit"
    )
    write_trust(config_folder / ".claude.json", {checkout.resolve(): True})
    (line,) = trust_step_lines(checkout, capsys)
    assert line.startswith(f"7. done: {TRUST_STEP_PART}")
    (config_folder / ".claude.json").write_text("not json")
    warning, line = trust_step_lines(checkout, capsys)
    assert warning.startswith(f"warning: the check of the trust of {checkout.resolve()} failed: ")
    assert line.startswith(f"7. missing: {TRUST_STEP_PART}; the human: run `{command}`")


def test_doctor_project_names_a_project_environment_file_that_it_cannot_read(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (checkout / "yesmerge.toml").write_text('[runner]\nenvironment_file = "missing.env"\n')
    warning, step = trust_step_lines(checkout, capsys)
    assert warning.startswith(
        f"warning: the check of the trust of {checkout.resolve()} failed: [runner] environment_file "
    )
    assert step.startswith(f"7. missing: {TRUST_STEP_PART}")


@pytest.mark.parametrize("text", ["not json", '{"projects": []}'], ids=["not json", "projects not an object"])
def test_doctor_project_names_a_global_config_that_it_cannot_read(  # noqa: PLR0913 -- pytest hands each fixture and each parametrized value as its own argument
    checkout: Path, claude_global_config: Path, capsys: pytest.CaptureFixture[str], text: str
) -> None:
    (checkout / "yesmerge.toml").write_text("")
    claude_global_config.write_text(text)
    warning, step = trust_step_lines(checkout, capsys)
    assert warning.startswith(
        f"warning: the check of the trust of {checkout.resolve()} failed: {claude_global_config} is not a config "
        "file of Claude Code: "
    )
    assert step.startswith(f"7. missing: {TRUST_STEP_PART}")


def test_doctor_project_after_init_warns_of_the_missing_checks_and_names_them_as_the_next_step(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The template of `yesmerge.toml` leaves `[checks]` out, and `yesmerge init` writes the output style
    and the import of `AGENTS.md`."""
    assert main(["init", str(checkout)]) == 0
    capsys.readouterr()
    assert main(["doctor", "--project", str(checkout)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [line for line in lines if "[checks]" in line and line.startswith("warning: ")] == [
        NO_CHECKS_LINE.format(path=checkout / "yesmerge.toml")
    ]
    assert not [line for line in lines if "outputStyle" in line or "@AGENTS.md" in line]
    assert lines[lines.index("setup steps of the project, in order:") + 1].startswith("1. done: yesmerge.toml ")
    assert lines[-1] == f"next step: 2, Claude: {CHECKS_ACTION}"


def test_doctor_project_names_init_while_a_file_of_init_is_missing(
    checkout: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A project with `yesmerge.toml` and without `AGENTS.md` gets `yesmerge init` as the next step, which
    writes the missing file and keeps the others."""
    (checkout / "yesmerge.toml").write_text("")
    assert main(["doctor", "--project", str(checkout)]) == 0
    assert (
        capsys.readouterr().out.splitlines()[-1]
        == f"next step: 1, the tool: run `yesmerge init {shlex.quote(str(checkout))}`"
    )
