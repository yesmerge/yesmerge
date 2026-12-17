# Plan — a check that finds a wrong direction early

This plan carries out the design spec `docs/specs/2026-10-05-direction-check-design.md`. This plan
calls that file "the spec". The page the human reads is
`docs/proposals/2026-10-05-direction-check.html`. A section number in this plan names a section of
the spec.

Every term of this plan has the meaning that the list of terms of the spec gives.

## How the tasks run

- The plan has six tasks, each a task of the devcycle repository.
- The runner starts T1 when the spec PR has merged. The runner starts each other task when the
  tasks of its `start_after` list have merged.
- A task's worker works in the worktree of the task's branch, `direction-check/<id>`.
- Each PR raises the version in `pyproject.toml` and `uv.lock`.
- A task's end-to-end check runs the PR's code with `uv run` in the task's worktree, with
  `DEVCYCLE_DB` set to a database file in a temporary folder. The check never writes the real
  database.
- A test never starts a model. A test replaces the command line of a run with a script that prints
  a fixed report.
- An end-to-end check that starts a real run starts one run, and names its model and its tokens in
  the `stage_d` record.
- An end-to-end check that writes an issue or a comment on GitHub marks the record as written by a
  stage-D check, and removes the record when the check ends.
- No task changes what a session does until T6 merges. Until then no standard and no skill names
  the new commands.
- T1's stop message carries the migration line that the `decision-brief` skill asks for. Migration
  `0011_challenges.sql` adds one empty table and changes no row.
- T1, T4 and T5 each add a prompt. The stop message of each carries the prompt and one report
  of a real run as the evidence of a prompt change.
- The worker of a task later than T1 writes that task's detail at its own stage C, from the
  sections of the spec that the table below names.

## The tasks

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | sections 3.2, 3.3 and 3.4 at signals 1 and 3, the events of signal 1, the skill folder and the prompt `PULL_REQUEST.md` | the table `challenges` with its store module, the launcher of a run, the reader of the answer lines, the material folder of a pull request, `devcycle challenge pr` at signals 1 and 3 | the launch functions of a review arm, the escalated findings of `src/devcycle/store/reviews.py`, `devcycle tier demote` |
| T2 | the functions and the events of signals 2 and 4 to 6 of section 3.1, the measurement of a finding that lands on a fix, the printed lines of signals 1, 2 and 4 to 6, the calls of `devcycle challenge pr` at signals 2 and 4 to 6 with the answer `change, rewrite`, and the trigger `challenge` | the four functions, the printed lines of `devcycle complexity checkpoint` and `devcycle review record` | T1's command, the complexity ladder, the review rows |
| T3 | section 3.8 | `devcycle challenge list`, `devcycle challenge disagree`, the inbox line | T1's table |
| T4 | sections 3.5 and 3.6, the functions of signals 7 to 9, and the prompt `FILE.md` | the From line, `--from-pr`, the direction issue, the pause, the table `[direction]`, `devcycle challenge file`, `devcycle challenge close` | T1's table, launcher and reader |
| T5 | section 3.7, the role `claude-strongest`, and the prompts `INVENTOR.md` and `JUDGE.md` | `devcycle challenge designs`, the comment with the judge's report, and the judge's row | T4's material folder of a part, T1's launcher |
| T6 | section 3.9, and section 3.10 without the skill folder | the check `direction` of the gate, the new `review_cycle`, the standards, the skills and the README in the new words | T1 to T5 |

## T1 in detail

**What T1 builds.** Sections 3.2, 3.3 and 3.4 carry every rule. T1 builds these parts.

1. Migration `0011_challenges.sql` with the columns of section 3.3. The table is `STRICT`. A CHECK
   lists the kinds, and a CHECK lists the answers.
2. The new module `src/devcycle/models/challenges.py` with the names of the nine signals, the
   kinds, the answers, and the models of a new row and a stored row.
3. The new store module `src/devcycle/store/challenges.py`: write a row, read the rows of a work
   item, and read the answer of an event.
4. The entries of the new table in `MODELS`, `FOREIGN_KEYS`, `VALID_ROWS` and `CLOSED_VALUE_SETS`
   of `tests/test_schema.py`.
5. In the new module `src/devcycle/domain/direction.py`: the reader of the answer lines of section
   3.2, the events of signal 1, the trigger of each signal of section 3.4, and the rules of steps 1
   to 3 of section 3.4.
6. In the new module `src/devcycle/cli/challenge.py`: the launcher of a run for a model role, built
   on `arm_command`, `run_to_log`, `codex_session_id` and `_arm_environment`. A Codex run gets the
   `-o` option. A Claude run uses the new settings file
   `src/devcycle/workers/challenger_settings.json`.
7. The material folder of a pull request: the requirement, the diff and the review threads.
8. `devcycle challenge pr <n> --signal <name> --reason "<line>" [--finding <id>]` with the steps of
   section 3.4, and its entry in the argument parser of `src/devcycle/cli/__init__.py`. T1 accepts
   the signals 1 and 3. T2 adds the signals 2 and 4 to 6. Signal 9 is evaluated from T4 on.
