"""The builders of the parser of `yesmerge`, and the types of its arguments."""

import argparse
from collections.abc import Callable
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import get_args

from pydantic import BaseModel, ValidationError

from yesmerge.cli import (
    agent_cli_source,
    answers,
    approvals,
    attention,
    backlog,
    blocking,
    board,
    challenge,
    challenge_designs,
    challenge_file,
    challenge_rule,
    challenge_suite,
    checkup_picks,
    claude_file,
    comments,
    complexity,
    confirm,
    contract_test_source,
    dashboard,
    deliver,
    delivery_closing,
    direction,
    escape_classes,
    escape_trace,
    escapes,
    evidence,
    finding_places,
    gate,
    heartbeat,
    history,
    init,
    lease,
    links,
    list_of_keeps,
    machine_config,
    note,
    notice_addresses,
    project,
    public_text_source,
    readiness_trial,
    review,
    review_replay,
    review_round,
    runner,
    runner_pass,
    sample,
    service,
    standards,
    sweep,
    tier,
    traffic_source,
    uninstall,
    upgrade,
    usage,
    windows_upgrade,
    work,
    worker_token,
    worktrees_entry,
)
from yesmerge.domain.approvals import DEFAULT_ITEMS, NAMED_ITEM_FLAGS, Quote
from yesmerge.domain.backlog import CHECKUP_TITLE, HUMAN_WORDS_HEADING, not_before_time
from yesmerge.domain.claude_files import WRITABLE_FILES, WRITABLE_FOLDERS
from yesmerge.domain.failed_launch import EarlierLaunches, FailedEnd
from yesmerge.domain.human_list import built_in_item
from yesmerge.domain.review_launch import LaunchRequest
from yesmerge.domain.vendors import REUSE_VENDOR
from yesmerge.hooks import guard as guard_hook
from yesmerge.hooks import message_display as message_display_hook
from yesmerge.hooks import session_end as session_end_hook
from yesmerge.hooks import session_start as session_start_hook
from yesmerge.hooks import stop as stop_hook
from yesmerge.hooks import upgrade_steps
from yesmerge.models import MAX_DAILY_CAP, ProjectSettingsChange, YesMergeError, validation_problems
from yesmerge.models.challenges import NO_ENTRY, ChosenEntry, FileSignal, PullRequestSignal
from yesmerge.models.escapes import REVIEW_CLASSES
from yesmerge.models.evidence import CheckResult
from yesmerge.models.github import PULL_REFERENCE_FORM, PullReference
from yesmerge.models.launch_notes import LaunchNoteKind
from yesmerge.models.notices import NoticeClass
from yesmerge.models.reviews import PriorRound, RunRole, Vendor
from yesmerge.models.tier_changes import AgentDemotionTrigger, PromotionGround, Tier
from yesmerge.models.work import Intake
from yesmerge.platform import current_platform
from yesmerge.project.templates import SAMPLE_FOLDERS

_HUNDRED_PERCENT = 100.0
#: The words of a flag that turns a switch on or off.
_ON_OFF = ("on", "off")
_HUMAN_COMMAND_QUOTE_HELP = "the human's message, whole; required inside a Claude session"
_AFTER_HELP = (
    "the issues and PRs of the repository whose result the issue needs; the runner starts it once all are done"
)
_RECORD_EXAMPLE = """\
An example of the --triage file with every field but status and severity_claimed. The command takes
the status from the launch file. Add status only when vendor-outage.md of the independent-review skill asks for one. Leave
out independence_note, note, same_defect_as and escalation_reason, or write null, when the field has no value. Leave
out smells, or write [], when the finding shows no smell. The command adds the status
of each earlier failed launch of the run to independence_note.
The --triage file takes independence only as contaminated. Without independence, the command writes
unknown when another launch file of the launch file's folder at the same head posted comments and
ended before the run started, and clean otherwise.

{
  "run": {"pr": 308, "review_number": 1, "implementer_model": "claude-opus-5-5",
          "independence": "contaminated", "independence_note": null},
  "findings": [
    {"artifact": "code", "dedup_key": "308-code-01",
     "comment_url": "https://github.com/<owner>/<repo>/pull/308#discussion_r3856360105",
     "gate_failed": "none", "score": 8, "fix_disposition": "escalated", "escalation_reason": "measure",
     "note": "the reviewer quoted a finding of the other reviewer", "smells": ["repeat"]},
    {"artifact": "code", "dedup_key": "308-code-02",
     "comment_url": "https://github.com/<owner>/<repo>/pull/308#discussion_r3856360117",
     "gate_failed": "none", "score": 7, "fix_disposition": "escalated",
     "same_defect_as": "308-code-01", "escalation_reason": "measure"}
  ]
}

The command refuses a value outside its allowed values, and names the field and the values.

Each finding whose comment_url the launch file holds takes the path, the line and the Principle of
that comment from the launch file. The reviewer's tag in the launch file, when the reviewer gave one,
writes severity_claimed. A finding without the tag keeps the severity_claimed of the triage file, or
untagged when the triage file names none.

To correct the triage of a recorded run, such as a finding to move to escalated, edit the file and
record the run again. The second record writes the fields comment_url, path, line, principle,
severity_claimed, gate_failed, score, fix_disposition, note, smells, same_defect_as and
escalation_reason over the stored findings, and each finding keeps its id.
The second record must repeat the run's fields and its dedup keys."""


def set_run(parser: argparse.ArgumentParser, handler: Callable[[argparse.Namespace], int]) -> None:
    """Register the handler that `main` runs for the action of `parser`. `set_defaults` types its values
    as `Any`, and this signature gives each handler's argument its type."""
    parser.set_defaults(run=handler)


def printed(line: str) -> int:
    """Print one line, the whole output of a command that prints one value."""
    print(line)
    return 0


def _quote(arguments: argparse.Namespace) -> Quote:
    return Quote(words=arguments.quote, said_at=arguments.said_at)


def optional_quote(arguments: argparse.Namespace) -> Quote | None:
    if arguments.quote is None and arguments.said_at is not None:
        raise YesMergeError("--said-at names the time of the message of --quote; pass --quote too")
    return None if arguments.quote is None else _quote(arguments)


def add_runner_actions(runner_parser: argparse.ArgumentParser) -> None:
    actions = runner_parser.add_subparsers(dest="action", required=True)
    launch_parser = actions.add_parser(
        "launch",
        help="start a worker on backlog/<n> of an open issue or on the head branch of an open PR now, after every "
        "refusal of a pass",
    )
    launch_parser.add_argument("branch")
    launch_parser.add_argument(
        "--prompt",
        type=nonblank_text,
        help="the worker's first prompt in place of the rendered one, for a throwaway worker",
    )
    set_run(launch_parser, lambda arguments: runner.launch(arguments.branch, arguments.prompt))
    pass_parser = actions.add_parser("pass", help="run the sweep, then start the worker of each branch that waits")
    pass_parser.add_argument(
        "--dry-run", action="store_true", help="write nothing, stop no session, and print what the pass would do"
    )
    set_run(pass_parser, lambda arguments: runner_pass.run_pass(arguments.dry_run))


def add_project_actions(project_parser: argparse.ArgumentParser) -> None:
    actions = project_parser.add_subparsers(dest="action", required=True)
    add_parser = actions.add_parser(
        "add", help="validate the yesmerge.toml of a repository, create its tier labels and register it"
    )
    add_parser.add_argument("path", help="any folder of the repository, a linked worktree included")
    set_run(add_parser, lambda arguments: project.add(Path(arguments.path)))
    set_run(
        actions.add_parser("list", help="list the registered repositories and their values on this machine"),
        lambda _arguments: project.list_all(),
    )
    set_parser = actions.add_parser(
        "set", help="change the runner switch, the backlog switch or the daily cap of a project on this machine"
    )
    set_parser.add_argument("repository", help="the registered repository, such as acme/widget")
    set_parser.add_argument("--runner", choices=_ON_OFF, help="turn the runner's pass of the project on or off")
    set_parser.add_argument("--backlog", choices=_ON_OFF, help="turn the start of backlog issues on or off")
    set_parser.add_argument(
        "--cap",
        type=_daily_cap,
        help=f"the most new backlog and tier-auto work items in one local day, 0 to {MAX_DAILY_CAP}",
    )
    set_run(set_parser, lambda arguments: project.set_values(arguments.repository, _settings_change(arguments)))
    worktrees_entry_parser = actions.add_parser(
        "worktrees-entry",
        help="in your own terminal, add the project's worktrees folder to permissions.additionalDirectories of the "
        "Claude Code user settings, with every other key kept",
    )
    worktrees_entry_parser.add_argument("path", help="any folder of the repository, a linked worktree included")
    set_run(worktrees_entry_parser, lambda arguments: worktrees_entry.add_worktrees_entry(Path(arguments.path)))
    trial_parser = actions.add_parser(
        "trial",
        help="run each [setup] step and each [checks] command twice in a new worktree, as a worker runs them, and "
        "store the result for yesmerge doctor --project",
    )
    trial_parser.add_argument("path", help="any folder of the repository, a linked worktree included")
    set_run(trial_parser, lambda arguments: readiness_trial.trial(Path(arguments.path)))


def _settings_change(arguments: argparse.Namespace) -> ProjectSettingsChange:
    """The values that the flags of `yesmerge project set` name."""
    change: ProjectSettingsChange = {}
    if arguments.runner is not None:
        change["runner_enabled"] = arguments.runner == "on"
    if arguments.backlog is not None:
        change["backlog_auto_start"] = arguments.backlog == "on"
    if arguments.cap is not None:
        change["daily_cap"] = arguments.cap
    return change


