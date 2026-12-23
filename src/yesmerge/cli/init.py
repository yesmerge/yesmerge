"""`yesmerge init`: the template files of a new project, or their merge into an existing project."""

import json
from pathlib import Path

from yesmerge import config
from yesmerge.origins import git
from yesmerge.project import PROJECT_CONFIG_FILE
from yesmerge.project.templates import write_template_files

#: The file, inside the git folder of the primary checkout, that `yesmerge init` writes when it writes
#: `yesmerge.toml`. The file stays on this machine, so the doctor can separate the machine that set up the
#: project from a clone on another machine, also after the setup commits `yesmerge.toml`.
SET_UP_HERE_FILE = "yesmerge-set-up-here"


def init(folder: Path) -> int:
    checkout = folder.expanduser().resolve()
    config_file = checkout / PROJECT_CONFIG_FILE
    new_config = not config_file.exists()
    # Only the record of a new `yesmerge.toml` reads the machine config, for the timeout of its git calls.
    timeout = config.load_machine_config().call_timeout_seconds if new_config else None
    try:
        writes = write_template_files(checkout)
    finally:
        # A later write can fail after the write of `yesmerge.toml`, and a second run keeps that file.
        if new_config and timeout is not None and config_file.is_file():
            set_up_here_path(checkout, timeout).touch()
    for write in writes:
        print(f"{write.outcome}: {write.path}")
        for key, value in write.kept_settings.items():
            print(
                f"warning: {write.path} keeps its own {key}; the template of `yesmerge init` sets {json.dumps(value)}"
            )
    return 0


def set_up_here_path(checkout: Path, timeout: float) -> Path:
    """The file of `SET_UP_HERE_FILE` of the repository that holds the folder `checkout`."""
    return git.git_folder(git.primary_checkout(checkout, timeout), timeout) / SET_UP_HERE_FILE
