"""The search for add-ons, the check of their command names, their commands and their doctor lines."""

from collections.abc import Callable
from importlib.metadata import EntryPoint

import pytest
from conftest import SAMPLE_ADDON_VERSION
from runner_error_lines import runner_errors
from sample_addon import GREETING, LATER_LINE

from yesmerge import addons
from yesmerge.addons import LoadFailure
from yesmerge.cli import main
from yesmerge.cli.addons import log_failure, usable_addons

InstallSamples = Callable[..., None]


@pytest.mark.usefixtures("connection")
def test_a_command_of_an_addon_runs_from_the_command_line(
    installed_samples: InstallSamples, capsys: pytest.CaptureFixture[str]
) -> None:
    installed_samples(sample="sample_addon")
    assert main(["sample-greet"]) == 0
    output = capsys.readouterr()
    assert output.out == f"{GREETING}\n"
    assert output.err == ""


def test_a_core_command_never_searches(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def searched(group: str) -> None:
        raise AssertionError(f"a core command searched the group {group}")

    monkeypatch.setattr(addons, "entry_points", searched)
    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip()


@pytest.mark.parametrize(
    ("function", "error"),
    [
        ("raising_addon", "RuntimeError: the sample cannot start"),
        ("not_an_addon", "its function returned a dict, not an Addon"),
        ("missing_function", "AttributeError: module 'sample_addon' has no attribute 'missing_function'"),
    ],
)
def test_an_addon_that_fails_to_load_adds_nothing(installed_samples: InstallSamples, function: str, error: str) -> None:
    installed_samples(broken=function, sample="sample_addon")
    usable = usable_addons()
    assert [loaded.name for loaded in usable.addons] == ["sample"]
    assert [(failure.name, failure.error) for failure in usable.failures] == [("broken", error)]


@pytest.mark.parametrize(
    ("function", "traceback_end"),
    [
        (
            "raising_addon",
            '\n    raise RuntimeError("the sample cannot start")\nRuntimeError: the sample cannot start\n',
        ),
        ("help_taking_addon", "conflicting option string: --help\n"),
        ("not_an_addon", ""),
    ],
)
def test_a_load_failure_keeps_a_traceback_only_when_the_load_raises(
    installed_samples: InstallSamples, function: str, traceback_end: str
) -> None:
    installed_samples(broken=function)
    [failure] = usable_addons().failures
    assert failure.traceback.endswith(traceback_end)
    assert failure.traceback.startswith("Traceback (most recent call last):\n") == bool(traceback_end)


@pytest.mark.parametrize(
    ("traceback", "logged"),
    [
        ("", [(None, "the add-on broken failed to load: OSError: gone", "ERROR")]),
        (
            "Traceback (most recent call last):\nOSError: gone\n",
            [
                (None, "the add-on broken failed to load: OSError: gone", "ERROR"),
                (
                    None,
                    "the traceback of the add-on broken:\nTraceback (most recent call last):\nOSError: gone\n",
                    "DEBUG",
                ),
            ],
        ),
    ],
)
def test_a_failure_logs_its_traceback_at_debug_only_when_it_has_one(
    traceback: str, logged: list[tuple[str | None, str, str]]
) -> None:
    log_failure(LoadFailure(name="broken", error="OSError: gone", traceback=traceback))
    assert runner_errors() == logged


def test_an_entry_point_without_a_distribution_fails_to_load(monkeypatch: pytest.MonkeyPatch) -> None:
    def without_distribution(group: str) -> tuple[EntryPoint, ...]:
        return (EntryPoint(name="loose", value="sample_addon:sample_addon", group=group),)

    monkeypatch.setattr(addons, "entry_points", without_distribution)
    assert addons.installed_addons().failures == (
        LoadFailure(name="loose", error="its entry point names no distribution"),
    )


def test_the_search_runs_once_per_process(installed_samples: InstallSamples) -> None:
    installed_samples(sample="sample_addon")
    assert addons.installed_addons() is addons.installed_addons()


@pytest.mark.usefixtures("connection")
def test_an_addon_with_a_taken_command_name_adds_none_of_its_commands(
    installed_samples: InstallSamples, capsys: pytest.CaptureFixture[str]
) -> None:
    """The clashing sample's second command names the core command `version`. Only an add-on that
    passed reserves its names, so the later sample may take the clashing sample's first name."""
    installed_samples(clashing="clashing_addon", later="later_addon", raising="raising_addon")
    assert main(["sample-shared"]) == 0
    output = capsys.readouterr()
    assert output.out == f"{LATER_LINE}\n"
    assert output.err.splitlines() == [
        "yesmerge: the add-on raising failed to load: RuntimeError: the sample cannot start",
        "yesmerge: the add-on clashing failed to load: its command name version is taken",
    ]
    assert main(["version"]) == 0
    assert capsys.readouterr().err == ""


HELP_FILL_FAILURE = (
    "its command sample-help failed to fill its parser: "
    "ArgumentError: argument --help: conflicting option string: --help"
)


@pytest.mark.usefixtures("connection")
def test_an_addon_whose_fill_raises_adds_none_of_its_commands(
    installed_samples: InstallSamples, capsys: pytest.CaptureFixture[str]
) -> None:
    """The first command of the help-taking sample fills its parser, and the second raises. The
    command line still runs the other add-on and prints the help, without either command of the
    help-taking sample."""
    installed_samples(helping="help_taking_addon", sample="sample_addon")
    assert [(failure.name, failure.error) for failure in usable_addons().failures] == [("helping", HELP_FILL_FAILURE)]
    assert main(["sample-greet"]) == 0
    output = capsys.readouterr()
    assert output.out == f"{GREETING}\n"
    assert output.err == f"yesmerge: the add-on helping failed to load: {HELP_FILL_FAILURE}\n"
    with pytest.raises(SystemExit) as help_exit:
        main(["--help"])
    assert help_exit.value.code == 0
    help_text = capsys.readouterr().out
    assert "sample-greet" in help_text
    assert "sample-before-help" not in help_text
    assert "sample-help" not in help_text


def test_an_addon_that_passed_reserves_its_command_names(installed_samples: InstallSamples) -> None:
    installed_samples(second="sample_addon", first="sample_addon")
    usable = usable_addons()
    assert [loaded.name for loaded in usable.addons] == ["first"]
    assert usable.failures == (LoadFailure(name="second", error="its command name sample-greet is taken"),)


def test_an_addon_with_two_commands_of_one_name_fails(installed_samples: InstallSamples) -> None:
    installed_samples(twice="twice_named_addon")
    usable = usable_addons()
    assert usable.addons == ()
    assert usable.failures == (LoadFailure(name="twice", error="its command name sample-twice is taken"),)


@pytest.mark.usefixtures("programs_found", "gh_signed_in", "connection")
def test_the_doctor_prints_each_addon_in_name_order_and_keeps_its_exit_status(
    installed_samples: InstallSamples, capsys: pytest.CaptureFixture[str]
) -> None:
    installed_samples(sample="sample_addon", clashing="clashing_addon", later="later_addon", raising="raising_addon")
    assert main(["doctor"]) == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("add-on ")]
    assert lines == [
        "add-on clashing failed to load: its command name version is taken",
        f"add-on later {SAMPLE_ADDON_VERSION}",
        "add-on raising failed to load: RuntimeError: the sample cannot start",
        f"add-on sample {SAMPLE_ADDON_VERSION}",
    ]


@pytest.mark.usefixtures("programs_found", "gh_signed_in", "connection")
def test_the_doctor_prints_no_addon_line_without_an_addon(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"]) == 0
    assert not [line for line in capsys.readouterr().out.splitlines() if line.startswith("add-on ")]
