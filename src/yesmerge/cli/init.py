"""`yesmerge init`: the template files of a new project, or their merge into an existing project."""

import json
from pathlib import Path

from yesmerge import config
from yesmerge.origins import git
from yesmerge.project import PROJECT_CONFIG_FILE
from yesmerge.project.templates import TemplateOutcome, write_template_files

#: The file, inside the git folder of the primary checkout, that `yesmerge init` writes when it writes
#: `yesmerge.toml`. The file stays on this machine, so it tells the machine that set up the project from
#: a clone of a project that another machine set up, also after the setup commits `yesmerge.toml`.
SET_UP_HERE_FILE = "yesmerge-set-up-here"


def init(folder: Path) -> int:
    checkout = folder.expanduser().resolve()
    for write in write_template_files(checkout):
        print(f"{write.outcome}: {write.path}")
        for key, value in write.kept_settings.items():
            print(
                f"warning: {write.path} keeps its own {key}; the template of `yesmerge init` sets {json.dumps(value)}"
            )
        if write.path == checkout / PROJECT_CONFIG_FILE and write.outcome == TemplateOutcome.WROTE:
            set_up_here_path(checkout, config.load_machine_config().call_timeout_seconds).touch()
    return 0


def set_up_here_path(checkout: Path, timeout: float) -> Path:
    """The file of `SET_UP_HERE_FILE` of the repository that holds the folder `checkout`."""
    return git.git_folder(git.primary_checkout(checkout, timeout), timeout) / SET_UP_HERE_FILE
