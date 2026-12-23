import argparse
import json
from pathlib import Path
from textwrap import dedent

import pytest
from duration_groups import DURATIONS_PATH, GroupChoice, file_of, parse_group, split_files

#: Three test files of the inner pytest: two slow ones and a quick one, with two tests each.
SAMPLE_FILES = ("test_slow_one", "test_slow_two", "test_quick")
SAMPLE_TESTS = dedent(
    """
    def test_first():
        pass


    def test_second():
        pass
    """
)
#: The record of the inner pytest: the two slow files must land in different groups.
SAMPLE_RECORD = {"tests/test_slow_one.py": 30.0, "tests/test_slow_two.py": 29.0, "tests/test_quick.py": 1.0}


@pytest.mark.parametrize(
    ("text", "choice"),
    [("1/2", GroupChoice(number=1, count=2)), ("2/2", GroupChoice(number=2, count=2)), ("1/1", GroupChoice(1, 1))],
)
def test_parse_group_reads_k_of_n(text: str, choice: GroupChoice) -> None:
    assert parse_group(text) == choice


@pytest.mark.parametrize("text", ["0/2", "3/2", "1", "1/", "/2", "a/2", "1/2/3", "-1/2"])
def test_parse_group_refuses_a_group_outside_its_count_or_another_form(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError, match="is no group K/N"):
        parse_group(text)


@pytest.mark.parametrize(
    ("durations", "files", "groups"),
    [
        # The longest file goes first, and each next file to the group with the fewest seconds.
        ({"a": 10.0, "b": 6.0, "c": 5.0, "d": 1.0}, ["a", "b", "c", "d"], [{"a", "d"}, {"b", "c"}]),
        # Two files that stand together in the name order end in different groups.
        ({"m1": 8.0, "m2": 8.0, "z": 2.0, "y": 2.0}, ["m1", "m2", "y", "z"], [{"m1", "y"}, {"m2", "z"}]),
        # A file without a record weighs the mean of the records, 6 seconds, and a record of a removed
        # file weighs nothing.
        ({"a": 10.0, "b": 2.0, "gone": 6.0}, ["a", "b", "new"], [{"a"}, {"new", "b"}]),
        # A file that the run collects twice counts once.
        ({"a": 1.0}, ["a", "a"], [{"a"}, set[str]()]),
        ({"a": 1.0, "b": 1.0, "c": 1.0}, ["a", "b", "c"], [{"a"}, {"b"}, {"c"}]),
    ],
)
def test_split_files_gives_each_file_the_longest_first_to_the_group_with_the_fewest_seconds(
    durations: dict[str, float], files: list[str], groups: list[set[str]]
) -> None:
    assert split_files(durations, files, len(groups)) == groups


@pytest.mark.parametrize(
    ("node_id", "file"),
    [
        ("tests/test_gate.py::test_one", "tests/test_gate.py"),
        ("tests/test_gate.py::test_a[x::y]", "tests/test_gate.py"),
    ],
)
def test_file_of_reads_the_file_part_of_a_node_id(node_id: str, file: str) -> None:
    assert file_of(node_id) == file


def _sample_suite(pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch) -> None:
    """The three sample files below `tests` of the inner pytest's root folder, which loads the plugin."""
    pytester.mkdir("tests")
    for name in SAMPLE_FILES:
        pytester.makepyfile(**{f"tests/{name}": SAMPLE_TESTS})
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))


def _run(pytester: pytest.Pytester, *arguments: str) -> pytest.RunResult:
    return pytester.runpytest_subprocess("-p", "duration_groups", "-p", "no:cacheprovider", "-n", "2", *arguments)


def test_the_groups_of_a_split_run_hold_each_test_once_on_several_workers(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sample_suite(pytester, monkeypatch)
    (pytester.path / DURATIONS_PATH).write_text(json.dumps(SAMPLE_RECORD), encoding="utf-8")
    first = _run(pytester, "--test-group=1/2", "-v")
    second = _run(pytester, "--test-group=2/2", "-v")
    first.assert_outcomes(passed=2)
    second.assert_outcomes(passed=4)
    first.stdout.fnmatch_lines_random(["*test_slow_one.py::test_first*", "*test_slow_one.py::test_second*"])
    second.stdout.fnmatch_lines_random(["*test_slow_two.py::test_first*", "*test_quick.py::test_second*"])


def test_a_run_that_stores_the_durations_writes_one_line_per_test_file(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sample_suite(pytester, monkeypatch)
    _run(pytester, "--store-file-durations").assert_outcomes(passed=6)
    record = json.loads((pytester.path / DURATIONS_PATH).read_text(encoding="utf-8"))
    assert sorted(record) == [f"tests/{name}.py" for name in sorted(SAMPLE_FILES)]
    assert all(seconds >= 0 for seconds in record.values())


def test_a_run_that_stores_the_durations_and_runs_no_test_keeps_the_record(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sample_suite(pytester, monkeypatch)
    record = pytester.path / DURATIONS_PATH
    record.write_text(json.dumps(SAMPLE_RECORD), encoding="utf-8")
    assert _run(pytester, "--store-file-durations", "--collect-only").ret == pytest.ExitCode.OK
    assert json.loads(record.read_text(encoding="utf-8")) == SAMPLE_RECORD


def test_a_group_outside_its_count_stops_the_run_with_a_usage_error(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sample_suite(pytester, monkeypatch)
    result = _run(pytester, "--test-group=3/2")
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*'3/2' is no group K/N with 1 <= K <= N, such as 1/2*"])
