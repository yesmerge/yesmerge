# List and answer the tasks that wait for the human, from any device: design

## Head

### Problem

- On 2026-12-19, the personal skill `/needs-you` listed 5 waiting tasks over two projects.
  `yesmerge inbox` listed 1: it reads one project, and leaves out each `Your step` issue.
- The skill lives only on this Mac, and no review covers it.
- Its script parses the dashboard's HTML, fails when the dashboard does not run, and prints no
  unblocks count.
- A task reaches the phone only after a box at the computer turns on Remote Control. On 2026-12-17, a
  session opened at 09:47 got Remote Control at 11:38.

### Proposal

You see every task that waits for you, over all your projects, from any device that reaches a Claude
session on the machine, and answer each task in its own session. That session opens on the computer, so
a phone reaches it only when it has Remote Control.

- You ask "what needs me" in a Claude session of a YesMerge project, also on the phone. It lists the
  tasks by project and plan, the most unblocking first, and gives the ask of the task that you pick. The
  plugin ships this skill, `needs-me`, to every user, and the personal skill goes.
- You pick a task, and the skill opens the task's own session, in which you answer. A finished step
  of yours has no session, so the skill records it.
- `yesmerge inbox open <task>` opens the task's own session in the desktop app on a Mac, and prints
  `claude --resume <id>` elsewhere. A worker in a turn stops only with `--interrupt`.
- `yesmerge inbox --all --tree` gives the list to the skill, from the tasks of `--json`. `yesmerge inbox` stays as it is.
- A first task finds whether a session can get Remote Control with nobody at the computer.
- A second design spec, written from that report, designs `yesmerge inbox sync`. If a session
  can, the sync keeps one phone session per waiting task that has a session, titled such as
  `devcycle · #3215 · #3227 Decide`, and turns it off when the task stops waiting. Where the desktop
  app allows it, the sync files each session in a sidebar section per plan. Each session keeps a
  process of 80 to 145 MB.
- If no session can, you start the sync at the computer, and press each box.

### Architecture

```mermaid
flowchart LR
  B[project_board of each project] --> R[task_rows]
  R --> P[board_page, group Needs you]
  P --> D[dashboard: Needs you]
  P --> J[yesmerge inbox --all --json]
  P --> T[yesmerge inbox --all --tree]
  T --> S[skill needs-me]
  S -->|closes a step of the human| C[yesmerge backlog done]
  S --> O[yesmerge inbox open]
  O -->|stops the worker, then| A[the session in the Claude app]
  J -.->|designed after the test| Y[yesmerge inbox sync]
```

### New parts

- The plugin skill `needs-me`, for "The skill `needs-me` of the plugin shows that list". The personal
  skill `/needs-you` comes closest, but it reads HTML, on one Mac.
- The flags `--all` and `--json` of `yesmerge inbox`, for "`yesmerge inbox --all --json`".
  `yesmerge inbox` comes closest, but it reads one project and misses `Your step`.
- The command `yesmerge inbox open <task>`, for "opens the task's own session". The dashboard's
  `/api/session/open` comes closest, but answers only a browser. The route and the command share the
  stop of the worker.
- The command `yesmerge backlog done <issue>`, for "the session records the answer". The dashboard's
  Mark my step done comes closest, but it needs the server.

### Size

Six tasks, about +340 net source lines, no new table or service. The sync's own spec forecasts the
sync.

### Questions

