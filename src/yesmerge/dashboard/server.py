"""The dashboard's web server, over FastAPI and uvicorn: the Tasks tab with the detail pane, the
worker log and the row actions, the Usage tab, the Reviews tab and the Terms tab, and the tabs, the
routes, the scripts and the page slots of each usable add-on."""

import logging
import socket
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated, cast, get_args

import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from pydantic import AwareDatetime, ConfigDict, Field, PositiveInt, StringConstraints
from starlette.datastructures import URL
from starlette.middleware.trustedhost import TrustedHostMiddleware

from yesmerge import tool_version
from yesmerge.addons import AddonPage, AddonTab, LoadedAddon, PageSlotContext, TaskRowKey
from yesmerge.cli.addons import log_failure, usable_addons
from yesmerge.cli.approvals import lift_hold_label, mirror_comment
from yesmerge.cli.backlog import drop_issue, finish_step, hold_issue
from yesmerge.cli.board_facts import last_turn, newer_answer, newest_session
from yesmerge.cli.dashboard import HOST
from yesmerge.cli.runner import launch_in
from yesmerge.cli.session_open import (
    SecondSessionError,
    WorkerInATurnError,
    newest_session_of_branch,
    refuse_a_second_session,
    stop_the_live_worker,
)
from yesmerge.config import load_machine_config
from yesmerge.dashboard import step_session
from yesmerge.dashboard.board import (
    ProjectBoard,
    every_project_board,
    kept_through_refusal,
    with_backlog,
    with_page_reads,
)
from yesmerge.dashboard.brief import brief_html, linked_text
from yesmerge.dashboard.graph import task_graph
from yesmerge.dashboard.kept_view import KeptPoll, KeptView, KeptWeeks
from yesmerge.dashboard.limits import choose_daily_cap, daily_cap_bar, limit_bars
from yesmerge.dashboard.review_panel import review_panel
from yesmerge.dashboard.reviews import (
    LINE_HEIGHT,
    LINE_WIDTH,
    REVIEWS_SECONDS,
    ReviewsView,
    category_chips,
    reviews_view,
    shown_facts,
    tile_cards,
)
from yesmerge.dashboard.statuses import GROUPS, BacklogStatus, Status
from yesmerge.dashboard.tasks import (
    GROUP_COLORS,
    GROUP_TITLES,
    MARKS,
    NO_PLAN,
    Filters,
    GroupBy,
    ProjectRows,
    View,
    board_page,
    pane,
    project_rows,
)
from yesmerge.dashboard.usage import Period, UsageWeekView, percent_text, usage_week_view
from yesmerge.dashboard.usage_chart import TICK_SPACING, PickedWeek, UsageChart, coordinate
from yesmerge.domain.approvals import DEFAULT_ITEMS, approvable_items, checked_items, items_text
from yesmerge.domain.backlog import HOLD_LABEL, HUMAN_ACTION_LABEL
from yesmerge.domain.display import cost_text, local_clock, local_clock_seconds, local_time, span_text, tokens_text
from yesmerge.domain.glossary import glossary
from yesmerge.domain.guard.state import DASHBOARD_APPROVE_ROUTE
from yesmerge.domain.kinds import backlog_branch
from yesmerge.domain.review_tiles import CATEGORY_CHOICES, EVERY_CATEGORY, CategoryChoice
from yesmerge.models import MAX_DAILY_CAP, FrozenModel, Project, YesMergeError
from yesmerge.models.approvals import Decision, HumanWords, IssueApproval, NewIssueDecision
from yesmerge.models.github import BacklogIssue, IssueReference, issue_url, pull_url
from yesmerge.models.tier_changes import Tier
from yesmerge.origins import desktop, transcripts
from yesmerge.project import load_project_config
from yesmerge.services.github_cache import BACKLOG_ISSUES, LIVE, GithubCache, Observed, cached, put_copy
from yesmerge.store.approvals import add_issue_decisions
from yesmerge.store.connection import chosen_database_path, creation_time, live_database_chosen, open_database
from yesmerge.store.projects import list_projects
from yesmerge.store.work import leases_of, work_items_of_branch

_FOLDER = Path(__file__).parent
_LOG = logging.getLogger(__name__)
#: How long the server keeps a computed board and the limit bars. A worker moves the board at any time.
VIEW_SECONDS = 30.0
#: How long the Usage tab keeps the view of a week. The sampler adds a reading once per runner pass of
#: 5 minutes.
USAGE_SECONDS = 60.0
#: The most lines of a worker's transcript that the worker log answers.
TRANSCRIPT_TAIL_LINES = 200
#: What a worker log answers for a session without a transcript.
NO_TRANSCRIPT = "no transcript of session {session} is found"
#: The hosts that a request may name. The server answers 400 to any other host, so a web page that
#: points its own hostname at the loopback address reaches no route of the dashboard.
TRUSTED_HOSTS = [HOST, "localhost"]
#: What a writing route answers to a request that no dashboard page sent.
FOREIGN_ORIGIN = "the request came from no page of the dashboard"
#: The words before the title of each page of a dashboard that reads another database than the live one.
TEST_COPY_TITLE_MARK = "[test copy] "
#: How long a stopping server waits for open connections before it closes them.
_GRACEFUL_SHUTDOWN_SECONDS = 5
WeekQuery = Annotated[
    int, Query(alias="week", description="the picked week: 0 is the current week, -1 the week before")
]
_DayQuery = Annotated[
    date | None, Query(alias="day", description="the local day of the picked week that the chart shows")
]
_FromQuery = Annotated[
    AwareDatetime | None, Query(alias="from", description="the start of the period that a drag on the chart picked")
]
_ToQuery = Annotated[
    AwareDatetime | None, Query(alias="to", description="the end of the period that a drag on the chart picked")
]
#: The smallest step of time. The last local day of the week before the picked week is the day of the
#: moment just before the picked week's start.
_INSTANT = timedelta(microseconds=1)
#: The label of the choice of the current week, in the week picker and in the week list.
_THIS_WEEK = "this week"
#: The label of the project list's choice of every project.
ALL_PROJECTS = "all projects"
#: What the page asks the human before it stops a worker that works.
INTERRUPT_QUESTION = (
    "The worker of {branch} is in the middle of a turn or of a job. The stop ends the turn and can end a job "
    "that the turn started, such as a review round or a test run. Stop the worker and open its session?"
)


#: The builders of GitHub addresses, which the board's templates call.
_ADDRESSES = {"pull_url": pull_url, "issue_url": issue_url}
_OneLine = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\r\n]*$")]


