"""The rules of a kept view: one build at a time, a request that never waits while a view is kept,
edits replayed onto a build that started before them, and a view stale at twice its age. Then the kept
board of the dashboard over HTTP, over the project of `widget_board`: a build that reads the cached
GitHub copies, the poll of the board's age, and a read that fails."""

import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeGithub
from dashboard_pages import TablePage, build_again, dashboard_client, read_github_again, with_limit_bars
from fastapi import HTTPException
from fastapi.testclient import TestClient

from yesmerge.dashboard import board as dashboard_board
from yesmerge.dashboard import server
from yesmerge.dashboard.board import ProjectBoard, project_board
from yesmerge.dashboard.kept_view import BUILD_THREAD_PREFIX, KeptPoll, KeptView, KeptWeeks
from yesmerge.dashboard.usage_chart import PickedWeek
from yesmerge.models import FrozenModel, Project, YesMergeError
from yesmerge.models.github import OpenPullRequests
from yesmerge.origins import github
from yesmerge.services.github_cache import MERGEABILITY
from yesmerge.store.connection import open_database

#: The `max_age` that each test reads its view with.
MAX_AGE = 30.0
#: The longest a test waits for an event of a build.
WAIT_SECONDS = 10.0
#: The name of the test's kept view, which names the view's build thread.
VIEW_NAME = "test"
#: The age of the saved GitHub copies when the dashboard restarts.
SAVED_AGE = timedelta(minutes=12)


class Clock:
    """A monotonic clock that moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class Source:
    """The data a view builds from. Each build reads `numbers`, and can wait for `release` after the read
    or fail once."""

    def __init__(self) -> None:
        self.numbers: tuple[int, ...] = (40, 41, 42)
        self.builds = 0
        self.read = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.fail_next = False
        self._running = 0
        self.most_running = 0
        self._lock = threading.Lock()

    def build(self) -> tuple[int, ...]:
        with self._lock:
            self.builds += 1
            self._running += 1
            self.most_running = max(self.most_running, self._running)
        try:
            numbers = self.numbers
            self.read.set()
            assert self.release.wait(WAIT_SECONDS)
            if self.fail_next:
                self.fail_next = False
                raise RuntimeError("a bug in the build")
            return numbers
        finally:
            with self._lock:
                self._running -= 1

    def hold(self) -> None:
        """Make the next build wait for `release` after its read."""
        self.read.clear()
        self.release.clear()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def source() -> Source:
    return Source()


@pytest.fixture
def kept(clock: Clock, source: Source) -> KeptView[tuple[int, ...]]:
    return KeptView(source.build, VIEW_NAME, clock)


def wait_for_builds() -> None:
    """Wait until no thread that builds the test's view runs, a thread that a failed build starts included."""
    while threads := [one for one in threading.enumerate() if one.name == f"{BUILD_THREAD_PREFIX}{VIEW_NAME}"]:
        for thread in threads:
            thread.join(WAIT_SECONDS)
            assert not thread.is_alive(), f"{thread.name} did not end in {WAIT_SECONDS} seconds"


def without(number: int) -> Callable[[tuple[int, ...]], tuple[int, ...]]:
    def change(numbers: tuple[int, ...]) -> tuple[int, ...]:
        return tuple(one for one in numbers if one != number)

    return change


def test_the_first_request_waits_for_the_first_build_and_kept_reads_none_before_it(
    kept: KeptView[tuple[int, ...]], source: Source
) -> None:
    assert kept.kept() is None
    assert source.builds == 0
    assert kept.view(MAX_AGE) == (1, (40, 41, 42))
    assert kept.kept() == (40, 41, 42)


@pytest.mark.parametrize(
    ("seconds_later", "builds_and_view"), [(MAX_AGE - 0.1, (1, (40, 41, 42))), (MAX_AGE, (2, (40,)))]
)
def test_a_view_is_kept_for_its_age_then_a_build_runs_in_the_background(  # noqa: PLR0913
    kept: KeptView[tuple[int, ...]],
    clock: Clock,
    source: Source,
    seconds_later: float,
    builds_and_view: tuple[int, tuple[int, ...]],
) -> None:
    kept.view(MAX_AGE)
    source.numbers = (40,)
    clock.now += seconds_later
    assert kept.view(MAX_AGE) == (1, (40, 41, 42))
    wait_for_builds()
    assert (source.builds, kept.view(MAX_AGE)[1]) == builds_and_view


