"""`yesmerge init`: the template files of a new project."""

from pathlib import Path

from yesmerge.project.templates import write_template_files


def init(folder: Path) -> int:
    for path, written in write_template_files(folder.expanduser().resolve()):
        print(f"{'wrote' if written else 'kept, it exists'}: {path}")
    return 0
