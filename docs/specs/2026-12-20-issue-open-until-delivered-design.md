# Keep an issue open until its delivery ends, and show what the delivery waits for: design

## Head

### Problem

On 2026-12-18, PR msoikis/devcycle#3197 of issue msoikis/devcycle#3170 merged, and one command of its
section "After the merge" waited 37 minutes for the human. Meanwhile:

- The merge had closed the issue, so an issue that waits for it could start.
- The inbox said that nothing waited for the human, though the worker ended at `GATE: decision`.
- The parent read "blocked as a parent with 0 open sub-issues of 10", and its sub-issues had left the
  dashboard.

In the 30 days to 2026-12-20, 10 of 371 deliveries of msoikis/devcycle stayed open more than 30 minutes
after the merge, and one stayed open 119 hours. All 26 merged `backlog/<n>` PRs of yesmerge/yesmerge name
their issue with a word that closes it at the merge, such as `Closes #57`.

### Proposal

An issue stays open while its merged PR still needs an action, and the dashboard says which one.

- The dashboard shows a merged task as **Merged · delivering**, **Merged · your step**, **Merged ·
  your decision**, **Merged · delivery failed** or **Merged · checking**, and a finished task as
  **Done**, each with a description line. The hover adds the commands, the start of the wait and the
  issues that the task holds back.
- The inbox lists a decision that a worker asks after the merge.
- A waiting issue names the reason, such as "waits for #3170: merged, needs your step". A parent reads
  "Waits · 9 of 10 sub-issues done" with the same reasons, and keeps its sub-issues shown.
- The merge gate refuses a PR whose title, body or commit message closes its backlog issue at the
  merge, so the issue stays open.
  `yesmerge deliver` closes the issue once the deploy and its probes pass.
- When the PR has commands under "After the merge", a comment on the issue names them, and
  `yesmerge complete` closes the issue.
- After a red delivery, or a merge outside `yesmerge deliver`, each command that no session ran becomes a
  sub-issue. The issue closes at its last sub-issue.
- The cycle standard tells a worker to write `Issue: #<n>` in the PR body, and to open the issue again
  for an action that it finds after the close.

### Architecture

```mermaid
flowchart LR
  G[merge gate] -->|refuse a PR that closes issue n at the merge| D
  D[yesmerge deliver] -->|comment, close after the probes| I[issue n on GitHub]
  C[yesmerge complete and resolve] -->|close| I
  V[supervisor step] -->|close after a merge outside deliver| I
  C -->|file each command that did not run| H[sub-issues of issue n]
  V -->|file each command| H
  D -->|steps| T[(deliveries)]
  T --> F[board facts]
  B[PR body: After the merge] --> F
  P[process table, last turn, production-check issues] --> F
  F --> R[board rules: the delivery wait]
  R --> X[inbox]
  R --> S[dashboard and yesmerge board]
```

### New parts

- The gate's check `issue_stays_open`, which refuses a PR whose title, body or commit message closes
  issue n of the PR's `backlog/<n>` branch. The closest part, the check `intake_line`, reads only the first line of the body.

### Size

Three tasks, about 425 net source lines, no new table and no new service.

### Mockup

![The Tasks tab with a merged task in each delivery wait](2026-12-20-issue-open-until-delivered-rows.svg)

### Examples

`yesmerge board` on a plan:

```text
#3078 Machine reports in a private repository:
  #3170 Read both repositories in the weekly report  auto  merged · your step  #3197  since 12m  blocks=1
        #3197 is merged, run 1 command to finish: set the repository for the machine reports
```

The comment on the issue at the merge:

````text
Merged in #3197. Stays open until these commands run and the change is checked in production:

```
yesmerge config set 'health.issue_repos."yesmerge/yesmerge"' msoikis/devcycle
```
````

### Questions

None.

### Changed since we agreed

- *Size*: we agreed to build the states and the closing rule together. The plan builds them in three
  PRs, the closing rule last, because each task works alone.
- *Proposal*: we agreed that `yesmerge deliver` opens an issue again that the merge closed. The human
  decided on PR #158 that the gate prevents the close, and that YesMerge opens no issue again.