def run(listener: socket.socket) -> None:
    """Serve on the bound socket until the process is stopped. The server logs no request line, so
    the dashboard job's log holds only the server's own lines and each launch that Start now runs."""
    config = uvicorn.Config(
        create_app(warm=True), access_log=False, timeout_graceful_shutdown=_GRACEFUL_SHUTDOWN_SECONDS
    )
    uvicorn.Server(config).run(sockets=[listener])


def create_app(*, warm: bool = False) -> FastAPI:
    """The app. With `warm`, the board, the limit bars, the view of the Usage tab and the view of the
    Reviews tab start to build in the background at once, so the first page does not wait for them.
    The app adds the routes of each usable add-on after its own routes, and logs each failed add-on
    to the runner's error log."""
    usable = usable_addons()
    for failure in usable.failures:
        log_failure(failure)
    dashboard = _Dashboard(usable.addons)
    if warm:
        dashboard.boards.rebuild()
        dashboard.limits.rebuild()
        dashboard.usage_weeks.of(0).rebuild()
        dashboard.reviews.rebuild()
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=TRUSTED_HOSTS)
    app.mount("/static", StaticFiles(directory=_FOLDER / "static"), name="static")
    pages: list[tuple[str, Callable[..., object]]] = [
        ("/board", dashboard.board_page),
        ("/board/fragment", dashboard.board_fragment),
        ("/api/detail/{branch:path}", dashboard.detail_pane),
        ("/usage", dashboard.usage_page),
        ("/reviews", dashboard.reviews_page),
        ("/terms", dashboard.terms_page),
    ]
    for path, endpoint in pages:
        app.add_api_route(path, endpoint, response_class=HTMLResponse)
    app.add_api_route("/", lambda: RedirectResponse("/board"))
    app.add_api_route("/inbox", lambda: RedirectResponse("/board?show=needs-you&group_by=next"))
    app.add_api_route("/api/passes", dashboard.passes)
    app.add_api_route("/api/usage/passes", dashboard.usage_passes)
    app.add_api_route("/api/reviews/passes", dashboard.reviews_passes)
    app.add_api_route("/api/worker-log", dashboard.block_log)
    app.add_api_route("/api/worker-log/{branch:path}", dashboard.worker_log)
    actions: list[tuple[str, Callable[..., dict[str, str]]]] = [
        ("/api/backlog/drop", dashboard.drop),
        ("/api/backlog/start", dashboard.start),
        ("/api/backlog/hold", dashboard.hold),
        ("/api/backlog/done", dashboard.mark_step_done),
        (DASHBOARD_APPROVE_ROUTE, dashboard.approve),
        ("/api/session/open", dashboard.open_session),
        ("/api/session/step", dashboard.open_step_session),
        ("/api/reveal", dashboard.reveal_path),
        ("/api/open-in-editor", dashboard.open_in_editor),
    ]
    for path, endpoint in actions:
        app.add_api_route(path, endpoint, methods=["POST"], dependencies=[Depends(_require_own_origin)])
    app.add_api_route(
        "/api/daily-cap",
        dashboard.set_daily_cap,
        methods=["POST"],
        dependencies=[Depends(_require_own_origin)],
        response_class=HTMLResponse,
    )
    for loaded in usable.addons:
        _add_addon_routes(app, dashboard, loaded)
    return app


def _add_addon_routes(app: FastAPI, dashboard: _Dashboard, loaded: LoadedAddon) -> None:
    """Add the page of each tab of the add-on in the page frame and each route of the add-on, as GET,
    and mount the add-on's static folder at `/addons/<name>/static`."""
    for tab in loaded.addon.tabs:
        app.add_api_route(tab.path, dashboard.framed(tab.endpoint), methods=["GET"], response_class=HTMLResponse)
    for route in loaded.addon.routes:
        app.add_api_route(route.path, route.endpoint, methods=["GET"])
    if loaded.addon.static_folder is not None:
        app.mount(_static_path(loaded.name), StaticFiles(directory=loaded.addon.static_folder))


def _row_keys(every: ProjectRows) -> tuple[TaskRowKey, ...]:
    """The repository and the branch of each row of `every`, the rows of the shown projects."""
    return tuple(TaskRowKey(repository=row.repo, branch=row.branch) for _, rows in every for row in rows)


def _tab_count(loaded: LoadedAddon, tab: AddonTab) -> int:
    """The number beside the label of the add-on's tab, or 0, which the tab bar leaves out, when the tab
    has no count or its count raises."""
    if tab.count is None:
        return 0
    try:
        return tab.count()
    except Exception:  # noqa: BLE001 -- an add-on's failure of any kind leaves the page whole
        _LOG.exception("the add-on %s failed to count for the tab %s", loaded.name, tab.path)
        return 0


def _slot_html(loaded: LoadedAddon, context: PageSlotContext) -> str:
    """The HTML of the add-on's renderer of the page slot `context.name`, or one line when it raises."""
    try:
        return loaded.addon.page_slots[context.name](context)
    except Exception:  # noqa: BLE001 -- an add-on's failure of any kind leaves the page whole
        _LOG.exception("the add-on %s failed to show the page slot %s", loaded.name, context.name)
        return f'<p class="error-line">{escape(f"the add-on {loaded.name} failed to show this part")}</p>'


def _static_path(addon_name: str) -> str:
    """The path at which the dashboard serves the static folder of the add-on."""
    return f"/addons/{addon_name}/static"


def page_templates(folder: Path | None = None) -> Jinja2Templates:
    """The templates of the dashboard's pages, with the filters that they call, such as `local_time`.
    An add-on's `folder` comes first, so its own templates can include the dashboard's."""
    templates = Jinja2Templates(directory=[*([] if folder is None else [folder]), _FOLDER / "templates"])
    templates.env.filters.update(
        local_time=_local_time,
        clock=_clock,
        duration=_duration,
        tokens=tokens_text,
        cost_text=cost_text,
        percent=percent_text,
        brief=brief_html,
        linked=linked_text,
        px=coordinate,
    )
    return templates


def _require_own_origin(request: Request) -> None:
    """Refuse a writing request whose `Origin` header names no page of the dashboard itself. A browser
    sets the header on each POST, and a page cannot change it, so a page of another site gets 403.
    The host check has already refused any untrusted host, so the origin `http://<the request's host>`
    is the dashboard's own. The check proves nothing about a client outside a browser: `curl` gets
    403 without the header, and passes with a matching one."""
    if request.headers.get("origin") != f"http://{request.headers.get('host')}":
        raise HTTPException(status.HTTP_403_FORBIDDEN, FOREIGN_ORIGIN)