@pytest.mark.parametrize(
    ("seconds_later", "poll"),
    [
        (0.0, KeptPoll(passes=1, age_seconds=0.0, stale=False, updating=False)),
        (MAX_AGE, KeptPoll(passes=1, age_seconds=MAX_AGE, stale=False, updating=True)),
        (2 * MAX_AGE, KeptPoll(passes=1, age_seconds=2 * MAX_AGE, stale=True, updating=True)),
    ],
    ids=["fresh", "old", "stale"],
)
def test_a_poll_answers_the_age_whether_the_view_is_stale_and_whether_a_build_runs(  # noqa: PLR0913
    kept: KeptView[tuple[int, ...]], clock: Clock, source: Source, seconds_later: float, poll: KeptPoll
) -> None:
    kept.view(MAX_AGE)
    source.hold()
    clock.now += seconds_later
    try:
        assert kept.poll(MAX_AGE) == poll
    finally:
        source.release.set()
    wait_for_builds()


def test_a_request_that_waited_for_another_build_takes_its_view_and_builds_run_one_at_a_time(
    kept: KeptView[tuple[int, ...]], source: Source
) -> None:
    source.hold()
    kept.rebuild()
    assert source.read.wait(WAIT_SECONDS)
    answers: list[tuple[int, ...]] = []
    request = threading.Thread(target=lambda: answers.append(kept.view(MAX_AGE)[1]))
    request.start()
    request.join(0.2)
    assert request.is_alive()
    kept.rebuild()
    source.release.set()
    request.join(WAIT_SECONDS)
    wait_for_builds()
    assert answers == [(40, 41, 42)]
    assert (source.builds, source.most_running) == (2, 1)


def test_an_edit_shows_at_once_and_stays_after_a_build_that_read_before_it(
    kept: KeptView[tuple[int, ...]], clock: Clock, source: Source
) -> None:
    kept.view(MAX_AGE)
    source.hold()
    clock.now += MAX_AGE
    kept.view(MAX_AGE)
    assert source.read.wait(WAIT_SECONDS)
    source.numbers = (40, 42)
    kept.edit(without(41))
    assert kept.view(MAX_AGE) == (2, (40, 42))
    source.release.set()
    wait_for_builds()
    assert kept.view(MAX_AGE) == (3, (40, 42))


def test_an_edit_before_a_build_started_is_not_applied_again_to_the_build(
    kept: KeptView[tuple[int, ...]], clock: Clock, source: Source
) -> None:
    kept.view(MAX_AGE)

    def appended(numbers: tuple[int, ...]) -> tuple[int, ...]:
        return (*numbers, 43)

    kept.edit(appended)
    source.numbers = (40, 41, 42, 43)
    clock.now += MAX_AGE
    kept.view(MAX_AGE)
    wait_for_builds()
    assert kept.view(MAX_AGE) == (3, (40, 41, 42, 43))


def test_an_edit_before_the_first_build_changes_no_view(kept: KeptView[tuple[int, ...]]) -> None:
    kept.edit(without(41))
    assert kept.kept() is None


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize(("asked_again", "builds", "view"), [(False, 2, (1, (40, 41, 42))), (True, 3, (2, (40,)))])
def test_a_failed_build_keeps_the_older_view_and_a_build_asked_while_it_ran_still_runs(  # noqa: PLR0913
    kept: KeptView[tuple[int, ...]],
    source: Source,
    asked_again: bool,
    builds: int,
    view: tuple[int, tuple[int, ...]],
) -> None:
    kept.view(MAX_AGE)
    source.hold()
    source.fail_next = True
    kept.rebuild()
    assert source.read.wait(WAIT_SECONDS)
    source.numbers = (40,)
    if asked_again:
        kept.rebuild()
    source.release.set()
    wait_for_builds()
    assert source.builds == builds
    assert kept.view(MAX_AGE) == view
    assert not kept.poll(MAX_AGE).updating


#: The fakes that each test of the kept board runs with.
ON_THE_WIDGET_BOARD = pytest.mark.usefixtures("claude_home", "own_process_table", "machine", "midday_time")


def test_a_read_without_a_wait_starts_the_first_build_once_and_answers_none_until_it_ends(
    kept: KeptView[tuple[int, ...]], source: Source
) -> None:
    source.hold()
    try:
        assert kept.view_without_wait(MAX_AGE) is None
        assert source.read.wait(WAIT_SECONDS)
        assert kept.view_without_wait(MAX_AGE) is None
    finally:
        source.release.set()
    wait_for_builds()
    assert (source.builds, kept.view_without_wait(MAX_AGE)) == (1, (40, 41, 42))


