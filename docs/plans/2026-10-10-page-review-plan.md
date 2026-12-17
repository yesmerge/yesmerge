# Plan — the page review

This plan carries out the design spec `docs/specs/2026-10-10-page-review-design.md`. This plan
calls that file "the spec". The page the human reads is
`docs/proposals/2026-10-10-page-review.html`. A section number in this plan names a section of the
spec.

Every term of this plan has the meaning that the list of terms of the spec gives.

## How the tasks run

- The plan has three tasks, each a task of the devcycle repository.
- The runner starts T1 and T3 when the spec PR has merged. The runner starts T2 when T1 has merged.
- T3 merges after T1 and T2 have merged.
- A task's worker works in the worktree of the task's branch, `page-review/<id>`.
- A task's end-to-end check runs the PR's code with `uv run` in the task's worktree, with
  `DEVCYCLE_DB` set to a database file in a temporary folder. The check never writes the real
  database.
- T1's stop message carries the migration line that the `decision-brief` skill asks for. Migration
  `0014_page_review_runs.sql` adds one column with a default and changes no stored row.
- T3's worker merges the default branch first and writes on top of the section layout that PR 477
  gave the skill `writing-design-specs`. When PR 477 has not merged, T3's worker waits for PR 477.
- The worker of T2 and the worker of T3 write that task's detail at the task's own stage C, from
  the sections of the spec that the table below names.

## The tasks

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | sections 3.2, 3.3 and 3.4 | the column `page` of `review_runs`, the field `page` of a run and of the record JSON, the flag `--page` of `devcycle review launch`, `transcript`, `status` and `report`, a store read that says whether a work item holds a page-review run of the vendor `claude` with the status `ok` | today's `review_runs`, today's review commands, today's model schedule |
| T2 | section 3.5 | the refusal "the proposal gate without a page review" of the Stop hook | T1's store read, today's Stop hook, `[project] proposals_dir` and `[project] specs_dir` |
| T3 | section 3.6 | the page review in stage B1 of the development-cycle standard, the section *The page review* of the skill `independent-review`, the rows of the page review in the skill `writing-design-specs`, the counts of the page review in the brief of the skill `decision-brief` | T1's flag and record key, T2's refusal |

## T1 in detail

**What T1 builds.** Sections 3.2, 3.3 and 3.4 carry every rule. T1 builds these parts.

1. Migration `src/devcycle/store/migrations/0014_page_review_runs.sql`, the one `ALTER TABLE`
   statement of section 3.2.
2. The field `page` in `ReviewRunFacts` of `src/devcycle/models/reviews.py`, and in `PriorRound`.
   The record model takes the disposition `escalated` on a page-review run.
3. The readers of section 3.3 in `src/devcycle/store/reviews.py`. Each reader that the table gives
   "the asked kind" takes the kind as an argument, with stage E as the default. `review_summary`
   reads stage-E runs only. The readers of escalated findings skip the page-review runs.
4. A new store read in `src/devcycle/store/reviews.py` that says whether a work item holds a
   page-review run of the vendor `claude` with the status `ok`. T2 consumes the read.
5. The skip of a page-review run in `second_review_findings` and `first_round_head` of
   `src/devcycle/domain/direction.py`, and the skip of the findings of a page-review run in
   `events_of_signal` of `src/devcycle/cli/direction_events.py`.
6. The flag `--page` in `src/devcycle/cli/__init__.py` and `src/devcycle/cli/review.py`, for
   `launch`, `transcript`, `status` and `report`, with the launch folder name and the refusal of a
   review number above 2 of section 3.4.
7. The arm of a reading in `arm_of_round` of `src/devcycle/domain/review_launch.py`: reading 1
   runs the arm of round 1 of a spec PR, and reading 2 runs the later reviewer's arm.
8. The sentences of `README.md` that describe the review commands.

**Tests.** T1 adds these tests.

- The migration applies to a database at migration 0012, every stored run reads `page` false, and
  the column refuses a value other than 0 and 1.
- One test records a page-review run and a round-1 run with findings on one work item, then reads
  every reader of section 3.3 for each kind and checks that each reader returns the runs of its
  kind only.
- The signal second-review, with a page-review run at an early head, a round-1 run and a round-2
  run with a serious finding: the base of the signal is the head of round 1.
- A page-review run with an escalated finding is stored. The finding raises no event of the
  signal `escalation`, and `devcycle review escalations` does not print the finding.
- `devcycle review status` at a head that holds only a page-review run prints a clean review
  with `--page` and none without the flag.
- The arm of a reading, parametrized over the vendor and the reading number.
- `devcycle review launch --page --review-number 3` is refused.
- The launch folder of a reading differs from the launch folder of the round with the same number.

**End-to-end check.** T1's worker records one page-review run and one round-1 run from JSON files
that the worker writes, with `uv run devcycle review record` against a scratch database. The
worker reads both runs back with `uv run devcycle sql --readonly`, and runs
`uv run devcycle review status` with and without `--page`. The neighbouring case is
`uv run devcycle review report` without the flag, which must print the round-1 run and not the
page-review run.

## Tasks

```yaml
archived: true
name: page-review
spec_pr: 470
tasks:
  - id: T1
    title: Record a page review apart from the rounds of stage E
    tier: human
    tier_reason: "list: \"schema migrations, backfills and other one-off writes to production data\""
    branch: page-review/T1
    start_after: []
    merge_after: []
    forecast: 120
  - id: T2
    title: The Stop hook refuses the proposal gate without a page review
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: page-review/T2
    start_after: [T1]
    merge_after: []
    forecast: 50
  - id: T3
    title: The page review in the standard and in three skills
    tier: human
    tier_reason: "list: \"the process documents, exactly the paths in [guard] protected_paths of devcycle.toml, except a small change\""
    branch: page-review/T3
    start_after: []
    merge_after: [T1, T2]
    forecast: 0
```
