"""Give every test run an empty home folder, no `YESMERGE_DB` and the UTC time zone. pytest loads this
module as a plugin, by `-p clean_environment` in `pyproject.toml`, before it imports the conftest
and with it any YesMerge module, because several YesMerge modules compute their paths from the home
folder at import. A test therefore never reads or writes the human's real files or a database that
the shell names, and never passes only because the machine's clock sits in one time zone. The home
folder holds the three empty folders of the tool's state, and a git config with a committer, because
git cannot make up a committer on a machine whose host name has no domain, such as a test machine of
GitHub.

A run whose mark expression is exactly `contract` keeps the real home folder, because the contract
tests read the human's `gh` sign-in, `~/.claude` and `~/.codex`. The run selects no other test, so
no test that writes files sees the real home folder.

Every test runs with no add-on, so a test passes also where an add-on is installed. A test that
needs an add-on installs a sample of `tests/sample_addon`."""

import atexit
import ctypes
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

#: The mark of the contract tests, which `yesmerge.origins.contract_tests` names too. The plugin
#: imports no YesMerge module, so that no YesMerge module computes a path before the home folder is set.
CONTRACT_MARK = "contract"
#: The folders below the home folder that hold one folder of the tool's state each, and the name of
#: that folder.
STATE_PARENTS = (".local/state", ".local/share", ".config")
TOOL_NAME = "yesmerge"
GIT_CONFIG = "[user]\n\tname = test\n\temail = test@example.com\n"


def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    if early_config.known_args_namespace.markexpr.strip() != CONTRACT_MARK:
        test_home = tempfile.mkdtemp(prefix="yesmerge-test-home-")
        atexit.register(shutil.rmtree, test_home, ignore_errors=True)
        os.environ["HOME"] = test_home
        # `Path.home` reads `USERPROFILE` on Windows, not `HOME`.
        os.environ["USERPROFILE"] = test_home
        for parent in STATE_PARENTS:
            (Path(test_home) / parent / TOOL_NAME).mkdir(parents=True)
        (Path(test_home) / ".gitconfig").write_text(GIT_CONFIG)
    os.environ.pop("YESMERGE_DB", None)
    os.environ["TZ"] = "UTC"
    read_local_zone()


def read_local_zone() -> None:
    """Make the C library read the local time zone from `TZ` again. Python has no `time.tzset` on
    Windows, so there the call goes to `_tzset` of the C runtime, which reads only a `TZ` of three
    letters and a fixed offset, such as `IST-3`."""
    if sys.platform == "win32":
        ctypes.CDLL("ucrtbase")._tzset()
    else:
        time.tzset()


@pytest.fixture(autouse=True)
def no_installed_addons(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make the search for add-ons find no entry point, and forget the result of an earlier search. The
    fixture imports `yesmerge.addons` at its run, after the home folder is set."""
    from yesmerge import addons  # noqa: PLC0415 -- the plugin imports no YesMerge module at its load

    monkeypatch.setattr(addons, "entry_points", no_entry_points)
    addons.installed_addons.cache_clear()
    yield
    addons.installed_addons.cache_clear()


def no_entry_points(group: str) -> tuple[()]:
    return ()
