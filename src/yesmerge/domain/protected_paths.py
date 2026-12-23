"""The protected paths that a PR changes, and the size of each change that a small change may cover,
as the gate's check `protected_paths` and the signal `protected-change` measure them. A protected
path lies under a prefix of item 8, `ProjectConfig.process_document_paths`, or under a path of an own
item of the tier-human list."""

import re
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from hashlib import sha256
from pathlib import PurePosixPath
from typing import cast

from yesmerge.domain.direction import ProtectedMeasure
from yesmerge.domain.guard.paths import has_path_prefix
from yesmerge.domain.human_list import EffectiveItem
from yesmerge.models import YesMergeError
from yesmerge.models.github import MODIFIED_STATUS, ChangedFile, Comment
from yesmerge.project import PROJECT_CONFIG_FILE, ProjectConfig, TiersSection

#: The names of the files that `protected_paths_under` never reads as protected paths, in any folder:
#: a README and a Python package's `__init__.py`, which is code and no instruction file, so the
#: human chose not to review it.
UNPROTECTED_NAMES = frozenset({"README.md", "__init__.py"})
#: The tables and keys of the project's `yesmerge.toml` that decide which files and which commands
#: need the human's yes. A change to one of them makes `yesmerge.toml` a protected path. A change to
#: any other key of the file does not.
PROTECTING_KEYS: tuple[tuple[str, ...], ...] = (
    ("guard",),
    ("tiers", "human"),
    ("tiers", "small_change_paths"),
    ("tiers", "small_change_max_growth_bytes"),
    ("tiers", "approve_every_pr"),
    ("review", "coding_standards"),
)
#: The PR comment with which the agent says that the words of an own item with paths and words do not
#: match the PR, such as `[Claude] Own item 12 does not match: the PR only renames a test`. The
#: comment names the item's number and a reason. The prefix `[Claude]` is optional, so that a comment
#: of the human counts too. The number holds at most 9 digits, below Python's limit of a conversion
#: to `int`.
_NO_MATCH_COMMENT = re.compile(r"^(?:\[Claude\]\s*)?Own item (\d{1,9}) does not match:\s*\S")


@dataclass(frozen=True)
class OwnPaths:
    """The own items with paths of the effective list, and the read of the PR's conversation comments,
    which runs only when the PR changes a file under the paths of an own item with words."""

    items: Sequence[EffectiveItem]
    read_comments: Callable[[], Sequence[Comment]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "read_comments", cache(self.read_comments))

    def unmatched(self) -> frozenset[int]:
        """The numbers of the own items that a comment of the PR says do not match."""
        found = (unmatched_item(comment.body) for comment in self.read_comments())
        return frozenset(number for number in found if number is not None)


def unmatched_item(body: str) -> int | None:
    """The number of the own item that a PR comment with the body `body` says does not match the PR,
    or None for any other comment."""
    match = _NO_MATCH_COMMENT.match(body)
    return None if match is None else int(match[1])


@dataclass(frozen=True)
class FileTexts:
    """The text of one file at a PR's merge base and at its head."""

    before: str
    after: str


@dataclass(frozen=True)
class ProtectedPathFacts:
    """What `protected_paths` reads of a PR: its changed files, the project's config, which holds the
    protected path prefixes of item 8 and the limits of a small change, the own items with paths, and
    the read of a file's texts, which runs only for a file that a small change may cover and for a
    change in place to the project's `yesmerge.toml`. The facts read the texts of each file once, however often the check walks the
    files."""

    files: Sequence[ChangedFile]
    config: ProjectConfig
    texts_of: Callable[[str], FileTexts]
    own: OwnPaths

    def __post_init__(self) -> None:
        object.__setattr__(self, "texts_of", cache(self.texts_of))


