"""`yesmerge init`: the template files of a new project, or their merge into an existing project."""

import json
from pathlib import Path

from yesmerge.project.templates import write_template_files


def init(folder: Path) -> int:
    for write in write_template_files(folder.expanduser().resolve()):
        print(f"{write.outcome}: {write.path}")
        for key, value in write.kept_settings.items():
            print(
                f"warning: {write.path} keeps its own {key}; the template of `yesmerge init` sets {json.dumps(value)}"
            )
    return 0
