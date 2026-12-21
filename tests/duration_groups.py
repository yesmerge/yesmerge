"""Split the test files into groups of about equal recorded duration, so that each of several machines
runs one group. The CI runs the Windows tests on two machines this way, because the Windows job ends
last in most runs.

`--test-group=K/N` keeps the tests of group K of N. The plugin splits by test file, not by test,
because a record of one line per file stays small and readable. `tests/file_durations.json` below the
root folder of the run holds the recorded seconds of each test file. The split gives each file, the
longest first, to the group with the fewest recorded seconds so far. A file without a record weighs
the mean of the records. Each worker of pytest-xdist splits the same collection, and the split sorts
the files, so every worker keeps the same tests.

`--store-file-durations` writes the record of the files that the run ran, from the seconds of setup,
call and teardown of each test. With pytest-xdist, the main process writes the record. Write the
record on the Windows machines of the CI, because a record of macOS split the Windows halves into
runs of 11 and 9 minutes:

1. In a temporary commit of a PR, add `--store-file-durations` to the step "Run the tests" of
   `.github/workflows/tests.yml`, and add a step that prints `tests/file_durations.json`.
2. Join the two printed records into `tests/file_durations.json`, and drop the temporary lines."""

import argparse
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from statistics import mean

import pytest
from pydantic import TypeAdapter

#: The record of the seconds of each test file, below the root folder of the run.
DURATIONS_PATH = Path("tests/file_durations.json")
#: The places of the seconds in the record: tenths of a second.
RECORD_DIGITS = 1
#: The record: the seconds of each test file, such as `{"tests/test_gate.py": 12.3}`.
RECORD = TypeAdapter(dict[str, float])


@dataclass(frozen=True)
class GroupChoice:
    """Group `number` of `count` groups, counted from 1."""

    number: int
    count: int


def parse_group(text: str) -> GroupChoice:
    """The group that `K/N` names, such as `1/2`."""
    number, slash, count = text.partition("/")
    if not (slash and number.isdecimal() and count.isdecimal() and 1 <= int(number) <= int(count)):
        raise argparse.ArgumentTypeError(f"{text!r} is no group K/N with 1 <= K <= N, such as 1/2")
    return GroupChoice(number=int(number), count=int(count))


def split_files(durations: Mapping[str, float], files: Iterable[str], count: int) -> list[set[str]]:
    """The files in `count` groups of about equal recorded seconds. The record must hold one file or
    more, because a file without a record weighs the mean of the records."""
    unique = set(files)
    unrecorded = mean(durations.values())
    weights = {file: durations.get(file, unrecorded) for file in unique}
    groups: list[set[str]] = [set() for _ in range(count)]
    totals = [0.0] * count
    for file in sorted(unique, key=lambda file: (-weights[file], file)):
        lightest = totals.index(min(totals))
        groups[lightest].add(file)
        totals[lightest] += weights[file]
    return groups


def file_of(node_id: str) -> str:
    """The test file of a test, such as `tests/test_gate.py`, which pytest writes with `/` also on
    Windows."""
    return node_id.split("::", 1)[0]


class DurationRecorder:
    """Sums the seconds of each test file of the run, and writes them as the record at the end."""

    def __init__(self, path: Path) -> None:
        self.path: Path = path
        self.seconds: defaultdict[str, float] = defaultdict(float)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        self.seconds[file_of(report.nodeid)] += report.duration

    def pytest_sessionfinish(self) -> None:
        # A run that ran no test, such as a run with `--collect-only`, keeps the record as it is.
        if not self.seconds:
            return
        record = {file: round(seconds, RECORD_DIGITS) for file, seconds in sorted(self.seconds.items())}
        self.path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("duration groups")
    group.addoption(
        "--test-group",
        type=parse_group,
        metavar="K/N",
        help=f"run only group K of N groups of test files of about equal recorded duration, by {DURATIONS_PATH}",
    )
    group.addoption(
        "--store-file-durations",
        action="store_true",
        help=f"write {DURATIONS_PATH} from the seconds of each test file of this run",
    )


def pytest_configure(config: pytest.Config) -> None:
    # A worker of pytest-xdist has `workerinput`, and its reports reach the main process too.
    if config.getoption("store_file_durations") and not hasattr(config, "workerinput"):
        config.pluginmanager.register(DurationRecorder(config.rootpath / DURATIONS_PATH), "duration-recorder")


# The split runs after the mark expression deselected its tests, so that only the selected files weigh.
@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    choice: GroupChoice | None = config.getoption("test_group")
    if choice is None:
        return
    durations = RECORD.validate_json((config.rootpath / DURATIONS_PATH).read_bytes())
    kept_files = split_files(durations, (file_of(item.nodeid) for item in items), choice.count)[choice.number - 1]
    config.hook.pytest_deselected(items=[item for item in items if file_of(item.nodeid) not in kept_files])
    items[:] = [item for item in items if file_of(item.nodeid) in kept_files]