- *Proposal*: we agreed that the issue is closed while the task reads **Merged · checking**. With commands,
  it stays open, because `yesmerge complete` closes it after the production check.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | After the merge, `yesmerge deliver` leaves issue n of a `backlog/<n>` branch open. The gate refuses a PR whose title, body or commit message closes issue n, or the parent that an added plan names, by a word such as `Closes`. YesMerge never opens a closed issue n again. Only a worker does, in the case that S16 names. |
| S2 | When the section "After the merge" of the PR body holds a command and issue n is open, `yesmerge deliver` posts one comment on issue n that names the merged PR and quotes each command. |
| S3 | When the delivery reaches step 4 and the section holds no command, `yesmerge deliver` closes issue n as completed, after a comment that names the PR. An issue with an open sub-issue stays open, as today. |
| S4 | `yesmerge complete` closes issue n, when it is still open, before it closes the delivery. A failed close leaves the delivery open for a rerun. |
| S5 | `yesmerge resolve` of a merged delivery below step 4 files each command of "After the merge" as a sub-issue of issue n, or without a parent when issue n is closed. An open issue n closes at its last sub-issue. When the section holds no command, the resolve closes issue n as S4 says, after a comment that quotes the reason. A resolve at step 4 files no command, and closes issue n in the same way. A resolve of a delivery that never merged leaves issue n open. |
| S6 | The board gives the task of each open delivery at step 1 or later the state `merged` and one delivery wait, by the rules of section 3.3. |
| S7 | The board shows a task whose PR merged, whose issue closed and whose delivery closed as `done`, also when its work item closed as resolved. |
| S8 | The board gives a row to the branch of each open delivery at step 1 or later, also on no plan. |
| S9 | The inbox lists a decision item for a merged task whose worker ended at `GATE: decision` and whose session no longer works, also while a later PR of its branch is on an inbox list. |
| S10 | A task whose PR merged and whose delivery closed, but whose issue is open, keeps the state `cannot start`. |
| S11 | The Tasks tab shows a merged task as `Merged · <the delivery wait>`, in the group of section 3.4, and a finished task as `Done`. Each status has its description line in the row. |
| S12 | The hover of the description line of a merged task shows the commands of "After the merge", the start of the wait, and the open backlog issues whose After line names the task. |
| S13 | A waiting issue names the delivery wait of each item of its After line that has one, such as `waits for #3170: merged, needs your step`. |
| S14 | The row of a parent whose own work ended, or that never had work of its own, reads `Waits` with `<closed> of <total> sub-issues done`, followed by each sub-issue with a delivery wait in the form of S13. |
| S15 | The dashboard shows the plan of each open issue that has a sub-issue, with or without the label `backlog`, also when no sub-issue is open. |
| S16 | The cycle standard tells a worker on a `backlog/<n>` branch to name issue n in the PR body as `Issue: #<n>`, and to write no word that closes the issue at the merge in the PR title, the PR body or a commit message. It tells a worker that finds a missing action after the close to open the issue again. It tells a worker to write above each command of "After the merge" what the command does. |
| S17 | `yesmerge board` prints the state of a merged task as `merged · <the delivery wait>`, and its description line under the row. |
| S18 | When a PR merged with no delivery, the supervisor step files each command of "After the merge" as a sub-issue of issue n, or without a parent when issue n is closed. Without such a command, it closes issue n as completed. It closes the work item last. |
| S19 | `yesmerge inbox --json` gives a `Merged · your step` task its description line and its commands as the whole ask, before the ask of a later PR of its branch. |
| S20 | The production-check issue that the supervisor step files names each command of "After the merge", and tells its worker to see that each one ran before `yesmerge complete`. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `deliveries` table, `GateRun.deliveries` | reuses | the open delivery's step, owner and merge time give the delivery wait |
| `after_the_merge_commands` of `domain/after_the_merge.py` | reuses | gives the commands of S2, S3, S6, S12, S18, S19 and S20; gains a function that gives the last line of text above each command |
| `production_check_title` of `domain/deliveries.py` | reuses | an open production-check issue can mark the wait `checking` |
| `_OBSERVATION_SOURCE` of `cli/supervisor.py` | moves to `domain/deliveries.py` | section 3.3 tells an issue that the supervisor step filed from one that stage G filed |
| `SeenProcesses` of `cli/board_facts.py` | reuses | tells whether the owner of an open delivery lives |
| `github.comments_by_marker` | reuses | the single comment of S2 |
| `issue_stays_open` of `domain/gate.py` | adds | S1; the check that refuses a PR that closes issue n at the merge |
| `manifest` of `domain/gate.py` | also reads the PR title, the PR body and the commit messages | S1; a closed parent takes no sub-issue |
| `github.compare` | also gives the message of each commit | S1; GitHub follows a closing word in a commit message too |
| `github.closing_pull_request`, `github.reopen_issue` | removes | S1; YesMerge opens no issue again |
| `_reopen_a_parent_that_the_merge_closed` of `cli/backlog.py` | removes | S1; the gate's check `manifest` refuses a PR that closes the parent of an added plan at the merge |
| `file_the_after_the_merge_commands` of `cli/backlog.py` | files under issue n while issue n is open, and runs also in the supervisor step; its text says "No session ran this command" in place of "The delivery ended red" | S5, S18; `file_issue` already files under a parent and takes the label `backlog` from the parent |
| `_close_the_backlog_issue` of `cli/deliver.py` | moves to `cli/backlog.py`, and runs at step 4, in `complete`, in `resolve` and in the supervisor step | S3, S4, S5, S18 |
| `BoardState` `merged` | keeps, for the task of an open delivery at step 1 or later | S6 |
| `BoardState` `cannot start` | keeps | S10; the runner pass replaces such an issue by a new issue, and leaves out an issue whose work item is open |
| `MERGED_STATES` | becomes `FINISHED_STATES`, `done` and `cannot start` | a merged task with an open delivery is no longer finished (S9) |
| `BranchFacts` | gains the field `delivery` | carries the facts of section 3.2 |
| `BoardRow` | gains the field `delivery_wait` | carries the wait to the inbox, the dashboard and `yesmerge board` |
| `_decision_items` of `domain/inbox.py` | skips finished rows and rows whose own PR is on an inbox list | S9 |
| `STATE_STATUSES` of `dashboard/statuses.py` | `done` reads `Done`, `cannot start` reads `Closed` with the detail `its PR merged`, and `merged` leaves the table | S11; only an issue that the backlog does not list, such as a dropped one, shows `cannot start` there |
| `PARENT_WAIT_PREFIX` of `domain/board.py` | removes; a flag of `BoardRow` and of `Status` says that a row waits only for its sub-issues | S14 changes the words that three readers match today |
| `_issue_plans` of `cli/board_facts.py` | also reads each open item that has a sub-issue | S15; the cached list of the open items already counts the sub-issues |
| cycle standard, stage C steps 4 and 5 and stage G step 3 | gains four sentences | S16 |

