"""The category of a file of the repository, by its path, which the numbers of the reviews count
by: code with test code as its sub-category, instruction documents, design documents and other
prose."""

from pathlib import PurePosixPath
from typing import Literal

from yesmerge.domain.measurement import is_test_path
from yesmerge.domain.protected_paths import is_protected_path
from yesmerge.project import ProjectConfig

FileCategory = Literal["code", "test code", "instruction document", "design document", "other prose"]
#: The categories of a file of code, test code included.
CODE_CATEGORIES: frozenset[FileCategory] = frozenset({"code", "test code"})
#: The suffixes of a file of prose outside the instruction documents and the design documents.
PROSE_SUFFIXES = frozenset({".md", ".rst", ".txt"})


def file_category(path: str, config: ProjectConfig) -> FileCategory:
    """The category of the path relative to the repository's top folder. The first test that matches
    names the category: a process document of `ProjectConfig.process_document_paths` is an
    instruction document, a file in `[project] specs_dir` or `[project] plans_dir` is a design
    document, a match of `[project] test_paths` is test code, and a suffix of `PROSE_SUFFIXES` is
    other prose. Every other file is code."""
    if is_protected_path(path, config.process_document_paths):
        return "instruction document"
    design_folders = (config.project.specs_dir, config.project.plans_dir)
    # The folders are paths of this platform, so compare their POSIX form with the repository path.
    if any(folder is not None and PurePosixPath(path).is_relative_to(folder.as_posix()) for folder in design_folders):
        return "design document"
    if is_test_path(path, config.test_paths):
        return "test code"
    if PurePosixPath(path).suffix in PROSE_SUFFIXES:
        return "other prose"
    return "code"
