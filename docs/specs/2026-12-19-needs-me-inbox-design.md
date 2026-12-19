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

You see every task that waits for you, over all your projects, and answer it from any device that
reaches a Claude session on the machine.

- You ask "what needs me" in a Claude session of a YesMerge project, also on the phone. It lists the
  tasks by project and plan, the most unblocking first, each with its whole ask. The plugin ships
  this skill, `needs-me`, to every user, and the personal skill goes.
- You answer there, also for another project's task. The session records your yes, decision or
  finished step.
- `yesmerge inbox open <task>` opens the task's own session in the desktop app on a Mac, and prints
  `claude --resume <id>` elsewhere. A worker in a turn stops only with `--interrupt`.
- `yesmerge inbox --all --json` gives the list to the skill. `yesmerge inbox` stays as it is.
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
  J --> S[skill needs-me]
  S -->|records the answer| C[yesmerge approve, answer, backlog done]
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
  `/api/session/open` comes closest, but answers only a browser. The route and the command share one
  code path.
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
| S2 | `yesmerge inbox --json` prints the waiting tasks of the current project as JSON. With `--all`, it reads every registered project. The parser refuses `--all` without `--json`. |
| S3 | Each task of the JSON holds the fields of the dashboard's `TaskRow`. Beside them, it holds its task id, its primary checkout, its session id, its whole ask and its Remote Control link. It also holds the interactive session that works in its worktree, as the runner finds it, the calling session among them, with that session's Remote Control link. The sessions and the links can be none. |
| S4 | The task id is `<repository>#<number>` for a row with an issue or a PR, and `<repository>:<branch>` for every other row. |
| S5 | The JSON lists each problem with its project: a board read that failed, a PR body that the whole ask could not read, and a Remote Control link that could not be read. The command still exits 0. |
| S6 | `yesmerge inbox` without flags prints what it prints today. |
| S7 | `yesmerge inbox open <task>` takes either form of the task id, and opens the session that the dashboard's route opens. After a recorded answer that no worker has read, that is the session in which the human answered, and not the session id of the JSON. The command stops a live worker of the session first. A worker in a turn stops only with `--interrupt`. |
| S8 | On macOS, `yesmerge inbox open` opens `claude://resume?session=<id>`, the dashboard's link. On every other platform, it prints `claude --resume <id>`. A task without a session gets a refusal with the task's status address. |
| S9 | The dashboard's route `/api/session/open` keeps its answers: 404, 409, 502 and the `claude://resume` link. It stops the worker with the code of S7. |
| S10 | `yesmerge answer` takes `<owner>/<repo>#<number>` of another registered project. It finds the quote in the checkouts of the current project and of that project, as `yesmerge approve` does. |
| S10a | The runner's takeover reads a stop `GATE: decision` or `GATE: approval #<pr>` as answered once `yesmerge answer` recorded an answer on the branch's issue or PR whose quoted message the human said after the turn end. The runner then takes over its resting worker at that stop, as at a rest that is no human stop. An answer to an earlier stop answers no later stop, and `GATE: hold` stays in force until the human lifts the hold. |
| S11 | `yesmerge backlog done <issue>` closes an issue with the label `human-action` as the dashboard's Mark my step done does: the issue, its open work item, and its parent once every sub-issue closed. It refuses an issue without the label. |
| S12 | The plugin skill `needs-me` lists the tasks of `yesmerge inbox --all --json` by project and plan, numbered, the group of the top task first. Plain words, such as "what needs me", load it. |
| S13 | The skill records the human's answer in its own session with the command that section 3.4 gives for the task's ask. When an interactive session works in the task's worktree, the skill records no answer that needs a launch, and sends the human to that session. A `Decide` or a `Look` without an issue and a PR has no place for the answer, so the skill opens the task's session, and the human answers there. |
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
| `resume_url` of `src/yesmerge/origins/desktop.py` | keeps for the dashboard; adds `open_in_app` | S8. The documented `claude --desktop --resume` refuses without a terminal, such as in a session that runs the skill, and without a sign-in of the CLI |
| `answer` of `src/yesmerge/cli/answers.py` | takes a number of another registered project | S10; today it finds the quote only in the target project's checkouts |
| `finish_step` of `src/yesmerge/cli/backlog.py` | reuses in `yesmerge backlog done` | S11; only the dashboard calls it today |
| `is_human_stop` of `src/yesmerge/domain/board.py`, as `_end_of_the_holder` of `src/yesmerge/cli/runner.py` calls it | reads a recorded answer at a decision or an approval stop, by the `said_at` of the answer | S10a; today a launch after `yesmerge answer` is refused while the worker rests at `GATE: decision` |
| `_refuse_an_interactive_session_in_the_worktree` of `cli/runner.py` | moves its search into a function that returns the session, which the refusal and the JSON call | S3 and S13 use the runner's own test |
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
by either form of the id. It takes the session of `session_to_open` of `cli/session_open.py`, which the
dashboard's route calls too, stops the live worker, and then:

