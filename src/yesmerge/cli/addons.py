"""The add-ons that the core runs. `usable_addons` is the one check of each loaded add-on's names
against the core's names and of its commands' parsers, so every place of the search runs the same
add-ons and prints the same failures. The module loads no web library, so a command line checks the
paths without one."""

import argparse
import sys
import traceback

from yesmerge import addons, cli
from yesmerge.addons import LoadedAddon, LoadFailure
from yesmerge.models import FrozenModel
from yesmerge.store.runner_errors import RunnerErrorLine, append_runner_error_line, log_runner_error

#: The path of each route of the dashboard's `create_app` without add-ons. A test holds the two equal.
CORE_ROUTE_PATHS = frozenset(
    {
        "/",
        "/inbox",
        "/board",
        "/board/fragment",
        "/api/detail/{branch:path}",
        "/usage",
        "/reviews",
        "/terms",
        "/api/passes",
        "/api/usage/passes",
        "/api/reviews/passes",
        "/api/worker-log",
        "/api/worker-log/{branch:path}",
        "/api/backlog/drop",
        "/api/backlog/start",
        "/api/backlog/hold",
        "/api/backlog/done",
        "/api/approve",
        "/api/daily-cap",
        "/api/session/open",
        "/api/session/step",
        "/api/reveal",
        "/api/open-in-editor",
    }
)
#: The mounts of the dashboard: the core's static folder, and the static folder of each add-on.
CORE_MOUNT_PATHS = ("/static", "/addons")
#: The prefixes under which the core catches each request: the fixed part of each core route before
#: its first parameter, such as `/api/detail/`, and the path of each mount with its slash.
_TAKEN_PREFIXES = tuple(
    sorted(
        {path.partition("{")[0] for path in CORE_ROUTE_PATHS if "{" in path}
        | {f"{mount}/" for mount in CORE_MOUNT_PATHS}
    )
)


class UsableAddons(FrozenModel):
    """The add-ons that passed the check, in name order, and every failure of the load and of the check."""

    addons: tuple[LoadedAddon, ...]
    failures: tuple[LoadFailure, ...]


def usable_addons() -> UsableAddons:
    """Check the loaded add-ons in name order. Fail an add-on when one of its command names is a
    command of `command_parser()`, of an add-on that passed before it, or of an earlier command of
    the same add-on. Fail it also when the path of one of its routes or tabs is taken, as `_taken_path`
    says, or when the `fill_parser` of one of its commands raises. Only an add-on that passed reserves
    its names and its paths."""
    installed = addons.installed_addons()
    taken = set(command_names(cli.command_parser()))
    taken_paths = set(CORE_ROUTE_PATHS)
    passed: list[LoadedAddon] = []
    failures = list(installed.failures)
    for loaded in installed.addons:
        names = [command.name for command in loaded.addon.commands]
        paths = sorted({route.path for route in loaded.addon.routes} | {tab.path for tab in loaded.addon.tabs})
        error = _name_error(names, taken) or _path_error(paths, taken_paths)
        failure = _fill_failure(loaded) if error is None else LoadFailure(name=loaded.name, error=error)
        if failure is None:
            passed.append(loaded)
            taken.update(names)
            taken_paths.update(paths)
        else:
            failures.append(failure)
    return UsableAddons(addons=tuple(passed), failures=tuple(failures))


def failure_text(failure: LoadFailure) -> str:
    """The line that each place of the search prints or logs for a failed add-on."""
    return f"the add-on {failure.name} failed to load: {failure.error}"


def log_failure(failure: LoadFailure) -> None:
    """Log the line of `failure_text` to the runner's error log at ERROR, and the failure's traceback,
    when it has one, at DEBUG. The health step reads no DEBUG line, so the failure keeps one signature."""
    log_runner_error(None, failure_text(failure))
    if failure.traceback:
        append_runner_error_line(
            RunnerErrorLine(project=None, error=f"the traceback of the add-on {failure.name}:\n{failure.traceback}"),
            "DEBUG",
        )


def _name_error(names: list[str], taken: set[str]) -> str | None:
    """Why one of `names` is taken, or None when every name is free."""
    clash = _first_taken_name(names, taken)
    return None if clash is None else f"its command name {clash} is taken"


def _path_error(paths: list[str], taken_paths: set[str]) -> str | None:
    """Why one of `paths` is taken, or None when every path is free."""
    clash = next((path for path in paths if _taken_path(path, taken_paths)), None)
    return None if clash is None else f"its path {clash} is taken"


def _fill_failure(loaded: LoadedAddon) -> LoadFailure | None:
    """The failure of `loaded`, with its traceback, when the `fill_parser` of one of its commands raised
    on a new parser of its own, or None when every fill passed. A trial parser of its own per command
    keeps a failed fill out of the parser of `command_parser()`, so the failed add-on adds nothing."""
    for command in loaded.addon.commands:
        try:
            command.fill_parser(argparse.ArgumentParser(prog=f"yesmerge {command.name}"))
        except Exception as error:  # noqa: BLE001 -- an add-on's failure of any kind leaves the core running
            return LoadFailure(
                name=loaded.name,
                error=f"its command {command.name} failed to fill its parser: {type(error).__name__}: {error}",
                traceback="".join(traceback.format_exception(error)),
            )
    return None


def _first_taken_name(names: list[str], taken: set[str]) -> str | None:
    """The first of `names` that `taken` or an earlier name of `names` holds, or None when every name is free."""
    seen = set(taken)
    for name in names:
        if name in seen:
            return name
        seen.add(name)
    return None


def _taken_path(path: str, taken_paths: set[str]) -> bool:
    """Whether `path` is a path of `taken_paths`, or starts with a prefix of `_TAKEN_PREFIXES` or is a
    mount. The core adds its routes and mounts first, so they would catch the request."""
    return path in taken_paths or path in CORE_MOUNT_PATHS or path.startswith(_TAKEN_PREFIXES)


def add_addon_commands(parser: argparse.ArgumentParser) -> None:
    """Add each command of each usable add-on to `parser`, the parser of `command_parser()`, and print
    each failure on standard error."""
    usable = usable_addons()
    for failure in usable.failures:
        print(f"yesmerge: {failure_text(failure)}", file=sys.stderr)
    commands = _commands_action(parser)
    for loaded in usable.addons:
        for command in loaded.addon.commands:
            command.fill_parser(commands.add_parser(command.name, help=command.help))


def command_names(parser: argparse.ArgumentParser) -> frozenset[str]:
    """The names of the commands of `parser`, the parser of `command_parser()`."""
    return frozenset(_commands_action(parser).choices)


def _commands_action(parser: argparse.ArgumentParser) -> argparse._SubParsersAction[argparse.ArgumentParser]:  # pyright: ignore[reportPrivateUsage] - the one subparsers class
    """The subparsers action of `parser`. argparse names it nowhere else, so the function reads the
    parser's actions."""
    actions = parser._actions  # pyright: ignore[reportPrivateUsage] - argparse lists its subparsers nowhere else
    for action in actions:
        if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage] - the one subparsers class
            return action  # pyright: ignore[reportUnknownVariableType] - argparse types the action loosely
    raise ValueError("the parser has no commands")