None: your yes on the issue accepted each recommended answer.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `yesmerge inbox --json` takes its tasks from the dashboard's own list: `board_page` with the filters `show=needs-you` and `group_by=next`, in that group's order. |
| S2 | `yesmerge inbox --json` prints the waiting tasks of the current project as JSON. With `--all`, it reads every registered project. The parser refuses `--all` without `--json` or `--tree`. |
| S3 | Each task of the JSON holds the fields of the dashboard's `TaskRow`. Beside them, it holds its task id, its primary checkout, its session id, its whole ask and its Remote Control link. It also holds the interactive session that works in its worktree, as the runner finds it, the calling session among them, with that session's Remote Control link. The sessions and the links can be none. |
| S4 | The task id is `<repository>#<number>` for a row with an issue or a PR, and `<repository>:<branch>` for every other row. |
| S5 | The JSON lists each problem with its project: a board read that failed, a PR body that the whole ask could not read, and a Remote Control link that could not be read. The command still exits 0. |
| S6 | `yesmerge inbox` without flags prints what it prints today. |
| S7 | `yesmerge inbox open <task>` takes either form of the task id, and stops a live worker of the task's session first. A worker in a turn stops only with `--interrupt`. The command refuses a task while another interactive session works in its worktree. |
| S8 | On macOS, `yesmerge inbox open` opens `claude://resume?session=<id>`, the dashboard's link. On every other platform, it prints `claude --resume <id>`. A task without a session gets a refusal with the task's status address. |
| S9 | The dashboard's route `/api/session/open` keeps its answers: 404, 409, 502 and the `claude://resume` link. It stops the worker with the code of S7. While another interactive session works in the branch's worktree, it stops no worker, and answers 423 with the name of that session and its Remote Control link. |
| S10 | `yesmerge answer` takes `<owner>/<repo>#<number>` of another registered project. It finds the quote in the checkouts of the current project and of that project, as `yesmerge approve` does. |
| S10a | The runner's takeover reads a stop `GATE: decision` or `GATE: approval #<pr>` as answered once `yesmerge answer` recorded an answer on the branch's issue or PR whose quoted message the human said after the turn end. The runner then takes over its resting worker at that stop, as at a rest that is no human stop. An answer to an earlier stop answers no later stop, and `GATE: hold` stays in force until the human lifts the hold. |
| S11 | `yesmerge backlog done <issue>` closes an issue with the label `human-action` as the dashboard's Mark my step done does: the issue, its open work item, and its parent once every sub-issue closed. It refuses an issue without the label. |
| S12 | The plugin skill `needs-me` shows `yesmerge inbox --all --tree`, the tasks by project and plan, numbered, the group of the top task first. Plain words, such as "what needs me", load it. |
| S13 | The skill opens the session of the task that the human picks, and the human answers there. A `Your step` task has no session, so the skill closes it with `yesmerge backlog done` once the human says that the step is done. When an interactive session works in the task's worktree, the skill opens no second session, and sends the human to that session. |
| S14 | A test under a scratch `CLAUDE_CONFIG_DIR` finds whether a session gets Remote Control on and off with nobody at the computer. The test also finds whether a program can file a session in a sidebar section of the desktop app. Its report goes under `docs/history/investigations/`. |
| S15 | Task T6 writes the design spec and the plan of `yesmerge inbox sync` from the report of S14. The spec settles each point of section 3.6. |
| S16 | `docs/manual.md` names `/yesmerge:needs-me` in place of `/needs-you`, and documents each new flag and command. The worker of task T4 removes the personal skill `~/.claude/skills/needs-you/` after the merge of the skill. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `board_page`, `project_rows` and `Filters` of `src/yesmerge/dashboard/tasks.py` | reuses | `board_page` with `show=needs-you` and `group_by=next` already gives the group Needs you in its order, and the problems of the boards |
| `TaskRow` of `dashboard/tasks.py` | reuses as the core of each task of the JSON | S3; a second model of the same fields would drift |
| `project_board` and `with_page_reads` of `src/yesmerge/dashboard/board.py` | reuses | they compute every row of Needs you, the `Your step` issues among them, without a server |
| `_all_boards` of `src/yesmerge/dashboard/server.py` | moves its threaded read into `every_project_board` of `dashboard/board.py`; the server keeps `kept_through_refusal` | the command reads the boards of every project in the same way |
| `BranchFacts.session` of `src/yesmerge/models/board.py` | reuses | the board already holds the newest session of each branch |
| `inbox` of `src/yesmerge/cli/board.py` | keeps | S6 |
| `src/yesmerge/cli/inbox.py` | adds | the flags and `open`, so that `cli/board.py` keeps the board and the old inbox |
| `_stop_the_live_worker` of `server.py` | moves into `src/yesmerge/cli/session_open.py`, without the HTTP answers | S7 and S9 share it |
| `resume_url` of `src/yesmerge/origins/desktop.py` | keeps for the dashboard; adds `open_in_app` | S8. `claude --desktop --resume` refuses without a terminal, such as in a session that runs the skill, and without a sign-in of the CLI |
| `answer` of `src/yesmerge/cli/answers.py` | takes a number of another registered project | S10; today it finds the quote only in the target project's checkouts |
| `finish_step` of `src/yesmerge/cli/backlog.py` | reuses in `yesmerge backlog done` | S11; only the dashboard calls it today |
| `is_human_stop` of `src/yesmerge/domain/board.py`, as `_end_of_the_holder` of `src/yesmerge/cli/runner.py` calls it | reads a recorded answer at a decision or an approval stop, by the `said_at` of the answer | S10a; today a launch after `yesmerge answer` is refused while the worker rests at `GATE: decision` |
| `_refuse_an_interactive_session_in_the_worktree` of `cli/runner.py` | moves its search into a function that returns the session, which the refusal, the JSON and `yesmerge inbox open` call | S3 and S7 use the runner's own test |
| `remote_control_id` of `src/yesmerge/origins/claude.py` and `session_link` of `src/yesmerge/domain/stop_notices.py` | reuse | the Remote Control link of S3 |
| `~/.claude/skills/needs-you/` | removes | S16 |