### 3. Design

#### 3.1 The close of issue n

**Open after the merge.** The gate's new check `issue_stays_open` fails for a PR of a `backlog/<n>` branch
whose title, body or commit message names issue n with a word that closes it at the merge, such as
`Closes #12`. GitHub follows such a word in a commit message, as `Closes #93` in commit `944c2c6` shows,
and writes the PR's title into the message of the merge commit. The merge sends no other text that a
worker writes. The detail of the check tells the worker to write `Issue: #<n>`. The check `manifest`
refuses a PR that closes the parent that an added plan names, in the same way. `closes_at_the_merge` of
`domain/backlog.py` finds the word.

Decision: the gate prevents the close, and YesMerge opens no issue again. The three texts are known before
the merge. A reopen would leave issue n closed for some seconds, and the issues behind it could start.

Trade-off: GitHub closes an issue also by a link that a person made on GitHub, which the gate does not
read. Such an issue n stays closed, and its commands get no parent.

**The comment.** After the merge, at step 0, the new function `_name_the_commands` of `yesmerge deliver`
posts the comment of S2 when issue n is open and `after_the_merge_commands` of the PR body is not empty.
The comment starts with the marker `Merged in #<pr>.`. A comment that `github.comments_by_marker` finds
skips the post.

**The close.** `close_the_delivered_issue` of `cli/backlog.py` closes issue n as completed, after a
comment. It leaves open an issue with an open sub-issue, and leaves a closed issue as it is.