9. The comment on the pull request. Its first line names the challenger, the signal and the
   answer.
10. The skill folder `src/devcycle/skills/direction-check/` with `SKILL.md` and `PULL_REQUEST.md`.
    `SKILL.md` says how a session starts the command and what the session does on each answer,
    the rewrite of requirement P18 among them. `PULL_REQUEST.md` carries the steps of section 3.4,
    the grouping by subject of requirement P17, the clause of `change, rewrite` at signal 4, and
    the answer lines of section 3.2. T1 writes the whole prompt, because T2 is tier auto and the
    skill folder is a protected path.

**Tests.**

- A report with each of the four answers is read to its answer. A report without an `ANSWER:`
  line, with an unknown answer, or without an `OUTSIDE:` line is refused.
- A finding that scores 9 at the signal `escalation` starts no run, stores no row, posts one
  comment, and demotes the pull request with the trigger `escalation`.
- A work item with two answers of any kind still starts a run, by issue #2260.
- A second call for the same escalated finding is refused. A call for a second escalated finding
  of the same work item with another `dedup_key` starts a run and stores a second row.
- A call with a finding that names no event of the work item is refused, such as a later finding
  below 9 with the `dedup_key` of an earlier escalated finding, by issue #2667.
- At the signal `escalation` a report with the plain answer `keep` makes a failed run. At the
  signal `failed-fixes` a report with the answer `keep, apply the fix` makes a failed run.
- A pull request that is already tier human keeps its tier on the answer `change`, and gets no
  new tier change.
- The answer `keep, apply the fix` stores a row with the id of the finding, posts one comment,
  and leaves the tier unchanged.
- The answer `keep, leave the fix out` and the answer `change` each store a row and demote the
  pull request with the trigger of the signal.
- At the signal `failed-fixes` a report that advises `keep` is stored as "change" and demotes the
  pull request.
- The settings file of a run allows no `devcycle backlog file` and no edit.
- A signal of the kind file is refused. In T1 the signals 2 and 4 to 6 are refused too.
- A run that fails once and then answers stores one row with the answer.
- Two failed runs store no row, post one comment with both log paths, and demote the pull
  request. A run that exits with an error fails. A report without an answer line fails.
- The requirement of a `backlog/<n>` branch is the issue, of a plan branch the plan task, and of
  any other branch the body of the pull request.
- The migration test opens a database of schema 10 and reads the empty table.

**Stage D.** The check uses a scratch database.

1. The check records one review round of the task's own PR with two escalated findings in the
   scratch database, with `devcycle review record`.
2. `uv run devcycle challenge pr <the task's own PR> --signal escalation --finding <the first id>
   --reason "stage-D check"` starts one real run. The command prints an answer, and the scratch
   database holds one row with the id of the finding, the report and the session.
3. The pull request carries one new comment that names the challenger. The check removes the
   comment.
4. The neighbouring case `--signal issue-count` is refused and starts no run.
5. The same call for the second finding, with a script in place of the run that prints no answer
   lines, starts the script twice, stores no row, and posts one comment with both logs. The pull
   request keeps its tier human. The check removes the comment.

## Notes for the later tasks

- **T2, the functions.** Each function is pure and takes the rows that the caller already holds:
  the ladder of `src/devcycle/domain/complexity.py`, the forecast of the plan task, and the
  findings of `src/devcycle/store/reviews.py`.
- **T2, the second checkpoint.** Signal 5 needs two `feature` rows of the work item. Signal 6 needs
  a `review_round` row whose label ends in `-simplified`.
- **T2, the events.** Each function returns the events of its signal: the first checkpoint that
  fired signals 2, 5 and 6, and round 2 for signal 4. `devcycle review record` prints one line
  for each escalated finding without an answer.
- **T2, a finding that lands on a fix.** The function takes the round-1 and round-2 heads of
  `review_runs`, the changed lines of `git diff` between them, and the file and line of each
  accepted round-2 finding that scores 7 or more, read from its comment on GitHub. Tests: a
  finding on a changed line lands, a finding on an unchanged line of a changed file does not, and
  a finding with no line does not.
- **T2, the rewrite answer.** At signal 4 the reader of the answer lines accepts
  `change, rewrite`, the command stores `change-rewrite`, keeps the tier and prints the subject
  and the rule. At every other signal that answer makes a failed run.
- **T2, the score of signal 4.** `devcycle challenge pr` reads the score of the signal
  `second-review` from the recorded findings. T2 adds that read. T1 reads the score of signal 1
  from the finding.
- **T2, the trigger.** `DemotionTrigger` in `src/devcycle/models/tier_changes.py` gains `challenge`.
  The column `cause` is free text, so no migration is needed.
- **T3, the inbox line.** `src/devcycle/cli/guard_report.py` holds the pattern: a count function
  of the store, a helper that returns one optional line, and a print after `print_awaiting`.
- **T3, the quote.** `devcycle challenge disagree` checks the quote with the functions of
  `src/devcycle/domain/approvals.py` that `devcycle approve` calls.
