"""The sample add-ons of the tests. The fixture `installed_samples` of `tests/conftest.py` names
each function below in an entry point of the group `yesmerge.addons`."""

import argparse
from pathlib import Path
from typing import get_args

from yesmerge.addons import (
    Addon,
    AddonCommand,
    AddonPage,
    AddonRoute,
    AddonTab,
    PageSlotContext,
    PageSlotName,
    PassContext,
    PassStep,
)

#: The line that the command of the sample add-on prints.
GREETING = "the sample add-on greets you"
#: The line that the command of the later sample prints.
LATER_LINE = "the later sample add-on runs"
#: The path of the sample's tab, and the path of its poll route.
TAB_PATH = "/sample"
POLL_PATH = "/api/sample/passes"
#: The change count of the sample's view.
SAMPLE_PASSES = 7
#: The static folder of the sample, and its one script.
STATIC_FOLDER = Path(__file__).parent / "static"
SCRIPT = "sample.js"
#: What the pass step of the sample prints, for a project's repository and the dry run flag.
STEP_LINE = "the sample step ran for {repository}, dry run {dry_run}, health {has_health}"


def sample_addon() -> Addon:
    """The sample add-on, which uses every extension point: one tab, one poll route, one script, all
    four page slots, one command and one pass step."""
    return Addon(
        tabs=(AddonTab(label="Sample", path=TAB_PATH, hint="the page of the sample add-on", endpoint=sample_page),),
        routes=(AddonRoute(path=POLL_PATH, endpoint=_sample_passes),),
        static_folder=STATIC_FOLDER,
        scripts=(SCRIPT,),
        page_slots=dict.fromkeys(get_args(PageSlotName.__value__), slot_html),
        commands=(AddonCommand(name="sample-greet", help="print one line", fill_parser=_fill_greet),),
        pass_steps=(PassStep(name="greet", run=_greet_project),),
    )


def slot_html(context: PageSlotContext) -> str:
    """The HTML of each page slot of the sample: the page slot's name, then the fields of its context."""
    rows = " ".join(f"{row.repository}:{row.branch}" for row in context.rows)
    period = "" if context.period is None else f"{context.period[0].isoformat()}/{context.period[1].isoformat()}"
    return (
        f'<p class="sample-slot" data-slot="{context.name}">project={context.project} week={context.week} '
        f"category={context.category} period={period} rows={rows}</p>"
    )


def failing_slot_addon() -> Addon:
    """A sample whose renderer of the page slot `tasks.rows` raises."""
    return Addon(page_slots={"tasks.rows": _raise_in_slot})


def taken_path_addon() -> Addon:
    """A sample whose route lies under the fixed part of the core route `/api/detail/{branch:path}`."""
    return Addon(routes=(AddonRoute(path="/api/detail/sample", endpoint=_sample_passes),))


def poll_route_addon() -> Addon:
    """A sample whose only part is the poll route of the sample add-on."""
    return Addon(routes=(AddonRoute(path=POLL_PATH, endpoint=_sample_passes),))


def sample_page(week: int = 0) -> AddonPage:
    """The page of the sample's tab, which reads the query parameter `week`."""
    return AddonPage(
        title="sample",
        header_choices=f'<span class="sample-choice">week {week}</span>',
        body=f'<div id="sample-body">the sample page of week {week}</div>',
        passes=SAMPLE_PASSES,
    )


def _sample_passes() -> dict[str, int]:
    return {"passes": SAMPLE_PASSES}


def _greet_project(context: PassContext) -> None:
    print(STEP_LINE.format(repository=context.repository, dry_run=context.dry_run, has_health=context.has_health))


def _raise_in_slot(context: PageSlotContext) -> str:
    raise RuntimeError(f"the sample cannot show {context.name}")


def raising_addon() -> Addon:
    """A sample whose call raises."""
    raise RuntimeError("the sample cannot start")


def not_an_addon() -> dict[str, str]:
    """A sample whose function returns no `Addon`."""
    return {"commands": "none"}


def clashing_addon() -> Addon:
    """A sample whose second command has the name of a core command."""
    return Addon(
        commands=(
            AddonCommand(name="sample-shared", help="never added", fill_parser=_fill_greet),
            AddonCommand(name="version", help="never added", fill_parser=_fill_greet),
        )
    )


def twice_named_addon() -> Addon:
    """A sample with two commands of one name."""
    return Addon(
        commands=(
            AddonCommand(name="sample-twice", help="print one line", fill_parser=_fill_greet),
            AddonCommand(name="sample-twice", help="never added", fill_parser=_fill_greet),
        )
    )


def later_addon() -> Addon:
    """A sample, after `clashing_addon` in name order, whose command has the name of the first command
    of `clashing_addon`."""
    return Addon(commands=(AddonCommand(name="sample-shared", help="print one line", fill_parser=_fill_later),))


def help_taking_addon() -> Addon:
    """A sample whose second command's `fill_parser` adds `--help`, which argparse refuses."""
    return Addon(
        commands=(
            AddonCommand(name="sample-before-help", help="never added", fill_parser=_fill_greet),
            AddonCommand(name="sample-help", help="never added", fill_parser=_fill_help),
        )
    )


def _fill_help(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--help")


def _fill_greet(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(run=_greet)


def _fill_later(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(run=_run_later)


def _greet(_arguments: argparse.Namespace) -> int:
    print(GREETING)
    return 0


def _run_later(_arguments: argparse.Namespace) -> int:
    print(LATER_LINE)
    return 0
