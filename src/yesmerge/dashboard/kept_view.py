"""A view that the dashboard keeps between requests, builds again in the background once the view is
old, and edits in place when the server knows the effect of a write."""

import threading
import time
from collections.abc import Callable
from functools import partial
from typing import Protocol

from fastapi import HTTPException

from yesmerge.dashboard.usage_chart import PickedWeek
from yesmerge.models import FrozenModel

#: A kept view at least this many times the `max_age` of `KeptView.poll` old is stale. An open page
#: starts a build once the view is `max_age` old, so a routine build never shows a stale view.
STALE_MULTIPLE_OF_MAX_AGE = 2
#: The start of the name of each thread that builds a kept view.
BUILD_THREAD_PREFIX = "build-"


class KeptPoll(FrozenModel):
    """What an open page polls of a kept view."""

    #: The count of the view's changes, which moves when the view is computed again or edited.
    passes: int
    #: The seconds since the build of the kept view ended.
    age_seconds: float
    #: Whether the kept view is at least `STALE_MULTIPLE_OF_MAX_AGE` times the poll's `max_age` old.
    stale: bool
    #: Whether a build of a newer view runs now.
    updating: bool


class KeptView[View]:
    """A view that `compute` builds, with the time the build ended and the count of changes, which an
    open page polls to learn that the view changed. A request never waits for a build while a view
    is kept. A view older than its age starts a build in a background thread, and the request answers
    the older view. Requests run in threads, so one lock guards the kept view and a second lock lets
    one build run at a time. `clock` gives the seconds of a monotonic clock, such as `time.monotonic`."""

    def __init__(self, compute: Callable[[], View], name: str, clock: Callable[[], float] = time.monotonic) -> None:
        self._compute = compute
        self._name = name
        self._clock = clock
        self._lock = threading.Lock()
        self._building = threading.Lock()
        self._kept: tuple[float, View] | None = None
        #: Set once the first view is kept.
        self._first_kept = threading.Event()
        self._changes = 0
        #: The build that the background thread runs next, and whether the thread runs.
        self._next: Callable[[], View] | None = None
        self._background = False
        #: Each edit since the running build started, with when it was made.
        self._edits: list[tuple[float, Callable[[View], View]]] = []

    def view(self, max_age: float) -> tuple[int, View]:
        """The count of changes and the kept view. A view older than `max_age` seconds starts a build
        in the background. A request that finds no view waits for the first build."""
        with self._lock:
            kept, changes = self._kept, self._changes
            if kept is not None and self._clock() - kept[0] >= max_age and not self._background:
                self._start(self._compute)
        if kept is None:
            return self._first_build()
        return changes, kept[1]

    def poll(self, max_age: float) -> KeptPoll:
        """The count of changes, the kept view's age and whether a build runs. Like `view`, a view
        older than `max_age` seconds starts a build in the background."""
        self.view(max_age)
        with self._lock:
            if self._kept is None:
                raise AssertionError("`view` returned before a view was kept")
            age = self._clock() - self._kept[0]
            return KeptPoll(
                passes=self._changes,
                age_seconds=round(age, 1),
                stale=age >= STALE_MULTIPLE_OF_MAX_AGE * max_age,
                updating=self._background,
            )

    def view_without_wait(self, max_age: float) -> View | None:
        """The kept view, as `view` gives it. A request that finds no view gets None, and starts the
        first build in the background unless a build runs, such as the first build of a request that
        waits for it."""
        with self._lock:
            if self._kept is None:
                if not self._background and not self._building.locked():
                    self._start(self._compute)
                return None
        return self.view(max_age)[1]

    def view_within(self, max_age: float, wait: float) -> View | None:
        """The kept view, as `view_without_wait` gives it, after a wait of at most `wait` seconds for
        the first build. None when the first build has not ended by then."""
        view = self.view_without_wait(max_age)
        if view is None and self._first_kept.wait(wait):
            return self.view(max_age)[1]
        return view

    def kept(self) -> View | None:
        """The kept view, None before the first build ends. Starts no build."""
        with self._lock:
            return None if self._kept is None else self._kept[1]

    def rebuild(self) -> None:
        """Build the view in the background. A build that runs now finishes first, and this build runs
        after it."""
        with self._lock:
            self._start(self._compute)

    def edit(self, change: Callable[[View], View]) -> None:
        """Apply `change` to the kept view now, and to the view of a build that started before this
        call. A write whose effect the server knows shows at once, without a build."""
        with self._lock:
            self._edits.append((self._clock(), change))
            if self._kept is not None:
                self._kept = (self._kept[0], change(self._kept[1]))
                self._changes += 1

    def _start(self, compute: Callable[[], View]) -> None:
        """Hold the lock. The last build asked for runs next."""
        self._next = compute
        if not self._background:
            self._background = True
            threading.Thread(
                target=self._build_in_background, name=f"{BUILD_THREAD_PREFIX}{self._name}", daemon=True
            ).start()

    def _first_build(self) -> tuple[int, View]:
        """The first build. A request that waited while another request built it takes that view."""
        with self._building:
            with self._lock:
                if self._kept is not None:
                    return self._changes, self._kept[1]
            return self._build(self._compute)

    def _build_in_background(self) -> None:
        """Run each build asked for, until none is. A failed build leaves its traceback in the server's
        log, ends the thread and keeps the older view. A build asked for while it ran starts a new thread."""
        finished = False
        try:
            while True:
                with self._lock:
                    compute, self._next = self._next, None
                    if compute is None:
                        self._background = False
                        finished = True
                        return
                with self._building:
                    self._build(compute)
        finally:
            if not finished:
                with self._lock:
                    self._background = False
                    if self._next is not None:
                        self._start(self._next)

    def _build(self, compute: Callable[[], View]) -> tuple[int, View]:
        """Hold the build lock. Builds run one at a time, so each edit before this build started shows
        in what it reads, and each edit after gets applied to its view."""
        started = self._clock()
        view = compute()
        with self._lock:
            for at, change in self._edits:
                if at >= started:
                    view = change(view)
            self._edits.clear()
            self._kept = (self._clock(), view)
            self._first_kept.set()
            self._changes += 1
            return self._changes, view


class OffersWeeks(Protocol):
    """A view of a week that names the weeks that a week list offers."""

    @property
    def weeks(self) -> tuple[PickedWeek, ...]: ...


class KeptWeeks[View: OffersWeeks]:
    """The kept view of each week, by the week's offset from the current week: 0 is the current week,
    -1 the week before. `compute` builds the view of an offset, and `name` starts the name of each
    week's view, such as `usage` for `usage0`."""

    def __init__(self, compute: Callable[[int], View], name: str) -> None:
        self._compute = compute
        self._name = name
        self._weeks: dict[int, KeptView[View]] = {}
        self._lock = threading.Lock()

    def of(self, offset: int) -> KeptView[View]:
        """The kept view of the week `offset` weeks from the current week."""
        with self._lock:
            if offset not in self._weeks:
                self._weeks[offset] = KeptView(partial(self._compute, offset), f"{self._name}{offset}")
            return self._weeks[offset]

    def offered(self, offset: int, max_age: float) -> KeptView[View]:
        """The kept view of a week that the week list offers. Raises 404 for any other week. The view of
        the current week names the offered weeks, so a week that the list does not offer builds no
        view. The list always offers the current week, so the current week skips the check. The caller
        reads the view once, and so starts at most one build of it."""
        if offset != 0 and offset not in {week.offset for week in self.of(0).view(max_age)[1].weeks}:
            raise HTTPException(404, detail=f"the week list offers no week {offset}")
        return self.of(offset)