@dataclass(frozen=True)
class ChangeSize:
    """How much a PR changes one file: how many bytes the file grows from the merge base."""

    growth_bytes: int

    def is_small(self, tiers: TiersSection) -> bool:
        return self.growth_bytes <= tiers.small_change_max_growth_bytes

    def __str__(self) -> str:
        return f"{self.growth_bytes:+d} bytes"


@dataclass(frozen=True)
class ProtectedChanges:
    """The protected paths of a PR as the tier-auto check measures them, sorted, each with the size of
    its change where a small change may cover it, and the fingerprint of the texts of each such change."""

    #: The paths that no small change covers, such as an added file, a change to `[guard]` or a path
    #: under an own item.
    uncovered: tuple[str, ...]
    #: The paths of a markdown change in place under `small_change_paths` over the limits.
    over_the_limits: tuple[str, ...]
    small: tuple[str, ...]
    fingerprint: str
    #: The texts of each path that `over_the_limits` and `small` name, which the small-change check reads.
    texts: Mapping[str, FileTexts]

    @property
    def large(self) -> tuple[str, ...]:
        return tuple(sorted((*self.uncovered, *self.over_the_limits)))

    @property
    def large_detail(self) -> str:
        return f"protected paths need tier human: {', '.join(self.large)}"

    @property
    def measure(self) -> ProtectedMeasure | None:
        """The measure that the small-change check answers at the signal `protected-change`, when a small
        change may cover each protected change, at any size. None when no protected
        change was measured, and when some change is one that no small change covers."""
        if self.uncovered or not (self.over_the_limits or self.small):
            return None
        groups = (("over the limits of a small change", self.over_the_limits), ("within the limits", self.small))
        line = "; ".join(f"{name}: {', '.join(paths)}" for name, paths in groups if paths)
        return ProtectedMeasure(
            line=f"markdown changes to protected paths at tier auto, {line}", fingerprint=self.fingerprint
        )


@dataclass(frozen=True)
class _MeasuredChange:
    """The texts of a change that a small change may cover, and its size."""

    texts: FileTexts
    size: ChangeSize


def protected_changes(facts: ProtectedPathFacts) -> ProtectedChanges:
    """Sort each protected path of the PR by what the tier-auto check measures of its change."""
    measured = [(paths, _measured_change(file, facts)) for file, paths in touched_protected_paths(facts)]
    sized = sorted(
        ((path, change) for paths, change in measured if change is not None for path in paths), key=lambda pair: pair[0]
    )
    over = [(path, change) for path, change in sized if not change.size.is_small(facts.config.tiers)]
    # Every measured file counts, because a small change to one file may drop the copy of an
    # instruction that the small-change check found still standing there.
    fingerprint = sha256(
        "\0".join(f"{path}\0{change.texts.before}\0{change.texts.after}" for path, change in sized).encode()
    )
    uncovered = [path for paths, change in measured if change is None for path in paths]
    return ProtectedChanges(
        uncovered=tuple(sorted([*uncovered, *own_item_paths(facts)])),
        over_the_limits=tuple(_described(path, change.size) for path, change in over),
        small=tuple(
            sorted(_described(path, change.size) for path, change in sized if change.size.is_small(facts.config.tiers))
        ),
        fingerprint=fingerprint.hexdigest(),
        texts={path: change.texts for path, change in sized},
    )


def touched_protected_paths(facts: ProtectedPathFacts) -> list[tuple[ChangedFile, list[str]]]:
    """Each changed file with its paths under one of the prefixes, and the project's config file when
    the PR changes one of its `PROTECTING_KEYS`."""
    return [
        (file, paths)
        for file in facts.files
        if (
            paths := protected_paths_under(file, facts.config.process_document_paths)
            or _protecting_config_change(file, facts)
        )
    ]