- **T4, one file.** A direction issue names one file. The pause never drops an issue with the
  label `direction`. After it files a direction issue, the function reads the open direction
  issues of the file again, and drops its own issue with `devcycle backlog drop` when one with a
  lower number exists. `backlog_line_of` skips a direction issue while an open direction issue
  with a lower number names the same file. A test files two direction issues for one file and
  sees one worker start.
- **T4, the close.** `devcycle challenge close` posts the note, closes the direction issue as
  completed, and closes the work item of the worker. Signals 7 to 9 read the close time of the
  newest closed direction issue of the file from GitHub. A test closes a direction issue on
  GitHub alone and sees the pause end.
- **T4, the tier.** On a "change" with the cause `requirement` or `design`, the skill tells the
  worker to run `devcycle backlog set-tier <issue> --to human` before the brief.
- **T4, the label.** `src/devcycle/cli/project.py` creates the tier labels of a repository. T4 adds
  the label `direction` there.
- **T4, the prompt of the worker.** `_backlog_start` in `src/devcycle/cli/runner.py` reads the
  issue before the launch. An issue with the label `direction` gets the prompt of the new template
  `src/devcycle/workers/direction_issue.md`.
- **T4, the count of signal 8.** One call reads the issues that changed in the counted hours, open
  or closed. The function keeps the issues that were created in those hours.
- **T4, the worker without a pull request.** `_note_the_backlog_items_without_a_pr` in
  `src/devcycle/cli/runner_pass.py` writes a `failed` note for a backlog worker that ended without
  a pull request. T4 tests that a closed direction issue gets no such note.
- **T4, the template.** `tests/test_init.py` asserts that the written template loads as the
  defaults. The table `[direction]` stays commented in
  `src/devcycle/project/templates/devcycle.toml`.
- **T4, stage D.** The check files four marked issues that name a scratch path, in the real
  repository and with a scratch database. It reads the direction issue, runs one dry pass of the
  runner and reads the note of a waiting issue. It starts one real run of `devcycle challenge
  file` on the marked direction issue, and carries the prompt and the report as the evidence of
  the prompt change. It then closes every issue that it filed.
- **T5, Codex out.** `src/devcycle/domain/later_reviewer.py` reads the Codex limits. T5 uses the
  same read to decide whether the Codex inventor runs.
- **T5, the forms.** `devcycle challenge designs` has the two forms of section 3.7. The judge's
  report is posted as one comment on the direction issue or on the pull request.
- **T5, the order of the reports.** The command shuffles the three reports before it names them A,
  B and C, and stores which report is which in the rows.
- **T6, one answer for each event.** At tier auto the check `direction` asks for one "keep"
  answer for each event of signals 2 and 4 to 6. At signal 4 a `change-rewrite` answer passes
  too. `review_cycle` asks for one answer
  `keep, apply the fix` for each escalated finding.
- **T6, the turn-on.** T6 registers the check `direction` in `_CHECKS` of
  `src/devcycle/cli/gate.py` after `review_cycle`, and changes `review_cycle` in
  `src/devcycle/domain/gate.py` to read the answers of the escalated findings. `escalations_of` in
  `src/devcycle/store/reviews.py` returns the id of each finding. T6 edits the standards and the
  skills in the same PR, so the rule and the route arrive together.
- **T6, the cycle policy.** The cycle policy of stage E starts the third cycle from signal 4, as
  section 3.10 says, and *Reading the cycle* of the skill `independent-review` follows.
- **T6, the texts.** The worker reads sections 3.1, 3.4, 3.6 and 3.7 as merged, and writes each
  text per the writing standards for instruction documents.

## The forecasts

| Task | Net source lines |
|---|---|
| T1 | +300 |
| T2 | +130 |
| T3 | +70 |
| T4 | +230 |
| T5 | +100 |
| T6 | +55 |
| All tasks | +885 |

The page forecasts about +880.

## Tasks

```yaml
archived: true
name: direction-check
spec_pr: 319
tasks:
  - id: T1
    title: The record of a run and the challenger of one pull request
    tier: human
    tier_reason: "list: \"schema migrations and anything touching production data\""
    branch: direction-check/T1
    start_after: []
    merge_after: []
    forecast: 300
  - id: T2
    title: The measured signals of one pull request
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: direction-check/T2
    start_after: [T1]
    merge_after: []
    forecast: 130
  - id: T3
    title: The list of keeps and the inbox line
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: direction-check/T3
    start_after: [T1]
    merge_after: []
    forecast: 70
  - id: T4
    title: The signals on a file, the pause and the challenger of one file
    tier: human
    tier_reason: "list: \"the process documents\""
    branch: direction-check/T4
    start_after: [T1]
    merge_after: []
    forecast: 230
  - id: T5
    title: The inventors and the judge
    tier: human
    tier_reason: "list: \"LLM prompts and model choices\""
    branch: direction-check/T5
    start_after: [T4]
    merge_after: []
    forecast: 100
  - id: T6
    title: The merge check, the standards and the skills in the new words
    tier: human
    tier_reason: "list: \"the process documents\""
    branch: direction-check/T6
    start_after: [T2, T3, T4, T5]
    merge_after: []
    forecast: 55
```
