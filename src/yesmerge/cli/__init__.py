"""The `yesmerge` command: one module per command group, and the entry point."""

import argparse
import sys
from pathlib import Path
from typing import get_args

from yesmerge import tool_version
from yesmerge.cli import backup, deliveries, doctor, github_app, sessions, sql, terms
from yesmerge.cli.addons import add_addon_commands, command_names
from yesmerge.cli.parser import (
    add_answer_command,
    add_approval_actions,
    add_approve_command,
    add_attention_actions,
    add_backlog_actions,
    add_board_command,
    add_challenge_actions,
    add_complexity_actions,
    add_dashboard_actions,
    add_days_report_commands,
    add_delivery_commands,
    add_evidence_actions,
    add_gate_actions,
    add_health_actions,
    add_hold_command,
    add_hook_actions,
    add_inbox_command,
    add_json_output,
    add_lease_actions,
    add_note_actions,
    add_project_actions,
    add_review_actions,
    add_runner_actions,
    add_service_actions,
    add_session_commands,
    add_setup_commands,
    add_tier_actions,
    add_usage_actions,
    add_work_actions,
    nonblank_text,
    printed,
    set_run,
)
from yesmerge.domain.model_roles import MODEL_OF_ROLE, ModelRole
from yesmerge.models import YesMergeError


def main(argv: list[str] | None = None) -> int:
    """Run one command. Search the add-ons only when the first word names no core command, so a core
    command and every hook run without the search."""
    words = sys.argv[1:] if argv is None else argv
    parser = command_parser()
    if not words or words[0] not in command_names(parser):
        add_addon_commands(parser)
    arguments = parser.parse_args(words)
    try:
        return arguments.run(arguments)
    except YesMergeError as error:
        print(f"yesmerge: {error}", file=sys.stderr)
        return 1


def _add_backup_command(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--to",
        type=Path,
        metavar="FILE",
        help="write the copy to this new file instead, and leave the backups folder as it is",
    )
    set_run(parser, lambda arguments: backup.backup() if arguments.to is None else backup.backup_to(arguments.to))


def _add_github_app_actions(parser: argparse.ArgumentParser) -> None:
    actions = parser.add_subparsers(dest="action", required=True)
    add_parser = actions.add_parser(
        "add", help="check a GitHub App of an owner on GitHub, and store it in place of the owner's earlier App"
    )
    add_parser.add_argument(
        "--owner", required=True, type=nonblank_text, help="the user or the organization that installed the App"
    )
    add_parser.add_argument("--app-id", required=True, type=int, help="the App ID of the App's page on GitHub")
    add_parser.add_argument("--key", required=True, type=Path, help="the private key file that GitHub gave")
    set_run(add_parser, lambda arguments: github_app.add(arguments.owner, arguments.app_id, arguments.key))


class _PrintVersion(argparse.Action):
    """The option `--version`, which prints the version as the command `version` does. It reads the
    package metadata only when the option is given, because every hook builds the parser."""

    def __init__(self, option_strings: list[str], dest: str, **_settings: object) -> None:
        super().__init__(option_strings, dest, nargs=0, help="print the tool's version, as `yesmerge version` does")

    def __call__(self, parser: argparse.ArgumentParser, *_values: object) -> None:
        print(tool_version())
        parser.exit()