class _Message(FrozenModel):
    """A request's body or a response. FastAPI reads or writes it, and pydantic warns about a model it
    builds late there."""

    model_config = ConfigDict(frozen=True, defer_build=False)


class _Issues(_Message):
    repository: str
    numbers: tuple[PositiveInt, ...]


class _Step(_Message):
    """The issue of the human's step on which the Claude desktop app opens a new session."""

    repository: str
    number: PositiveInt


class _DailyCap(_Message):
    repository: str
    cap: Annotated[int, Field(ge=0, le=MAX_DAILY_CAP)]


class _Drop(_Issues):
    reason: _OneLine


class _Approval(_Issues):
    """The issues that the human approves on the dashboard, and the items of the tier-human list that
    the yes covers."""

    items: tuple[int, ...]


class _WorkerLog(_Message):
    """The readable tail of a worker's transcript, or why there is none."""

    lines: tuple[str, ...] = ()
    error: str | None = None


#: The id of a session or of a subagent, which the reader of transcripts joins into a path. A dot or
#: a slash could name a file outside the transcripts' folder.
_TranscriptId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]+$")]


class _Block(_Message):
    """The block of the Usage tab whose transcript lines a click asks for: its session, its subagent
    or None for the session's own lines, and its start and end."""

    session: _TranscriptId
    agent: _TranscriptId | None = None
    start: AwareDatetime
    end: AwareDatetime


class _ProjectPath(_Message):
    path: Path


class _SessionToOpen(_Message):
    """The branch whose session the Claude desktop app opens."""

    repository: str
    branch: str
    #: The human confirmed the stop of a worker in the middle of a turn or of a job.
    interrupt: bool = False


class _DaySteps(FrozenModel):
    """The addresses of the Usage tab's chart of one day: the day before, the day after and the
    whole week. A step is None when no offered week holds that day."""

    previous: str | None
    next: str | None
    week: str


class _TestCopy(FrozenModel):
    """The database that a dashboard reads in place of the machine's live database, such as a copy that
    a stage-D check serves: its path, and the moment at which the file system created the file, when
    the file system keeps it."""

    path: Path
    made_at: datetime | None


def _test_copy() -> _TestCopy | None:
    """The database that the dashboard reads, or None when it reads the machine's live database."""
    if live_database_chosen():
        return None
    path = chosen_database_path()
    return _TestCopy(path=path, made_at=creation_time(path))


class ChoiceLink(FrozenModel):
    """One choice of the project list, of the week list or of the week picker: its words, the address of the page
    that shows it, and whether the page shows it now."""

    label: str
    url: str
    current: bool


def _all_boards(kept: KeptView[tuple[ProjectBoard, ...]]) -> tuple[ProjectBoard, ...]:
    """The board of every project, as `every_project_board` reads it. A project whose new board names a
    problem keeps its kept board, as `kept_through_refusal` says. While no board is kept, such as after
    the server starts, the boards come from the saved GitHub copies in about a second, and a build that
    reads GitHub follows once a board came from them."""
    boards = kept.kept()
    if boards is None:
        first = every_project_board(saved_only=True)
        if any(board.saved_at is not None for board in first):
            kept.rebuild()
        return first
    kept_by_project = {board.project.id: board for board in boards}
    return tuple(kept_through_refusal(kept_by_project.get(board.project.id), board) for board in every_project_board())


class _Starts:
    """The Start now of each backlog issue since the server started, by project and issue: those
    that run, and the refusal of each that failed. A launch that succeeded leaves its lease, which the
    Tasks tab reads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[tuple[int, int]] = set()
        self._refusals: dict[tuple[int, int], str] = {}

    def statuses(self, project_id: int) -> dict[int, BacklogStatus]:
        starting = BacklogStatus(status=Status(label="Running", group="running", detail="starting"), starting=True)
        with self._lock:
            refused = {
                number: BacklogStatus(status=Status(label="Waits", group="waiting", detail=f"refused: {refusal}"))
                for (project, number), refusal in self._refusals.items()
                if project == project_id
            }
            return refused | {number: starting for project, number in self._running if project == project_id}

    def start(self, project: Project, number: int) -> None:
        """Launch a worker on the issue's branch in a thread, unless a launch of the issue runs. A
        launch runs as long as stage A takes, so the request that asks for it does not wait."""
        key = (project.id, number)
        with self._lock:
            if key in self._running:
                return
            self._running.add(key)
            self._refusals.pop(key, None)
        threading.Thread(target=self._launch, args=(project, number), name=f"start-{number}", daemon=True).start()

    def _launch(self, project: Project, number: int) -> None:
        """An error that is not a refusal leaves its traceback in the server's log."""
        refusal = "the launch stopped on an error that the dashboard's log shows"
        try:
            launch_in(project.primary_checkout, backlog_branch(number), None)
            refusal = None
        except YesMergeError as error:
            refusal = str(error)
        finally:
            with self._lock:
                self._running.discard((project.id, number))
                if refusal is not None:
                    self._refusals[(project.id, number)] = refusal