def add_health_actions(health_parser: argparse.ArgumentParser) -> None:
    health_actions = health_parser.add_subparsers(dest="action", required=True)
    for action, what_it_does, lines in (
        (
            "contract-tests",
            "run the contract tests in the current folder and print a JSON line for each failure and one for the run",
            contract_test_source.contract_test_lines,
        ),
        (
            "agent-cli-upgrades",
            "upgrade each agent CLI and print a JSON line for each step that did not pass and one for the check",
            agent_cli_source.upgrade_lines,
        ),
        (
            "agent-cli-sign-ins",
            "run one headless prompt on each agent CLI and print a JSON line for each step that did not pass and "
            "one for the check",
            agent_cli_source.sign_in_lines,
        ),
    ):
        source_parser = health_actions.add_parser(action, help=_command_source_help(what_it_does))
        _add_since(source_parser)
        set_run(source_parser, lambda arguments, lines=lines: lines(arguments.since))
    traffic_parser = health_actions.add_parser(
        "repository-traffic",
        help=(
            "a command source of the health monitor: a week after its last copy, copy the GitHub traffic of the "
            "current folder's repository into the log repository-traffic, and print a JSON line only for a failure"
        ),
    )
    _add_since(traffic_parser)
    set_run(traffic_parser, lambda _arguments: traffic_source.traffic_lines())
    texts_parser = health_actions.add_parser(
        "public-texts",
        help=_command_source_help(
            "scan the texts of the current folder's public repository that changed since --since for a private "
            "name, the home folder and a secret, and print a JSON line for each kind found and one for the scan"
        ),
    )
    _add_since(texts_parser)
    texts_parser.add_argument(
        "--replace",
        action="store_true",
        help=(
            "write a mask in place of each name, home folder and secret on GitHub, and file the list of the old "
            "versions in the private issue repository; without it, only list the texts"
        ),
    )
    set_run(
        texts_parser, lambda arguments: public_text_source.public_text_lines(arguments.since, replace=arguments.replace)
    )


def _command_source_help(what_it_does: str) -> str:
    return f"a command source of the health monitor: a day after --since, {what_it_does}"


def _add_since(source_parser: argparse.ArgumentParser) -> None:
    source_parser.add_argument("--since", type=_aware_time, required=True, help="the time of the source's last line")


def add_dashboard_actions(dashboard_parser: argparse.ArgumentParser) -> None:
    serve_parser = dashboard_parser.add_subparsers(dest="action", required=True).add_parser(
        "serve", help=f"serve the dashboard's history tab on {dashboard.HOST} until stopped"
    )
    serve_parser.add_argument("--port", type=_positive, default=dashboard.DEFAULT_PORT, help="the port to serve on")
    set_run(serve_parser, lambda arguments: dashboard.serve(arguments.port))


def add_usage_actions(usage_parser: argparse.ArgumentParser) -> None:
    actions = usage_parser.add_subparsers(dest="action", required=True)
    set_run(
        actions.add_parser(
            "sample",
            help="start one turn of claude -p for the Claude limits, unless the shortest gap or the wait after failed "
            "turns holds",
        ),
        lambda _arguments: usage.sample(),
    )
    set_run(
        actions.add_parser(
            "show", help="print for each vendor the newest sample, its week, and the newest failed row after it"
        ),
        lambda _arguments: usage.show(),
    )
    allowance_parser = actions.add_parser(
        "allowance", help="print the allowance of the week, the first refusal of the pacing rule, and their numbers"
    )
    allowance_parser.add_argument(
        "--json", action="store_true", required=True, help="print one object; the command has no other output"
    )
    allowance_parser.add_argument(
        "--model", type=nonblank_text, help="the model of the launch; by default the model of the workers' role"
    )
    set_run(allowance_parser, lambda arguments: usage.allowance(arguments.model))
    set_run(
        actions.add_parser(
            "attribute", help="store the tokens of each response in the new lines of every transcript that grew"
        ),
        lambda _arguments: usage.attribute(),
    )


def add_board_command(board_parser: argparse.ArgumentParser) -> None:
    board_parser.add_argument(
        "plan",
        nargs="?",
        help="print only this plan's board, named by its parent issue's number; by default every plan with an "
        "unmerged sub-issue and the rows on no plan",
    )
    set_run(board_parser, lambda arguments: board.board(arguments.plan))


def add_inbox_command(inbox_parser: argparse.ArgumentParser) -> None:
    output = inbox_parser.add_mutually_exclusive_group()
    output.add_argument(
        "--json",
        action="store_true",
        help="print as JSON each task of the dashboard's group Needs you, with its task id, its session, its whole "
        "ask and its Remote Control links",
    )
    output.add_argument(
        "--tree",
        action="store_true",
        help="print the same tasks as a markdown tree of projects, plans and numbered tasks",
    )
    inbox_parser.add_argument(
        "--all", action="store_true", help="with --json or --tree, list the tasks of every registered project"
    )
    set_run(inbox_parser, partial(_run_inbox, inbox_parser))
    open_parser = inbox_parser.add_subparsers(dest="action").add_parser(
        "open",
        help="open the session of one task: in the Claude app on macOS, and elsewhere as a printed "
        "`claude --resume` command",
    )
    open_parser.add_argument(
        "task",
        help="the task id of `yesmerge inbox --json`: <owner>/<repo>#<number>, or <owner>/<repo>:<branch>",
    )
    open_parser.add_argument(
        "--interrupt",
        action="store_true",
        help="stop the task's worker also in the middle of a turn or of a job, which ends both",
    )
    set_run(open_parser, _open_task)


def _open_task(arguments: argparse.Namespace) -> int:
    # `cli/inbox.py` loads the web libraries, as `_run_inbox` says.
    from yesmerge.cli import inbox

    return inbox.open_task(arguments.task, interrupt=arguments.interrupt)


