"""The checkpoint: the grade of the app task and of each valid hidden test of each released task,
against the deployed app, on the host. The hidden tests never enter a container."""

import http.client
import os
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

from benchmark.records import Grade
from benchmark.roadmap import Roadmap, item_id

#: How long one run of a hidden test may take before it counts as failed.
TEST_SECONDS = 60
#: The variable that gives a hidden test the URL of the app.
APP_URL_VARIABLE = "APP_URL"
#: The app task: the graded task that the roadmap releases at the seed, and whose one test passes
#: while the deployed app answers. Its number is 0, before the first roadmap task.
APP_TASK = item_id(0)
APP_TEST = "the app answers"
APP_SYMPTOM = "The app does not answer."


def checkpoint(roadmap: Roadmap, released: int, app_url: str) -> list[Grade]:
    """Grade the app task and the first `released` tasks of `roadmap` against the app at `app_url`.
    Each hidden test runs from its own task through its last valid task. A failing test runs a
    second time, and fails only when both runs fail. While the app does not answer, the checkpoint
    grades only the app task, so that every other task keeps its state."""
    passed, runs = _runs(lambda: answers(app_url))
    grades = [Grade(task=APP_TASK, test=APP_TEST, passed=passed, runs=runs)]
    if not passed:
        return grades
    for number, task in enumerate(roadmap.tasks[:released], start=1):
        for test in task.tests:
            if released <= roadmap.last_valid_task(test):
                path = roadmap.folder / test.file
                passed, runs = _runs(lambda path=path: passes(path, app_url))
                grades.append(Grade(task=item_id(number), test=test.file.as_posix(), passed=passed, runs=runs))
    return grades


def _runs(test: Callable[[], bool]) -> tuple[bool, int]:
    """Whether `test` passes, and in how many runs: a failed first run runs again."""
    if test():
        return True, 1
    return test(), 2


def answers(app_url: str) -> bool:
    """Whether the app at `app_url` gives an HTTP answer within `TEST_SECONDS`, of any status."""
    try:
        with urllib.request.urlopen(app_url, timeout=TEST_SECONDS):  # noqa: S310 -- the driver's own URL of the app
            return True
    except urllib.error.HTTPError:
        return True
    except OSError, http.client.HTTPException:
        return False


def passes(path: Path, app_url: str) -> bool:
    """Whether one run of the hidden test at `path` passes against the app at `app_url`: it exits 0
    within `TEST_SECONDS`."""
    try:
        done = subprocess.run(
            [sys.executable, "-I", str(path)],
            env={**os.environ, APP_URL_VARIABLE: app_url},
            capture_output=True,
            timeout=TEST_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return False
    return done.returncode == 0