class _Dashboard:
    def __init__(self, addons: Sequence[LoadedAddon] = ()) -> None:
        #: The usable add-ons, in name order.
        self.addons = tuple(addons)
        #: The kept view of each week of the Usage tab, by the week's offset.
        self.usage_weeks: KeptWeeks[UsageWeekView] = KeptWeeks(
            lambda offset: usage_week_view(load_machine_config(), offset), "usage"
        )
        self.boards: KeptView[tuple[ProjectBoard, ...]] = KeptView(lambda: _all_boards(self.boards), "boards")
        self.limits = KeptView(lambda: limit_bars(load_machine_config(), datetime.now(UTC)), "limits")
        self.reviews: KeptView[ReviewsView] = KeptView(lambda: reviews_view(load_machine_config()), "reviews")
        self.starts = _Starts()
        #: One backlog action at a time, so the backlogs they read reach the kept board in order.
        self.backlog_writes = threading.Lock()
        #: One save of a daily cap at a time, so the kept bars show the cap that the database holds.
        self.daily_cap_writes = threading.Lock()
        self.templates = page_templates()
        # Jinja types its globals by its own default globals only. Every template reads the add-ons, for
        # their tabs and their scripts, and the Tasks list gives each row a cell when an add-on fills
        # the page slot `tasks.rows`.
        template_globals = cast("dict[str, object]", self.templates.env.globals)
        template_globals["addons"] = self.addons
        template_globals["addon_static_path"] = _static_path
        template_globals["addon_tab_count"] = _tab_count
        template_globals["addon_cells"] = any("tasks.rows" in loaded.addon.page_slots for loaded in self.addons)
        # Every page marks a dashboard on another database than the live one, so that the human does
        # not read its old rows as the live state.
        test_copy = _test_copy()
        template_globals["test_copy"] = test_copy
        template_globals["title_mark"] = "" if test_copy is None else TEST_COPY_TITLE_MARK

    def framed(self, endpoint: Callable[..., AddonPage]) -> Callable[..., HTMLResponse]:
        """The endpoint of an add-on's tab: FastAPI calls `endpoint` with the request's parameters, as a
        dependency, and the page frame wraps the `AddonPage` that it returns. The frame's header holds
        the limit bars, the tabs, the page's header choices and its change count."""

        def page(request: Request, shown: Annotated[AddonPage, Depends(endpoint)]) -> HTMLResponse:
            project = request.query_params.get("project", "")
            context = {
                "page": shown,
                "header_choices": Markup(shown.header_choices),  # noqa: S704 -- the add-on runs with the user's full rights
                "body": Markup(shown.body),  # noqa: S704 -- the add-on runs with the user's full rights
                "current_tab": request.url.path,
                **self._header_context(project, *([] if shown.read_at is None else [shown.read_at])),
                **_tab_links(project),
                "version": tool_version(),
            }
            return self.templates.TemplateResponse(request, "addon_page.html", context)

        return page

    def page_slot(self, context: PageSlotContext) -> Markup:
        """The HTML of each add-on's renderer of the page slot `context.name`, in name order. A renderer
        that raises is logged with its traceback, and shows one line in its place."""
        filling = [loaded for loaded in self.addons if context.name in loaded.addon.page_slots]
        return Markup("".join(_slot_html(loaded, context) for loaded in filling))  # noqa: S704 -- the add-on runs with the user's full rights

    def board_page(self, request: Request, filters: Annotated[Filters, Query()]) -> HTMLResponse:
        return self.templates.TemplateResponse(request, "board.html", self._board_context(filters))

    def board_fragment(self, request: Request, filters: Annotated[Filters, Query()]) -> HTMLResponse:
        """The header and the list, which an open page reads again when the board changed."""
        return self.templates.TemplateResponse(request, "_page_body.html", self._board_context(filters))

    def passes(self) -> KeptPoll:
        """The count of the board's changes, the kept board's age, and whether a newer board builds."""
        return self.boards.poll(VIEW_SECONDS)

    def usage_passes(self, offset: WeekQuery = 0) -> KeptPoll:
        """The count of the changes of the picked week's view, the kept view's age, and whether a newer
        view builds. The Usage tab polls it as the Tasks tab polls `passes`."""
        return self.usage_weeks.offered(offset, USAGE_SECONDS).poll(USAGE_SECONDS)

    def reviews_passes(self) -> KeptPoll:
        """As `usage_passes`, at the age of the Reviews tab."""
        return self.reviews.poll(REVIEWS_SECONDS)

    def detail_pane(self, request: Request, branch: str, repository: str) -> HTMLResponse:
        found = pane(self._shown_board(repository), branch)
        if found is None:
            raise HTTPException(404, detail="the board shows no such row")
        work_item = None if found.facts is None else found.facts.work_item
        with open_database() as connection:
            reviews = None if work_item is None else review_panel(connection, work_item.id)
        row = TaskRowKey(repository=repository, branch=branch)
        slot = self.page_slot(PageSlotContext(name="tasks.detail", project=repository, rows=(row,)))
        context = {"pane": found, "reviews": reviews, "addon_slot": slot, **_ADDRESSES}
        return self.templates.TemplateResponse(request, "_detail.html", context)

    def worker_log(self, branch: str, repository: str) -> _WorkerLog:
        """The readable tail of the transcript of the session of the branch's newest lease that has one."""
        project = _project(repository)
        session = newest_session_of_branch(project, branch)
        if session is None:
            return _WorkerLog(error=f"no session of {branch} is on record")
        try:
            tail = transcripts.readable_tail(session, TRANSCRIPT_TAIL_LINES)
        except YesMergeError as error:
            return _WorkerLog(error=str(error))
        if not tail:
            return _WorkerLog(error=NO_TRANSCRIPT.format(session=session))
        return _log_of(tail)

    def block_log(self, block: Annotated[_Block, Query()]) -> _WorkerLog:
        """The readable lines of a block of the Usage tab: of its session or its subagent, from its start
        up to its end."""
        try:
            tail = transcripts.readable_tail(
                block.session, TRANSCRIPT_TAIL_LINES, (block.start, block.end), block.agent
            )
        except YesMergeError as error:
            return _WorkerLog(error=str(error))
        if tail:
            return _log_of(tail)
        if not transcripts.transcript_files(block.session):
            return _WorkerLog(error=NO_TRANSCRIPT.format(session=block.session))
        source = (
            f"session {block.session}" if block.agent is None else f"subagent {block.agent} of session {block.session}"
        )
        return _WorkerLog(error=f"no readable line of {source} lies in the block's time")

    def drop(self, payload: _Drop) -> dict[str, str]:
        return self._backlog_writes(
            payload, lambda repo, timeout, number: drop_issue(repo, timeout, number, payload.reason), _closed
        )

    def hold(self, payload: _Issues) -> dict[str, str]:
        """Record a hold on each issue, which stops each PR under the issue, then add the label `hold`,
        so that the runner starts no worker on it, and post the comment that mirrors the hold. A failed
        label write keeps the hold, the answer says that the label is missing, and the page lists the issue
        without the label."""
        rows = _decided(payload, "hold", ())
        unlabelled: set[int] = set()

        def held(repo: str, timeout: float, number: int) -> str:
            try:
                said = hold_issue(repo, timeout, number)
            except YesMergeError as error:
                unlabelled.add(number)
                said = f"the hold of {repo}#{number} stands, and the label {HOLD_LABEL} is missing: {error}"
            row = rows.get(number)
            return "; ".join(_said((said, None if row is None else mirror_comment(repo, row, timeout))))

        return self._backlog_writes(payload, held, lambda issue, written: _held(issue, written - unlabelled))

    def approve(self, payload: _Approval) -> dict[str, str]:
        """Record the human's yes on each issue, covering the items of the payload, then remove the label
        `hold` and post the comment that mirrors the yes. A failed label write keeps the yes, and the page
        lists the issue with the label. An item outside the approvable items answers 422, and nothing is
        written."""
        try:
            items = checked_items(payload.items)
        except YesMergeError as error:
            raise HTTPException(422, detail=str(error)) from error
        rows = _decided(payload, "yes", items)
        labelled: set[int] = set()

        def approved(repo: str, timeout: float, number: int) -> str:
            kept = lift_hold_label(repo, number, timeout)
            if kept is not None:
                labelled.add(number)
            said = f"approved {repo}#{number}, covering {items_text(items)}"
            return "; ".join(_said((said, kept, mirror_comment(repo, rows[number], timeout))))

        return self._backlog_writes(payload, approved, lambda issue, written: _unheld(issue, written - labelled))

    def mark_step_done(self, payload: _Issues) -> dict[str, str]:
        """Close each issue of a step that only the human can do as completed. An issue that the kept
        backlog does not list with the label `human-action` is refused, and nothing is closed."""
        self._refuse_other_issues_than_steps(_project(payload.repository), payload.numbers)
        return self._backlog_writes(payload, finish_step, _closed)

    def _refuse_other_issues_than_steps(self, project: Project, numbers: Sequence[int]) -> None:
        """Answer 404 when the kept backlog lists one of the issues without the label `human-action`, or not
        at all."""
        steps = {
            item.issue.number
            for item in self._kept_board(project.repo).backlog
            if HUMAN_ACTION_LABEL in item.issue.labels
        }
        others = [number for number in numbers if number not in steps]
        if others:
            detail = (
                f"the backlog lists no issue {others} with the label {HUMAN_ACTION_LABEL}; refresh the page and retry"
            )
            raise HTTPException(404, detail=detail)

    def start(self, payload: _Issues) -> dict[str, str]:
        """Start a worker on each issue. An issue that the kept backlog does not list is refused."""
        project = _project(payload.repository)
        listed = {item.issue.number for item in self._kept_board(project.repo).backlog}
        missing = [number for number in payload.numbers if number not in listed]
        if missing:
            raise HTTPException(404, detail=f"the backlog lists no issue {missing}; refresh the page and retry")
        for number in payload.numbers:
            self.starts.start(project, number)
        return {"status": "starting"}

    def set_daily_cap(self, request: Request, payload: _DailyCap) -> HTMLResponse:
        """Keep the daily cap that the human typed, and answer the project's new daily-cap bar. The edit
        of the boards changes no board: it moves their count of changes, so an open Tasks tab reads again
        which issues the cap holds."""
        project = _project(payload.repository)
        with self.daily_cap_writes:
            try:
                with open_database() as connection:
                    choose_daily_cap(connection, project, payload.cap)
                    bar = daily_cap_bar(connection, project, datetime.now(UTC))
            except YesMergeError as error:
                raise HTTPException(500, detail=str(error)) from error
            self.limits.edit(lambda bars: bars.with_daily_cap_bar(bar))
        self.boards.edit(lambda boards: boards)
        return self.templates.TemplateResponse(request, "_limit_bar.html", {"bar": bar})

    def open_session(self, payload: _SessionToOpen) -> dict[str, str]:
        """Answer the address at which the Claude desktop app opens the branch's session. The app
        cannot resume a session while a background worker of the session lives, so a live worker is
        stopped first, as the session list reads at this moment and not as the page last showed.
        A worker in a turn or on a job is stopped only with `interrupt`, and answers 409 without.
        While another interactive session works in the branch's worktree, the route stops no worker
        and answers 423, also with `interrupt`."""
        project = _project(payload.repository)
        session = _session_to_open(project, payload.branch)
        if session is None:
            raise HTTPException(404, detail=f"no session of {payload.branch} is on record")
        _refuse_a_second_session(project, session, payload.branch)
        stopped = _stop_the_live_worker(project, session, payload)
        if stopped:
            self.boards.rebuild()
        return {"status": "stopped" if stopped else "not running", "url": desktop.resume_url(session)}

    def open_step_session(self, payload: _Step) -> dict[str, str]:
        """Open a session on the issue of the human's step in the Claude desktop app, as
        `step_session.open_session` says. The status is `started` for a session whose first turn is done,
        and `unsent` for a session in which the human confirms the folder and sends the prompt."""
        project = _project(payload.repository)
        self._refuse_other_issues_than_steps(project, (payload.number,))
        step = IssueReference(repo=project.repo, number=payload.number)
        try:
            return {"status": step_session.open_session(step, project.primary_checkout)}
        except YesMergeError as error:
            raise HTTPException(502, detail=str(error)) from error

    def reveal_path(self, payload: _ProjectPath) -> dict[str, str]:
        """Show the path selected in the file manager, when it lies under a project's primary
        checkout or worktrees folder."""
        target = _existing_project_path(payload.path)
        machine = load_machine_config()
        _run_desktop_action(lambda: desktop.reveal_path(target, machine.call_timeout_seconds))
        return {"status": "ok"}

    def open_in_editor(self, payload: _ProjectPath) -> dict[str, str]:
        """Open the folder in the machine's editor, when it lies under a project's primary checkout or
        worktrees folder."""
        target = _existing_project_path(payload.path)
        machine = load_machine_config()
        _run_desktop_action(
            lambda: desktop.open_in_editor(target, machine.editor.command, machine.call_timeout_seconds)
        )
        return {"status": "ok"}

    def usage_page(  # noqa: PLR0913 -- FastAPI reads each query parameter from its own argument
        self,
        request: Request,
        project: str = "",
        offset: WeekQuery = 0,
        day: _DayQuery = None,
        start: _FromQuery = None,
        end: _ToQuery = None,
    ) -> Response:
        """The chart of the whole machine in the picked week, with the week list in the header, and the
        page slot `usage.below_chart` under it. The chart shows the whole week, or the picked `day` of
        the week with the steps to the day before and after. The page slot gets the period from `start`
        to `end` that a drag on the chart picked, or the chart's span up to now for a day, or no period
        for the whole week. The page drops a `start` or an `end` outside the chart's span. A week
        without a sample has no chart, so a day of that week, such as the step after the last day of
        the week before, opens the whole week. The chosen project changes no figure of the chart, so
        the tab offers no project list. The project that another tab chose still picks the daily-cap
        bars, and the links to the other tabs carry it. The header holds the count of the kept view's
        changes, which the open page polls."""
        passes, view = self.usage_weeks.offered(offset, USAGE_SECONDS).view(USAGE_SECONDS)
        require_registered(project, _registered_repositories())
        chart, steps = view.chart, None
        if day is not None:
            if chart is None:
                return RedirectResponse(tab_url("/usage", project=project, week=offset))
            chart = chart.day_chart(day)
            if chart is None:
                raise HTTPException(404, detail=f"the chart of the picked week has no day {day}")
            steps = _day_steps(view, day, project)
        reach = _reach(view, chart)
        selection = _selection(reach, start, end)
        shown_period = selection or (reach if day is not None else None)
        context = {
            "view": view,
            "passes": passes,
            "chart": chart,
            "day_steps": steps,
            "selection": selection,
            "shown_period": shown_period,
            "whole_span_url": tab_url("/usage", project=project, week=offset, day=day.isoformat() if day else ""),
            "day_url": partial(_usage_day_url, project, offset),
            "tick_spacing": TICK_SPACING,
            "addon_slot": self.page_slot(
                PageSlotContext(
                    name="usage.below_chart",
                    project=project,
                    week=offset,
                    period=None if shown_period is None else (shown_period.start, shown_period.end),
                )
            ),
            **self._header_context(project, view.computed_at),
            "week_links": week_links(view.weeks, offset, lambda week: tab_url("/usage", project=project, week=week)),
            **_tab_links(project),
            "version": tool_version(),
        }
        return self.templates.TemplateResponse(request, "usage.html", context)

    def reviews_page(
        self, request: Request, project: str = "", category: CategoryChoice = EVERY_CATEGORY
    ) -> HTMLResponse:
        """The verdict tiles of the chosen category, for the chosen project or for every project, with
        the row of category chips over them and the page slot `reviews.below_tiles` under them. The
        chosen category stays in the page's address. The header holds the count of the view's changes,
        which the open page polls."""
        passes, view = self.reviews.view(REVIEWS_SECONDS)
        repositories = [one.repo for one in view.projects] + [problem.repo for problem in view.problems]
        require_registered(project, repositories)
        facts = shown_facts(view, project)
        context = {
            "view": view,
            "passes": passes,
            "category": category,
            "chips": category_chips(facts),
            "chip_urls": {choice: tab_url("/reviews", project=project, category=choice) for choice in CATEGORY_CHOICES},
            "cards": tile_cards(view, facts, category),
            "addon_slot": self.page_slot(
                PageSlotContext(name="reviews.below_tiles", project=project, category=category)
            ),
            "line_width": LINE_WIDTH,
            "line_height": LINE_HEIGHT,
            "problems": tuple(problem for problem in view.problems if project in ("", problem.repo)),
            "project_links": project_links(
                sorted(repositories), project, lambda repo: tab_url("/reviews", project=repo, category=category)
            ),
            **self._header_context(project, view.read_at),
            **_tab_links(project),
            "version": tool_version(),
        }
        return self.templates.TemplateResponse(request, "reviews.html", context)

    def terms_page(self, request: Request, project: str = "") -> HTMLResponse:
        """The glossary of the *Terms* sections of the standards, the skills, the prompts and the
        `docs/architecture.md` of every registered project. The chosen project changes no entry, so the tab
        offers no project list. The project still picks the daily-cap bars, and the links to the other tabs
        carry it. A project that is not registered is not found."""
        with open_database() as connection:
            registered = list_projects(connection)
        require_registered(project, [one.repo for one in registered])
        projects = [(one.repo, one.primary_checkout) for one in registered]
        context = {
            "entries": glossary(projects),
            **self._header_context(project),
            **_tab_links(project),
            "version": tool_version(),
        }
        return self.templates.TemplateResponse(request, "terms.html", context)

    def _board_context(self, filters: Filters) -> dict[str, object]:
        """What the board's page shows: the boards of the chosen project, or of every project. The
        choice of a project clears the plan filter, because a plan belongs to one project."""
        passes, kept = self.boards.view(VIEW_SECONDS)
        repositories = [board.project.repo for board in kept]
        require_registered(filters.project, repositories)
        with open_database() as connection:
            boards = [
                with_page_reads(connection, board, self.starts.statuses(board.project.id))
                for board in kept
                if filters.project in ("", board.project.repo)
            ]
        every = project_rows(boards, datetime.now(UTC))
        page = board_page(every, filters)
        rows_slot = PageSlotContext(name="tasks.rows", project=filters.project, rows=_row_keys(every))
        return {
            "page": page,
            "addon_slot": self.page_slot(rows_slot),
            "graph": task_graph(every, filters) if filters.view == "graph" else None,
            "passes": passes,
            "filters": filters,
            **_tab_links(filters.project),
            "project_links": project_links(
                repositories, filters.project, lambda repo: _board_url(filters, project=repo, plan="")
            ),
            "clear_url": _board_url(
                Filters(project=filters.project, group_by=filters.group_by, view=filters.view, done=filters.done)
            ),
            "show_urls": {show: _board_url(filters, show=show) for show in ("", *GROUPS, *MARKS)},
            "group_by_urls": {group_by: _board_url(filters, group_by=group_by) for group_by in get_args(GroupBy)},
            "view_urls": {view: _board_url(filters, view=view) for view in get_args(View)},
            "done_urls": {done: _board_url(filters, done=done) for done in (False, True)},
            "tiers": get_args(Tier),
            "editor_name": load_machine_config().editor.name,
            "group_colors": GROUP_COLORS,
            "group_titles": GROUP_TITLES,
            **self._header_context(filters.project, *(board.facts.now for board in boards)),
            "saved_age": _saved_age(boards),
            "no_plan": NO_PLAN,
            "approvable_items": approvable_items(),
            "default_items": DEFAULT_ITEMS,
            "version": tool_version(),
            **_ADDRESSES,
        }

    def _header_context(self, project: str, *read_at: datetime) -> dict[str, object]:
        """The machine's limit bars, the daily-cap bars of the chosen `project`, and the moment of the
        oldest data that a tab shows: the limit bars and each moment of `read_at`, or now when the tab
        shows neither. No page waits for the first build of the bars: until it ends, the header shows
        no bar."""
        limits = self.limits.view_without_wait(VIEW_SECONDS)
        if limits is None:
            return {"machine_bars": (), "daily_cap_bars": (), "computed_at": min(read_at, default=datetime.now(UTC))}
        return {
            "machine_bars": limits.machine_bars,
            "daily_cap_bars": limits.daily_cap_bars_of(project),
            "computed_at": min([limits.computed_at, *read_at]),
        }

    def _kept_board(self, repository: str) -> ProjectBoard:
        """The kept board of the project of `repository`. Raises 404 when no project has it."""
        board = next((one for one in self.boards.view(VIEW_SECONDS)[1] if one.project.repo == repository), None)
        if board is None:
            raise HTTPException(404, detail=f"no project of {repository} is registered")
        return board

    def _shown_board(self, repository: str) -> ProjectBoard:
        board = self._kept_board(repository)
        with open_database() as connection:
            return with_page_reads(connection, board, self.starts.statuses(board.project.id))

    def _backlog_writes(
        self,
        payload: _Issues,
        write: Callable[[str, float, int], str],
        settle: Callable[[BacklogIssue, frozenset[int]], BacklogIssue | None],
    ) -> dict[str, str]:
        """Write each issue in turn, then read the backlog again from GitHub and put it in the kept
        board, so the page lists it as it is now. GitHub's list of open issues can lag a write by a
        few seconds, so `settle` gives each issue of the list as the write left it, or None for an
        issue that the write closed. The settled list also replaces the cached copy that the next
        build reads. A board that a refused read emptied holds no `config` and takes no backlog, so a
        build of the board starts instead. A failed write stops the rest, starts a build of the board and
        answers 502 with the error."""
        project = _project(payload.repository)
        timeout = load_machine_config().call_timeout_seconds
        with self.backlog_writes:
            try:
                done = [write(project.repo, timeout, number) for number in payload.numbers]
                with open_database() as connection:
                    cache = GithubCache(connection, project, timeout)
                    read = cached(cache, BACKLOG_ISSUES, "", LIVE)
                    written = frozenset(payload.numbers)
                    issues = [settled for issue in read.answer if (settled := settle(issue, written)) is not None]
                    put_copy(cache, BACKLOG_ISSUES, "", Observed(issues, read.observed_at))
            except YesMergeError as error:
                self.boards.rebuild()
                raise HTTPException(502, detail=str(error)) from error
            self.boards.edit(
                lambda boards: tuple(
                    with_backlog(one, issues) if one.project.id == project.id and one.config is not None else one
                    for one in boards
                )
            )
            if self._kept_board(project.repo).config is None:
                self.boards.rebuild()
        return {"status": "; ".join(done)}


