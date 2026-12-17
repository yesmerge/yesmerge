"""`yesmerge sample create` and `yesmerge sample issues`: the sample project of the quick start, the
demo and the platform tests."""

import shlex
import shutil
from pathlib import Path

from yesmerge.cli.backlog import BacklogItem, file_issue
from yesmerge.cli.note import project_database
from yesmerge.config import load_machine_config
from yesmerge.models import FrozenModel, YesMergeError
from yesmerge.origins import git, github
from yesmerge.project import PROJECT_CONFIG_FILE
from yesmerge.project.templates import SAMPLE_FOLDERS, agents_instructions, write_sample, write_template_files

#: The branch of the sample's first commit, which its `yesmerge.toml` names as the default branch.
SAMPLE_BRANCH = "main"
SAMPLE_COMMIT_MESSAGE = "Start the sample project of YesMerge"
#: The place of the sample's list of building blocks, which its `AGENTS.md` names.
SAMPLE_BUILDING_BLOCKS = "the section *The building blocks* of `README.md`"
_SAMPLE_SOURCE = "The sample project of YesMerge"
#: The Python sample's two backlog issues: a small fix, which merges at tier auto, and a schema
#: migration that moves data and drops a column, which waits at tier human for the human's yes.
SAMPLE_ISSUES = (
    BacklogItem(
        title='Print "1 task open" in place of "1 tasks open"',
        why=(
            "`tasklist list` ends with the count of the open tasks. With one open task, the line reads "
            '"1 tasks open". The line must read "1 task open" for one open task, and stay as it is for '
            'any other count, such as "0 tasks open" and "2 tasks open".'
        ),
        where="src/tasklist/store.py, tests/test_tasklist.py",
        source=_SAMPLE_SOURCE,
        labels=(),
    ),
    BacklogItem(
        title="Let a task carry several tags",
        why=(
            "A task holds at most one tag, in the column `tag` of the table `tasks`. A task such as "
            '"Pay the rent" belongs both to the tag home and to the tag money.\n\n'
            "Add a migration that creates the table `task_tags`, with one row per tag of a task. The "
            "migration copies the tag of each existing task into the new table, and drops the column "
            "`tag`. `tasklist add` then takes `--tag` more than once, and `tasklist list` prints every "
            "tag of a task."
        ),
        where="src/tasklist/store.py, src/tasklist/cli.py, tests/test_tasklist.py",
        source=_SAMPLE_SOURCE,
        labels=(),
    ),
)
_GO_SAMPLE_SOURCE = "The Go sample project of YesMerge"
#: The logo of issue G4 of the Go sample, a 32 by 32 PNG image, in base64 in lines of 80 characters.
GO_SAMPLE_LOGO = (
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAMAAABEpIrGAAAABlBMVEUui1f///8Ik00DAAAARElEQVR4\n"
    "2mNgGAV4ASMheUoVMBJQwEhAAVZ5RkL6EWI4zEeI4rAfro8RjwJGvB6AqMDnQUYowO99MgKIpCggnAqG\n"
    "LQAAnDAAUhohiKQAAAAASUVORK5CYII="
)
_GO_FIX_TITLE = 'Print "1 task open" in place of "1 tasks open"'
#: The Go sample's four scenario issues G1 to G4, in the order of their filing. Each tests one path
#: of the gate: a fix at tier auto, a destructive migration at tier human, an issue that waits for
#: G1, and a binary file at tier human.
GO_SAMPLE_ISSUES = (
    BacklogItem(
        title=_GO_FIX_TITLE,
        why=(
            "`tasklist list` ends with the count of the open tasks. With one open task, the line reads "
            '"1 tasks open". The line must read "1 task open" for one open task, and stay as it is for '
            'any other count, such as "0 tasks open" and "2 tasks open". The fix matches no item of the '
            "tier-human list, so the PR merges at tier auto."
        ),
        where="main.go, store_test.go",
        source=_GO_SAMPLE_SOURCE,
        labels=(),
    ),
    BacklogItem(
        title="Let a task carry several tags, in version 2 of the data file",
        why=(
            "A task holds at most one tag, in the field `tag` of the data file. A task such as "
            '"Pay the rent" belongs both to the tag home and to the tag money.\n\n'
            "Write version 2 of the data file: a JSON object whose field `version` holds 2 and whose field "
            "`tasks` holds the tasks. Each task holds the list `tags` in place of the field `tag`. "
            "`tasklist add` then takes `--tag` more than once, and `tasklist list` prints every tag of a "
            "task.\n\n"
            "Add the command `tasklist migrate`, which rewrites a data file of version 1 in place as "
            "version 2, with the tag of each task. `migrate` keeps no copy of the old file. A data file "
            "at version 2 stays as it is.\n\n"
            "The data file of this machine holds tasks of version 1. Write `go run . migrate` in the "
            'section "After the merge" of the PR body, and mark it `(destructive)`, because it replaces '
            "the old file and keeps no copy. So the PR waits at tier human, on item 6 of the tier-human "
            "list."
        ),
        where="store.go, main.go, store_test.go",
        source=_GO_SAMPLE_SOURCE,
        labels=(),
    ),
    BacklogItem(
        title="Print the count of the done tasks after the count of the open tasks",
        why=(
            "`tasklist list` ends with the count of the open tasks only. Add the count of the done tasks "
            'to the same line, after the count of the open tasks, such as "2 tasks open, 1 task done". '
            'Write the singular form for one done task, as the fix of "1 tasks open" does for one open '
            'task, and the plural form for every other count, such as "0 tasks done". This issue waits '
            "for that fix, which its After line names. The change matches no item of the tier-human "
            "list, so the PR merges at tier auto."
        ),
        where="main.go, store_test.go",
        source=_GO_SAMPLE_SOURCE,
        labels=(),
    ),
    BacklogItem(
        title="Add the logo of the task list",
        why=(
            "The task list has no logo. Write the PNG image below to `docs/logo.png`, byte for byte, "
            "such as with `base64 --decode`. The image is a white check mark on a green square, 32 by 32 "
            "pixels. Show the image at the top of `README.md`. The PR adds a binary file, so it waits at "
            f"tier human, on item 11 of the tier-human list.\n\n```text\n{GO_SAMPLE_LOGO}\n```"
        ),
        where="docs/logo.png, README.md",
        source=_GO_SAMPLE_SOURCE,
        labels=(),
    ),
)


