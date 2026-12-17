"""The plan reader: the task list of each plan document, the fenced `yaml` block under the heading
`## Tasks`. The block is a short manifest, whose tasks carry no branch. PyYAML's safe loader
composes the block into nodes, which keep the line of each value. The reader gives the models each
value as its text, a key without a value as None, and refuses a value that YAML reads as anything
other than a string or an integer, such as `no`, `1.0` or `~`, and a key that repeats. The reader
also refuses a `parent` key without a value, such as `parent: #12`, whose `#12` YAML reads as a comment."""

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import yaml
from pydantic import ValidationError

from yesmerge.models import YesMergeError, validation_problems
from yesmerge.models.github import ADDED_STATUS, ChangedFile
from yesmerge.models.plans import ShortPlan, ShortTask

_TASKS_HEADING = re.compile(r"^## Tasks[ \t]*$")
#: The heading that ends the Tasks section: one of the same level or higher.
_NEXT_SECTION = re.compile(r"^#{1,2} ")
_BLOCK_START = "```yaml"
_BLOCK_END = "```"
_TASKS_KEY = "tasks"
_PATH_KEY = "path"
_PARENT_KEY = "parent"
#: The refusal of a `parent` key without a value. YAML reads `parent: #12` as a key and a comment.
_EMPTY_PARENT = (
    f"{_PARENT_KEY} has no value: write the issue number without `#`, such as `{_PARENT_KEY}: 12`, "
    "or leave the line out for the default parent"
)
#: The YAML tags of a scalar whose text the reader gives the models. The models read an integer's text.
_TEXT_TAGS = frozenset({"tag:yaml.org,2002:str", "tag:yaml.org,2002:int"})
_NULL_TAG = "tag:yaml.org,2002:null"
#: The fields of an old manifest, on a task and on the plan, which the reader no longer reads.
_OLD_TASK_FIELDS = frozenset({"branch", "tier", "tier_reason", "merge_after"})
_OLD_PLAN_FIELDS = frozenset({"spec_pr", "archived"})
_OLD_FORM = (
    "the manifest has fields of the old form, which YesMerge no longer reads: a short manifest's tasks carry "
    f"no {', '.join(sorted(_OLD_TASK_FIELDS))} and its plan carries no {', '.join(sorted(_OLD_PLAN_FIELDS))}"
)

type _Plain = str | None | tuple[_Plain, ...] | dict[str, _Plain]


class PlanRefusedError(YesMergeError):
    """A plan document whose task list the reader cannot read."""


def added_documents(files: Sequence[ChangedFile], folder: Path) -> list[str]:
    """The markdown documents directly in `folder` that a PR with the changed files `files` adds."""
    return [
        file.path
        for file in files
        if file.status == ADDED_STATUS
        and file.path.endswith(".md")
        and PurePosixPath(file.path).parent == PurePosixPath(folder.as_posix())
    ]


def added_plans(files: Sequence[ChangedFile], folder: Path, text_of: Callable[[str], str]) -> list[ShortPlan]:
    """The short manifest of each document of `added_documents` that holds one, from the text that
    `text_of` reads for the document's path. Raises `PlanRefusedError` as `parse_plan` does."""
    return [plan for path in added_documents(files, folder) if (plan := parse_plan(path, text_of(path))) is not None]


def parse_plan(path: str, text: str) -> ShortPlan | None:
    """The short manifest of the document at `path` whose text is `text`, or None when the document
    has no `## Tasks` heading. Raises `PlanRefusedError`, which names the path and the line, when the
    heading has no `yaml` block under it, the reader cannot read the block, the block has a field of
    the old form or a `parent` key without a value, or the manifest's `start_after` forms a cycle."""
    lines = text.splitlines()
    heading = next((index for index, line in enumerate(lines) if _TASKS_HEADING.match(line)), None)
    if heading is None:
        return None
    fence = _block_start(path, lines, heading)
    end = next((index for index in range(fence + 1, len(lines)) if lines[index].rstrip() == _BLOCK_END), None)
    if end is None:
        raise _refused(path, fence, "the yaml block has no closing fence")
    return _read_block(_Block(path, fence), "\n".join(lines[fence + 1 : end]))