- on macOS: runs `open_in_app(session_id)`, which opens the link of `resume_url` with `open`, and
  prints one line that names the session
- on another platform: prints `claude --resume <id>`

The command prints its lines only when the human or the skill calls it.

Failure path: a failed `open` prints its error and the `claude --resume` line, and exits 1.
Two opens at once: the second finds no live worker and opens the same session. The app shows that
session once.

When the human then answers in the opened session, the runner refuses a launch on the branch while
that session lives. So the opened session carries the task, as an interactive session does today.

#### 3.4 The skill `needs-me`

The skill runs `yesmerge inbox --all --json`, shows the tasks under one heading per project and plan,
and numbers them. It shows each problem of the JSON as one line.

When the JSON names an interactive session of the task, the skill records no answer that ends in
`yesmerge runner launch`, because the runner would refuse that launch while the session lives. The
skill shows the Remote Control link of that session, or names it, and the human answers there. When
that session is the skill's own session, the skill tells the human that this session carries the
task. The skill still records a yes, because `yesmerge deliver` lets only one session deliver.

Otherwise, when the human picks a task and answers, the skill runs the command for the task's ask:

| The ask or the label | The human's answer | The command |
|---|---|---|
| `Approve …`, `Decide a demoted PR` | a yes | `yesmerge approve <repository>#<pr> --quote`, then stage G as the cycle standard says |
| `Approve …`, `Decide a demoted PR` | a request for changes | `yesmerge answer <repository>#<pr> --quote`, then `yesmerge runner launch <branch>` in the task's primary checkout |
| `Decide` with a task id `<repository>#<number>` | the decision | `yesmerge answer <repository>#<number> --quote`, then `yesmerge runner launch <branch>` in the task's primary checkout |
| `Decide` with a task id `<repository>:<branch>` | any | `yesmerge inbox open <task>`; the human answers in that session, because no issue and no PR takes the answer |
| `Look` with a task id `<repository>#<number>` | any | `yesmerge inbox open <task>`, or `yesmerge runner launch <branch>` in the task's primary checkout |
| `Look` with a task id `<repository>:<branch>` | any | `yesmerge inbox open <task>`, because the runner starts no branch without an issue or a PR |
| `Your step` | the step is done | `yesmerge backlog done <repository>#<issue>` |

A held task, whose ask is held, takes a request for changes by `yesmerge inbox open <task>` in place
of a launch, because the takeover of S10a leaves a stop `GATE: hold` in force.

After `yesmerge answer`, the launch takes over the resting worker, as S10a says. When the launch
still refuses, the skill shows the refusal, and offers `yesmerge inbox open <task>`, so that the
human can carry the task in its session.

The human can also ask for the task's session, and the skill then runs `yesmerge inbox open <task>`.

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
