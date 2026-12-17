"""The plan reader: every field of a short manifest, the refusals that name the line, and the
refusal of a field of the old form."""

import re

import pytest

from yesmerge.domain.plans import PlanRefusedError, parse_plan
from yesmerge.models.plans import ShortPlan, ShortTask

PATH = "docs/plans/2026-09-25-widget-plan.md"
PLAN = """# Plan — widget

The `## Tasks` heading below holds the task list.

## Tasks

```yaml
name: widget
parent: 12
tasks:
  - id: T1
    title: "The first slice: \\"branch: fake/T9\\""
    start_after: []
    forecast: 250

  # The second task waits on the first.
  - id: T2
    title: 'A task''s second slice'
    start_after: ["T1"]
```

## Example

```yaml
tasks:
  - id: T4
    branch: widget/T4
    forecast: 10
```
"""
#: The line of the plan's `- id: T2` item.
T2_LINE = 17


def test_the_reader_reads_every_field() -> None:
    assert parse_plan(PATH, PLAN) == ShortPlan(
        path=PATH,
        name="widget",
        parent=12,
        tasks=(
            ShortTask(id="T1", title='The first slice: "branch: fake/T9"', forecast=250),
            ShortTask(id="T2", title="A task's second slice", start_after=("T1",)),
        ),
    )


@pytest.mark.parametrize(
    "text",
    [
        PLAN.replace("## Tasks\n", "## Tasks for the yesmerge repository\n"),
        "# Notes\n\nNo task list here, only a mention of `## Tasks`.\n",
    ],
    ids=["another-heading", "no-heading"],
)
def test_a_document_without_the_exact_heading_has_no_plan(text: str) -> None:
    assert parse_plan(PATH, text) is None


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('start_after: ["T1"]\n', "start_after:\n      - T1\n"),
        ("parent: 12", "parent: 12 # the issue"),
        ("title: 'A task''s second slice'", "title: >-\n      A task's second\n      slice"),
    ],
    ids=["block-list", "comment-after-a-value", "folded-scalar"],
)
def test_the_reader_reads_the_other_yaml_forms_of_the_same_plan(old: str, new: str) -> None:
    text = PLAN.replace(old, new, 1)
    assert text != PLAN
    assert parse_plan(PATH, text) == parse_plan(PATH, PLAN)


@pytest.mark.parametrize(
    ("old", "new", "refusal"),
    [
        ("forecast: 250", "forecast: eighty", "line 11: forecast: Input should be a valid integer"),
        ("forecast: 250", "prompt: Build it.", "line 11: prompt: Extra inputs are not permitted"),
        ("title: 'A task", "titel: 'A task", f"line {T2_LINE}: title: Field required"),
        (
            'start_after: ["T1"]',
            "start_after: [T3]",
            f"line {T2_LINE}: task T2 waits on tasks the plan does not name: T3",
        ),
        ("  - id: T2", "  - id: T1", "line 7: task ids repeat: T1"),
        ("    title: 'A task", "      title: 'A task", "line 18: the reader cannot read the yaml: mapping values"),
        ("forecast: 250\n", "forecast: 250\n    forecast: 260\n", "line 15: the key 'forecast' repeats"),
        ('title: "The first', 'title: "The\\x first', "line 12: the reader cannot read the yaml: expected escape"),
        ("parent: 12", "parent: none", "line 7: parent: Input should be a valid integer"),
        ("parent: 12", "parent: 0", "line 7: parent: Input should be greater than 0"),
        ("parent: 12", "parent: ~", "line 9: YAML reads the value '~' as a null: quote the value"),
        ("  - id: T2", "  - id: no", f"line {T2_LINE}: YAML reads the value 'no' as a bool: quote the value"),
        ("title: 'A task''s second slice'", "title: 1.0", "line 18: YAML reads the value '1.0' as a float"),
        ("  - id: T2", "  - id: 2026-10-31", f"line {T2_LINE}: YAML reads the value '2026-10-31' as a timestamp"),
        ("parent: 12", "parent: 12\npath: elsewhere.md", "line 7: the manifest carries no path"),
        ("  - id: T2", "  - T2\n  - id: T3", f"line {T2_LINE}: Input should be a valid dictionary"),
        ("name: widget", "name: [widget", "line 9: the reader cannot read the yaml: expected ',' or ']'"),
        ("name: widget", "name: wid\x07get", "line 7: the reader cannot read the yaml: unacceptable character"),
        ("  - id: T2", "  - [id]: T2", f"line {T2_LINE}: the key ('id',) is not text"),
    ],
    ids=[
        "forecast-not-a-number",
        "unknown-field",
        "missing-field",
        "unknown-task",
        "repeated-id",
        "field-at-another-indent",
        "repeated-field",
        "escape-yaml-lacks",
        "parent-not-a-number",
        "parent-zero",
        "parent-null",
        "id-a-bool",
        "title-a-float",
        "id-a-date",
        "path-in-the-block",
        "task-not-a-mapping",
        "unclosed-flow-list",
        "control-character",
        "key-not-text",
    ],
)
def test_a_block_the_reader_cannot_read_is_refused_with_its_line(old: str, new: str, refusal: str) -> None:
    text = PLAN.replace(old, new, 1)
    assert text != PLAN
    with pytest.raises(PlanRefusedError, match=f"^{re.escape(f'{PATH} {refusal}')}"):
        parse_plan(PATH, text)


