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
after the merge, and the longest stayed open 119 hours. All 26 merged `backlog/<n>` PRs of
yesmerge/yesmerge name their issue with a word that closes it at the merge, such as `Closes #57`.

### Proposal

An issue stays open while its merged PR still needs an action, and the dashboard says which one.

- The dashboard shows a merged task as **Merged · delivering**, **Merged · your step**, **Merged ·
  your decision**, **Merged · delivery failed** or **Merged · checking**, and a finished task as
  **Done**, each with a description line. The hover adds the commands, the start of the wait and the
  issues that the task holds back.
- The inbox lists a decision that a worker asks after the merge.
- A waiting issue names the reason, such as "waits for #3170: merged, needs your step". A parent reads
  "Waits · 9 of 10 sub-issues done", with the same words, and its sub-issues stay shown until it closes.
- `yesmerge deliver` opens the issue again when the merge closed it. When the PR has commands under
  "After the merge", it posts one comment: "Merged in #3197. Stays open until these commands run: …".
- `yesmerge deliver` closes the issue once the deploy and its probes pass. When the PR has such
  commands, `yesmerge complete` closes it. `yesmerge resolve` of a merged delivery closes it too.
- When a PR without commands merged outside `yesmerge deliver`, the supervisor step closes its issue.
- The cycle standard tells a worker to write `Issue: #<n>` in the PR body, and to open the issue again
  for an action that it finds after the close.

### Architecture

```mermaid
flowchart LR
  D[yesmerge deliver] -->|open again, comment, close after the probes| I[issue n on GitHub]
  C[yesmerge complete and resolve] -->|close| I
  V[supervisor step] -->|close after a merge outside deliver| I
  D -->|steps| T[(deliveries)]
  T --> F[board facts]
  B[PR body: After the merge] --> F
  P[process table, last turn, production-check issues] --> F
  F --> R[board rules: the delivery wait]
  R --> X[inbox]
  R --> S[dashboard and yesmerge board]
```

### New parts

None.

### Size

Three tasks, about 380 net source lines, no new table and no new service.

### Mockup

![The Tasks tab with a merged task in each delivery wait](2026-12-20-issue-open-until-delivered-rows.svg)

### Examples

`yesmerge board` on a plan:

```text
#3078 Machine reports in a private repository:
  #3170 Read both repositories in the weekly report  auto  merged · your step  #3197  since 12m  blocks=1
        #3197 is merged, run 1 command of "After the merge" to finish
```

The comment on the issue at the merge:

````text
Merged in #3197. Stays open until these commands of its section "After the merge" run:

```
yesmerge config set 'health.issue_repos."yesmerge/yesmerge"' msoikis/devcycle
```
````

### Questions

None.

### Changed since we agreed

- *Size*: we agreed to build the states and the closing rule together. The plan builds them in three
  PRs, the closing rule last, because each task works alone (section 3.6).
