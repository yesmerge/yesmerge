"""A temporary probe: how long a process of an ended Job object still runs on Windows. A later commit
of this branch removes the file."""

import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest
from programs import SLEEPER, process_runs, python_command

from yesmerge.origins import job_objects
from yesmerge.origins.command import close_group, end_group, join_group, new_group

ROUNDS = 200


@pytest.mark.skipif(sys.platform != "win32", reason="Job objects exist only on Windows")
def test_probe(tmp_path: Path) -> None:
    seen: Counter[str] = Counter()
    empty_after: list[float] = []
    gone_after: list[float] = []
    for index in range(ROUNDS):
        ids = tmp_path / f"ids{index}"
        source = f"import os, pathlib; pathlib.Path({str(ids)!r}).write_text(str(os.getpid())); {SLEEPER}"
        command = python_command(source)
        process = subprocess.Popen(command, env=dict(os.environ), **new_group(own_session=True))
        group = join_group(process, command)
        while not (ids.exists() and ids.read_text()):
            time.sleep(0.01)
        pid = int(ids.read_text())
        assert group.job is not None
        end_group(group)
        process.wait()
        started = time.monotonic()
        active = job_objects.active_processes(group.job)
        runs = process_runs(pid)
        seen[f"launcher={pid != process.pid} after-wait active={active} runs={runs}"] += 1
        while job_objects.active_processes(group.job) > 0:
            time.sleep(0.001)
        empty_after.append(time.monotonic() - started)
        seen[f"once-empty runs={process_runs(pid)}"] += 1
        while process_runs(pid):
            time.sleep(0.001)
        gone_after.append(time.monotonic() - started)
        close_group(group, wait_until=None)
    pytest.fail(f"PROBE {dict(seen)} empty_max={max(empty_after):.4f} gone_max={max(gone_after):.4f}")