| Caller | When | The comment |
|---|---|---|
| `yesmerge deliver` | at step 4, when the PR body holds no command | `Closed: #<pr> merged, and its deploy and probes passed.`, or `Closed: #<pr> merged, and no probe confirmed its delivery.` without a verify command |
| `yesmerge complete` | before the close of the delivery | `Closed: #<pr> works in production: <the observation>` |
| `yesmerge resolve` | before the close of a merged delivery, after the filing of the commands | `Closed: the delivery of #<pr> ends without its production check: <the reason>` |
| supervisor step, state "merged, item open" | before the close of the work item, after the filing of the commands | `Closed: #<pr> merged.` |

A rerun of `yesmerge deliver` at step 4 calls the close again. `complete`, `resolve` and the supervisor
step then close the parent of issue n once its every sub-issue closed, with
`close_the_finished_parent_of_branch`. Only the call of the supervisor step is new.

Decision: `complete` and `resolve` close issue n before the delivery. The close of the delivery also
closes the work item. The runner pass replaces each open backlog issue with a merged PR and a closed work
item by a new issue, since PR #60. The other order would leave such an issue after a failed GitHub call.

Decision: `resolve` below step 4 and the supervisor step file each command as a `human-action` sub-issue
of issue n, with `file_the_after_the_merge_commands`. Issue n then has an open sub-issue, so it stays
open, and the issues behind it keep waiting. `yesmerge backlog done` and Mark my step done close the
sub-issue, and close issue n at its last sub-issue, as they do for every parent. When issue n
is closed, or the branch is no `backlog/<n>` branch, the function files the commands without a parent, as
today.

Trade-off: a resolve at step 4 files no command, as today, because the session may have run some of the
commands. It closes issue n. In the 30 days to 2026-12-20, 1 of 406 deliveries of the two projects closed
as resolved. A sub-issue that the human closes on GitHub by hand leaves issue n open, as it leaves every
parent open today.

Decision: the supervisor step ends the task of a PR that merged outside `yesmerge deliver`, such as by
the merge button of GitHub. The gate checks no such merge, so a word such as `Closes` closes issue n then,
and each command becomes an issue without a parent. All 35 merged PRs of yesmerge/yesmerge went through `yesmerge deliver`, so the case is rare. The
runner pass replaces no such issue n before the step runs, because the work item is still open. After the
filing, issue n has lost the label `backlog`, so no later pass replaces it.

**Failure path**: In `yesmerge deliver`, each failed GitHub call of this section prints a note with the
step's command by hand, and never stops the delivery, because the merge happened. `complete` closes the
issue that such a failure left open. In `complete` and `resolve`, a failed close raises, and the delivery
stays open for a rerun. An issue that is gone from GitHub counts as closed. In the supervisor step, a
failed close leaves the work item open, and the next pass tries again.

**Two runs at once**: The owner check of the delivery row lets one `yesmerge deliver` run per delivery.
`yesmerge complete` can run while `yesmerge deliver` closes issue n at step 4. Each reads the issue's
state before its post, so a race can post two close comments, and the issue closes once. The marker of
the comment of S2 lets a rerun post no second comment.

**Line frequency**: The comment of S2 posts once per merge whose section holds a command, 2 of the 26
merged `backlog/<n>` PRs of yesmerge/yesmerge. The close comment posts once per delivery.

#### 3.2 The facts of a merged task

`board_facts` adds the field `delivery` to the `BranchFacts` of the branch of each open delivery at step
1 or later, when the caller asks for the plans of parent issues. The runner pass does not ask, so its
facts stay as they are. The field holds:

- `row`: the `DeliveryFacts` of the delivery, from `run.deliveries`
- `owner_lives`: the owner's pid and start time match a row of `SeenProcesses`
- `pr_title`, `commands` and the line above each command that says what the command does, from the cached
  read of the merged PR. The field `BranchFacts.pull_requests` holds no body, and is empty for a branch
  on no plan.