- *Proposal*: we agreed that the issue is closed while the task reads **Merged · checking**. The issue
  of a PR with commands stays open in that state, because `yesmerge complete` closes it after the
  production check (section 3.1).

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | After the merge, `yesmerge deliver` leaves issue n of a `backlog/<n>` branch open. When the merge closed issue n, the command opens it again. |
| S2 | When the section "After the merge" of the PR body holds a command, `yesmerge deliver` posts one comment on issue n that names the merged PR and quotes each command. |
| S3 | When the delivery reaches step 4 and the section holds no command, `yesmerge deliver` closes issue n as completed, after a comment that names the PR. An issue with an open sub-issue stays open, as today. |
| S4 | `yesmerge complete` closes issue n, when it is still open, before it closes the delivery. A failed close leaves the delivery open for a rerun. |
| S5 | `yesmerge resolve` of a merged delivery closes issue n as S4 says, after a comment that quotes the reason and names each issue that the resolve filed. A resolve at step 4 also prints how to file each command that did not run. A resolve of a delivery that never merged leaves issue n open. |
| S6 | The board gives the task of each open delivery at step 1 or later the state `merged` and one delivery wait, by the rules of section 3.3. |
| S7 | The board shows a task whose PR merged and whose issue closed as `done`, also when its work item closed as resolved. |
| S8 | The board gives a row to the branch of each open delivery at step 1 or later, also on no plan. |
| S9 | The inbox lists a decision item for a merged task whose worker ended at `GATE: decision` and whose session no longer works. |
| S10 | A task whose PR merged and whose delivery closed, but whose issue is open, keeps the state `cannot start`. |
| S11 | The Tasks tab shows a merged task as `Merged · <the delivery wait>`, in the group of section 3.4, and a finished task as `Done`. Each status has its description line in the row. |
| S12 | The hover of the description line of a merged task shows the commands of "After the merge", the start of the wait, and the open issues whose After line names the task. |
| S13 | A waiting issue names the delivery wait of each item of its After line that has one, such as `waits for #3170: merged, needs your step`. |
| S14 | A parent whose own work ended, or that never had work of its own, reads `Waits` with `<closed> of <total> sub-issues done`, followed by each sub-issue with a delivery wait in the form of S13. |
| S15 | The dashboard shows the plan of each open issue that has a sub-issue, with or without the label `backlog`, also when no sub-issue is open. |
| S16 | The cycle standard tells a worker on a `backlog/<n>` branch to name issue n in the PR body as `Issue: #<n>`, never with a word that closes the issue at the merge. It tells a worker that finds a missing action after the close to open the issue again. |
| S17 | `yesmerge board` prints the state of a merged task as `merged · <the delivery wait>`, and its description line under the row. |
| S18 | When a PR merged with no delivery, the supervisor step closes issue n as completed before it closes the work item. It leaves issue n open when the PR body holds a command under "After the merge". |
| S19 | `yesmerge inbox --json` gives a `Merged · your step` task its description line and its commands as the whole ask. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `deliveries` table, `GateRun.deliveries` | reuses | the open delivery's step, owner and merge time give the delivery wait |
| `after_the_merge_commands` of `domain/after_the_merge.py` | reuses | gives the commands of S2, S3, S6, S12, S18 and S19 |
| `production_check_title` of `domain/deliveries.py` | reuses | an open production-check issue can mark the wait `checking` |
| `_OBSERVATION_SOURCE` of `cli/supervisor.py` | moves to `domain/deliveries.py` | section 3.3 tells an issue that the supervisor step filed from one that stage G filed |
| `SeenProcesses` of `cli/board_facts.py` | reuses | tells whether the owner of an open delivery lives |
| `github.closing_pull_request`, `github.reopen_issue`, `github.comments_by_marker` | reuses | the reopen of S1 and the single comment of S2 |
| `_reopen_a_parent_that_the_merge_closed` of `cli/backlog.py` | generalizes into `reopen_an_issue_that_the_merge_closed` | the same check serves the parent of a spec PR and issue n of any PR |
| `_close_the_backlog_issue` of `cli/deliver.py` | moves to `cli/backlog.py`, and runs at step 4, in `complete`, in `resolve` and in the supervisor step | S3, S4, S5, S18 |
| `BoardState` `merged` | keeps, for the task of an open delivery at step 1 or later | S6 |
| `BoardState` `cannot start` | keeps | S10; the runner pass already leaves out an issue whose work item is open |
| `MERGED_STATES` | becomes `FINISHED_STATES`, `done` and `cannot start` | a merged task with an open delivery is no longer finished (S9) |
| `BranchFacts` | gains the field `delivery` | carries the facts of section 3.2 |
| `BoardRow` | gains the field `delivery_wait` | carries the wait to the inbox, the dashboard and `yesmerge board` |
| `_decision_items` of `domain/inbox.py` | skips only finished rows | S9 |
| `STATE_STATUSES` of `dashboard/statuses.py` | `done` reads `Done`, and `merged` leaves the table | S11 |
| `PARENT_WAIT_PREFIX` of `domain/board.py` | removes; a flag of `BoardRow` and of `Status` says that a row waits only for its sub-issues | S14 changes the words that three readers match today |
| `_issue_plans` of `cli/board_facts.py` | also reads each open item that has a sub-issue | S15; the cached list of the open items already counts the sub-issues |
| cycle standard, stage C step 4 and stage G step 3 | gains three sentences | S16 |

### 3. Design

#### 3.1 The close of issue n

**Open after the merge.** The new function `_keep_the_issue_open` of `yesmerge deliver` takes two steps:

1. Read issue n. When it is closed and `github.closing_pull_request` names the delivered PR, open it
   again with `reopen_an_issue_that_the_merge_closed`. Any other closed issue stays closed, such as an
   issue that the human closed by hand.
