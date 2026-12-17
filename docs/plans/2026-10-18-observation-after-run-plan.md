# Plan — observation after a scheduled run

This plan carries out the design spec `docs/specs/2026-10-18-observation-after-run-design.md`. This
plan calls that file "the spec". The page the human reads is
`docs/proposals/2026-10-16-observation-session.html`. A section number in this plan names a section
of the spec.

Every term of this plan has the meaning that the *Terms* sections of the spec and of the page give.

## How the tasks run

- The plan has three tasks, each a task of the devcycle repository.
- The runner starts T1 when the spec PR has merged, T2 when T1 has merged, and T3 when T2 has
  merged.
- T2 merges after T1, because a worker that follows the skill `observation-issue` writes a time in the
  not-before line, and the runner before T1 holds such an issue as a line with no date.
- T3 merges after T2, because the body of the issue that T3 files tells the worker to follow the
  skill `observation-issue` that T2 writes.
- A task's worker works in the worktree of the task's branch, `observation-after-run/<id>`.
- A task's end-to-end check runs the PR's code with `uv run` in the task's worktree, with
  `DEVCYCLE_DB` set to a database file in a temporary folder. The check never writes the real
  database.
- A check that needs an issue on GitHub writes its own. The worker marks the issue as written by a
  stage-D verification and closes the issue after the check.
- The worker of T2 and the worker of T3 write that task's detail at the task's own stage C, from
  the section of the spec that the table below names.

## The tasks

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | section 4.1 | a not-before line that holds a day or a local time, `BacklogBody.not_before` as an aware datetime, `backlog_wait` that takes the time of the pass | today's not-before line, `backlog_wait`, and its two callers in `cli/runner.py` and `dashboard/board.py` |
| T2 | section 4.2 | the skill `observation-issue`, which the green delivery of stage G names, with the observation title and the three ends of an observing worker, and the paragraph of the backlog-issue prompt for an observation issue | T1's time in the not-before line, today's `devcycle complete`, `devcycle resolve` and the supervisor's state `issue dropped, item open` |
| T3 | section 4.3 | the delivery field `OVERDUE` among the live deliveries, the state `observation overdue` and its action, which files an observation issue once per PR | T2's observation title and its prompt paragraph, today's `file_issue`, `is_stuck`, `github.issues_with_label` and the supervisor's state table |

## Task 1 in detail

T1 is the thin slice from a line in an issue's body to the runner's start of the issue.

1. In `_not_before` of `src/devcycle/domain/backlog.py`, return
   `datetime.fromisoformat(line[1]).astimezone()`, and keep the `ValueError` branch. Change the
   problem text to name both forms. Change the type of `BacklogBody.not_before` to an aware
   `datetime | None`, and its comment.
2. Test the parser with one parametrized test: a day, a day and a time, a line in bold, a text that
   holds neither form, and no line.
3. Make `backlog_wait` of `src/devcycle/domain/runner.py` take the aware `now` in place of
   `today`, and compare with `now < not_before`. Write the reason with the time when the line holds
   one, and with the day alone otherwise. Update the docstring.
4. Pass the time of the pass at `src/devcycle/cli/runner.py:567` and the time of the page at
   `src/devcycle/dashboard/board.py:487`. Remove each `today` that no other line reads.
5. Test `backlog_wait` at one minute before the time, at the time, and at a day alone before and
   after its midnight.
6. End to end: in a temporary database, run `devcycle runner pass --dry-run` against a test issue
   whose not-before line holds a time ten minutes ahead. Check that the pass prints the issue as
   `not before <the time>`. Edit the line to a time one minute behind, run the dry pass again, and
   check that the issue is the next to start.

## Tasks

```yaml
archived: true
name: observation-after-run
spec_pr: 551
tasks:
  - id: T1
    title: Read a local time in the not-before line of a backlog issue
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: observation-after-run/T1
    start_after: []
    merge_after: []
    forecast: 20
  - id: T2
    title: Tell the delivering worker to file an observation issue, and its worker how to end
    tier: human
    tier_reason: "list: \"the process documents, exactly the paths in [guard] protected_paths of devcycle.toml, except a small change\""
    branch: observation-after-run/T2
    start_after: [T1]
    merge_after: [T1]
    forecast: 0
  - id: T3
    title: File an observation issue for a delivery owed 24 hours after its merge
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: observation-after-run/T3
    start_after: [T2]
    merge_after: [T2]
    forecast: 70
```