def _block_start(path: str, lines: list[str], heading: int) -> int:
    """The index of the line that opens the `yaml` block of the Tasks section at `heading`."""
    for index in range(heading + 1, len(lines)):
        if lines[index].rstrip() == _BLOCK_START:
            return index
        if _NEXT_SECTION.match(lines[index]):
            break
    raise _refused(path, heading, "the `## Tasks` heading has no yaml block under it")


@dataclass(frozen=True)
class _Block:
    """The place of a yaml block in its document: the document's path and the index of the opening fence."""

    path: str
    fence: int

    def index_of(self, node: yaml.Node) -> int:
        """The index in the document of the line where `node` starts."""
        return self.fence + 1 + node.start_mark.line

    def refused(self, index: int, problem: str) -> PlanRefusedError:
        return _refused(self.path, index, problem)


def _read_block(block: _Block, text: str) -> ShortPlan:
    """The plan of the yaml block `block` whose text is `text`."""
    root = _compose(block, text)
    if not isinstance(root, yaml.MappingNode):
        raise block.refused(block.fence, "the yaml block holds no mapping of the plan's fields")
    task_nodes = _task_nodes(root)
    _refuse_old_form(block, root, task_nodes)
    _refuse_empty_parent(block, root)
    try:
        fields = _mapping(block, root)
    except RecursionError as error:
        raise block.refused(block.fence, "the yaml block holds an alias that contains itself") from error
    if _PATH_KEY in fields:
        raise block.refused(block.fence, f"the manifest carries no {_PATH_KEY}")
    tasks = [(block.index_of(node), _plain(block, node)) for node in task_nodes]
    plan_fields: dict[str, object] = {**fields, _PATH_KEY: block.path}
    if tasks:
        plan_fields[_TASKS_KEY] = tuple(_task(block, index, task) for index, task in tasks)
    try:
        plan = ShortPlan.model_validate(plan_fields)
    except ValidationError as error:
        raise block.refused(block.fence, validation_problems(error)) from error
    task_lines = [index for index, _ in tasks]
    _check_task_names(block, plan, task_lines)
    return _in_start_order(block, plan, task_lines)


def _compose(block: _Block, text: str) -> yaml.Node | None:
    """The node tree of the block's text, from the safe loader."""
    try:
        loader = yaml.SafeLoader(text)
        try:
            return loader.get_single_node()
        finally:
            loader.dispose()
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        index = block.fence + 1 + mark.line if mark else block.fence
        raise block.refused(index, f"the reader cannot read the yaml: {error.problem or error.context}") from error
    except yaml.YAMLError as error:
        raise block.refused(block.fence, f"the reader cannot read the yaml: {error}") from error


def _task_nodes(root: yaml.MappingNode) -> list[yaml.Node]:
    """The item nodes of the plan's `tasks` list, or no node when `tasks` holds no list."""
    tasks = next((value for key, value in root.value if key.value == _TASKS_KEY), None)
    return list(tasks.value) if isinstance(tasks, yaml.SequenceNode) else []


def _refuse_old_form(block: _Block, root: yaml.MappingNode, task_nodes: list[yaml.Node]) -> None:
    """Refuse a block that has a field of the old form, at the line of the first task that carries
    one, or at the fence when only the plan carries one."""
    old_lines = [block.index_of(node) for node in task_nodes if not _OLD_TASK_FIELDS.isdisjoint(_keys(node))]
    if old_lines or not _OLD_PLAN_FIELDS.isdisjoint(_keys(root)):
        raise block.refused([*old_lines, block.fence][0], _OLD_FORM)