class Sample(FrozenModel):
    """The backlog issues of one sample project."""

    #: The issues, in the order of their filing.
    issues: tuple[BacklogItem, ...]
    #: The title of each issue whose After line names an earlier issue, with the earlier issue's title.
    waits: dict[str, str] = {}


#: The sample of each language of `SAMPLE_FOLDERS`.
SAMPLES = {
    "python": Sample(issues=SAMPLE_ISSUES),
    "go": Sample(issues=GO_SAMPLE_ISSUES, waits={GO_SAMPLE_ISSUES[2].title: _GO_FIX_TITLE}),
}


def create(folder: Path, language: str) -> int:
    """Write the sample project of `language`, a key of `SAMPLE_FOLDERS`, into the new folder `folder`
    as a new git repository with one commit, and print the commands that put it on GitHub, register it
    and file its issues."""
    target = folder.expanduser().resolve()
    if target.exists():
        raise YesMergeError(f"{target} exists; name a new folder for the sample project")
    timeout = load_machine_config().call_timeout_seconds
    try:
        write_sample(target, language)
        git.init_repository(target, SAMPLE_BRANCH, timeout)
        (target / "AGENTS.md").write_text(agents_instructions(SAMPLE_BUILDING_BLOCKS), encoding="utf-8")
        write_template_files(target)
        git.commit_every_file(target, SAMPLE_COMMIT_MESSAGE, timeout)
    except BaseException:
        # A second run, such as after the human sets a missing git identity, finds no half-written folder.
        shutil.rmtree(target, ignore_errors=True)
        raise
    print(f"wrote the sample project into {target}, with one commit on {SAMPLE_BRANCH}")
    print("next, put it on GitHub as a private repository, register it, and file its backlog issues:")
    for command in (
        f"cd {shlex.quote(str(target))}",
        f"gh repo create {shlex.quote(target.name)} --private --source . --push",
        "yesmerge project add .",
        "yesmerge sample issues",
    ):
        print(f"  {command}")
    return 0


def issues() -> int:
    """File in order each issue of the sample whose title GitHub does not list among the open issues
    of the registered sample project that holds the current folder. An issue that waits files with an
    After line that names the earlier issue, in the same request. GitHub lists a new issue only after
    a delay, so a run right after another run can file a second copy."""
    with project_database() as (_, project):
        repo, config = project.repo, project.primary_checkout / PROJECT_CONFIG_FILE
    sample = _sample_of(repo, config)
    timeout = load_machine_config().call_timeout_seconds
    numbers = {item.title: item.number for item in github.open_items(repo, timeout) if not item.pull_request}
    for item in sample.issues:
        if item.title in numbers:
            print(f"kept, it is open: {item.title}")
            continue
        waits_for = sample.waits.get(item.title)
        filed = item if waits_for is None else item.model_copy(update={"after": (numbers[waits_for],)})
        numbers[item.title] = file_issue(repo, timeout, filed).number
        print(f"filed {repo}#{numbers[item.title]}: {item.title}")
    return 0


def _sample_of(repo: str, config: Path) -> Sample:
    """The sample whose `yesmerge.toml` has the first line of the file at `config`. Refuse a project
    whose `yesmerge.toml` has another first line, so that no other project gets a sample's issues."""
    languages = {_first_line(folder / PROJECT_CONFIG_FILE): language for language, folder in SAMPLE_FOLDERS.items()}
    language = languages.get(_first_line(config)) if config.is_file() else None
    if language is None:
        raise YesMergeError(
            f"{repo} is not a sample project of YesMerge: the first line of its {PROJECT_CONFIG_FILE} is none of "
            f"{sorted(languages)}"
        )
    return SAMPLES[language]


def _first_line(path: Path) -> str:
    """The first line of the file at `path`, without its line break."""
    return path.read_text(encoding="utf-8").partition("\n")[0]