def _closed(issue: BacklogIssue, written: frozenset[int]) -> BacklogIssue | None:
    """The issue of a list read after a close, None when the write closed it."""
    return None if issue.number in written else issue


def _decided(payload: _Issues, decision: Decision, items: tuple[int, ...]) -> dict[int, IssueApproval]:
    """Record the dashboard's yes or hold on the issues of the payload in one transaction, and answer
    each written row by its issue's number. The row carries no words, no session and the time of the
    request. A refused write answers 500, and nothing is written."""
    now = datetime.now(UTC)
    request = NewIssueDecision(
        message=HumanWords(said_at=now, words="", said_in_session=""),
        project_id=_project(payload.repository).id,
        issue_numbers=payload.numbers,
        decision=decision,
        items=items,
        source="dashboard",
        recorded_at=now,
    )
    try:
        with open_database() as connection:
            rows = add_issue_decisions(connection, [request])
    except YesMergeError as error:
        raise HTTPException(500, detail=f"nothing was recorded: {error}") from error
    return {row.issue_number: row for row in rows}


def _said(lines: Sequence[str | None]) -> list[str]:
    """The lines of one issue's write that say something."""
    return [line for line in lines if line is not None]


def _unheld(issue: BacklogIssue, written: frozenset[int]) -> BacklogIssue:
    """The issue of a list read after a yes, without the label `hold` when the yes approved it."""
    if issue.number not in written:
        return issue
    return issue.model_copy(update={"labels": tuple(label for label in issue.labels if label != HOLD_LABEL)})