### 3. Design

#### 3.1 The list of Needs you

The command builds the rows as the Tasks tab builds them: `with_page_reads` on each board, then
`project_rows`. It then calls `board_page` with `Filters(show="needs-you", group_by="next")`, and takes
the rows of its one group and its `problems`. So the command and the dashboard select and order the
rows by one code path.

The command and the dashboard differ in two inputs:

- **A failed read**: the dashboard keeps the board of an earlier read, and the command lists the
  project's problem with no tasks.
- **Start now**: the dashboard shows the status of a Start now that its server runs. The command
  passes no Start now statuses, because only the server starts one.

#### 3.2 `yesmerge inbox --all --json`

`every_project_board()` reads the board of each registered project, each in its own thread over its
own connection, as the server does today. Without `--all`, the command reads the board of the project
whose repository holds the current folder.

The whole ask of a task depends on the ask of its row, `ShownAsk.item.ask`, or on its status label
when the row has no ask:

| The ask or the label | The whole ask |
|---|---|
| `Approve the spec`, `Approve the implementation` | the worker's last response when its turn ended with `GATE: approval #<pr>`; otherwise the body of the PR |
| `Decide a demoted PR` | the reason of the branch's newest tier change, then the body of the PR |
| `Decide` | the text of the ask, the worker's last response |
| `Look — nobody is driving it`, and the label `Look` | the row's detail, then the worker's last response |
| the label `Your step` | the body of the issue |

The session id comes from `BranchFacts.session`. The Remote Control link comes from
`remote_control_id` and `session_link`, or is none. The interactive session comes from the runner's
search of `_refuse_an_interactive_session_in_the_worktree`, or is none. The search for the JSON also
counts the calling session, which the launch's refusal leaves out. The interactive session gets its
own Remote Control link, as the session of the board does.

Failure path: a board read that fails leaves the project out of `tasks`, and puts the project and the
error into `problems`. A failed read of a PR body leaves that part of the whole ask empty, and puts
the PR and the error into `problems`. A missing transcript leaves only the worker's response out of
the whole ask. A session file that `remote_control_id` cannot read leaves the link none, and puts
the session and the error into `problems`. Each failure of one task keeps the task in `tasks`.

The command writes only the GitHub cache, through the existing cached reader and its transaction, so
two runs at once write the same entries one after another. It prints its lines only when called.

#### 3.3 `yesmerge inbox open <task>`

`cli/session_open.py` holds `stop_the_live_worker`. It raises `WorkerInATurnError` in place of the
409, and `YesMergeError` in place of the 502. The server maps each error to its old answer.

The command reads the board of the project that the task id names, and finds the task among its rows
by either form of the id. It takes the newest session of the branch's newest work item. When another
interactive session works in the task's worktree at that moment, the command refuses, stops nothing,
and names that session and its Remote Control link. When that session runs the command itself, the
refusal only says to answer the task there. Otherwise the command stops the live worker, and then:

- on macOS: runs `open_in_app(session_id)`, which opens the link of `resume_url` with `open`, and
  prints one line that names the session
- on another platform: prints `claude --resume <id>`

After a recorded answer, the dashboard's route opens the session in which the human answered. The
command still opens the task's own session, because that session knows the task.

The command prints its lines only when the human or the skill calls it.

Failure path: a failed `open` prints its error and the `claude --resume` line, and exits 1. A failed
read of the session list or the process table stops nothing, opens nothing, and exits 1. A failed
read of the Remote Control link leaves the link out of the refusal, and adds the error.
Two opens at once: the second finds no live worker and opens the same session. The app shows that
session once.

When the human then answers in the opened session, the runner refuses a launch on the branch while
that session lives. So the opened session carries the task, as an interactive session does today.

#### 3.4 The skill `needs-me`

The skill shows the output of `yesmerge inbox --all --tree`, which numbers the tasks under one heading
per project and plan. Each task has its title, its status and its unblocks count. The problems follow
the tasks.

