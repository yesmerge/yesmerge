# One stage B with a head that the human approves: plan

## Design spec

`docs/specs/2026-11-05-one-stage-b-design.md`. Section 5 of the design spec defines the terms of
this plan.

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | 3.1, 3.2, 3.3, and S14 in `src/devcycle/domain/tiers.py` | one stage B in the instruction documents; the section *The head* of the `writing-design-specs` skill; the new words of item 4 | nothing |
| T2 | 3.4 | devcycle without `--page`, the page check of the stop hook and `proposals_dir` | T1's instruction documents, which no longer run `--page` |

## Tasks

```yaml
name: one-stage-b
tasks:
  - id: T1
    title: Make stage B one stage whose design spec opens with the head
    start_after: []
    forecast: 5
  - id: T2
    title: Remove the code of the page review and of the proposal page
    start_after: [T1]
```

## Task 1

1. Invoke the `writing-instructions` skill before you edit an instruction document.
2. Rewrite stage B, the list of stops, *Before you add a part*, the intake paragraph of *Task
   tiers*, item 4 and *Terms* of `src/devcycle/standards/cycle-standards.md`, as 3.1 and S14 say.
3. Rewrite `src/devcycle/skills/writing-design-specs/SKILL.md` as 3.1 says: its description, the
   section *The head* with S2, S3 and S5 to S8, the steps of stage B with S9 to S12, the sections
   of the design spec of S4, and the checklist.
4. Remove `src/devcycle/skills/writing-proposal-pages/` and
   `src/devcycle/skills/independent-review/page-review.md`. Change every instruction document that
   names them, the proposal page, the proposal stop, the page review or a page round, as 3.1 says:
   `writing-standards.md`, the `independent-review` skill and its `RUBRIC.md`, the
   `decision-brief` and `clean-code-review` skills, and the prompts `reviewer/reuse.md` and
   `challenger/pull_request.md`. Leave the `--page` flag in no instruction.
5. Change `SPEC_ITEM` of `src/devcycle/domain/tiers.py` to the words of S14, and remove
   `writing-proposal-pages` from the skill list of `tests/test_standards.py`. Update the prompt
   snapshots under `tests/prompt_snapshots/` that the prompt changes alter.
6. Search `src/` and `tests/` for "proposal page", "proposal stop" and "page review", and for the
   old words of item 4. Change each text that T1's documents make false. Leave the code of 3.4 to
   T2.
7. Run `uv run pytest tests/test_standards.py tests/test_gate_rules.py tests/test_direction.py`
   and the snapshot tests of the prompts.
8. Open the PR at tier human on item 8, because the PR removes process documents, row 2 of the
   table of item 8.