2. When `after_the_merge_commands` of the PR body is not empty, post the comment of S2. The comment
   starts with the marker `Merged in #<pr>.`. A comment that `github.comments_by_marker` finds skips
   the post.

Decision: `yesmerge deliver` calls the function twice, at step 0 after the filing of the plans, and at
step 3 before the verify command. GitHub closes the issue on its own 1 to 2 seconds after the merge,
as the 26 merged PRs of *Problem* show. So the read at step 0 can come before that close, and the second
call finds it. Trade-off: when the read at step 0 misses the close and the deploy then fails, issue n
stays closed until a rerun reaches step 3.

**The close.** `close_the_delivered_issue` of `cli/backlog.py` closes issue n as completed, after a
comment. It leaves open an issue with an open sub-issue, and leaves a closed issue as it is.

| Caller | When | The comment |
|---|---|---|
| `yesmerge deliver` | at step 4, when the PR body holds no command | `Closed: #<pr> merged, and its deploy and probes passed.` |
| `yesmerge complete` | before the close of the delivery | `Closed: the delivery of #<pr> closed: <the observation>` |
| `yesmerge resolve` | before the close of a merged delivery, after the filing of the commands | `Closed: the delivery of #<pr> closed: <the reason>`, then one line per filed issue |
| supervisor step, state "merged, item open" | before the close of the work item, when the PR body holds no command | `Closed: #<pr> merged.` |

A rerun of `yesmerge deliver` at step 4 calls the close again.

Decision: `complete` and `resolve` close issue n before the delivery. The close of the delivery also
closes the work item. An open issue with a merged PR and a closed work item counts as stuck, and PR
#60 replaces each stuck issue by a new issue. The other order would leave such an issue after a
failed GitHub call.

Decision: `resolve` closes issue n. Below step 4, it files each command as a `human-action` issue
first, so issue n holds no action of its own. At step 4, the session may have run some of the
commands, so `resolve` files none, as today. It prints the number of the commands and the line
`yesmerge backlog file --label human-action --from-pr <pr>` for each one that did not run. Trade-off:
an issue whose After line names issue n may start before a filed command runs. In the 30 days to
2026-12-20, 1 of 406 deliveries of the two projects closed as resolved.

Decision: the supervisor step closes issue n after a merge outside `yesmerge deliver`, such as by the
merge button of GitHub. Today a word such as `Closes` does that close, and S16 takes the word away.
With a command under "After the merge", issue n stays open and gets the state `cannot start`, because
no session ran the command.

**Failure path**: In `yesmerge deliver`, each failed GitHub call of this section prints a note with the
step's command by hand, and never stops the delivery, because the merge happened. `complete` closes the
issue that such a failure left open. In `complete` and `resolve`, a failed close raises, and the
delivery stays open for a rerun. An issue that is gone from GitHub counts as closed. In the supervisor
step, a failed close leaves the work item open, and the next pass tries again.

**Two runs at once**: The owner check of the delivery row lets one `yesmerge deliver` run per delivery.
`yesmerge complete` can run while `yesmerge deliver` closes issue n at step 4. Each reads the issue's
state before its post, so a race can post two close comments, and the issue closes once. The marker of
the comment of S2 lets the second call of one run, and a rerun, post no second comment.

**Line frequency**: The comment of S2 posts once per merge whose section holds a command, 2 of the 26
merged `backlog/<n>` PRs of yesmerge/yesmerge. The close comment posts once per delivery. The reopen
runs once per merge whose body closes issue n, all 26 of those PRs until workers write `Issue: #<n>`.
The line of `resolve` at step 4 prints only when the section holds a command.

#### 3.2 The facts of a merged task

`board_facts` adds the field `delivery` to the `BranchFacts` of the branch of each open delivery at
step 1 or later, when the caller asks for the plans of parent issues. The runner pass does not ask, so
its facts stay as they are. The field holds:

- `pr`, `step` and `merged_at` of the delivery
- `owner_lives`: the owner's pid and start time match a row of `SeenProcesses`
- `pr_title` and `commands`, from the cached read of the merged PR
- `production_check`: an open backlog issue carries `production_check_title(pr)`, and its Source line
  is not the one of the supervisor step

`board_facts` also puts the branch into `branches`, so that `unplanned_rows` gives it a row (S8). The
board reads one PR per open delivery. In the 30 days to 2026-12-20, at most 4 deliveries of one project
were open at once.

