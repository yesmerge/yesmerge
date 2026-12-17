# Plan — the escape line

This plan carries out the design spec `docs/specs/2026-10-07-escape-line-design.md`. This plan calls
that file "the spec". The page the human reads is `docs/proposals/2026-10-07-escape-line.html`. A
section number in this plan names a section of the spec.

Every term of this plan has the meaning that the list of terms of the spec gives.

## How the tasks run

- The plan has three tasks, each a task of the devcycle repository.
- The runner starts T1 and T3 when the spec PR has merged. The runner starts T2 when T1 has merged.
- T3 merges after T1 has merged.
- A task's worker works in the worktree of the task's branch, `escape-line/<id>`.
- Each PR that changes the package raises the version in `pyproject.toml` and `uv.lock`.
- A task's end-to-end check runs the PR's code with `uv run` in the task's worktree, with
  `DEVCYCLE_DB` set to a database file in a temporary folder. The check never writes the real
  database.
- T1's stop message carries the migration line that the `decision-brief` skill asks for. Migration
  `0012_escapes.sql` adds one empty table and changes no row.
- The worker of T2 and the worker of T3 write that task's detail at the task's own stage C, from
  the sections of the spec that the table below names.

## The tasks

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | sections 3.1, 3.2, 3.4, 3.5 and 3.6, and the cause names of 3.3 | the reader of the escape line, the cause names, the two label names, the gate check `escape_line`, the table `escapes` with its store module, the row written at the merge | today's gate, today's `devcycle deliver`, the label constant of `domain/health.py` |
| T2 | section 3.7 | the command `devcycle escapes` | T1's table, T1's store module, T1's cause names |
| T3 | section 3.8, and the cause table of 3.3 in the skill `escape-line` | the escape line and the repair PR in the development-cycle standard, the cause table in the skill `escape-line`, the escape line in the worker prompt of a backlog issue | T1's check and T1's cause names |

## T1 in detail

**What T1 builds.** Sections 3.1, 3.2, 3.4, 3.5 and 3.6 carry every rule. T1 builds these parts.

1. The new module `src/devcycle/domain/escapes.py`: the enumeration of the six cause names in the
   order of section 3.3, the two label names of section 3.2, the model of a parsed escape line,
   and the reader of section 3.1.
2. Migration `0012_escapes.sql` with the columns and the two checks of section 3.5.
3. The new store module `src/devcycle/store/escapes.py`: write one row, and read the rows of one
   project merged since a given time.
4. The check `escape_line` in `src/devcycle/domain/gate.py`, with the outcomes of the table of
   section 3.4.
5. The facts of the check in `src/devcycle/cli/gate.py`: the labels of the backlog issue behind a
   `backlog/<n>` branch, read from `TIER_ISSUES`, the delivery that names the PR's work item its
   remedy, and the read of the named PR's state. The check sits after
   `intake_line` in the list of checks.
6. The write of section 3.6 in `_write_merge` of `src/devcycle/cli/deliver.py`, inside the
   transaction of the stage write, with the printed line.
7. The sentences of the *Deliveries* section and of the gate's part of `README.md` that name the
   check `escape_line` and the row written at the merge.

**Tests.** T1 adds these tests.

- The reader, with one parametrized test over the lines of this list: both forms, a `#` before
  the number, a PR written as `<owner>/<repo>#<N>`, which is a problem, a small stage letter, each of the six causes, a cause
  `other` with its text, a cause `other` without a text, a cause with a text that takes none, an
  unknown cause, two causes, a stage letter outside A to G, a line that starts with `Escape.` and
  holds nothing else, two escape lines in one body, and a body without an escape line.
- The check, with one parametrized test over the seven rows of the table of section 3.4.
- A `backlog/<n>` branch whose issue carries the label `escape` is a repair PR. The same branch
  with the label `health-review` is a repair PR. The same branch with neither label is not.
- A PR that a delivery names its remedy is a repair PR.
- The migration applies to a database at migration 0011, and both checks of the table refuse a
  row that breaks them.
- A delivery of a PR with a valid line writes one row in the transaction of stage 1. A second run
  of `deliver` writes no second row.
- A delivery of a PR with `Escape. None.` writes a row with the four columns empty.
- A delivery of a PR without an escape line writes no row.
- A delivery of a PR that merged outside the gate with a line that does not parse writes no row,
  prints the problem and reaches stage 1. The same holds for a line that names the PR itself.
- A delivery that restarts after the merge writes the row from the body that GitHub returns at
  the restart.

**End-to-end check.** T1's worker runs the gate with `uv run devcycle gate check` against a
scratch database, on test PR bodies that the worker supplies, and reads the printed row
`escape_line` for a repair PR without the line, for a repair PR with a valid line, and for a PR
that is not a repair PR. The worker then writes one row through the store module and queries the
row back with `uv run devcycle sql --readonly`. The neighbouring case is the row `intake_line`,
which must read as before.

## Tasks

```yaml
archived: true
name: escape-line
spec_pr: 384
tasks:
  - id: T1
    title: The escape line, its gate check and its table
    tier: human
    tier_reason: "list: \"schema migrations, backfills and other one-off writes to production data\""
    branch: escape-line/T1
    start_after: []
    merge_after: []
    forecast: 190
  - id: T2
    title: The command devcycle escapes
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: escape-line/T2
    start_after: [T1]
    merge_after: []
    forecast: 90
  - id: T3
    title: The escape line in the standard and in the worker prompt
    tier: human
    tier_reason: "list: \"the process documents\""
    branch: escape-line/T3
    start_after: []
    merge_after: [T1]
    forecast: 0
```
