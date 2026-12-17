import re
from collections.abc import Sequence

import pytest
from platform_marks import only_on_macos

from yesmerge.models import YesMergeError
from yesmerge.models.scheduled_jobs import LoadedJob
from yesmerge.origins import command, launchd
from yesmerge.origins.launchd import SERVICE_NAME_VARIABLE, parse_loaded_jobs

LISTED = "PID\tStatus\tLabel\n-\t0\tcom.apple.progressd\n91370\t-9\tcom.yesmerge.backup\n-\t-\tcom.apple.xpc"


def test_each_line_of_launchctl_list_gives_whether_its_label_runs_and_its_last_exit_status() -> None:
    assert parse_loaded_jobs(LISTED) == {
        "com.apple.progressd": LoadedJob(running=False, last_exit_status=0),
        "com.yesmerge.backup": LoadedJob(running=True, last_exit_status=-9),
        "com.apple.xpc": LoadedJob(running=False, last_exit_status=None),
    }


def test_the_loaded_jobs_are_the_jobs_of_yesmerge_by_their_names(monkeypatch: pytest.MonkeyPatch) -> None:
    def launchctl(command: Sequence[str], timeout: float) -> str:
        return LISTED

    monkeypatch.setattr(launchd, "run", launchctl)
    assert launchd.loaded_jobs(1.0) == {"backup": LoadedJob(running=True, last_exit_status=-9)}


@pytest.mark.parametrize(
    ("service_name", "job_name"),
    [("com.yesmerge.runner", "runner"), ("com.apple.Terminal", None), ("0", None), (None, None)],
)
def test_the_job_of_this_process_is_the_end_of_a_label_of_yesmerge(
    monkeypatch: pytest.MonkeyPatch, service_name: str | None, job_name: str | None
) -> None:
    if service_name is None:
        monkeypatch.delenv(SERVICE_NAME_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(SERVICE_NAME_VARIABLE, service_name)
    assert launchd.job_name_of_this_process() == job_name


@pytest.mark.parametrize(
    "output",
    [
        "Label\n-\t0\tcom.yesmerge.backup",
        "PID\tStatus\tLabel\n-\tcom.yesmerge.backup",
        "PID\tStatus\tLabel\n-\tSIGKILL\tcom.yesmerge.backup",
    ],
)
def test_an_unreadable_launchctl_list_raises_an_error_that_names_the_command(output: str) -> None:
    with pytest.raises(YesMergeError, match=re.escape("`launchctl list` printed")):
        parse_loaded_jobs(output)


@pytest.mark.contract
@only_on_macos
def test_the_loaded_labels_include_launchd_s_own_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launchd, "run", command.run)
    assert any(label.startswith("com.apple.") for label in launchd.loaded_labels(30.0))