def own_item_paths(facts: ProtectedPathFacts) -> list[str]:
    """Each changed path under the paths of an own item that holds the PR, with the item, such as
    `src/billing/a.py (list item 12: "a change under src/billing")`. An own item with words holds no
    PR that a comment says the item does not match. A file named in `UNPROTECTED_NAMES` counts too."""
    hits = [(item, paths) for item in facts.own.items if (paths := _paths_under(facts.files, item.paths))]
    unmatched = facts.own.unmatched() if any(item.has_words for item, _ in hits) else frozenset[int]()
    return [
        f'{path} (list item {item.number}: "{item.words}")'
        for item, paths in hits
        if not (item.has_words and item.number in unmatched)
        for path in paths
    ]


def _paths_under(files: Sequence[ChangedFile], prefixes: Sequence[str]) -> list[str]:
    """Each path of the files, and each path before a rename, that lies under one of the prefixes."""
    paths = (path for file in files for path in (file.path, file.previous_path) if path is not None)
    return [path for path in paths if has_path_prefix(path, prefixes)]


def _protecting_config_change(file: ChangedFile, facts: ProtectedPathFacts) -> list[str]:
    """The name of the project's config file, `yesmerge.toml`, when the PR adds, removes or renames
    the file, or changes one of its `PROTECTING_KEYS` in place. An empty list otherwise."""
    name = PROJECT_CONFIG_FILE
    if name not in (file.path, file.previous_path):
        return []
    if file.status != MODIFIED_STATUS:
        return [name]
    texts = facts.texts_of(name)
    before, after = (
        _config_table(texts.before, f"{name} at the merge base"),
        _config_table(texts.after, f"{name} at the head"),
    )
    changed = any(_value_at(before, keys) != _value_at(after, keys) for keys in PROTECTING_KEYS)
    return [name] if changed else []


def _config_table(text: str, file_at_commit: str) -> dict[str, object]:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise YesMergeError(f"{file_at_commit} is not valid TOML: {error}") from error


def _value_at(table: dict[str, object], keys: tuple[str, ...]) -> object:
    """The value under the keys, one table deeper per key, or None when a key is missing."""
    first, *rest = keys
    value = table.get(first)
    if not rest:
        return value
    if not isinstance(value, dict):
        return None
    return _value_at(cast("dict[str, object]", value), tuple(rest))


def _described(path: str, size: ChangeSize) -> str:
    return f"{path} ({size})"


def protected_paths_under(file: ChangedFile, prefixes: Sequence[str]) -> list[str]:
    """The file's path and its path before a rename that lie under one of the prefixes. A file named
    in `UNPROTECTED_NAMES` is no protected path, so it lies under none."""
    paths = (file.path, file.previous_path)
    return [path for path in paths if path is not None and is_protected_path(path, prefixes)]


def is_protected_path(path: str, prefixes: Sequence[str]) -> bool:
    """Whether the path lies under one of the prefixes and has no name of `UNPROTECTED_NAMES`."""
    return PurePosixPath(path).name not in UNPROTECTED_NAMES and has_path_prefix(path, prefixes)


def small_change_covered_paths(config: ProjectConfig) -> list[str]:
    """The path prefixes of the process documents that a small change may cover:
    `[tiers] small_change_paths`, and the file that `[review] coding_standards` names. A prefix of
    `[guard] protected_paths` that holds that file keeps the file out, so that the key never makes a
    protected file easier to change."""
    standards = config.coding_standards_file
    if standards is None or has_path_prefix(standards, config.guard.protected_paths):
        return list(config.tiers.small_change_paths)
    return [*config.tiers.small_change_paths, standards]


def _measured_change(file: ChangedFile, facts: ProtectedPathFacts) -> _MeasuredChange | None:
    """The texts and the size of the change to a markdown file in place under
    `small_change_covered_paths`, or None for any other file, which no small change covers."""
    covered = file.status == MODIFIED_STATUS and file.path.endswith(".md")
    if not (covered and has_path_prefix(file.path, small_change_covered_paths(facts.config))):
        return None
    texts = facts.texts_of(file.path)
    size = ChangeSize(growth_bytes=len(texts.after.encode()) - len(texts.before.encode()))
    return _MeasuredChange(texts=texts, size=size)