- `production_check`: the open backlog issue that carries `production_check_title(pr)`, or `None`. It
  holds the number of the issue, its not-before time, and whether its Source line is the one of the
  supervisor step.

`board_facts` also puts the branch into `branches`, so that `unplanned_rows` gives it a row (S8). The
board reads one PR per open delivery. In the 30 days to 2026-12-20, at most 4 deliveries of one project
were open at once.

**Failure path**: A failed read of the PR raises, as every other read of `board_facts` does, and the
dashboard shows the project's problem line. A PR that is gone from GitHub gives no command and the
branch's name as its title, so that such a PR never refuses the board.

#### 3.3 The delivery wait

`_settled_state` returns `merged` first of all, for a row whose branch has the field `delivery`. The new
function `delivery_wait` of `domain/board.py` gives such a row the first wait whose rule holds. The
session still works when `_still_works` says so: a holder drives the branch, or a live holder ended its
turn at `GATE: waiting`.

| Wait | Rule |
|---|---|
| `delivering` | the delivery stands below step 4, and its owner lives |
| `your decision` | the last turn ended at `GATE: decision`, and the session no longer works |
| `delivery failed` | the delivery stands below step 4 |
| `checking` | `commands` is empty, or `production_check` holds an issue that the supervisor step did not file |
| `delivering` | the session still works |
| `your step` | every other merged row |

Decision: a production-check issue of the supervisor step does not count for `checking`. Stage G files
its issue after the commands ran. The supervisor step files one 24 hours after the merge, also while a
command still waits for the human.

Decision: the issue that the supervisor step files names the commands of "After the merge". Its text
tells the worker to finish the commands in their order before the production check. The worker goes on to
the next command only when this one succeeded, and runs a command only when production shows that the
command has not run yet. At a failed command, or when nothing shows whether a command ran, the worker
stops for the human, because a second run can do harm. Without this text, the worker could close the
delivery, and with it issue n, while a command still waits.

Trade-off: a session that holds no lease of the branch can run the commands, such as the session that
received the human's yes. The row then reads `your step` while that session works.

A merged PR whose issue closed gives `done`, also when the work item closed as resolved (S7). A merged PR
whose delivery closed and whose issue is open gives `cannot start`, as today (S10). So an issue that a
worker opens again after `yesmerge complete` gets a new issue in its place from the next runner pass.
`FINISHED_STATES` lacks `merged`, so `_decision_items` lists the decision of a merged row (S9).

`_since` gives a merged row the moment at which its wait began:

- `your decision` and `your step`: the end of the last turn
- `checking`: the moment at which the probes passed, or the merge time without a verify command
- `delivering` and `delivery failed`: the merge time, because the table `deliveries` stores no moment for
  a failed step

`delivery_wait_words(wait)` gives the short words that S13 and S14 use:

| Wait | Words |
|---|---|
| `delivering` | `merged, its delivery runs` |
| `your step` | `merged, needs your step` |
| `your decision` | `merged, needs your decision` |
| `delivery failed` | `merged, its delivery failed` |
| `checking` | `merged, its production check is left` |

#### 3.4 The dashboard

| Wait | Label | Group | Description line |
|---|---|---|---|
| `delivering` | Merged · delivering | running | below step 4: #N is merged, the deploy and its checks are running. At step 4: #N is merged, its session runs the commands of "After the merge" |
| `your step` | Merged · your step | needs-you | #N is merged, run K command(s) to finish: <what the first command does> |
| `your decision` | Merged · your decision | needs-you | #N is merged, the worker asks: <the start of the decision> |
| `delivery failed` | Merged · delivery failed | running while the session still works, else needs-you | #N is merged, but its delivery stopped at step S. While the session works, the line adds: and its session works on it |
| `checking` | Merged · checking | running while the session still works, else waiting | #N is live, only the production check is left. With an open production-check issue #M: only the production check #M is left. With its not-before time, the line adds: not before <the time> |
| none, state `done` | Done | done | with a delivery of #N that closed as completed: #N is merged and checked in production. With any other merge: #N is merged. Without a merged PR: the issue closed as completed |