When the human picks a task, the skill runs `yesmerge inbox open <task>`, turns on Remote Control for
the session, and names the session by its task. It gives the human the ask from
`yesmerge inbox show <task>` with the link, and the human answers in the opened session. Only a session
of the desktop app can turn on Remote Control, and the app can ask the human to approve it. Without a
link, the human answers in the session on the computer. That session knows the task, so it can also answer a question about the task.

When `yesmerge inbox open` refuses because another interactive session works on the task, the skill
connects that session in place of a second one. When that session is the skill's own
session, the skill tells the human that this session carries the task.

A `Your step` task has no session. Once the human says that the step is done, the skill runs
`yesmerge backlog done <task>`.

The skill holds no rule for an answer that the human types in the list session. The cycle standard
already says how a session records a yes and a decision. On 2026-12-19, the human dropped the table of
commands per ask that this section held before.

#### 3.5 The test of Remote Control

The worker of task T5 runs each try under a scratch `CLAUDE_CONFIG_DIR`, never on the live host:

1. `remoteControlAtStartup` in the settings file of a background session
2. `claude --bg --remote-control`
3. `claude --resume <id> --remote-control`
4. `claude --desktop --resume <id>` under the app's setting that connects new sessions

The worker checks that each route that turns Remote Control on also turns it off. The worker also
looks for a way by which a program files a session in a sidebar section of the app. The worker
writes the report, and adds to `origins/claude.py` the functions of the route that works. When no try
works, the PR adds the report only.

#### 3.6 The sync's own design spec

Task T6 writes the design spec and the plan of `yesmerge inbox sync`, after the report of T5. The
route that T5 finds decides most of the sync's design, so this spec does not design the sync. The
sync's spec settles each of these points, which round 1 of the review of this spec found:

1. **The route**: the sync needs a route that turns Remote Control both on and off. The spec says
   what the sync does when T5 finds a route for one of the two only.
2. **The off rule**: which sessions the sync turns off, a session whose work item closed between two
   runs among them. Without a list of the sessions that the sync turned on, the sync cannot tell them
   from a session that the human connected. The spec keeps such a list or widens the rule.
3. **The human's session**: one test of a session in which the human works, for the on rule, the off
   rule and the skill. `_refuse_an_interactive_session_in_the_worktree` of
   `src/yesmerge/cli/runner.py` holds the runner's test, which the sync can share.
4. **A failed read**: a project whose board read failed keeps the Remote Control of each of its
   sessions as it is.
5. **The title**: `<repository name> · #<plan> · #<task> <status label>`,
   `<repository name> · #<task> <status label>` for a task on no plan, and a title for a task
   whose id is the branch form. The sync also corrects the
   title of a session that is already on, and files each session in a sidebar section per plan when
   T5 found a way.
6. **Without a route**: what `yesmerge inbox sync` prints, and how the skill applies the changes with
   `set_remote_control`. Two sessions of the skill can apply at once, so the spec serializes the
   fresh read and the application of each change across the sessions of the skill.
7. **The lock**: a lock of its own beside `database_path()`, or `runner_lock`. A sync under
   `runner_lock` makes a runner pass skip and a launch wait.
8. **The schedule**: whether each runner pass runs the sync, behind a machine key such as
   `[inbox] sync_to_phone`, and only when a route exists.

The sync keeps the human's choice of 2026-10-26: workers stay off the phone's list.

#### 3.7 The documents and the old skill

Each task documents its own flags and commands in `docs/manual.md`, and names its new modules in
`docs/architecture.md`. Task T4 names `/yesmerge:needs-me` in the manual's sentence that names
`/needs-you`. The worker of T4 also writes the removal of `~/.claude/skills/needs-you/` into the
section "After the merge" of its PR.

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | +160 | `src/yesmerge/cli/inbox.py` |
| T2 | +60 | `src/yesmerge/cli/session_open.py` |
| T3 | +80 | none |
| T4 | 0 | `plugin/skills/needs-me/SKILL.md` |
| T5 | +40, or 0 without a route | a report under `docs/history/investigations/` |
| T6 | 0 | the design spec and the plan of the sync |

The counts hold docstrings, comments and blank lines. The design adds no table and no service.

### 5. Terms

- waiting task: a row of the dashboard's group Needs you, as `board_page` gives it.
- whole ask: the text that tells the human what a waiting task asks, as section 3.2 gives it.
- route: a way by which a program turns Remote Control on or off for a session with nobody at the
  computer.