def _held(issue: BacklogIssue, written: frozenset[int]) -> BacklogIssue:
    """The issue of a list read after a hold, with the label `hold` when the write held it."""
    if issue.number not in written or HOLD_LABEL in issue.labels:
        return issue
    return issue.model_copy(update={"labels": (*issue.labels, HOLD_LABEL)})


def _project(repository: str) -> Project:
    with open_database() as connection:
        found = next((project for project in list_projects(connection) if project.repo == repository), None)
    if found is None:
        raise HTTPException(404, detail=f"no project of {repository} is registered")
    return found


def _session_to_open(project: Project, branch: str) -> str | None:
    """The session that `BranchFacts.session_to_open` names for the branch's newest work item: the
    session of the item's newer answer, or else the session of `newest_session_of_branch`."""
    with open_database() as connection:
        items = work_items_of_branch(connection, project.id, branch)
        if not items:
            return None
        leases = leases_of(connection, items[-1].id)
        answer = newer_answer(connection, items[-1], leases, last_turn(leases))
        return newest_session(leases) if answer is None else answer.said_in_session


def _log_of(tail: Sequence[transcripts.TailLine]) -> _WorkerLog:
    """The lines of a readable tail, each with its local time to the second and its speaker."""
    return _WorkerLog(lines=tuple(f"{local_clock_seconds(line.at)}  {line.speaker:<6}  {line.text}" for line in tail))