def test_a_read_without_a_wait_starts_no_build_while_a_request_waits_for_the_first_build(
    kept: KeptView[tuple[int, ...]], source: Source
) -> None:
    source.hold()
    waiting = threading.Thread(target=kept.view, args=(MAX_AGE,))
    waiting.start()
    try:
        assert source.read.wait(WAIT_SECONDS)
        assert kept.view_without_wait(MAX_AGE) is None
    finally:
        source.release.set()
    waiting.join(WAIT_SECONDS)
    wait_for_builds()
    assert source.builds == 1


@pytest.mark.parametrize(("seconds_later", "builds"), [(MAX_AGE - 0.1, 1), (MAX_AGE, 2)], ids=["fresh", "old"])
def test_a_read_without_a_wait_answers_the_kept_view_and_an_old_view_starts_a_build(  # noqa: PLR0913 -- pytest passes each parametrized value as its own argument
    kept: KeptView[tuple[int, ...]], clock: Clock, source: Source, seconds_later: float, builds: int
) -> None:
    kept.view(MAX_AGE)
    source.numbers = (40,)
    clock.now += seconds_later
    assert kept.view_without_wait(MAX_AGE) == (40, 41, 42)
    wait_for_builds()
    assert source.builds == builds


#: The `wait` of `view_within` that a held build outlasts.
SHORT_WAIT = 0.05


@pytest.mark.parametrize("released", [True, False], ids=["build-ends-in-the-wait", "build-outlasts-the-wait"])
def test_a_read_within_a_wait_answers_the_first_build_that_ends_in_the_wait_and_none_otherwise(
    kept: KeptView[tuple[int, ...]], source: Source, released: bool
) -> None:
    if not released:
        source.hold()
    try:
        view = kept.view_within(MAX_AGE, WAIT_SECONDS if released else SHORT_WAIT)
    finally:
        source.release.set()
    wait_for_builds()
    assert (view, source.builds) == ((40, 41, 42) if released else None, 1)
    assert kept.view_within(MAX_AGE, SHORT_WAIT) == (40, 41, 42)


class Offered(FrozenModel):
    """A view of a week that names the weeks of the week list."""

    offset: int
    weeks: tuple[PickedWeek, ...]


def picked(offset: int) -> PickedWeek:
    start = datetime(2026, 12, 10, tzinfo=UTC) + offset * timedelta(days=7)
    return PickedWeek(start=start, reset=start + timedelta(days=7), offset=offset)


def test_the_kept_weeks_keep_one_view_per_week_and_refuse_a_week_that_the_list_does_not_offer() -> None:
    built: list[int] = []

    def build(offset: int) -> Offered:
        built.append(offset)
        return Offered(offset=offset, weeks=(picked(0), picked(-1)))

    weeks = KeptWeeks(build, VIEW_NAME)
    assert weeks.offered(-1, MAX_AGE) is weeks.of(-1)
    assert weeks.of(-1).view(MAX_AGE)[1].offset == -1
    with pytest.raises(HTTPException) as refused:
        weeks.offered(-2, MAX_AGE)
    assert (refused.value.status_code, refused.value.detail) == (404, "the week list offers no week -2")
    assert built == [0, -1]


@ON_THE_WIDGET_BOARD
def test_a_build_of_the_board_reads_the_cached_github_copies(
    board_client: TestClient, board_github: FakeGithub, monkeypatch: pytest.MonkeyPatch
) -> None:
    board_client.get("/api/passes")
    reads = board_github.calls.count("open_pull_requests")
    build_again(board_client, monkeypatch)
    assert board_github.calls.count("open_pull_requests") == reads