@pytest.mark.parametrize(
    ("text", "refusal"),
    [
        (PLAN.replace("```yaml\nname", "```text\nname", 1), "line 5: the `## Tasks` heading has no yaml block"),
        (PLAN.split("```\n\n## Example")[0], "line 7: the yaml block has no closing fence"),
        (PLAN.replace("```yaml\nname", "```yaml\n```\nname", 1), "line 7: the yaml block holds no mapping"),
        ("## Tasks\n\n```yaml\n- T1\n```\n", "line 3: the yaml block holds no mapping"),
        (
            "## Tasks\n\n```yaml\nname: &loop {self: *loop}\ntasks: []\n```\n",
            "line 3: the yaml block holds an alias that contains itself",
        ),
    ],
    ids=["no-block", "no-closing-fence", "empty-block", "block-a-list", "recursive-alias"],
)
def test_a_heading_without_a_whole_block_is_refused(text: str, refusal: str) -> None:
    with pytest.raises(PlanRefusedError, match=f"^{re.escape(f'{PATH} {refusal}')}"):
        parse_plan(PATH, text)


FIRST_TASK = """  - id: T1
    title: Build the gadget
    start_after: []
    forecast: 120
"""
SECOND_TASK = """  - id: T2
    title: Show the gadget
    start_after: [T1]
"""
SHORT_PLAN = """# Plan — gadget

## Tasks

```yaml
name: gadget
parent: 700
tasks:
  - id: T1
    title: Build the gadget
    start_after: []
    forecast: 120
  - id: T2
    title: Show the gadget
    start_after: [T1]
```
"""
#: The short plan with T2 listed before T1, which the reader puts back in start order.
SECOND_FIRST = SHORT_PLAN.replace(FIRST_TASK + SECOND_TASK, SECOND_TASK + FIRST_TASK)
SHORT = ShortPlan(
    path=PATH,
    name="gadget",
    parent=700,
    tasks=(
        ShortTask(id="T1", title="Build the gadget", forecast=120),
        ShortTask(id="T2", title="Show the gadget", start_after=("T1",)),
    ),
)


#: The refusal of a manifest that has a field of the old form.
OLD_FORM = "the manifest has fields of the old form"


@pytest.mark.parametrize(
    ("text", "outcome"),
    [
        (SHORT_PLAN, SHORT),
        (SECOND_FIRST, SHORT),
        (SHORT_PLAN.replace("parent: 700", "parent:"), "line 7: parent has no value: write the issue number"),
        (SHORT_PLAN.replace("parent: 700", "parent: #700"), "line 7: parent has no value: write the issue number"),
        (SHORT_PLAN.replace("parent: 700\n", ""), SHORT.model_copy(update={"parent": None})),
        *(
            (SHORT_PLAN.replace("    forecast: 120\n", f"    forecast: 120\n    {field}\n"), f"line 9: {OLD_FORM}")
            for field in ("branch: gadget/T1", "tier: auto", "tier_reason: a reason", "merge_after: []")
        ),
        *(
            (SHORT_PLAN.replace("parent: 700\n", f"parent: 700\n{field}\n"), f"line 5: {OLD_FORM}")
            for field in ("spec_pr: 724", "archived: true")
        ),
        (SHORT_PLAN.replace("start_after: []", "start_after: [T2]"), "line 9: the start_after of tasks T1, T2 forms a"),
        (
            SHORT_PLAN.replace("    forecast: 120\n", '    forecast: 120\n    pre_approved: "true"\n'),
            "line 9: pre_approved",
        ),
        (SHORT_PLAN.split("tasks:\n")[0] + "```\n", "line 5: tasks: Field required"),
        (SHORT_PLAN.split("tasks:\n")[0] + "tasks: []\n```\n", SHORT.model_copy(update={"tasks": ()})),
        (SHORT_PLAN.split("tasks:\n")[0] + "tasks:\n```\n", "line 5: tasks: Input should be a valid tuple"),
    ],
    ids=[
        "short",
        "short-in-another-order",
        "parent-without-a-value",
        "parent-with-only-a-comment",
        "without-a-parent",
        "task-with-a-branch",
        "task-with-a-tier",
        "task-with-a-tier-reason",
        "task-with-merge-after",
        "plan-with-spec-pr",
        "plan-archived",
        "cycle",
        "task-with-a-pre-approval",
        "without-tasks",
        "empty-task-list",
        "tasks-without-a-value",
    ],
)
def test_the_reader_reads_a_short_manifest_and_refuses_a_field_of_the_old_form(
    text: str, outcome: ShortPlan | str
) -> None:
    if isinstance(outcome, str):
        with pytest.raises(PlanRefusedError, match=f"^{re.escape(f'{PATH} {outcome}')}"):
            parse_plan(PATH, text)
    else:
        assert parse_plan(PATH, text) == outcome
