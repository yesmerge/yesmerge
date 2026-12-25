"""The checkpoint: the grade of each valid hidden test of each released task, against the deployed
app, on the host. The hidden tests never enter a container."""

import os
import subprocess
import sys
from pathlib import Path

from benchmark.records import Grade
from benchmark.roadmap import Roadmap, item_id

#: How long one run of a hidden test may take before it counts as failed.
TEST_SECONDS = 60
#: The variable that gives a hidden test the URL of the app.
APP_URL_VARIABLE = "APP_URL"


def checkpoint(roadmap: Roadmap, released: int, app_url: str) -> list[Grade]:
    """Grade the first `released` tasks of `roadmap` against the app at `app_url`. Each hidden test
    runs from its own task through its last valid task. A failing test runs a second time, and fails
    only when both runs fail."""
    grades: list[Grade] = []
    for number, task in enumerate(roadmap.tasks[:released], start=1):
        for test in task.tests:
            if released <= roadmap.last_valid_task(test):
                passed, runs = _runs(roadmap.folder / test.file, app_url)
                grades.append(Grade(task=item_id(number), test=test.file.as_posix(), passed=passed, runs=runs))
    return grades


def _runs(path: Path, app_url: str) -> tuple[bool, int]:
    """Whether the hidden test at `path` passes, and in how many runs: a failed first run runs again."""
    if passes(path, app_url):
        return True, 1
    return passes(path, app_url), 2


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
