"""The add-on interface: what an add-on adds to YesMerge, and the search for the installed add-ons.
This module is the one module whose names a community add-on may use, and the one module that
promises them stability, except where a docstring marks a name unstable.

An add-on is a Python package that names one entry point in the group `yesmerge.addons`. The
entry point's name is the add-on's name. Its object is a function without arguments that returns
an `Addon`. An add-on runs with the user's full rights."""

import argparse
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Self

from pydantic import DirectoryPath, Field, model_validator

from yesmerge.models import FrozenModel

if TYPE_CHECKING:
    from yesmerge.cli.gate import GateRun

#: The entry point group in which each add-on names its function.
ENTRY_POINT_GROUP = "yesmerge.addons"
#: The path pattern of a tab and of a route of the dashboard.
_PATH_PATTERN = r"^/"

#: The named places in the core's pages where an add-on's renderer puts HTML: the end of the Tasks
#: list, the place in a row's detail pane under what the row asks the human or its status, the place
#: under the chart of the Usage tab, and the place under the five score tiles of the Reviews tab.
type PageSlotName = Literal["tasks.rows", "tasks.detail", "usage.below_chart", "reviews.below_tiles"]


class AddonPage(FrozenModel):
    """What the endpoint of a tab's path returns: the title, the HTML of the header choices, such as a
    project list and week links, the HTML of the page body, and the change count of the add-on's
    view, which the page's poll compares. `read_at` is the moment of the oldest data of the body, and
    None when the body holds no data that was read before the request."""

    title: str
    header_choices: str = ""
    body: str
    passes: int
    read_at: datetime | None = None


class AddonRoute(FrozenModel):
    """A route of the dashboard, which answers GET only: its path and its endpoint, a FastAPI endpoint
    function, which returns what FastAPI sends, such as a dict for a JSON answer."""

    path: str = Field(pattern=_PATH_PATTERN)
    endpoint: Callable[..., object]


class AddonTab(FrozenModel):
    """A tab of the dashboard, which answers GET only: its label, its path, the hint of its link, and
    its endpoint, a FastAPI endpoint function that returns an `AddonPage`. The core puts the page in
    the page frame. The tab bar lists the tabs of the add-ons in name order, before the Terms tab.
    `count` returns the number that the tab bar shows beside the label, such as the count of unread
    reports. The tab bar shows no number for 0 and for a tab without `count`. Each page of the
    dashboard calls `count`, so it must return fast."""

    label: str = Field(min_length=1)
    path: str = Field(pattern=_PATH_PATTERN)
    hint: str
    endpoint: Callable[..., AddonPage]
    count: Callable[[], int] | None = None


class TaskRowKey(FrozenModel):
    """A row of the Tasks tab: its repository, such as `owner/name`, and its branch."""

    repository: str
    branch: str


class PageSlotContext(FrozenModel):
    """What a page slot's renderer gets. `project` is the chosen project, empty for every project.
    `week` is the offset of the shown week, 0 for the current week. `period` is the start and the end
    of a day or of a drag on the Usage tab's chart, and None for the whole week. `category` is the chosen category of the Reviews tab. `rows` are the rows of the projects
    that the Tasks tab shows, before its filters, or the one row of a detail pane. A field that the
    page slot's page does not show stays at its default."""

    name: PageSlotName
    project: str = ""
    week: int = 0
    period: tuple[datetime, datetime] | None = None
    category: str = ""
    rows: tuple[TaskRowKey, ...] = ()


#: A page slot's renderer: the HTML that the page shows in the page slot.
type PageSlotRenderer = Callable[[PageSlotContext], str]


@dataclass(frozen=True)
class PassContext:
    """What a pass step gets: the repository and the primary checkout of the project, the time of the
    step, whether the pass is a dry run, the call timeout, and whether the project's `yesmerge.toml`
    has a `[health]` section. A dry run writes nothing and prints what the step would do.
    `gate_run` is unstable: the core's `GateRun` of the project's pass."""

    repository: str
    primary_checkout: Path
    now: datetime
    dry_run: bool
    call_timeout: float
    has_health: bool
    gate_run: GateRun


