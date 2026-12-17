# Observation after a scheduled run — design spec

The page the human reads is `docs/proposals/2026-10-16-observation-session.html`. This spec calls
that file "the page". An id such as R2 names a requirement of the page. Every term of this spec has
the meaning that the *Terms* section of the page gives, and the section below adds the terms that
only this spec uses.

## Terms

- **Observation title**: the title `Observe the delivery of #<pr>`, which marks an observation
  issue and names the delivered PR.
- **Local time**: the time in the time zone of the machine that runs the runner.
- **Overdue delivery**: an owed delivery whose merge lies 24 hours or more in the past.

## 1. Problem

A delivery whose change shows only at a later scheduled run stays owed after the delivering worker
ends its turn, and nobody comes back to observe the change. Section 1 of the page holds the
measured numbers.

## 2. Requirements

The page holds the requirements R1 to R3 and the human's two decisions. This spec adds the
requirements that follow from them and that the human need not approve.

| Id | Requirement |
|---|---|
| S1 | The not-before line accepts `YYYY-MM-DD` and `YYYY-MM-DD HH:MM`, both in local time. A day alone means 00:00 of that day, as today. |
| S2 | Every observation issue carries the observation title. The supervisor step files no second issue for a PR when an issue with the observation title exists, open or closed. |
| S3 | The prompt of a backlog-issue worker tells the worker of an issue whose title starts with `Observe the delivery of #` to follow the skill `observation-issue` and to open no PR. The prompt serves the issues of both filers alike. |
| S4 | The worker of an observation issue closes the issue after `devcycle complete` or `devcycle resolve`, and leaves its own work item to the supervisor step. After a verdict of not yet, the worker leaves the issue open and ends the turn. |

## 3. Parts

| Part | Reused or added | Why |
|---|---|---|
| Backlog issue and the runner pass | reused | The runner already starts one ordinary worker per backlog issue. |
| Not-before line, `backlog_wait` | reused, extended by a time | A day starts the issue at 00:00, before a run at night or in the morning. Without the time, an observation of a 05:30 run waits a whole day. |
| `devcycle backlog file` | reused | The worker adds the not-before line with `gh issue edit`, decision 2 of the page. |
| `devcycle complete`, `devcycle resolve` | reused | They close a delivery from any folder. |
| Escape label and repair PR | reused | A failed change becomes an escape issue, which the runner starts as a repair PR. |
| Supervisor step, its state table and its cap of a branch that ends without a PR twice | reused, extended by one state | The step reads every owed delivery already. Without the new state, a delivery whose worker named no time stays owed. |
| Stage G of `cycle-standards.md` | reused, extended by one sentence | The standard is where a worker learns what to do after a delivery. The sentence sends the worker to the skill below. |
| The skill `observation-issue` | added | The standard loads into every session, and the steps serve only a change that shows at a later run and the worker of its issue. The skill `escape-line` holds a narrow rule of stage C the same way. |
| `src/devcycle/prompts/worker/backlog_issue.md` | reused, extended by one paragraph | The prompt already holds one paragraph per kind of issue, for the labels `escape` and `health-review`. Without the paragraph, the worker of an observation issue starts the development cycle and looks for something to build. |
| The supervisor's state `issue dropped, item open` | reused | The state closes the open work item of a closed backlog issue as resolved, so the observing worker need not close its own work item. |
| `is_stuck` of `domain/deliveries.py` | reused | The function answers whether a delivery merged further back than a limit. |
| `github.issues_with_label` and the once-per-title filing of `_file_the_weekly_report` | reused | The weekly report already files a backlog issue once per title this way. |

The design adds no table, column, config key, label, agent run, prompt file, model choice or
launchd job.

## 4. Design

### 4.1 A time in the not-before line

- `_NOT_BEFORE` of `src/devcycle/domain/backlog.py` keeps its pattern. `_not_before` returns
  `datetime.fromisoformat` of the captured text, made aware in local time with `astimezone`. On the
  project's Python 3.14, the one call reads both forms, and a day alone gives 00:00 of the day. The
  function keeps its `ValueError` branch with the new problem text.
- `BacklogBody.not_before` becomes an aware `datetime | None`. The problem text names both forms:
  "holds no date YYYY-MM-DD or YYYY-MM-DD HH:MM".
- `backlog_wait` of `src/devcycle/domain/runner.py` takes the aware `now` in place of `today`, and
  waits while `now < not_before`. The reason reads `not before 2026-10-17 06:30` for a time, and
  `not before 2026-10-17` for a day alone, so the board shows what the issue says.
- Each caller of `backlog_wait` passes the time of its pass in place of the local day.

