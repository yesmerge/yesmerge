"""The files `yesmerge init` writes into a project, the sample project of `yesmerge sample create`,
and the functions that write them."""

import shutil
from pathlib import Path

from yesmerge.models import YesMergeError
from yesmerge.project import PROJECT_CONFIG_FILE
from yesmerge.prompts import PACKAGE_PROMPTS, filled_prompt

_FOLDER = Path(__file__).parent
_CONFIG_TEMPLATE = _FOLDER / PROJECT_CONFIG_FILE
#: The template of `AGENTS.md`, which `yesmerge init` fills with the placeholder of the building blocks.
AGENTS_TEMPLATE = PACKAGE_PROMPTS / "init" / "agents_instructions.md"
#: The text that `AGENTS.md` holds in place of the project's list of building blocks, for Claude to
#: replace. No key of `yesmerge.toml` names the list.
BUILDING_BLOCKS_PLACEHOLDER = "<the path of the list>"
#: The template of `.claude/settings.json`, which enables the plugin and names the output style.
SETTINGS_TEMPLATE = _FOLDER / "claude_settings.json"
#: The template of `CLAUDE.md`, which imports `AGENTS.md`.
CLAUDE_TEMPLATE = PACKAGE_PROMPTS / "init" / "claude_instructions.md"
#: Each template file, and the path in the project it becomes. The instruction files are prompts,
#: so they live in `yesmerge.prompts`.
TEMPLATE_TARGETS: dict[Path, Path] = {
    _CONFIG_TEMPLATE: Path(PROJECT_CONFIG_FILE),
    SETTINGS_TEMPLATE: Path(".claude") / "settings.json",
    CLAUDE_TEMPLATE: Path("CLAUDE.md"),
    AGENTS_TEMPLATE: Path("AGENTS.md"),
}


#: The folder of each sample project, by its language. The Python sample's folder holds no
#: `__init__.py`, so YesMerge's coverage skips the sample's own Python package.
SAMPLE_FOLDERS = {"python": _FOLDER / "sample", "go": _FOLDER / "sample_go"}
#: The name of each git file of a sample in the package, and its name in the sample. A file named
#: `.gitignore` or `.gitattributes` in the package would also apply to the git of the YesMerge
#: repository. Only the Go sample has a `gitattributes`.
SAMPLE_RENAMES = {"gitignore": ".gitignore", "gitattributes": ".gitattributes"}
#: The files that a run of the sample's tests or checks leaves in the package, which the copy leaves out.
_SAMPLE_RUN_FILES = shutil.ignore_patterns(
    "__pycache__", ".pytest_cache", ".ruff_cache", ".coverage", "coverage.xml", "cover.out"
)


def agents_instructions(building_blocks: str = BUILDING_BLOCKS_PLACEHOLDER) -> str:
    """The text of `AGENTS.md`: the reading list, and `building_blocks`, which names the list of
    building blocks."""
    return filled_prompt("init/agents_instructions.md", building_blocks=building_blocks)


def write_sample(folder: Path, language: str) -> None:
    """Copy the sample project of `language`, a key of `SAMPLE_FOLDERS`, into `folder`, which must not
    exist yet."""
    shutil.copytree(SAMPLE_FOLDERS[language], folder, ignore=_SAMPLE_RUN_FILES)
    for name_in_package, name_in_sample in SAMPLE_RENAMES.items():
        if (folder / name_in_package).exists():
            (folder / name_in_package).rename(folder / name_in_sample)


def write_template_files(folder: Path) -> list[tuple[Path, bool]]:
    """Write each template into the working tree at `folder`, and return each target with whether
    this call wrote it. An existing file is never overwritten."""
    if not (folder / ".git").exists():
        raise YesMergeError(f"{folder} is not the top folder of a git working tree")
    texts = {
        folder / target: agents_instructions() if template == AGENTS_TEMPLATE else template.read_text(encoding="utf-8")
        for template, target in TEMPLATE_TARGETS.items()
        if not (folder / target).exists()
    }
    for path, text in texts.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(text)
    return [(folder / target, folder / target in texts) for target in TEMPLATE_TARGETS.values()]