class PassStep(FrozenModel):
    """A last step of the runner's pass of each project: its name, and its function. A failure of the
    step is printed and logged, and never fails the pass or the next step."""

    name: str = Field(min_length=1)
    run: Callable[[PassContext], None]


class AddonCommand(FrozenModel):
    """One command of an add-on, such as `yesmerge weekly-report`. `fill_parser` adds the command's
    arguments to its parser, and sets the parser's default `run`, by `parser.set_defaults(run=...)`.
    `run` is a function of the parsed arguments that returns the exit status."""

    name: str = Field(min_length=1)
    help: str
    fill_parser: Callable[[argparse.ArgumentParser], None]


class Addon(FrozenModel):
    """What one add-on adds to YesMerge, one field per extension point. Each field defaults to empty.
    The core serves `static_folder` at `/addons/<name>/static/`, and each core page loads each file
    of `scripts` from there, after its own scripts. A `static_folder` that is no folder fails the
    add-on's load, so the dashboard starts without the add-on."""

    tabs: tuple[AddonTab, ...] = ()
    routes: tuple[AddonRoute, ...] = ()
    static_folder: DirectoryPath | None = None
    scripts: tuple[str, ...] = ()
    page_slots: dict[PageSlotName, PageSlotRenderer] = Field(default_factory=dict[PageSlotName, PageSlotRenderer])
    commands: tuple[AddonCommand, ...] = ()
    pass_steps: tuple[PassStep, ...] = ()

    @model_validator(mode="after")
    def _scripts_have_a_folder(self) -> Self:
        if self.scripts and self.static_folder is None:
            raise ValueError("an add-on with scripts needs a static folder")
        return self


class LoadedAddon(FrozenModel):
    """An add-on whose entry point loaded: its name, the version of its distribution, and its `Addon`."""

    name: str
    version: str
    addon: Addon


class LoadFailure(FrozenModel):
    """An add-on that the core runs without: its name, why it failed to load, and the traceback of
    the exception that failed the load, empty when no exception failed it."""

    name: str
    error: str
    traceback: str = ""


class InstalledAddons(FrozenModel):
    """The result of the search: the loaded add-ons and the load failures, each in name order."""

    addons: tuple[LoadedAddon, ...] = ()
    failures: tuple[LoadFailure, ...] = ()


@cache
def installed_addons() -> InstalledAddons:
    """Unstable. Load each entry point of `ENTRY_POINT_GROUP`, in name order, once per process. The
    core can still drop a loaded add-on, so `yesmerge.cli.addons.usable_addons` gives the add-ons that
    the core runs. An exception of `entry_points` itself propagates."""
    results = [
        _load(entry_point)
        for entry_point in sorted(entry_points(group=ENTRY_POINT_GROUP), key=lambda entry_point: entry_point.name)
    ]
    return InstalledAddons(
        addons=tuple(result for result in results if isinstance(result, LoadedAddon)),
        failures=tuple(result for result in results if isinstance(result, LoadFailure)),
    )


def _load(entry_point: EntryPoint) -> LoadedAddon | LoadFailure:
    """Load one add-on. The load fails when the load or the call of its function raises, when the
    function returns no `Addon`, or when the entry point names no distribution."""
    try:
        addon = entry_point.load()()
        if not isinstance(addon, Addon):
            return LoadFailure(
                name=entry_point.name, error=f"its function returned a {type(addon).__name__}, not an Addon"
            )
        if entry_point.dist is None:
            return LoadFailure(name=entry_point.name, error="its entry point names no distribution")
        return LoadedAddon(name=entry_point.name, version=entry_point.dist.version, addon=addon)
    except Exception as error:  # noqa: BLE001 -- an add-on's failure of any kind leaves the core running
        return LoadFailure(
            name=entry_point.name,
            error=f"{type(error).__name__}: {error}",
            traceback="".join(traceback.format_exception(error)),
        )