def _refuse_empty_parent(block: _Block, root: yaml.MappingNode) -> None:
    """Refuse a `parent` key without a value, at the key's line, because the filing would put the
    tasks under the default parent without a word."""
    for key, value in root.value:
        if key.value == _PARENT_KEY and value.tag == _NULL_TAG and value.value == "":
            raise block.refused(block.index_of(key), _EMPTY_PARENT)


def _keys(node: yaml.Node) -> set[str]:
    """The text of each key of a mapping node, or no key for another node."""
    return {str(key.value) for key, _ in node.value} if isinstance(node, yaml.MappingNode) else set()


def _plain(block: _Block, node: yaml.Node) -> _Plain:
    """The node as plain values: a mapping as a dict, a list as a tuple, and a scalar as its text."""
    if isinstance(node, yaml.MappingNode):
        return _mapping(block, node)
    if isinstance(node, yaml.SequenceNode):
        return tuple(_plain(block, item) for item in node.value)
    return _scalar(block, node)


def _mapping(block: _Block, node: yaml.MappingNode) -> dict[str, _Plain]:
    """The mapping as a dict. Refuses a key that is not text and a key that repeats, which YAML would drop."""
    fields: dict[str, _Plain] = {}
    for key_node, value_node in node.value:
        key = _plain(block, key_node)
        if not isinstance(key, str):
            raise block.refused(block.index_of(key_node), f"the key {key!r} is not text")
        if key in fields:
            raise block.refused(block.index_of(key_node), f"the key {key!r} repeats")
        fields[key] = _plain(block, value_node)
    return fields


def _scalar(block: _Block, node: yaml.Node) -> str | None:
    """The text of a string or an integer, or None for a key without a value."""
    if node.tag in _TEXT_TAGS:
        return str(node.value)
    if node.tag == _NULL_TAG and node.value == "":
        return None
    kind = node.tag.rsplit(":", 1)[-1]
    raise block.refused(block.index_of(node), f"YAML reads the value {node.value!r} as a {kind}: quote the value")


def _task(block: _Block, index: int, fields: _Plain) -> ShortTask:
    try:
        return ShortTask.model_validate(fields)
    except ValidationError as error:
        raise block.refused(index, validation_problems(error)) from error


def _check_task_names(block: _Block, plan: ShortPlan, task_lines: list[int]) -> None:
    """Refuse a task id that repeats, and a task that waits on a task the plan does not name."""
    ids = [task.id for task in plan.tasks]
    if repeated := sorted({task_id for task_id in ids if ids.count(task_id) > 1}):
        raise block.refused(block.fence, f"task ids repeat: {', '.join(repeated)}")
    for index, task in zip(task_lines, plan.tasks, strict=True):
        if unknown := sorted(set(task.start_after) - set(ids)):
            raise block.refused(index, f"task {task.id} waits on tasks the plan does not name: {', '.join(unknown)}")


def _in_start_order(block: _Block, plan: ShortPlan, task_lines: list[int]) -> ShortPlan:
    """The plan with its tasks in the order that `start_after` allows, each after every task that it
    names, and otherwise in the manifest's order. Refuses a `start_after` cycle at the line of the
    first task that the cycle holds back, because the filing needs the sub-issue of each
    `start_after` task first."""
    ordered: list[ShortTask] = []
    left = list(plan.tasks)
    while ready := next((task for task in left if {*task.start_after} <= {done.id for done in ordered}), None):
        ordered.append(ready)
        left.remove(ready)
    if left:
        cycle = ", ".join(task.id for task in left)
        raise block.refused(task_lines[plan.tasks.index(left[0])], f"the start_after of tasks {cycle} forms a cycle")
    return plan.model_copy(update={"tasks": tuple(ordered)})


def _refused(path: str, index: int, problem: str) -> PlanRefusedError:
    return PlanRefusedError(f"{path} line {index + 1}: {problem}")