Decision: local time, and no zone in the line. The worker writes the time of a scheduled job as the
machine's clock shows the job, and the runner reads the line on the same machine. The trade-off: a
line moved to a machine in another zone starts the issue at another hour. Both registered projects
run on one machine.

Failure path: a line that holds neither form holds the issue, with the problem text in the board's
reason, as a bad day does today.

### 4.2 Stage G: the observation issue

The green delivery of stage G in `src/devcycle/standards/cycle-standards.md` sends the worker of a
change that shows only at a later scheduled run to the new skill `observation-issue`. The skill
says:

- When the change shows only at a later scheduled run, the delivering worker files an issue with
  `devcycle backlog file`, the observation title and `--from-pr <pr>`. The Why text says what shows
  that the change works. The worker then adds the line `Not before: <the end of the run>` to the
  body with `gh issue edit`, and ends the turn. R1.
- The worker of an observation issue looks at production with the checks of the
  `end-to-end-verification` skill and opens no PR. R2.
- The change works: the worker runs `devcycle complete <pr> --observed "<what the worker saw>"`.
- The change failed: the worker files an escape issue with `--label escape` and `--from-pr <pr>`,
  then runs `devcycle resolve <pr> --reason "escape #<issue>"`.
- The worker then closes the observation issue with `gh issue close`, and leaves its own work item
  open. The supervisor step's state `issue dropped, item open` closes the work item as resolved at
  the next pass. S4.
- The run has not happened yet: the worker writes a later time in the not-before line and ends the
  turn, with its work item open. The supervisor step closes the work item as dropped, and the
  runner starts the issue again after the new time. At the second such ending the step caps the
  branch and sends its one notice.

The text of the skill is decided at the task's stage C, within the bullets above.

The prompt `src/devcycle/prompts/worker/backlog_issue.md` gains one paragraph beside its paragraphs
for the labels `escape` and `health-review`: when the title of issue #$number starts with
`Observe the delivery of #`, follow the skill `observation-issue` and open no pull request. S3.

Decision: the worker closes only the issue. The trade-off: the worker's work item stays open until
the next pass, at most 300 seconds. A `devcycle work close` by the worker would remove the worker's
worktree under the worker's feet, and a `gh issue close` after it would find no repository.

### 4.3 The supervisor step files an overdue observation

- `DeliveryField` of `src/devcycle/domain/supervision.py` gains `OVERDUE`. `_delivery` of
  `src/devcycle/cli/supervisor.py` returns `OVERDUE` for a `VERIFIED` row when
  `is_stuck(row, now, OBSERVATION_DEADLINE)` holds, a merge more than `OBSERVATION_DEADLINE` before
  the pass. The docstring of `is_stuck` widens from the blocking row to any row with a merge time.
  `OBSERVATION_DEADLINE` is 24 hours, from section 1 of the page: no closed delivery took longer.
- `_LIVE_DELIVERIES` gains `OVERDUE`, so a branch whose only live fact is an overdue delivery stays
  a subject. Every owed delivery of section 1 of the page is such a branch, with a closed work item
  and no open PR.
- A new state, `observation overdue`, holds for a subject whose delivery is `OVERDUE`. Its row comes
  before the row of `DELIVERY_IN_PROGRESS`.
- The step lists the backlog issues of every state once per pass, with
  `github.issues_with_label(repo, BACKLOG_LABEL, "all", timeout)`, the read that
  `_file_the_weekly_report` of `src/devcycle/cli/health_monitor.py` makes before it files. The step
  makes the read only when a subject is in the state `observation overdue`.
- Its action, *file its observation issue*, compares the titles of that list with the observation
  title of the PR. When no title matches, the action reads the PR from GitHub and files the issue
  with `file_issue` of `src/devcycle/cli/backlog.py`: the observation title, `--from-pr`, the
  source `the supervisor step`, and a Why text that quotes the PR's body as what to look for. The
  issue has no not-before line. S2, R3.
- When an issue exists, the action does nothing and says so in the pass line.

Decision: the observation title marks the issue, and no table records the filing. The title is what
the delivering worker writes in R1 as well, so one search covers both filers. The trade-off: a
human who renames the issue makes the step file a second one.

Failure path: a GitHub call that fails ends the action with the error in the supervisor log, as
every action does, and the next pass tries again.

## 5. Size forecast

- Source lines: about 20 net for 4.1, about 70 for 4.3, and none for 4.2, which changes the
  standard and a prompt only.
- Modules: none added. `domain/backlog.py`, `domain/runner.py`, `domain/deliveries.py`,
  `domain/supervision.py`, `cli/runner.py`, `cli/supervisor.py` and `dashboard/board.py` change,
  and the prompt `prompts/worker/backlog_issue.md` gains one paragraph.
- Tables: none.
- Services: none.
- New concepts: one, the observation issue. The supervisor state reuses the shape of the other
  states.
