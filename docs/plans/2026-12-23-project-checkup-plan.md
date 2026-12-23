# The checkup that a worker runs on the first backlog issue of a project: plan

## Design spec

`docs/specs/2026-12-23-project-checkup-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S12 to S14; section 3.6, *`yesmerge backlog picks`* | the command `yesmerge backlog picks`, the log `checkup-picks`, the format of the findings file, and `CHECKUP_TITLE` | nothing |
| T2 | S1 to S11 and S15; section 3.1, *The checkup issue*, to section 3.5, *The brief and the pick*, and section 3.7, *Filing the picks* | the skill `project-checkup` with its sections *Filing the checkup issue* and *The worker of a checkup issue*, and the checkup paragraph of a worker's prompt | `yesmerge backlog picks`, the format of the findings file, and `CHECKUP_TITLE` of T1 |

## Tasks

```yaml
name: project-checkup
tasks:
  - id: T1
    title: Add yesmerge backlog picks, which checks the cap of a checkup and logs the human's picks
    start_after: []
    forecast: 115
    where: [src/yesmerge/cli/checkup_picks.py, src/yesmerge/cli/parser.py, src/yesmerge/domain/backlog.py, tests/test_checkup_picks.py, docs/architecture.md, docs/manual.md]
  - id: T2
    title: Add the skill project-checkup, and send the worker of a checkup issue to it
    start_after: [T1]
    forecast: 5
    where: [plugin/skills/project-checkup/SKILL.md, src/yesmerge/prompts/worker/checkup_issue.md, src/yesmerge/workers/__init__.py, tests/test_workers.py, docs/architecture.md, docs/manual.md]
```

## Task 1

1. Add `CHECKUP_TITLE = "Checkup of the project"` to `src/yesmerge/domain/backlog.py`, with a comment
   that names the checkup issue.
2. Add the module `src/yesmerge/cli/checkup_picks.py` with:
   - the model `CheckupFinding` with the fields `id`, `title`, `dimension` and `kind` of section 3.6,
     each `dimension` and each `kind` as a `Literal` of the values of section 3.6, and `id` checked
     against the pattern `F<number>`;
   - the model `CheckupFindings` with the field `findings`, which refuses every other field and a
     repeated id;
   - the constants of the cap, five quick wins and three long runs, and of the comment's marker
     `The picks of the checkup:`;
   - the model of the log line, with the fields of step 4 of section 3.6;
   - the function `picks`, which takes steps 1 to 5 of section 3.6, and prints the comment it posted.
3. Register the action `picks` of `yesmerge backlog` in `add_backlog_actions` of
   `src/yesmerge/cli/parser.py`: the positional issue number, the positional path of the findings file,
   and `--picked` with zero or more ids.
4. Write `tests/test_checkup_picks.py`:
   - one parametrized test of the refusals of section 3.6: a sixth quick win, a fourth long run, an
     unknown dimension, an unknown field, a repeated id, a picked id that the file lacks, a closed
     issue, another title, and an issue that holds the comment of the picks;
   - one system test that runs `yesmerge backlog picks` with a mocked GitHub origin, and checks the log
     lines of each finding and the posted comment;
   - one test with no picked id, which logs each finding as not picked.
5. Add the action `picks` to the line of `yesmerge backlog` in *The commands* of `docs/architecture.md`,
   and the log `checkup-picks` to the paragraph of the logs. Describe the action in `docs/manual.md`.
6. Run `uv run pytest tests/test_checkup_picks.py tests/test_architecture.py`.
