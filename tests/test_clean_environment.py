"""The home folder of a test run, which `clean_environment` sets: a temporary folder, and the real home
folder for a run of the contract tests alone. `paths.TRANSCRIPTS` stands for each path that a
YesMerge module computes from the home folder at import."""

import os
import sys

import clean_environment
import pytest

from yesmerge.config import paths
from yesmerge.origins import contract_tests


def _real_home() -> str:
    """The home folder of the account, which `clean_environment` leaves as it is: the entry of the user
    database on POSIX, and the profile folder that `HOMEDRIVE` and `HOMEPATH` name on Windows."""
    if sys.platform == "win32":
        return os.environ["HOMEDRIVE"] + os.environ["HOMEPATH"]
    import pwd  # noqa: PLC0415 -- Windows has no module pwd

    return pwd.getpwuid(os.getuid()).pw_dir


REAL_HOME = _real_home()


def test_the_plugin_and_the_origin_name_the_same_contract_mark() -> None:
    assert clean_environment.CONTRACT_MARK == contract_tests.CONTRACT_MARK


def test_a_test_sees_a_temporary_home_folder_in_the_paths_yesmerge_computes_at_import() -> None:
    assert os.environ["HOME"] != REAL_HOME
    # The temporary home folder lies inside the real one on Windows, in its folder `AppData\Local\Temp`.
    assert paths.TRANSCRIPTS.is_relative_to(os.environ["HOME"])


@pytest.mark.contract
def test_a_contract_test_sees_the_real_home_folder_in_the_paths_yesmerge_computes_at_import() -> None:
    assert os.environ["HOME"] == REAL_HOME
    assert paths.TRANSCRIPTS.is_relative_to(REAL_HOME)