# Every command and action of `yesmerge`. `docs/architecture.md` names each command, and a test checks that.
def command_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="yesmerge")
    parser.add_argument("--version", action=_PrintVersion)
    commands = parser.add_subparsers(dest="command", required=True)
    set_run(commands.add_parser("version", help="print the tool's version"), lambda _arguments: printed(tool_version()))
    model_parser = commands.add_parser("model", help="print the model id of a role of the development cycle")
    model_parser.add_argument("role", choices=get_args(ModelRole))
    set_run(model_parser, lambda arguments: printed(MODEL_OF_ROLE[arguments.role]))
    doctor_parser = commands.add_parser(
        "doctor", help="print the version, the database and the programs the tool calls"
    )
    doctor_parser.add_argument(
        "--project", metavar="PATH", help="validate the yesmerge.toml of the repository that holds PATH instead"
    )
    set_run(
        doctor_parser,
        lambda arguments: (
            doctor.doctor() if arguments.project is None else doctor.doctor_project(Path(arguments.project))
        ),
    )
    add_setup_commands(commands.add_parser)
    add_project_actions(commands.add_parser("project", help="the registered repositories"))
    add_work_actions(commands.add_parser("work", help="the work items"))
    add_hook_actions(
        commands.add_parser(
            "hook",
            help="the Claude Code hooks, which read the hook input from standard input and exit 0 unless they refuse",
        )
    )
    add_lease_actions(commands.add_parser("lease", help="the runner's leases, and giving a lease back"))
    add_note_actions(
        commands.add_parser("note", help="the launch notes, which say why the runner did not start a branch")
    )
    add_complexity_actions(
        commands.add_parser("complexity", help="the complexity measurements of a work item and their deltas")
    )
    add_attention_actions(commands.add_parser("attention", help="the items that wait for the human"))
    add_review_actions(commands.add_parser("review", help="the review runs of the PRs and their findings"))
    add_evidence_actions(
        commands.add_parser("evidence", help="the results of pre-commit, the tests and the end-to-end check of a PR")
    )
    add_tier_actions(commands.add_parser("tier", help="the tier of a PR's work item, which its tier label shows"))
    add_approve_command(
        commands.add_parser("approve", help="record the human's yes on the PRs that one message of the human approved")
    )
    add_answer_command(
        commands.add_parser(
            "answer", help="post the human's answer to a worker's decision brief, checked against the transcript"
        )
    )
    add_hold_command(
        commands.add_parser("hold", help="record the human's hold of the PRs or the issues, which stops their merge")
    )
    add_approval_actions(commands.add_parser("approval", help="the human's yes and hold of the PRs"))
    add_backlog_actions(
        commands.add_parser(
            "backlog", help="the findings out of a task's scope, as GitHub issues with the label backlog"
        )
    )
    add_challenge_actions(
        commands.add_parser("challenge", help="the direction check: a challenger that answers keep or change")
    )
    add_gate_actions(commands.add_parser("gate", help="the merge gate: whether a PR may merge, check by check"))
    add_board_command(
        commands.add_parser(
            "board",
            help="the board: the state of each sub-issue of a plan and each open PR, the critical path and the "
            "bottleneck",
        )
    )
    add_inbox_command(
        commands.add_parser(
            "inbox",
            help="print what waits for the human, then the delivery that blocks the next merge and the deliveries owed "
            "an observation; with --json, the tasks of the dashboard's group Needs you",
        )
    )
    add_delivery_commands(commands.add_parser)
    add_runner_actions(commands.add_parser("runner", help="the runner, which starts the workers"))
    add_usage_actions(
        commands.add_parser("usage", help="the samples of the subscription's usage, which pace the runner's launches")
    )
    add_session_commands(commands.add_parser)
    set_run(
        commands.add_parser("sessions", help="list the live Claude sessions and the work item each holds"),
        lambda _arguments: sessions.sessions(),
    )
    add_days_report_commands(commands.add_parser)
    set_run(
        commands.add_parser(
            "terms",
            help="print each term of the Terms sections of the standards, the skills, the prompts and the docs/architecture.md of the current checkout",
        ),
        lambda _arguments: terms.terms(),
    )
    _add_backup_command(
        commands.add_parser(
            "backup",
            help=f"copy the database into the backups folder beside it, keeping the newest {backup.KEPT_COPIES}",
        )
    )
    _add_github_app_actions(
        commands.add_parser("github-app", help="the GitHub Apps of this machine, under whose names the agents write")
    )
    add_service_actions(
        commands.add_parser(
            "service",
            help="the scheduled jobs of the daily backup, the dashboard and the runner",
        )
    )
    add_health_actions(
        commands.add_parser(
            "health",
            help="the daily contract tests, the daily check of the agent CLIs and the daily scan of public texts",
        )
    )
    add_dashboard_actions(commands.add_parser("dashboard", help="the dashboard server"))
    deliveries_parser = commands.add_parser(
        "deliveries",
        help="print every delivery of the project, the one that blocks the next merge, and whether it is stuck",
    )
    add_json_output(deliveries_parser)
    set_run(deliveries_parser, lambda _arguments: deliveries.deliveries_json())
    sql_parser = commands.add_parser("sql", help="run one SQL statement over the database and print the rows")
    sql_parser.add_argument(
        "--readonly", action="store_true", required=True, help="open the database read-only, so SQLite refuses a write"
    )
    sql_parser.add_argument("query", type=nonblank_text, help="one SQL statement")
    set_run(sql_parser, lambda arguments: sql.read_only(arguments.query))
    return parser