@ON_THE_WIDGET_BOARD
def test_a_poll_reads_the_kept_boards_age_and_whether_a_newer_board_builds(
    board_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()
    build = project_board

    def held(connection: sqlite3.Connection, project: Project, *, saved_only: bool = False) -> ProjectBoard:
        assert release.wait(5)
        return build(connection, project, saved_only=saved_only)

    kept = board_client.get("/api/passes").json()
    assert (kept["updating"], kept["stale"]) == (False, False)
    assert 0 <= kept["age_seconds"] < server.VIEW_SECONDS
    assert f'data-passes="{kept["passes"]}"' in board_client.get("/board/fragment").text
    monkeypatch.setattr(dashboard_board, "project_board", held)
    kept_seconds = server.VIEW_SECONDS
    monkeypatch.setattr(server, "VIEW_SECONDS", 0.0)
    building = board_client.get("/api/passes").json()
    assert (building["passes"], building["updating"], building["stale"]) == (kept["passes"], True, True)
    assert building["age_seconds"] >= kept["age_seconds"]
    monkeypatch.setattr(server, "VIEW_SECONDS", kept_seconds)
    release.set()
    assert settled_poll(board_client)["passes"] == kept["passes"] + 1


def settled_poll(board_client: TestClient) -> dict[str, object]:
    """The board's poll once no build of the board runs."""
    for _ in range(50):
        poll: dict[str, object] = board_client.get("/api/passes").json()
        if not poll["updating"]:
            return poll
        time.sleep(0.1)
    raise AssertionError("a build of the board never ended")


@ON_THE_WIDGET_BOARD
def test_a_board_whose_read_fails_names_its_problem(board_client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(repo: str, timeout: float) -> OpenPullRequests:
        raise YesMergeError("`gh pr list` exited 1: HTTP 502")

    monkeypatch.setattr(github, "open_pull_requests", unreachable)
    page = board_client.get("/board")
    assert page.status_code == 200
    assert TablePage(page.text, "task-row").texts == ["acme/widget: `gh pr list` exited 1: HTTP 502"]
    assert TablePage(page.text, "task-row").rows == []


@ON_THE_WIDGET_BOARD
def test_a_board_whose_read_fails_after_a_good_read_keeps_the_kept_rows_with_its_problem(
    board_client: TestClient, board_database: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreachable(repo: str, timeout: float) -> OpenPullRequests:
        raise YesMergeError("`gh pr list` exited 1: HTTP 502")

    kept = TablePage(board_client.get("/board").text, "task-row").rows
    assert kept
    monkeypatch.setattr(github, "open_pull_requests", unreachable)
    for _ in range(2):
        read_github_again(board_client, board_database, monkeypatch)
        page = TablePage(board_client.get("/board").text, "task-row")
        assert (page.texts, page.rows) == (["acme/widget: `gh pr list` exited 1: HTTP 502"], kept)


@ON_THE_WIDGET_BOARD
def test_a_restarted_server_shows_the_board_of_the_saved_copies_with_their_age_and_then_reads_github(
    board_client: TestClient,
    board_github: FakeGithub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    kept = TablePage(board_client.get("/board").text, "task-row").rows
    with open_database() as connection:
        connection.execute("UPDATE obs_github SET observed_at = ?", (datetime.now(UTC) - SAVED_AGE,))
    release = threading.Event()
    build = project_board

    def held(connection: sqlite3.Connection, project: Project, *, saved_only: bool = False) -> ProjectBoard:
        assert saved_only or release.wait(WAIT_SECONDS)
        return build(connection, project, saved_only=saved_only)

    monkeypatch.setattr(dashboard_board, "project_board", held)
    calls = len(board_github.calls)
    restarted = with_limit_bars(dashboard_client(server.create_app()))
    saved = restarted.get("/board").text
    assert len(board_github.calls) == calls
    assert TablePage(saved, "task-row").rows == kept
    assert "updated 12 min ago" in saved
    assert "computed " not in saved
    assert restarted.get("/api/passes").json()["updating"]
    release.set()
    settled_poll(restarted)
    read = restarted.get("/board").text
    assert len(board_github.calls) > calls
    assert TablePage(read, "task-row").rows == kept
    assert "updated 12 min ago" not in read
    assert "computed " in read


@ON_THE_WIDGET_BOARD
def test_a_restarted_server_reads_github_for_a_project_that_lacks_a_saved_copy(
    board_client: TestClient, board_github: FakeGithub
) -> None:
    kept = TablePage(board_client.get("/board").text, "task-row").rows
    with open_database() as connection:
        connection.execute("DELETE FROM obs_github WHERE kind = ?", (MERGEABILITY.name,))
    calls = len(board_github.calls)
    restarted = with_limit_bars(dashboard_client(server.create_app()))
    page = restarted.get("/board").text
    assert len(board_github.calls) > calls
    assert TablePage(page, "task-row").rows == kept
    assert "no saved copy" not in page
    assert "computed " in page