def _run_inbox(inbox_parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> int:
    """Run `yesmerge inbox` as its flags say. Refuses `--all` without `--json` or `--tree`."""
    if arguments.json or arguments.tree:
        # `cli/inbox.py` imports `yesmerge.dashboard`, which loads the web libraries, so only this run
        # imports it.
        from yesmerge.cli import inbox, inbox_tree

        if arguments.json:
            return inbox.inbox_json(every_project=arguments.all)
        print(inbox_tree.inbox_tree(inbox.read_inbox(every_project=arguments.all)))
        return 0
    if arguments.all:
        inbox_parser.error("--all needs --json or --tree")
    return board.inbox()


def add_setup_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """The commands that set up a project and the machine, added through `add_parser` of the top-level
    commands."""
    init_parser = add_parser("init", help="write the template files of a project, merging them into existing ones")
    init_parser.add_argument("path", help="the top folder of the project's working tree")
    set_run(init_parser, lambda arguments: init.init(Path(arguments.path)))
    sample_parser = add_parser("sample", help="the sample project, a small task list for a first run of the cycle")
    sample_actions = sample_parser.add_subparsers(dest="action", required=True)
    create_parser = sample_actions.add_parser(
        "create", help="write the sample project into a new folder, as a new git repository with one commit"
    )
    create_parser.add_argument("path", help="the new folder, which must not exist yet")
    create_parser.add_argument(
        "--language", choices=tuple(SAMPLE_FOLDERS), default="python", help="the language of the sample"
    )
    set_run(create_parser, lambda arguments: sample.create(Path(arguments.path), arguments.language))
    issues_parser = sample_actions.add_parser(
        "issues",
        help="file the sample's backlog issues in the registered sample project of the current folder: two for "
        "the Python sample, four scenario issues for the Go sample",
    )
    set_run(issues_parser, lambda _arguments: sample.issues())
    standards_parser = add_parser("standards", help="the standards, the skills and the hook of this release")
    standards_actions = standards_parser.add_subparsers(dest="action", required=True)
    install_parser = standards_actions.add_parser(
        "install",
        help="write the standards, the skills, the hook and the output styles below the home folder, "
        "and link each skill for Claude Code, and for Codex and the Antigravity CLI when the PATH finds them",
    )
    install_parser.add_argument(
        "--home", type=Path, metavar="FOLDER", help="write below this folder instead of the home folder"
    )
    set_run(install_parser, lambda arguments: standards.install(arguments.home))
    link_parser = standards_actions.add_parser(
        "link",
        help="print the markdown link of each named place of the standards, the skills and the prompts: "
        "a file, a heading, a stage such as 'stage E', a stage step such as 'stage B step 6', "
        "a paragraph lead such as 'Promotion.', a table row or a term",
    )
    link_parser.add_argument(
        "names",
        nargs="+",
        metavar="name",
        help="the file's name or the skill's name, the title, the stage, the step, the lead, the row or the term",
    )
    set_run(link_parser, lambda arguments: standards.link(arguments.names))
    uninstall_parser = add_parser(
        "uninstall",
        help="list what YesMerge wrote on this machine: the scheduled jobs, the Claude Code plugin with its "
        "marketplace, the old Claude Code parts, the skill links and the installed standards; remove them with --yes",
        # The guard refuses only the whole word `--yes`, so the parser takes no abbreviation such as `--y`.
        allow_abbrev=False,
    )
    uninstall_parser.add_argument("--yes", action="store_true", help="remove what the list names")
    uninstall_parser.add_argument(
        "--purge", action="store_true", help="remove also the database, the logs and the machine config"
    )
    set_run(uninstall_parser, lambda arguments: uninstall.uninstall(arguments.yes, arguments.purge))
    upgrade_parser = add_parser(
        "upgrade",
        help="install a newer release of the program, and keep the Claude Code plugin at the program's release",
    )
    upgrade_modes = upgrade_parser.add_mutually_exclusive_group(required=True)
    upgrade_modes.add_argument(
        "version",
        nargs="?",
        help="install this release X.Y.Z from the package index, then move the plugin to it; on native Windows, "
        "at the next sign-in",
    )
    upgrade_modes.add_argument(
        "--pin",
        action="store_true",
        help="move the marketplace yesmerge to the release tag of the program, and install the plugin of that "
        "tag again at each scope where it was installed; each session start runs it while the two differ",
    )
    upgrade_modes.add_argument(
        "--check",
        action="store_true",
        help="write the newest release into the upgrade state file; the first session start of a day runs it",
    )
    upgrade_modes.add_argument(
        "--later",
        nargs="?",
        const=upgrade_steps.SNOOZE_DAYS,
        type=_positive,
        metavar="DAYS",
        help=f"offer no new release for DAYS days, {upgrade_steps.SNOOZE_DAYS} without a number",
    )
    windows_modes = upgrade_parser.add_mutually_exclusive_group()
    windows_modes.add_argument(
        "--now", action="store_true", help="with a version on native Windows, run the upgrade task at once"
    )
    windows_modes.add_argument(
        "--from-cache",
        nargs="?",
        const="",
        metavar="FOLDER",
        help="with a version, install it as the upgrade task of native Windows does, from the process that uv "
        "runs from its cache; FOLDER holds packages for each uv call, as UV_FIND_LINKS does",
    )
    set_run(upgrade_parser, _run_upgrade)


def _run_upgrade(arguments: argparse.Namespace) -> int:
    """Run the mode of `yesmerge upgrade` that the arguments name."""
    version: str | None = arguments.version
    if version is not None:
        if arguments.from_cache is not None:
            return windows_upgrade.from_cache(version, arguments.from_cache)
        if current_platform() == "windows":
            return windows_upgrade.approve(version, now=arguments.now)
        return upgrade.install(version)
    if arguments.now or arguments.from_cache is not None:
        raise YesMergeError("--now and --from-cache go only with a version")
    if arguments.pin:
        return upgrade.pin()
    if arguments.check:
        return upgrade.check()
    return upgrade.later(arguments.later)


def add_days_report_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """The reports of the last days, added through `add_parser` of the top-level commands."""
    history_parser = add_parser("history", help="list the work items closed in the last days, with their cost")
    history_parser.add_argument(
        "--days", type=_positive, help="how many days back to list; by default the history window of the machine config"
    )
    set_run(history_parser, lambda arguments: history.history(arguments.days))
    confirmations_parser = add_parser(
        "confirmations",
        help="list the warnings of the guard that sessions confirmed in the last days, with the call and the reason",
    )
    confirmations_parser.add_argument(
        "--days", type=_positive, default=confirm.DEFAULT_DAYS, help="how many days back to list"
    )
    confirmations_parser.add_argument(
        "--project", help="the repository of one project, such as owner/name; by default every project"
    )
    set_run(confirmations_parser, lambda arguments: confirm.confirmations(arguments.days, arguments.project))
    escapes_parser = add_parser(
        "escapes",
        help="count the repairs and the escapes of the project in the last days, print the escape rate per tier, then list the escapes",
    )
    escapes_parser.add_argument(
        "--days", type=_positive, default=escapes.DEFAULT_DAYS, help="how many days back to count"
    )
    set_run(escapes_parser, lambda arguments: escapes.escapes(arguments.days))
    escape_actions = escapes_parser.add_subparsers(dest="action")
    trace_parser = escape_actions.add_parser(
        "trace",
        help="print the rounds of stage E of the PR that brought an escape, its findings on the files of the "
        "repair PR, and which commit wrote each line that the repair removes or changes",
    )
    trace_parser.add_argument("causing_pr", type=_positive, help="the merged PR that brought the escape")
    trace_parser.add_argument("--repair", type=_positive, required=True, help="the PR that repairs the escape")
    set_run(trace_parser, lambda arguments: escape_trace.trace(arguments.causing_pr, arguments.repair))
    classify_parser = escape_actions.add_parser(
        "classify",
        help="write the review class of recorded escapes whose escape line names none, such as a line from before the review class",
    )
    classify_parser.add_argument(
        "review_class", choices=REVIEW_CLASSES, help="how the review of stage E met the defect"
    )
    classify_parser.add_argument("repairs", type=_positive, nargs="+", help="the repair PRs of the escapes")
    classify_parser.add_argument(
        "--finding", help="the URL of the review comment on the causing PR that named the defect, for one repair PR"
    )
    set_run(
        classify_parser,
        lambda arguments: escape_classes.classify(arguments.review_class, arguments.repairs, arguments.finding),
    )


def add_session_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """The commands that act for the calling session, added through `add_parser` of the top-level
    commands."""
    takeover_parser = add_parser("takeover", help="stop the holder of a branch and take its lease")
    takeover_parser.add_argument("branch")
    takeover_parser.add_argument("--reason", type=nonblank_text, required=True, help="why this session takes over")
    set_run(takeover_parser, lambda arguments: lease.takeover(arguments.branch, arguments.reason))
    confirm_parser = add_parser(
        "confirm",
        help="give the reason for a call that the guard warned on, so that its repeat runs once",
    )
    confirm_parser.add_argument("code", help="the code that the warning printed")
    confirm_parser.add_argument("--reason", type=nonblank_text, required=True, help="why the task needs the call")
    set_run(confirm_parser, lambda arguments: confirm.confirm(arguments.code, arguments.reason))
    heartbeat_parser = add_parser(
        "heartbeat",
        help="wait until ten minutes pass or no process holds the log of a long job open, then print the newest "
        "line of the log, whether the job still runs, and a stall when the log stayed unchanged for twenty minutes",
    )
    heartbeat_parser.add_argument("log", type=Path, help="the file that the job writes its output to")
    set_run(heartbeat_parser, lambda arguments: heartbeat.heartbeat(arguments.log))
    comments_parser = add_parser(
        "comments",
        help="print an issue or a PR with its body and the comments of the repository's owner, members and "
        "collaborators, oldest first",
    )
    comments_parser.add_argument("number", type=int, help="the number of the issue or the PR")
    comments_parser.add_argument(
        "--repo", help="the repository as owner/name; the current folder's project when not named"
    )
    set_run(comments_parser, lambda arguments: comments.show(arguments.number, arguments.repo))
    links_parser = add_parser("links", help="the markdown links of a message to the human")
    links_actions = links_parser.add_subparsers(dest="action", required=True)
    links_check_parser = links_actions.add_parser(
        "check",
        help="print each markdown link of a message that leads nowhere in the Claude app. The command "
        "resolves a link to a file as the app does, against the primary checkout",
    )
    links_check_parser.add_argument("message", type=Path, help="the file that holds the message")
    set_run(links_check_parser, lambda arguments: links.check(arguments.message))
    _add_config_actions(add_parser("config", help="the machine config, ~/.config/yesmerge/config.toml"))
    claude_file_parser = add_parser("claude-file", help="the files that Claude Code protects from a worker's own write")
    claude_file_actions = claude_file_parser.add_subparsers(dest="action", required=True)
    claude_file_write_parser = claude_file_actions.add_parser(
        "write",
        help=f"copy a draft to {' or '.join(WRITABLE_FILES)}, or to a file below {', '.join(WRITABLE_FOLDERS)}, "
        "in the worktree of a feature branch, when Claude Code refuses the write",
    )
    claude_file_write_parser.add_argument(
        "path", type=Path, help="the file to write, such as .claude/skills/<the skill>/SKILL.md"
    )
    claude_file_write_parser.add_argument(
        "--from", dest="draft", type=Path, required=True, help="the file that holds the draft"
    )
    set_run(claude_file_write_parser, lambda arguments: claude_file.write(arguments.path, arguments.draft))


def _add_config_actions(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    set_parser = actions.add_parser(
        "set",
        help="change one key, keep the file from before the change as config.toml.backup, and send the human a notice",
    )
    set_parser.add_argument(
        "key",
        type=nonblank_text,
        help="the dotted key, such as usage.weeks_kept, with quotes around a part such as "
        'health.issue_repos."acme/widget"',
    )
    set_parser.add_argument(
        "value", help='the value in TOML, such as 4 or \'["code", "-n"]\'; any other text is a string'
    )
    _add_quote(
        set_parser,
        "the human's message, whole; required inside a Claude session for a key that decides whose word counts as the "
        "human's, what waits for the human's yes or how strict the guard is",
        required=False,
    )
    set_run(
        set_parser,
        lambda arguments: machine_config.set_value(arguments.key, arguments.value, optional_quote(arguments)),
    )
    worker_token_parser = actions.add_parser(
        "worker-token",
        help="run claude setup-token in your own terminal, and write its token into the worker environment file, "
        "with every other line kept and, on macOS, Linux and WSL2, the mode 600",
    )
    set_run(worker_token_parser, lambda _arguments: worker_token.write_worker_token())
    notices_parser = actions.add_parser(
        "notices",
        help="in your own terminal, read the ntfy topic and each Slack webhook from a hidden prompt, send a test "
        "notice to each, and write the machine's notices file when every test notice went out",
    )
    set_run(notices_parser, lambda _arguments: notice_addresses.write_notice_addresses())


def add_delivery_commands(add_parser: Callable[..., argparse.ArgumentParser]) -> None:
    """The commands that deliver a PR and close its delivery, added through `add_parser` of the
    top-level commands."""
    deliver_parser = add_parser(
        "deliver",
        help="merge a PR through the gate, then deploy it, apply its migrations and probe production, in the primary "
        "checkout; a rerun resumes at the stage the delivery reached",
    )
    deliver_parser.add_argument("pr", type=_positive, help="the PR number")
    set_run(deliver_parser, lambda arguments: deliver.deliver(arguments.pr))
    complete_parser = add_parser(
        "complete",
        help="close a delivery whose probes passed with what the session observed, close the issue of its backlog "
        "branch, its work item and each open production-check issue of the PR, then "
        "run the [teardown] steps in its worktree, end the processes that run there, and remove the worktree and "
        "the branch",
    )
    _add_closing_arguments(complete_parser, "--observed", "what the session saw the change do")
    set_run(complete_parser, lambda arguments: delivery_closing.complete(arguments.pr, arguments.observed))
    resolve_parser = add_parser(
        "resolve",
        help="close a delivery that will not finish with the reason; a merged one whose probes have not passed "
        'first files each command of the PR body\'s section "After the merge" as a human-action issue; a merged '
        "one also closes the issue of its backlog branch, unless a sub-issue is open, closes its work item as resolved, closes each open production-check issue of the PR as "
        "completed, and runs the cleanup",
    )
    _add_closing_arguments(resolve_parser, "--reason", "why the delivery ends")
    resolve_parser.add_argument(
        "--migration-applied",
        action="store_true",
        help="close a delivery that owes production a migration, which the reason says was applied by hand under "
        "the human's approval",
    )
    set_run(
        resolve_parser,
        lambda arguments: delivery_closing.resolve(
            arguments.pr, arguments.reason, migration_applied=arguments.migration_applied
        ),
    )
    set_run(
        add_parser(
            "awaiting",
            help="print the delivery that blocks the next merge, then each delivery owed a production check; exit 1 when "
            "the blocking delivery is stuck",
        ),
        lambda _arguments: blocking.awaiting(),
    )


def _add_closing_arguments(parser: argparse.ArgumentParser, option: str, words: str) -> None:
    parser.add_argument("pr", type=_positive, help="the PR number")
    parser.add_argument(option, type=nonblank_text, required=True, help=words)


def add_hook_actions(hook_parser: argparse.ArgumentParser) -> None:
    actions = hook_parser.add_subparsers(dest="action", required=True)
    stop_parser = actions.add_parser(
        "stop",
        help="judge the turn-end line, log the turn end, end this session's lease on GATE: done, send the "
        "notice of a turn that waits for the human, and exit 2 to refuse the end",
    )
    stop_parser.add_argument(
        "--gate-checks",
        action="store_true",
        help="does nothing; accepted because the installed settings files still pass it",
    )
    _add_session_hook_plugin_flag(stop_parser, "Stop")
    set_run(stop_parser, lambda arguments: stop_hook.stop(plugin=arguments.plugin))
    session_end_parser = actions.add_parser("session-end", help="end the lease of the session that ends")
    _add_session_hook_plugin_flag(session_end_parser, "SessionEnd")
    set_run(session_end_parser, lambda arguments: session_end_hook.session_end(plugin=arguments.plugin))
    session_start_parser = actions.add_parser(
        "session-start", help="give a Claude session the agents' GitHub token and its git settings"
    )
    _add_session_hook_plugin_flag(session_start_parser, "SessionStart")
    set_run(session_start_parser, lambda arguments: session_start_hook.session_start(plugin=arguments.plugin))
    guard_parser = actions.add_parser(
        "guard", help="judge one tool call, log the verdict, and exit 2 to refuse the call or 0 to let it run"
    )
    guard_runs = guard_parser.add_mutually_exclusive_group()
    guard_runs.add_argument(
        "--dry-run",
        dest="guard_run",
        action="store_const",
        const="dry-run",
        default="guard",
        help="print the verdict as JSON, write nothing, and exit 0",
    )
    guard_runs.add_argument(
        "--plugin",
        dest="guard_run",
        action="store_const",
        const="plugin",
        help="the run of the plugin's hook: exit 0 at once while the guard's entry in the user settings file "
        "judges every call",
    )
    set_run(guard_parser, lambda arguments: guard_hook.guard(arguments.guard_run))
    message_display_parser = actions.add_parser(
        "message-display", help="print the local time above the first batch of an assistant message"
    )
    message_display_parser.add_argument(
        "--plugin",
        action="store_true",
        help="the run of the plugin's hook: print nothing while the user settings file runs message_display_hook.sh",
    )
    set_run(message_display_parser, lambda arguments: message_display_hook.message_display(plugin=arguments.plugin))


def _add_session_hook_plugin_flag(hook_parser: argparse.ArgumentParser, event: str) -> None:
    hook_parser.add_argument(
        "--plugin",
        action="store_true",
        help=f"the run of the plugin's hook: exit 0 at once while the user settings file holds the {event} entry "
        "of the installed tool",
    )


def add_review_actions(review_parser: argparse.ArgumentParser) -> None:
    actions = review_parser.add_subparsers(dest="action", required=True)
    record_parser = actions.add_parser(
        "record",
        help="write one review run and its findings from a JSON file",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=_RECORD_EXAMPLE,
    )
    record_files = record_parser.add_mutually_exclusive_group(required=True)
    record_files.add_argument(
        "--json",
        type=Path,
        dest="json_path",
        metavar="FILE",
        help="the whole run and its findings, for a reviewer run without a launch file",
    )
    record_files.add_argument(
        "--launch",
        type=Path,
        metavar="FILE",
        help="the reviewer run's <vendor>_launch.json, which gives the run its fields "
        f"{', '.join(sorted(review.LAUNCH_FIELDS))}; needs --triage",
    )
    record_parser.add_argument(
        "--triage", type=Path, metavar="FILE", help="with --launch, the run's other fields and its triaged findings"
    )
    set_run(record_parser, _record)
    status_parser = actions.add_parser(
        "status", help="whether a clean run that finished reviewed a head, and each vendor's newest reviewed head"
    )
    _add_pr(status_parser)
    status_parser.add_argument("--head", type=nonblank_text, required=True, help="the full commit id of the head")
    add_json_output(status_parser)
    set_run(status_parser, lambda arguments: review.status(arguments.pr, arguments.head))
    transcript_parser = actions.add_parser(
        "transcript", help="write the file of prior findings that a later round's reviewer reads"
    )
    _add_pr(transcript_parser)
    transcript_parser.add_argument(
        "--vendor", choices=get_args(Vendor), required=True, help="the vendor of the reviewer about to run"
    )
    transcript_parser.add_argument(
        "--review-number", type=_positive, required=True, help="the review number of the prior round"
    )
    transcript_parser.add_argument(
        "--role",
        choices=get_args(RunRole),
        default="scheduled",
        help="the role of the prior round's run to read, not the role of the reviewer about to run",
    )
    transcript_parser.add_argument(
        "--implementer-model", type=nonblank_text, required=True, help="the model that wrote the change under review"
    )
    transcript_parser.add_argument("--out", type=Path, required=True, metavar="FILE", help="where to write the file")
    set_run(
        transcript_parser,
        lambda arguments: review.transcript(
            review.TranscriptRequest(
                arguments.pr,
                PriorRound(
                    vendor=arguments.vendor,
                    review_number=arguments.review_number,
                    role=arguments.role,
                ),
                arguments.implementer_model,
                arguments.out,
            )
        ),
    )
    later_parser = actions.add_parser(
        "later-reviewer", help="print the vendor, the model and the effort of the reviewer of a round after round 1"
    )
    later_parser.add_argument(
        "--vendor", choices=get_args(Vendor), help="the vendor of a substitute or of the targeted third round"
    )
    set_run(later_parser, lambda arguments: review.later_reviewer(arguments.vendor))
    set_run(
        actions.add_parser("reviewer-settings", help="print the path of the settings file of a Claude reviewer"),
        lambda _arguments: review.reviewer_settings(),
    )
    set_run(
        actions.add_parser(
            "fill-places",
            help="fill the path and the line of each recorded finding of every project from its comment on GitHub",
        ),
        lambda _arguments: finding_places.fill_places(),
    )
    replay_parser = actions.add_parser(
        "replay",
        help=(
            "run each reviewer on each merged PR at the head of its round 1, post nothing, and write the findings "
            "under ids that hide the reviewer"
        ),
    )
    replay_parser.add_argument(
        "--pr", type=_positive, action="append", required=True, help="a merged PR to replay; give the flag once per PR"
    )
    replay_parser.add_argument(
        "--reviewer",
        type=nonblank_text,
        action="append",
        required=True,
        metavar="MODEL[:EFFORT]",
        help="a reviewer, such as gpt-6.2-sol:high; give the flag once per reviewer, and twice for a second run",
    )
    replay_parser.add_argument(
        "--out", type=Path, required=True, metavar="FOLDER", help="the folder of the files of the replay"
    )
    set_run(
        replay_parser,
        lambda arguments: review_replay.replay(arguments.pr, arguments.reviewer, arguments.out),
    )
    launch_parser = actions.add_parser(
        "launch",
        help=(
            "start every reviewer run of the round at the current folder's head, or the one of --vendor or --reuse, "
            "wait for each, post its findings, and print the result of each"
        ),
    )
    _add_pr(launch_parser)
    launch_parser.add_argument("--review-number", type=_positive, required=True, help="the round of the review")
    reviewer = launch_parser.add_mutually_exclusive_group()
    reviewer.add_argument(
        "--vendor",
        choices=get_args(Vendor),
        help="the vendor of the one reviewer run to launch; without the flag the launch starts every run of the round",
    )
    reviewer.add_argument(
        "--reuse",
        action="store_true",
        help="the reuse reviewer of review 1 of a spec PR, a Claude run beside the two reviewer runs",
    )
    launch_parser.add_argument(
        "--files", type=nonblank_text, help="the files under review, in place of every file that the PR changes"
    )
    launch_parser.add_argument(
        "--prompt",
        type=Path,
        metavar="FILE",
        help="a review request in place of the round's, with the same $slots, for a steer that the human asked for",
    )
    launch_parser.add_argument(
        "--spec-pr",
        action="store_true",
        help="the PR is a stage-B spec PR, whose round-1 Codex reviewer run uses codex-strong",
    )
    _add_quote(
        launch_parser,
        "the human's whole message that authorized a review after review 1, which the round policy alone does not start",
        required=False,
    )
    launch_parser.add_argument(review_round.IN_THIS_PROCESS_FLAG, action="store_true", help=argparse.SUPPRESS)
    launch_parser.add_argument(review_round.SUBSTITUTE_FLAG, action="store_true", help=argparse.SUPPRESS)
    launch_parser.add_argument(
        review_round.FAILED_END_FLAG, action="append", default=[], choices=get_args(FailedEnd), help=argparse.SUPPRESS
    )
    set_run(
        launch_parser,
        lambda arguments: review_round.launch(
            LaunchRequest(
                pr=arguments.pr,
                review_number=arguments.review_number,
                vendor=REUSE_VENDOR if arguments.reuse else arguments.vendor,
                files=arguments.files,
                prior=None,
                prompt=arguments.prompt,
                spec_pr=arguments.spec_pr,
                reuse=arguments.reuse,
                authorization=optional_quote(arguments),
            ),
            in_this_process=arguments.in_this_process,
            earlier=EarlierLaunches(substitute=arguments.substitute, ends=tuple(arguments.failed_end)),
        ),
    )


def add_evidence_actions(evidence_parser: argparse.ArgumentParser) -> None:
    actions = evidence_parser.add_subparsers(dest="action", required=True)
    record_parser = actions.add_parser(
        "record", help="store a check result at the PR's head, in place of the result of the same check there"
    )
    record_parser.add_argument("pr", type=_positive, help="the PR number")
    # The parser of each check adds only the options of its own check, and the model reads the fields it names.
    set_run(record_parser, lambda arguments: evidence.record(arguments.pr, _arguments_model(CheckResult, arguments)))
    result = argparse.ArgumentParser(add_help=False)
    outcome = result.add_mutually_exclusive_group(required=True)
    outcome.add_argument("--passed", dest="passed", action="store_true", help="the check passed")
    outcome.add_argument("--failed", dest="passed", action="store_false", help="the check failed")
    result.add_argument("--detail", type=nonblank_text, required=True, help="what the check ran and what it found")
    checks = record_parser.add_subparsers(dest="check", required=True)
    checks.add_parser("precommit", parents=[result], help="pre-commit over every file")
    tests_parser = checks.add_parser("tests", parents=[result], help="the whole test suite, with coverage")
    tests_parser.add_argument(
        "--test-command", type=nonblank_text, required=True, help="the command that ran the tests"
    )
    tests_parser.add_argument(
        "--changed-line-coverage",
        type=_percentage,
        required=True,
        help="the share of the changed lines the tests cover, 0 to 100",
    )
    stage_d_parser = checks.add_parser("stage_d", help="the end-to-end check")
    stage_d_outcome = stage_d_parser.add_mutually_exclusive_group(required=True)
    stage_d_outcome.add_argument("--passed", dest="passed", action="store_true", help="the check passed")
    stage_d_outcome.add_argument("--failed", dest="passed", action="store_false", help="the check failed")
    stage_d_outcome.add_argument(
        "--carry-over",
        action="store_true",
        help="copy the newest stage_d record, which passed at an earlier head, to this head, when no commit since"
        " that head changed what a person or a program sees",
    )
    stage_d_parser.add_argument("--detail", type=nonblank_text, help="what the check ran and what it found")
    stage_d_parser.add_argument(
        "--exercised",
        type=nonblank_text,
        help="the neighboring case that the check exercised, and the failure path when the check ran one",
    )
    set_run(stage_d_parser, lambda arguments: _record_stage_d(stage_d_parser, arguments))
    run_parser = actions.add_parser(
        "run",
        help="run the [checks] commands of yesmerge.toml in the checkout, and record precommit and tests at its head",
    )
    run_parser.add_argument("pr", type=_positive, help="the PR number")
    set_run(run_parser, lambda arguments: evidence.run(arguments.pr))
    show_parser = actions.add_parser("show", help="print the check results of a PR at a head, and their verdict")
    show_parser.add_argument("pr", type=_positive, help="the PR number")
    show_parser.add_argument("--head", type=nonblank_text, required=True, help="the full commit id of the head")
    add_json_output(show_parser)
    set_run(show_parser, lambda arguments: evidence.show(arguments.pr, arguments.head))


def add_challenge_actions(challenge_parser: argparse.ArgumentParser) -> None:
    actions = challenge_parser.add_subparsers(dest="action", required=True)
    pr_parser = actions.add_parser(
        "pr", help="start the challenger of a PR on a signal, wait for it, store and post its report, and act on it"
    )
    pr_parser.add_argument("pr", type=_positive)
    pr_parser.add_argument(
        "--signal",
        choices=(*get_args(PullRequestSignal), *get_args(FileSignal)),
        required=True,
        help="the signal that fired",
    )
    pr_parser.add_argument(
        "--reason",
        type=_line,
        help="at the signals failed-fixes and contradiction, and only there, one line: at failed-fixes the failure "
        "and its failing boundary, and at contradiction the decision and the two choices",
    )
    pr_parser.add_argument(
        "--finding", type=_positive, help="the id of the escalated finding, at the signal escalation"
    )
    pr_parser.add_argument(
        "--other",
        type=_positive,
        help="at the signal contradiction, and only there, the PR of another session in the same repository that "
        "makes the opposite choice, open or merged",
    )
    set_run(
        pr_parser,
        lambda arguments: challenge.challenge_pr(
            challenge.PullRequestChallenge(
                pr=arguments.pr,
                signal=arguments.signal,
                reason=arguments.reason,
                finding=arguments.finding,
                other=arguments.other,
            )
        ),
    )
    file_parser = actions.add_parser(
        "file",
        help="start the challenger of the file of a direction issue, wait for it, store and post its report, "
        "and print its answer",
    )
    file_parser.add_argument("issue", type=_positive, help="the direction issue")
    set_run(file_parser, lambda arguments: challenge_file.challenge_file(arguments.issue))
    close_parser = actions.add_parser(
        "close",
        help="record the human's choice of the judge's ranked list, post the note, close the direction issue as "
        "completed, and close its open work item",
    )
    close_parser.add_argument("issue", type=_positive, help="the direction issue")
    close_parser.add_argument("--note", type=_line, required=True, help="what the check concluded, in one line")
    close_parser.add_argument(
        "--entry",
        type=_chosen_entry,
        help=f"the rank of the entry of the judge's ranked list that the human chose, or {NO_ENTRY} when the human "
        "chose no entry; needed when a judge stored its ranked list on the issue and no choice is recorded",
    )
    set_run(
        close_parser, lambda arguments: challenge_file.close_check(arguments.issue, arguments.note, arguments.entry)
    )
    choice_parser = actions.add_parser(
        "choice",
        help="record the entry of the judge's ranked list that the human chose, for a run of designs with --path",
    )
    choice_parser.add_argument("answer", type=_positive, help="the judge's answer id")
    choice_parser.add_argument(
        "--entry",
        type=_chosen_entry,
        required=True,
        help=f"the rank of the entry that the human chose, or {NO_ENTRY} when the human chose no entry",
    )
    set_run(choice_parser, lambda arguments: challenge_file.record_choice(arguments.answer, arguments.entry))
    designs_parser = actions.add_parser(
        "designs",
        help="start one inventor per seat of [direction] inventors on a path, then a judge that ranks their designs with the challenger's options, "
        "and store, post or print the judge's report",
    )
    target = designs_parser.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "--challenge", type=_positive, help="the id of the answer of a challenger of a file, whose file to review"
    )
    target.add_argument(
        "--path", type=nonblank_text, help="the file or folder to review, when the human asks for other designs"
    )
    set_run(
        designs_parser,
        lambda arguments: challenge_designs.challenge_designs(
            challenge_designs.DesignsRequest(challenge=arguments.challenge, path=arguments.path)
        ),
    )
    rule_parser = actions.add_parser(
        "rule",
        help="run pairs of sessions on a task with and without rules of an instruction document, then a blind "
        "judge, and print in how many pairs the rules changed the output, and in which direction",
    )
    rule_parser.add_argument("--file", type=Path, required=True, help="the instruction document that holds the rules")
    rule_parser.add_argument(
        "--rule",
        type=nonblank_text,
        required=True,
        action="append",
        help="a rule, a sentence that the document holds once; repeat --rule for each further rule of the group",
    )
    rule_parser.add_argument("--task", type=Path, required=True, help="the file of the task that each session runs")
    rule_count = rule_parser.add_mutually_exclusive_group()
    rule_count.add_argument(
        "--pairs",
        type=_positive,
        help=f"the number of pairs; when not named, {challenge_rule.FIRST_PAIRS} pairs, and one more pair only when "
        "the judge answers SAME on each of them",
    )
    rule_count.add_argument(
        "--plain",
        action="store_true",
        help=f"the screen: run {challenge_rule.SCREEN_SESSIONS} sessions without the document, and print for each "
        "rule in how many outputs a session broke the rule",
    )
    rule_parser.add_argument(
        "--base",
        type=nonblank_text,
        help="a commit: each pair runs with the document as it stands and with the document at this commit, "
        "instead of the document without the rules",
    )
    set_run(
        rule_parser,
        lambda arguments: challenge_rule.challenge_rule(
            challenge_rule.RuleRequest(
                document=arguments.file,
                rules=tuple(arguments.rule),
                task=arguments.task,
                pairs=arguments.pairs,
                plain=arguments.plain,
                base=arguments.base,
            )
        ),
    )
    suite_parser = actions.add_parser(
        "suite",
        help=f"run the pairs of `rule --base` on each case of {challenge_suite.SUITE_FILE} whose document changed "
        "since the base commit, and print the result of each case",
    )
    suite_parser.add_argument(
        "--base", type=nonblank_text, required=True, help="the commit whose documents the cases compare with"
    )
    set_run(suite_parser, lambda arguments: challenge_suite.challenge_suite(arguments.base))
    set_run(
        actions.add_parser(
            "list", help="print the keep answers and the changes of a file in its code, newest first: the list of keeps"
        ),
        lambda _arguments: list_of_keeps.challenge_list(),
    )


def add_tier_actions(tier_parser: argparse.ArgumentParser) -> None:
    actions = tier_parser.add_subparsers(dest="action", required=True)
    show_parser = actions.add_parser(
        "show", help="print the intake, the tier, the path and the newest cause and reason of a PR's work item"
    )
    show_parser.add_argument("pr", type=_positive, nargs="?", help="the PR number; without it, every open work item")
    add_json_output(show_parser)
    set_run(show_parser, lambda arguments: tier.show(arguments.pr))
    demote_parser = actions.add_parser(
        "demote",
        help="move a PR from tier auto to tier human, on a trigger; the trigger contradiction refuses, and prints "
        "the yesmerge challenge pr command that settles the contradiction",
    )
    demote_parser.set_defaults(to="human")
    demote_parser.add_argument(
        "--trigger", dest="cause", choices=get_args(AgentDemotionTrigger), required=True, help="the trigger that fired"
    )
    promote_parser = actions.add_parser(
        "promote",
        help="move a PR from tier human to tier auto on a ground, past no hold, no tier the human set and no demotion "
        "but list-item",
    )
    promote_parser.set_defaults(to="auto")
    promote_parser.add_argument(
        "--ground", dest="cause", choices=get_args(PromotionGround), required=True, help="why the tier was too high"
    )
    set_parser = actions.add_parser("set", help="move a PR's tier in any direction; the human's route")
    set_parser.add_argument("--to", choices=get_args(Tier), required=True, help="the new tier")
    set_parser.set_defaults(cause=tier.SET_CAUSE)
    _add_quote(set_parser, _HUMAN_COMMAND_QUOTE_HELP, required=False)
    set_run(
        set_parser,
        lambda arguments: tier.move(
            tier.TierMove(
                arguments.action,
                arguments.pr,
                arguments.to,
                arguments.cause,
                arguments.reason,
                approvals.human_words(optional_quote(arguments)),
            )
        ),
    )
    set_run(demote_parser, lambda arguments: tier.demote(_agent_tier_move(arguments)))
    set_run(promote_parser, lambda arguments: tier.move(_agent_tier_move(arguments)))
    for parser in (demote_parser, promote_parser, set_parser):
        parser.add_argument("pr", type=_positive, help="the PR number")
        parser.add_argument("--reason", type=nonblank_text, required=True, help="why the tier moves")


def _agent_tier_move(arguments: argparse.Namespace) -> tier.TierMove:
    """The move of `yesmerge tier demote` or `yesmerge tier promote`, which carries no words of the human."""
    return tier.TierMove(arguments.action, arguments.pr, arguments.to, arguments.cause, arguments.reason)


def add_approval_actions(approval_parser: argparse.ArgumentParser) -> None:
    actions = approval_parser.add_subparsers(dest="action", required=True)
    show_parser = actions.add_parser(
        "show", help="print whether a PR's yes stands, with its newest yes and its newest hold"
    )
    show_parser.add_argument("pr", type=_positive, nargs="?", help="the PR number; without it, every open work item")
    add_json_output(show_parser)
    set_run(show_parser, lambda arguments: approvals.show(arguments.pr))


def add_gate_actions(gate_parser: argparse.ArgumentParser) -> None:
    check_parser = gate_parser.add_subparsers(dest="action", required=True).add_parser(
        "check", help="print each check of the gate at the head of each PR; exit 1 when a PR fails"
    )
    targets = check_parser.add_mutually_exclusive_group(required=True)
    targets.add_argument("prs", type=_positive, nargs="*", default=[], metavar="pr", help="a PR number")
    targets.add_argument(
        "--all", dest="every_open", action="store_true", help="every open PR, from one read of the open PR list"
    )
    check_parser.add_argument(
        "--json", action="store_true", help="print a JSON list of the PRs, and exit 0 whenever the gate ran"
    )
    check_parser.add_argument(
        "--cached",
        action="store_true",
        help="read the PR list and each PR's GitHub facts through the board's cache, and count an unsettled "
        "mergeability as passing; never for a merge",
    )
    set_run(
        check_parser,
        lambda arguments: gate.check(
            gate.GateRequest(tuple(arguments.prs), arguments.every_open, arguments.json, arguments.cached)
        ),
    )


def add_approve_command(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "prs",
        type=_pull_reference,
        nargs="*",
        metavar="pr",
        help="a PR number of this project, or <owner>/<repo>#<number> of another registered project",
    )
    _add_issues(parser, "the issues whose PRs, and the PRs of every issue below them, the yes covers")
    for flag, key in NAMED_ITEM_FLAGS.items():
        item = built_in_item(key)
        parser.add_argument(
            flag,
            action="store_true",
            dest=key,
            help=f'with --issue, the yes covers item {item.number}, "{item.words}", beside the default items '
            f"{', '.join(map(str, DEFAULT_ITEMS))}",
        )
    _add_quote(parser, "the human's message, whole", required=True)
    set_run(parser, _approve)


def _approve(arguments: argparse.Namespace) -> int:
    """The yes on the PRs, or with `--issue` on the issues. A call names PRs or issues, not both."""
    _prs_or_issues(arguments)
    named = [built_in_item(key).number for key in NAMED_ITEM_FLAGS.values() if getattr(arguments, key)]
    if arguments.issues:
        return approvals.approve_issues(arguments.issues, _quote(arguments), named)
    if named:
        raise YesMergeError(f"{' and '.join(NAMED_ITEM_FLAGS)} name what a yes on an issue covers; pass --issue too")
    return approvals.approve(arguments.prs, _quote(arguments))


def add_answer_command(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "target",
        type=_pull_reference,
        metavar="number",
        help="the issue or the PR of the worker: a number of this project, or <owner>/<repo>#<number> of another "
        "registered project",
    )
    _add_quote(parser, "the human's message that answers the worker, whole", required=True)
    set_run(parser, lambda arguments: answers.answer(arguments.target, _quote(arguments)))


def add_hold_command(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("prs", type=_positive, nargs="*", metavar="pr", help="a PR number")
    _add_issues(parser, "the issues whose PRs, and the PRs of every issue below them, the hold stops")
    _add_quote(parser, "the human's message, whole, when the human typed one", required=False)
    set_run(parser, _hold)


def _hold(arguments: argparse.Namespace) -> int:
    """The hold of the PRs, or with `--issue` of the issues. A call names PRs or issues, not both."""
    _prs_or_issues(arguments)
    if arguments.issues:
        return approvals.hold_issues(arguments.issues, optional_quote(arguments))
    return approvals.hold(arguments.prs, optional_quote(arguments))


def _add_issues(parser: argparse.ArgumentParser, words: str) -> None:
    parser.add_argument(
        "--issue",
        dest="issues",
        type=_pull_reference,
        nargs="+",
        action="extend",
        default=[],
        metavar="ISSUE",
        help=f"{words}: an issue number of this project, or <owner>/<repo>#<number> of another registered project",
    )


def _prs_or_issues(arguments: argparse.Namespace) -> None:
    if bool(arguments.prs) == bool(arguments.issues):
        raise YesMergeError("name the PRs or, with --issue, the issues, and not both")


def _add_quote(parser: argparse.ArgumentParser, words: str, *, required: bool) -> None:
    parser.add_argument("--quote", type=nonblank_text, required=required, help=words)
    parser.add_argument(
        "--said-at",
        type=_aware_time,
        help="the time of the message, as a refusal of several matching messages prints it",
    )


def add_backlog_actions(backlog_parser: argparse.ArgumentParser) -> None:
    actions = backlog_parser.add_subparsers(dest="action", required=True)
    file_parser = actions.add_parser("file", help="open an issue with the label backlog and the body of the finding")
    file_parser.add_argument("--title", type=_line, required=True, help="the title of the issue, in one line")
    file_parser.add_argument("--why", type=nonblank_text, required=True, help="why the finding matters")
    file_parser.add_argument(
        "--where",
        type=_line,
        required=True,
        help="the files to look at, never where in a file the change lands, in one line",
    )
    file_parser.add_argument("--source", type=_line, required=True, help="the PR or session that found it, in one line")
    file_parser.add_argument(
        "--quote",
        type=nonblank_text,
        help=(
            "the human's words that ask for the change, copied word for word from the human's message; "
            f"the body quotes them under the heading {HUMAN_WORDS_HEADING!r}, and every other text of the body "
            "is the filer's proposal"
        ),
    )
    file_parser.add_argument(
        "--label",
        dest="labels",
        metavar="LABEL",
        type=_line,
        nargs="+",
        action="extend",
        default=[],
        help="the labels beside the label backlog, such as cleanup escape",
    )
    file_parser.add_argument(
        "--after",
        type=_positive,
        nargs="+",
        default=(),
        help=_AFTER_HELP,
    )
    file_parser.add_argument(
        "--from-pr",
        type=_positive,
        help="the PR from whose work the issue came; without it, the open PR of the current branch",
    )
    file_parser.add_argument(
        "--parent",
        type=_positive,
        help="the open issue whose plan the new issue joins, as its sub-issue; the parent loses the label backlog",
    )
    file_parser.add_argument(
        "--not-before",
        type=_not_before,
        metavar="YYYY-MM-DD HH:MM",
        help="the local time before which the runner starts no worker on the issue",
    )
    file_parser.add_argument("--json", action="store_true", help="print only the issue number, as JSON")
    set_run(
        file_parser,
        lambda arguments: direction.file_and_measure(_arguments_model(backlog.BacklogItem, arguments), arguments.json),
    )
    seen_parser = actions.add_parser("seen", help="add today's recurrence line to an issue, once a day per source")
    seen_parser.add_argument("--source", type=_line, required=True, help="what saw the finding again, in one line")
    seen_parser.add_argument(
        "--detail", type=nonblank_text, help="the text the comment adds, such as the report's path"
    )
    set_run(seen_parser, lambda arguments: backlog.seen(arguments.issue, arguments.source, arguments.detail))
    drop_parser = actions.add_parser(
        "drop",
        help="post why the issue goes, close it and its open sub-issues as not planned, and close the open "
        "work item of each branch; without --replaced-by, print the open backlog issues whose After line "
        "names the issue",
    )
    drop_parser.add_argument("--reason", type=_line, required=True, help="why the issue goes, in one line")
    drop_parser.add_argument(
        "--replaced-by",
        type=_positive,
        nargs="+",
        default=(),
        metavar="ITEM",
        help="the issues and PRs of the repository that carry the work of the issue; each open backlog issue "
        "whose After line names the issue then names these items in its place",
    )
    set_run(drop_parser, lambda arguments: backlog.drop(_arguments_model(backlog.Drop, arguments)))
    after_parser = actions.add_parser(
        "after", help="replace, extend or remove the line of the items an issue waits for"
    )
    named = after_parser.add_mutually_exclusive_group(required=True)
    named.add_argument("--on", type=_positive, nargs="+", help=_AFTER_HELP)
    named.add_argument(
        "--add",
        type=_positive,
        nargs="+",
        metavar="ITEM",
        help="the issues and PRs to add to the line; the line keeps its other items",
    )
    named.add_argument("--clear", action="store_true", help="remove the line, so the issue waits for nothing")
    after_parser.add_argument(
        "--blocked",
        type=nonblank_text,
        metavar="WHY",
        help="with --on or --add: also post a comment that names the line's items and why the issue waits, "
        "and close the open work item of the issue's backlog branch",
    )
    set_run(
        after_parser,
        lambda arguments: backlog.set_after(
            arguments.issue,
            backlog.AfterChange(named=arguments.add or arguments.on or (), keep_others=arguments.add is not None),
            arguments.blocked,
        ),
    )
    split_parser = actions.add_parser(
        "split",
        help="file the task block of a document as sub-issues of an open issue, or of a new issue Plan <name>",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=backlog.TASK_BLOCK_EXAMPLE,
    )
    split_parser.add_argument("document", type=Path, help="the document whose ## Tasks heading holds the task block")
    split_parser.add_argument(
        "--parent",
        type=_positive,
        help="the open issue that takes the sub-issues and the Done-when line, and whose open work item closes; "
        "without it, the parent that the task block names, or a new issue Plan <name>",
    )
    split_parser.add_argument("--done-when", type=_line, required=True, help="the parent's Done-when line, in one line")
    set_run(split_parser, lambda arguments: backlog.split(_arguments_model(backlog.Split, arguments)))
    done_parser = actions.add_parser(
        "done",
        help="close an issue with the label human-action once the human's step is done, with its open work item, "
        "and its parent once every sub-issue closed",
    )
    done_parser.add_argument(
        "issue",
        type=_pull_reference,
        help="the issue: a number of this project, or <owner>/<repo>#<number> of another registered project",
    )
    set_run(done_parser, lambda arguments: backlog.done(arguments.issue))
    not_before_parser = actions.add_parser(
        "not-before",
        help="write or replace the line of the local time before which the runner starts no worker on an issue",
    )
    for parser in (seen_parser, drop_parser, after_parser, not_before_parser):
        parser.add_argument("issue", type=_positive, help="the issue number; a PR number is refused")
    not_before_parser.add_argument(
        "not_before",
        type=_not_before,
        metavar="YYYY-MM-DD HH:MM",
        help="the local time before which the runner starts no worker on the issue",
    )
    set_run(not_before_parser, lambda arguments: backlog.set_not_before(arguments.issue, arguments.not_before))
    picks_parser = actions.add_parser(
        "picks",
        help=f"log each finding of a checkup and whether the human picked it, then post the picks on the "
        f"open issue titled {CHECKUP_TITLE!r}",
    )
    picks_parser.add_argument("issue", type=_positive, help="the checkup issue")
    picks_parser.add_argument(
        "findings_file", type=Path, help="the YAML file of the findings, each with its id, title, dimension and kind"
    )
    picks_parser.add_argument(
        "--picked",
        nargs="*",
        default=[],
        metavar="ID",
        help="the ids of the findings that the human picked, such as F2",
    )
    set_run(
        picks_parser,
        lambda arguments: checkup_picks.picks(arguments.issue, arguments.findings_file, arguments.picked),
    )


def _record(arguments: argparse.Namespace) -> int:
    """Run `yesmerge review record` with `--json` alone, or with `--launch` and `--triage`."""
    if (arguments.launch is None) != (arguments.triage is None):
        raise YesMergeError("yesmerge review record takes --launch and --triage together, or --json alone")
    if arguments.launch is None:
        return review.record(arguments.json_path)
    return review.record(arguments.triage, arguments.launch)


def _add_pr(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--pr", type=_positive, required=True, help="the PR number")


def add_json_output(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", required=True, help="print JSON, the one output it has")


def add_note_actions(note_parser: argparse.ArgumentParser) -> None:
    actions = note_parser.add_subparsers(dest="action", required=True)
    put_parser = actions.add_parser(
        "put", help="write the launch note of a branch, keeping the time of the first refusal"
    )
    put_parser.add_argument("branch")
    put_parser.add_argument("--kind", choices=get_args(LaunchNoteKind), required=True, help="why the branch waits")
    put_parser.add_argument("--reason", type=nonblank_text, required=True, help="what refused or failed the launch")
    set_run(put_parser, lambda arguments: note.put(arguments.branch, arguments.kind, arguments.reason))
    settle_parser = actions.add_parser(
        "settle", help="remove the throttled or failed note of a branch, never a capped one"
    )
    settle_parser.add_argument("branch")
    set_run(settle_parser, lambda arguments: note.settle(arguments.branch))
    clear_parser = actions.add_parser(
        "clear", help="remove the launch note of a branch, a capped one included, and log it; the human's route"
    )
    clear_parser.add_argument("branch")
    clear_parser.add_argument("--reason", type=nonblank_text, required=True, help="why the note goes")
    _add_quote(clear_parser, _HUMAN_COMMAND_QUOTE_HELP, required=False)
    set_run(
        clear_parser,
        lambda arguments: note.clear(
            arguments.branch, arguments.reason, approvals.human_words(optional_quote(arguments))
        ),
    )
    show_parser = actions.add_parser("show", help="print the launch note of a branch")
    show_parser.add_argument("branch")
    show_parser.add_argument("--json", action="store_true", help="print the note as JSON, and null without a note")
    set_run(show_parser, lambda arguments: note.show(arguments.branch, arguments.json))
    list_parser = actions.add_parser("list", help="print every launch note of the project")
    list_parser.add_argument("--json", action="store_true", help="print the notes as a JSON list")
    set_run(list_parser, lambda arguments: note.list_all(arguments.json))


def add_attention_actions(attention_parser: argparse.ArgumentParser) -> None:
    actions = attention_parser.add_subparsers(dest="action", required=True)
    notify_parser = actions.add_parser(
        "notify", help="send the item's banner, Slack line and ntfy message, once per item"
    )
    _add_item(notify_parser)
    notify_parser.add_argument("--text", type=nonblank_text, required=True, help="the line of the notice")
    notify_parser.add_argument(
        "--class",
        dest="notice_class",
        type=_notice_class,
        metavar="{" + ",".join(_notice_class_name(notice_class) for notice_class in NoticeClass) + "}",
        help="the class of the notice, which sets the ntfy priority, in place of Report for a key "
        "and Needs you for a session",
    )
    notify_parser.add_argument(
        "--link", type=nonblank_text, help="the address of the report that the notice of a key opens"
    )
    set_run(
        notify_parser,
        lambda arguments: attention.notify(
            arguments.key, arguments.session, arguments.text, arguments.notice_class, arguments.link
        ),
    )


def _notice_class_name(notice_class: NoticeClass) -> str:
    """The name of the class on the command line, such as `needs-you`."""
    return notice_class.lower().replace(" ", "-")


def _notice_class(value: str) -> NoticeClass:
    """The class whose command-line name is the value."""
    for notice_class in NoticeClass:
        if _notice_class_name(notice_class) == value:
            return notice_class
    raise argparse.ArgumentTypeError(f"no class is named {value}")


def _add_item(parser: argparse.ArgumentParser) -> None:
    """The item a command names: its key, or the session that waits at a decision."""
    item = parser.add_mutually_exclusive_group(required=True)
    item.add_argument("key", nargs="?", help="the item's key, such as pr:641 or launch:plan/T7")
    item.add_argument("--session", type=nonblank_text, help="in place of a key, the session that waits at a decision")


def add_complexity_actions(complexity_parser: argparse.ArgumentParser) -> None:
    actions = complexity_parser.add_subparsers(dest="action", required=True)
    checkpoint_parser = actions.add_parser("checkpoint", help="measure the worktree's head against its merge base")
    checkpoint_parser.add_argument(
        "--kind",
        choices=[complexity.RETIRED_KIND, "feature", "review_round"],
        required=True,
        help=f"the stage of the measurement; {complexity.RETIRED_KIND} records nothing",
    )
    checkpoint_parser.add_argument(
        "--label", type=nonblank_text, help="the round, such as round1; a review_round needs one"
    )
    checkpoint_parser.add_argument(
        "--pr", type=_positive, help="the PR of the branch, for the first checkpoint after you open the PR"
    )
    set_run(
        checkpoint_parser,
        lambda arguments: (
            complexity.retired_kind()
            if arguments.kind == complexity.RETIRED_KIND
            else complexity.checkpoint(arguments.kind, arguments.label or "", arguments.pr)
        ),
    )
    fix_parser = actions.add_parser("fix", help="measure one uncommitted review fix alone")
    fix_parser.add_argument(
        "--comment", type=nonblank_text, required=True, help="the URL of the review comment that the fix answers"
    )
    set_run(fix_parser, lambda arguments: complexity.fix(arguments.comment))
    delta_parser = actions.add_parser(
        "delta", help="print the newest feature or review_round checkpoint of a PR and its delta against the baseline"
    )
    delta_parser.add_argument("--pr", type=_positive, required=True)
    delta_parser.add_argument("--json", action="store_true", help="print the checkpoint as JSON, and null without one")
    set_run(delta_parser, lambda arguments: complexity.delta(arguments.pr, arguments.json))
    report_parser = actions.add_parser("report", help="print the complexity report of a PR: its complexity deltas")
    report_parser.add_argument("--pr", type=_positive, required=True)
    set_run(report_parser, lambda arguments: complexity.report(arguments.pr))
    summary_parser = actions.add_parser(
        "summary", help="print the summary of a PR's complexity, and bring the PR's summary comment up to date"
    )
    summary_parser.add_argument("--pr", type=_positive, required=True)
    set_run(summary_parser, lambda arguments: complexity.summary(arguments.pr))


def add_service_actions(service_parser: argparse.ArgumentParser) -> None:
    service_actions = service_parser.add_subparsers(dest="action", required=True)
    install_parser = service_actions.add_parser(
        "install", help="write the jobs' definitions into the folder of launchd or systemd, and load them"
    )
    install_parser.add_argument("path", help="any folder of the project whose primary checkout the jobs run in")
    install_parser.add_argument(
        "--folder", type=Path, help="write the definitions into this folder instead, and load nothing"
    )
    set_run(install_parser, lambda arguments: service.install(Path(arguments.path), arguments.folder))
    uninstall_parser = service_actions.add_parser("uninstall", help="unload the jobs and remove their definitions")
    uninstall_parser.add_argument(
        "--folder", type=Path, help="remove the definitions from this folder instead, and unload nothing"
    )
    set_run(uninstall_parser, lambda arguments: service.uninstall(arguments.folder))


def add_work_actions(work_parser: argparse.ArgumentParser) -> None:
    actions = work_parser.add_subparsers(dest="action", required=True)
    start_parser = actions.add_parser(
        "start", help="claim a branch for this session, then create its worktree and run the setup steps"
    )
    start_parser.add_argument("branch")
    _add_intake(start_parser)
    set_run(
        start_parser,
        lambda arguments: work.start(arguments.branch, _intake(start_parser, arguments)),
    )
    close_parser = actions.add_parser(
        "close", help="end the open lease of the branch's work item, then close the item with its token usage"
    )
    close_parser.add_argument("branch")
    close_parser.add_argument("--outcome", choices=["completed", "resolved"], required=True, help="how the work ended")
    set_run(close_parser, lambda arguments: work.close(arguments.branch, arguments.outcome))


def add_lease_actions(lease_parser: argparse.ArgumentParser) -> None:
    actions = lease_parser.add_subparsers(dest="action", required=True)
    bind_parser = actions.add_parser("bind", help="give the runner's lease the session it started")
    bind_parser.add_argument("branch")
    bind_parser.add_argument("--session", type=nonblank_text, required=True, help="the session id of the worker")
    set_run(bind_parser, lambda arguments: lease.bind(arguments.branch, arguments.session))
    end_parser = actions.add_parser("end", help="give this session's lease back")
    end_parser.add_argument("branch")
    set_run(end_parser, lambda arguments: lease.end(arguments.branch))
    sweep_parser = actions.add_parser(
        "sweep",
        help="run the sweep, the first step of the runner pass: end the leases of gone sessions and of claims "
        "no session took, adopt each open PR that has no work item, write the PR number of each open work item, "
        "and clean up the worktree of each branch whose work ended; the sweep closes no work item",
    )
    sweep_parser.add_argument(
        "--tiers", action="store_true", help="also repair each tier label that shows less attention than its tier"
    )
    set_run(sweep_parser, lambda arguments: sweep.sweep(arguments.tiers))


def _add_intake(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--tier",
        choices=get_args(Tier),
        help="the first tier of a new work item; without it the work item stays untiered until its PR's tier line",
    )
    parser.add_argument(
        "--reason",
        type=nonblank_text,
        help="the tier line after the tier's dash: at tier human the item of the tier-human list, at tier auto "
        "an optional note",
    )


def _intake(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> Intake | None:
    """The intake of a new work item, None without `--tier`. Refuses `--reason` without `--tier`, and
    tier human without `--reason`, which names the list item."""
    if arguments.tier is None:
        if arguments.reason is not None:
            parser.error("--reason needs --tier")
        return None
    if arguments.tier == "human" and arguments.reason is None:
        parser.error("--tier human needs --reason with the item of the tier-human list")
    return Intake(tier=arguments.tier, criterion=arguments.reason or "")


def _record_stage_d(parser: argparse.ArgumentParser, arguments: argparse.Namespace) -> int:
    """Record the `stage_d` result of the arguments, or carry the newest one over with `--carry-over`.
    Refuses `--detail` or `--exercised` beside `--carry-over`, and a result without both."""
    texts = {"--detail": arguments.detail, "--exercised": arguments.exercised}
    if arguments.carry_over:
        if given := [flag for flag, text in texts.items() if text is not None]:
            parser.error(f"--carry-over copies the newest stage_d record, so it takes no {' or '.join(given)}")
        return evidence.carry_over_stage_d(arguments.pr)
    if missing := [flag for flag, text in texts.items() if text is None]:
        parser.error(f"--passed and --failed need {' and '.join(missing)}")
    return evidence.record(arguments.pr, _arguments_model(CheckResult, arguments))


def nonblank_text(value: str) -> str:
    """A command-line text that holds more than blanks."""
    if not value.strip():
        raise argparse.ArgumentTypeError("a blank text")
    return value.strip()


def _aware_time(value: str) -> datetime:
    """An ISO time with its offset."""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise argparse.ArgumentTypeError("a time without its offset")
    return moment


def _not_before(value: str) -> datetime:
    """The local time of a not-before line, `YYYY-MM-DD HH:MM` or `YYYY-MM-DD`. A time with seconds
    is refused, because the line holds the minute alone, and a runner pass would start the issue early."""
    try:
        moment = not_before_time(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{value!r} holds no date YYYY-MM-DD or YYYY-MM-DD HH:MM") from error
    if moment.second or moment.microsecond:
        raise argparse.ArgumentTypeError(f"{value!r} holds seconds, and the not-before line holds the minute alone")
    return moment


def _line(value: str) -> str:
    """A command-line text of one line that holds more than blanks."""
    text = nonblank_text(value)
    if len(text.splitlines()) > 1:
        raise argparse.ArgumentTypeError("a text of several lines")
    return text


def _percentage(value: str) -> float:
    """A share from 0 to 100."""
    share = float(value)
    if not 0 <= share <= _HUNDRED_PERCENT:
        raise argparse.ArgumentTypeError("a share outside 0 to 100")
    return share


def _arguments_model[Model: BaseModel](model: type[Model], arguments: argparse.Namespace) -> Model:
    """The model of a command's arguments. A value that the model refuses raises the error that
    `main` prints in one line, with each refused field of the model and why."""
    try:
        return model.model_validate(vars(arguments))
    except ValidationError as error:
        raise YesMergeError(f"the arguments are refused: {validation_problems(error)}") from error


def _pull_reference(value: str) -> PullReference:
    try:
        return PullReference.model_validate(value)
    except ValidationError as error:
        raise argparse.ArgumentTypeError(f"a PR is {PULL_REFERENCE_FORM}, not {value}") from error


def _chosen_entry(value: str) -> ChosenEntry:
    """The rank of an entry of the judge's list, or the word `NO_ENTRY`."""
    return ChosenEntry(rank=None if value == NO_ENTRY else _positive(value))


def _positive(value: str) -> int:
    """A whole number, one or more."""
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("a number below one")
    return number


def _daily_cap(value: str) -> int:
    """A whole number from zero to `MAX_DAILY_CAP`."""
    number = int(value)
    if not 0 <= number <= MAX_DAILY_CAP:
        raise argparse.ArgumentTypeError(f"a number outside 0 to {MAX_DAILY_CAP}")
    return number