def _refuse_a_second_session(project: Project, session_id: str, branch: str) -> None:
    """Refuse as `refuse_a_second_session` does. A live session beside `session_id` answers 423 with the
    words that name it, because the page asks to confirm a stop on 409. A read that fails answers 502
    with the failure."""
    try:
        refuse_a_second_session(project, branch, session_id)
    except SecondSessionError as error:
        raise HTTPException(status.HTTP_423_LOCKED, detail=str(error)) from error
    except YesMergeError as error:
        raise HTTPException(502, detail=str(error)) from error


def _stop_the_live_worker(project: Project, session_id: str, asked: _SessionToOpen) -> bool:
    """Stop the live worker as `stop_the_live_worker` does. A worker that works answers 409 with
    `INTERRUPT_QUESTION` unless the human confirmed the stop. A read or a stop that fails answers 502
    with the failure."""
    try:
        return stop_the_live_worker(project, session_id, interrupt=asked.interrupt)
    except WorkerInATurnError as error:
        raise HTTPException(409, detail=INTERRUPT_QUESTION.format(branch=asked.branch)) from error
    except YesMergeError as error:
        raise HTTPException(502, detail=str(error)) from error


def _existing_project_path(path: Path) -> Path:
    """The resolved path, when it exists under a project's primary checkout or worktrees folder."""
    target = path.expanduser().resolve()
    with open_database() as connection:
        projects = list_projects(connection)
    if not any(target.is_relative_to(root) for project in projects for root in _roots(project)):
        raise HTTPException(400, detail="the path lies under no project's primary checkout or worktrees folder")
    if not target.exists():
        raise HTTPException(404, detail=f"{target} does not exist")
    return target