**Failure path**: A failed read of the PR raises, as every other read of `board_facts` does, and the
dashboard shows the project's problem line. A PR that is gone from GitHub gives no command and the
branch's name as its title, so that it never refuses the board.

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
| `checking` | `commands` is empty, or `production_check` holds |
| `delivering` | the session still works |
| `your step` | every other merged row |

Decision: a production-check issue of the supervisor step does not count for `checking`. Stage G files
its issue after the commands ran. The supervisor step files one 24 hours after the merge, also while a
command still waits for the human.

Trade-off: a session that holds no lease of the branch can run the commands, such as the session that
received the human's yes. The row then reads `your step` while that session works.

A merged PR whose issue closed gives `done`, also when the work item closed as resolved (S7). A merged
PR whose delivery closed and whose issue is open gives `cannot start`, as today (S10). So an issue that a
worker opens again after `yesmerge complete` goes to a new issue by PR #60. `FINISHED_STATES` lacks
`merged`, so `_decision_items` lists the decision of a merged row (S9).

`_since` gives a merged row the time of the last turn for `your decision` and `your step`, and the
merge time for every other wait. `delivery_wait_words(wait)` gives the short words that S13 and S14 use:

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
| `your step` | Merged · your step | needs-you | #N is merged, run K command(s) of "After the merge" to finish |
| `your decision` | Merged · your decision | needs-you | #N is merged, the worker asks: <the start of the decision> |
| `delivery failed` | Merged · delivery failed | running while the session still works, else needs-you | #N is merged, but its delivery stopped at step S. While the session works, the line adds: and its session works on it |
| `checking` | Merged · checking | running while the session still works, else waiting | #N is live, only the production check is left |
| none, state `done` | Done | done | #N is merged and checked in production. For a work item that closed as resolved: #N is merged, and its delivery closed without the check |

The status of a merged row comes before the status of its ask, so a decision item keeps the label
`Merged · your decision`. The row shows the description line already, as `status-detail`. The new field
`hint` of `Status` gives the hover: each command, `waits since <the local time>`, and
`holds back #a, #b`. The row of a merged task in Needs you waits since the time of section 3.3, which
orders the group.

`shows_board_row` shows the board row of each merged sub-issue, also while the backlog lists its issue.
`_waiting` of `dashboard/board.py` and the `blocked` status of `_state_status` add the words of section
3.3 to each waited item that has them (S13). The wait kind `sub-issues` and the `blocked` state of a
parent both give the label `Waits` with `<closed> of <total> sub-issues done`, then the waits of its
sub-issues (S14). A dropped sub-issue counts as done, because no work of it is left. The graph lists a
task among the merged ones of a band by the group `done`, in place of the label `Merged`.

`_issue_plans` reads the plan of each open item with a sub-issue, beside the ancestors of the open
backlog issues (S15). On 2026-12-20, yesmerge/yesmerge had 2 such items.

`whole_ask` of `cli/inbox.py` gives the description line and the commands for `your step` (S19). For
`delivery failed`, it gives the description line and the worker's last response, as for every status
without a rule of its own.

#### 3.5 The cycle standard

Stage C step 4 gains: "On a branch `backlog/<n>`, name issue n in the PR body as `Issue: #<n>`. Write
no word that closes the issue at the merge, such as `Closes`." Stage G step 3 gains, in the first
bullet: "When you find a missing action after issue n closed, open issue n again with
`gh issue reopen <n>`, and name the action in a comment."

`.github/pull_request_template.md` stays as it is. It serves the branches of contributors, which no
delivery closes an issue for.

#### 3.6 The order of the work

T1 builds sections 3.2 and 3.3, and prints the wait in `yesmerge board`. T2 builds section 3.4. Both read
open deliveries, which exist today, so they work before T3. T3 builds sections 3.1 and 3.5 last, so
that each issue that it keeps open already has its words on the dashboard.

PR #60 is open, and changes the text of `cannot start` and the runner pass. It reads the stuck issues
from `BacklogLine.merged`, which leaves out an issue with an open work item. So it never replaces an issue
whose delivery is open, and this design needs no change of PR #60.

### 4. Size forecast

| Task | Net source lines |
|---|---|
| T1 | 150 |
| T2 | 130 |
| T3 | 100 |

No new module, table or service.

### 5. Terms

- delivery wait: what a merged task waits for before it is done, one of `delivering`, `your
  step`, `your decision`, `delivery failed` and `checking`.
- issue n: the issue of a `backlog/<n>` branch.
