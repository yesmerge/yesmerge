"""A temporary probe: whether the program of `run_until` still runs after the call on Windows, and
whether it ends within the wait of the test. A later commit of this branch removes the file."""

import os
import sys
import time
from collections import Counter
from pathlib import Path

import pytest
from programs import SLEEPER, ends_within, process_runs, python_command

from yesmerge.origins.command import run_until

ROUNDS = 200


@pytest.mark.skipif(sys.platform != "win32", reason="Job objects exist only on Windows")
def test_probe(tmp_path: Path) -> None:
    seen: Counter[str] = Counter()
    longest = 0.0
    for index in range(ROUNDS):
        ids = tmp_path / f"ids{index}"
        source = f"import os, pathlib; pathlib.Path({str(ids)!r}).write_text(str(os.getpid())); {SLEEPER}"

        def is_done(ids: Path = ids) -> bool:
            return ids.exists() and ids.read_text() != ""

        run_until(python_command(source), is_done, 60, stdin="", folder=tmp_path, environment=dict(os.environ))
        pid = int(ids.read_text())
        started = time.monotonic()
        old_assertion = not process_runs(pid)
        new_assertion = ends_within(pid, 5.0)
        longest = max(longest, time.monotonic() - started)
        seen[f"old={old_assertion} new={new_assertion} runs_after_new={process_runs(pid)}"] += 1
    pytest.fail(f"PROBE {dict(seen)} longest={longest:.4f}")