What a command does stands in the last line of text above its code block in the section "After the
merge", such as "Set the repository for the machine reports:". Without such a line, the description shows
the command itself.

The status of a merged row comes before the status of its ask, so a decision item keeps the label `Merged
· your decision`. When the branch has a `newer_answer`, the description line reads "#N is merged, you
answered it in another session", and the button opens that session, as today. The row shows the
description line already, as `status-detail`. The new field `hint` of `Status` gives the hover: each
command, `waits since <the local time>`, and `holds back #a, #b`. For `delivering` and `delivery failed`,
the hover reads `merged at` in place of `waits since`. The row of a merged task in Needs you waits since
the time of section 3.3, which orders the group. A merged row that also carries the ask of a later PR of
its branch goes to Needs you, also while its session works, and waits since the time of that ask. The row
keeps the label and the description line of its wait. The row's mark `approved` stands for the yes on the
later PR, and its status button opens the later PR when the row has no session to open.

A merged row offers no Start now, because the runner refuses a branch whose PR merged. `shows_board_row`
shows the board row of each merged sub-issue, also while the backlog lists its issue. `_waiting` of
`dashboard/board.py` and the `blocked` status of `_state_status` add the words of section 3.3 to each
waited item that has them (S13). The wait kind `sub-issues` and the `blocked` state of a parent both give
the label `Waits` with `<closed> of <total> sub-issues done`, then the waits of its sub-issues (S14). The
two numbers come from the `SubIssueCount` of the parent, in one property that `IssuePlan.progress` uses
too. The graph lists a task among the merged ones of a band by the label `Done`, in place of the label
`Merged`, so that a task with the label `Closed` stays out of the list.

A parent without the label `backlog` that is a sub-issue of no parent has no row. The heading of its
plan's section shows its progress, as today, and the rows below show the delivery waits.

`_issue_plans` reads the plan of each open item with a sub-issue, beside the ancestors of the open
backlog issues (S15). On 2026-12-20, yesmerge/yesmerge had 2 such items.

`whole_ask` of `cli/inbox.py` gives the description line and the commands for `your step` (S19). For
`delivery failed`, it gives the description line and the worker's last response, as for every status
without a rule of its own. A merged row that carries the ask of a later PR gives its description line,
with the commands for `your step`, then the ask of each item of the branch. The items take the place of
the worker's last response. Issue #251 holds the delivery's own response beside the items.

#### 3.5 The cycle standard

Stage C step 4 gains: "On a branch `backlog/<n>`, name issue n in the PR body as `Issue: #<n>`. Write in
the PR title, the PR body and each commit message no word that closes the issue at the merge, such as `Closes`." Stage C step 5 gains, in the bullet on a
one-off step: "Write above each code block one line that says what the command does." Stage G step 3
gains, in the first bullet: "When issue n of the PR's branch `backlog/<n>` closed and you found a missing
action, open issue n again after `yesmerge complete`, with `gh issue reopen <n>`. Name the action in a
comment."

`.github/pull_request_template.md` stays as it is. It serves the branches of contributors, which no
delivery closes an issue for.

#### 3.6 The order of the work

T1 builds sections 3.2 and 3.3, and prints the wait in `yesmerge board`. T2 builds section 3.4. Both read
open deliveries, which exist today, so they work before T3. T3 builds sections 3.1 and 3.5 last, so that
each issue that it keeps open already has its words on the dashboard.

The runner pass replaces each issue of `BacklogLine.merged` by a new issue, as PR #60 built it. That list
leaves out an issue with an open work item. So the pass never replaces an issue whose delivery is open,
and this design changes nothing in the replacement.

### 4. Size forecast

| Task | Net source lines |
|---|---|
| T1 | 165 |
| T2 | 130 |
| T3 | 130 |

No new module, table or service.

### 5. Terms

- delivery wait: what a merged task waits for before it is done, one of `delivering`, `your
  step`, `your decision`, `delivery failed` and `checking`.
- issue n: the issue of a `backlog/<n>` branch.