def _run_desktop_action(action: Callable[[], None]) -> None:
    """Run the action, and answer its failure as a 502 that names the failure."""
    try:
        action()
    except YesMergeError as error:
        raise HTTPException(502, detail=str(error)) from error


def _roots(project: Project) -> tuple[Path, Path]:
    """The folders under which the board's desktop actions accept a path: the primary checkout and
    the worktrees folder."""
    checkout = project.primary_checkout
    return checkout.resolve(), load_project_config(checkout).project.worktrees_folder(checkout).resolve()


def require_registered(project: str, repositories: Sequence[str]) -> None:
    """Refuse a chosen project that is not registered. An empty choice is every project."""
    if project and project not in repositories:
        raise HTTPException(404, detail=f"no project of {project} is registered")


def _registered_repositories() -> list[str]:
    with open_database() as connection:
        return [project.repo for project in list_projects(connection)]


def project_links(repositories: Sequence[str], chosen: str, url_of: Callable[[str], str]) -> tuple[ChoiceLink, ...]:
    """The choices of the project list: every project, then each registered repository, each with the
    address that `url_of` gives its choice. Empty while one project is registered, so the list stays hidden."""
    if len(repositories) <= 1:
        return ()
    return tuple(
        ChoiceLink(label=repo or ALL_PROJECTS, url=url_of(repo), current=repo == chosen) for repo in ("", *repositories)
    )


def week_links(weeks: Sequence[PickedWeek], offset: int, week_url: Callable[[int], str]) -> tuple[ChoiceLink, ...]:
    """The choices of the week list, one per offered week, whose address `week_url` gives. The week
    `offset` is the current choice."""
    return tuple(
        ChoiceLink(
            label=f"from {local_time(offered.start)}" if offered.closed else _THIS_WEEK,
            url=week_url(offered.offset),
            current=offered.offset == offset,
        )
        for offered in weeks
    )


def tab_url(path: str, **given: str | int) -> str:
    """The address of `path` with the `given` parameters, each empty or zero parameter left out."""
    return str(URL(path).include_query_params(**{name: value for name, value in given.items() if value}))


def _reach(view: UsageWeekView, chart: UsageChart | None) -> Period:
    """The span of the chart up to the moment that `view` was computed, or the week up to then without a
    chart. The span of a day after that moment ends where it starts, so the day shows no row."""
    week = view.week
    start, end = (week.start, week.reset) if chart is None else (chart.span.start, chart.span.end)
    return Period(start=start, end=max(start, min(end, view.computed_at)))


def _selection(reach: Period, start: datetime | None, end: datetime | None) -> Period | None:
    """The period from `start` to `end` that a drag on the chart picked. A moment outside `reach` is
    dropped, and the period then starts or ends with `reach`. None when both moments are dropped, or
    when the period is empty."""
    kept_start, kept_end = (
        moment if moment is not None and reach.start <= moment <= reach.end else None for moment in (start, end)
    )
    if kept_start is None and kept_end is None:
        return None
    period = Period(start=kept_start or reach.start, end=kept_end or reach.end)
    return period if period.start < period.end else None


def _usage_day_url(project: str, offset: int, day: date) -> str:
    """The address of the Usage tab's chart of `day` in the week `offset` weeks from the current week."""
    return tab_url("/usage", project=project, week=offset, day=day.isoformat())


def _day_steps(view: UsageWeekView, day: date, project: str) -> _DaySteps:
    """The steps from the chart of `day` in the view's week. A step past the first or the last day of
    the week goes to the nearest day of the week beside it, when the week list offers that week."""
    week, chart = view.week, view.chart
    if chart is None:
        raise ValueError("a week without a chart has no day to step from")
    offset = week.offset
    offered = {offered_week.offset for offered_week in view.weeks}
    first, last = chart.days[0].day, chart.days[-1].day
    previous, after = None, None
    if day > first:
        previous = _usage_day_url(project, offset, day - timedelta(days=1))
    elif offset - 1 in offered:
        previous = _usage_day_url(project, offset - 1, (week.start - _INSTANT).astimezone().date())
    if day < last:
        after = _usage_day_url(project, offset, day + timedelta(days=1))
    elif offset + 1 in offered:
        after = _usage_day_url(project, offset + 1, week.reset.astimezone().date())
    return _DaySteps(previous=previous, next=after, week=tab_url("/usage", project=project, week=offset))


def _tab_links(project: str) -> dict[str, str]:
    """The address of each tab, which carries the chosen project, and the chosen project, which the
    links of the add-on tabs carry."""
    return {
        "chosen_project": project,
        "tasks_url": _board_url(Filters(project=project)),
        "usage_url": tab_url("/usage", project=project),
        "reviews_url": tab_url("/reviews", project=project),
        "terms_url": tab_url("/terms", project=project),
    }


def _board_url(filters: Filters, **changes: object) -> str:
    """The board's address with the filters and the changes, each filter at its default left out."""
    changed = filters.model_copy(update=changes)
    defaults = Filters()
    parameters = {
        name: "1" if value is True else value
        for name, value in changed.model_dump().items()
        if value != getattr(defaults, name)
    }
    return str(URL("/board").include_query_params(**parameters))


def _local_time(moment: datetime | None) -> str:
    return "—" if moment is None else local_time(moment)


def _saved_age(boards: Sequence[ProjectBoard]) -> timedelta | None:
    """The age of the oldest saved GitHub copies that a board of `boards` was built from, None when every
    board read GitHub."""
    saved = [board.saved_at for board in boards if board.saved_at is not None]
    return datetime.now(UTC) - min(saved) if saved else None


def _clock(moment: datetime | None) -> str:
    """The local time, with the date when the day is not today."""
    return "—" if moment is None else local_clock(moment, datetime.now(UTC))


def _duration(span: timedelta | None) -> str:
    """`34 min`, `3 h 9 min` or `4 d 3 h`."""
    return "" if span is None else span_text(span, 2)
