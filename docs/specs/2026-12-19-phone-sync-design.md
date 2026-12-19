# Sync the tasks that wait for the human to the phone: design

## Head

### Problem

- On 2026-12-19, `yesmerge inbox --all --json` listed 5 waiting tasks over three projects. 4 of them
  had a session, and no session had Remote Control. So the phone reached none of them.
- On 2026-12-17, the human asked a session to connect one task. The app's tool
  `set_remote_control` connected the task's session in about 2 seconds, 111 minutes after the session
  opened.
- The test of 2026-12-19 tried four ways to connect a session with nobody at the computer. None
  worked. For each new connection, the app asks the person at the computer in a box.

### Proposal

You sit at the computer, say "sync my tasks to my phone" in a session of the Claude desktop app, and
press one box per new connection. Then your phone holds the waiting tasks, and the sync reports each
task that it left out, with the reason.

- The skill `needs-me` does the sync with the app's own tools. YesMerge gets no command
  `yesmerge inbox sync`, because only a session of the app can call these tools.
- Each synced session gets a title such as `devcycle · #3215 · #3227 Decide`. In the app's sidebar, it
  stands in a section per plan, such as `Needs me · msoikis/devcycle · #3215`.
- The next sync takes off the phone each session of these sections whose task stopped waiting. It
  leaves a session that is in the middle of a turn or asks you something. It never takes off a
  session outside these sections, such as one that you connected yourself.
- A `Your step` task has no session, so it stays in the list that "what needs me" shows.
- Nothing syncs on a schedule. You run the sync again when you want a fresh phone. A second sync at
  the same time changes nothing, and asks you whether the first one still runs.
- Each synced session keeps a process of 80 to 145 MB on the computer. The sync of the 4 sessions
  above keeps 320 to 580 MB.
- One check needs you after the merge: the first sync, at the computer, with the phone beside you.

### Architecture

```mermaid
flowchart LR
  H[the human at the computer] -->|sync my tasks to my phone| S[skill needs-me]
  J[yesmerge inbox --all --json] -->|waiting tasks and problems| S
  L[sidebar sections of the app] -->|synced sessions| S
  S -->|opens a session| O[yesmerge inbox open]
  S -->|title, section, Remote Control| A[tools of the Claude desktop app]
  A -->|one box per new connection| H
  A --> P[the phone]
```

### New parts

The name prefix `Needs me · ` of a sidebar section marks the sessions that the sync manages.
The archive mark of a session comes closest, but it does not say whether the sync connected the
session. A lock folder in `/tmp` keeps two syncs apart. `runner_lock` comes closest, but it lasts
only as long as one process.

The design reuses these existing parts in place of the command of "`yesmerge inbox sync` keeps one
phone session per waiting task":

- The skill `needs-me`, `yesmerge inbox --all --json` and `yesmerge inbox open` replace the command.
- The app's sidebar sections replace a stored list of the sessions that the sync connected.

### Size

One task, 0 net source lines, no new table or service.

### Examples

You type in a session of the Claude desktop app:

```text
sync my tasks to my phone
```

The session answers after you pressed the boxes:

```text
On your phone now:
1. widget · #210 · #214 Approve
2. widget · #210 · #215 Approve
3. yesmerge · #41 Decide

Taken off your phone: gadget · #87 · #90 Decide
Not synced: widget#213, because you did not press its box.
No session: gadget#95, Your step.
```

### Questions

None.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | When the human asks to sync the waiting tasks to the phone, the skill `needs-me` runs the sync of section 3. |
| S2 | The sync connects the session of each waiting task that has a session, except the tasks that section 3.4 leaves out. |
| S3 | Each session that the sync connects gets the title and the section of section 3.2. Each later sync corrects the title and the section of a synced session whose task still waits. |
| S4 | The sync turns Remote Control off for each synced session that belongs to no waiting task, and takes the session out of its section. It changes no session outside the sync sections, except the session of a task of S2. It opens, names and files such a session before it tries to connect the session. |
| S5 | The sync changes no session of a project that `problems` of the JSON names. |
| S6 | The sync passes no `--interrupt` and archives no session. It stops a worker only as `yesmerge inbox open` does, when the worker rests. |
| S7 | In a session without the tool `set_remote_control`, the skill says that the sync needs a session of the Claude desktop app, and changes nothing. |
| S8 | One sync runs at a time for each user of the computer. A second sync changes nothing, and asks the human whether the first one still runs. |
| S9 | The sync ends with one report: each task on the phone, each session taken off, and each task left out with its reason. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `plugin/skills/needs-me/SKILL.md` | adds a section for the sync, and the words that start the sync to the description | S1; the skill already reads the JSON and opens the sessions |
| `yesmerge inbox --all --json` | reuses | each task holds its session, its Remote Control link and its interactive session; `problems` holds the failed reads |
| `yesmerge inbox open <task>` | reuses | it stops the worker and opens the session in the app |
| `set_remote_control`, `set_session_title`, `get_session` and `list_sessions` of the app | reuses | the only known way to connect an existing session, and the title |
| `list_sections`, `create_section`, `move_sessions` and `delete_section` of the app | reuses | the section per plan, and the list of the synced sessions |
| `interactive_session_in_the_worktree` of `src/yesmerge/cli/runner.py` | reuses through `interactive_session` of the JSON, at steps 3 to 5 of section 3.4 | it finds the session in which the human works on a waiting task. Step 2 reads the app's `state` instead, because the JSON names no session of a task that stopped waiting. |
| `docs/manual.md` and `docs/architecture.md` | describe the sync beside the skill | the human reads the manual |

### 3. Design

#### 3.1 The tool that connects a session

The report `docs/history/investigations/2026-12-19-remote-control-unattended.md` of the maintainer's
private repository found no way for a program to turn Remote Control on. The one way left is the
app's tool `set_remote_control`, which turns Remote Control both on and off. Its description says:

- Before a new connection, the app asks the person in a box, in every permission mode, so the app
  must be in front on the computer.
- An "on" for a connection that is up changes nothing.
- The tool refuses a session that ran no turn, a session that another device started and an
  unattended session.

Only a session of the app holds this tool, and no command of `yesmerge` can call it. So the skill
applies each change. A command `yesmerge inbox sync` could compute each title and section name, but
only from the fields that `yesmerge inbox --all --json` already prints. It could not see which
sessions the app holds, so it could not say what to change.

Two other designs lose:

- **A sign-in of the CLI**: After `claude auth login`, a session outside the app could likely connect
  with nobody at the computer. No try checked this. The sync would need a terminal process of its own
  per session, and a job that keeps these processes. The agreed direction names the sync at the
  computer for this case.
- **A list in the database**: A table of the synced sessions needs a migration, and drifts when the
  human changes a session in the app.

#### 3.2 The title and the section

Issue #22 asks for both. The phone's list shows only the title of a session, so the title names the
project and the plan. On the desktop, the sections group the sessions by plan.

| Part | Form | Without a plan |
|---|---|---|
| title | `<repository name> · #<plan> · #<task> <status label>` | `<repository name> · #<task> <status label>` |
| section | `Needs me · <repository> · #<plan>` | `Needs me · <repository>` |

- `<repository>` is `row.repo`, such as `acme/widget`. The section holds the owner, so that the sync
  finds the project of a session also when the JSON lists no task of the project.
- `<repository name>` is the part of `row.repo` after the slash, `#<plan>` is the number at the start
  of `row.plan`, and `<status label>` is `row.status.label`.
- For a task id of the form `<repository>:<branch>`, the branch stands in place of `#<task>`.

A sync section is a section whose name starts with `Needs me · `. A synced session is a session in
a sync section. So the app holds the list of the sync's sessions, and the sync needs no list of its
own. The section alone decides: the sync also takes off a synced session whose box the human
closed, and which the human connected later. To keep a session on the phone, the human moves it out
of its sync section.

#### 3.3 The app's session of a task

The app names a session that it imports `local_<session id>`, with the session id of the CLI. On
2026-12-19, this held for 342 of the 345 app sessions in a `backlog/` worktree. The session of a task
is its `interactive_session` when that field is set, and the session of its `session_id` otherwise.
When `yesmerge inbox open` prints another session id than the `session_id` of the JSON, the session
of the task changed during the sync. The sync then leaves the task out and reports it, and the next
sync takes it.

The sync looks the session up with `get_session` after step 3, because the open imports the session.
When the app holds no such session, the sync leaves the task out and reports it, such as for a
session that runs in a terminal.

One interactive session can belong to two waiting tasks, because the runner's search also finds a
session by its recent work in a worktree. The first of these tasks in the JSON then gives the
session its title and its section. The report names each of these tasks.

#### 3.4 The steps of the sync

The skill runs the steps in this order, under the lock of section 3.6, *One sync at a time*:

1. **Read**: Run `yesmerge inbox --all --json`. List the sync sections with `list_sections`, and the
   sessions of each with the parameter `group` of `list_sessions`. Without that parameter, the read
   covers every session outside the archive, 102 on 2026-12-19.
2. **Take off**: For each synced session that is the session of no waiting task, turn Remote Control
   off. Then move the session to `sessions`, the app's list of the sessions in no section. Leave a
   session whose `state` is `working` or `needs_input`, because the human can be at work in it. Then
   delete each sync section that became empty.
3. **Open**: For each waiting task that stays in the sync, in the order of the JSON, run
   `yesmerge inbox open <task>` when the task has no `interactive_session`.
4. **Name and file**: Give each session its title, and then file the sessions of each section with
   one call of `move_sessions`. `create_section` returns the existing section when one has the name.
5. **Connect**: Call `set_remote_control` for each session without a Remote Control link. The human
   presses the box of each.
6. **Report**: Read each session that step 5 connected with `get_session`, and write the report of S9.

Step 4 comes before step 5, so that an interrupted sync leaves no connected session outside the sync
sections.

The sync leaves out these tasks at steps 3 to 5:

- a task without a session, such as a `Your step` task
- a task whose `interactive_session` is the calling session, because the human already works there
- a task whose session has a Remote Control link and stands in no sync section, because the human
  connected that session
- a task that `yesmerge inbox open` refuses, such as a task whose worker is in the middle of a turn
- a task whose session changed during the sync, as section 3.3 says

A task whose session is synced and has a link passes step 4 only, which corrects its title when the
status label changed.

The human answers a synced task in its own session, on the phone or at the computer. The session
records the answer, and carries the task on. The runner launches no worker on the branch while that
session lives.

In normal operation, the skill writes two texts per sync: before step 1, the notice that the app asks
in one box per new connection, and after step 6, the report of S9.

#### 3.5 Failures

| What fails | What the sync does |
|---|---|
| the board read of a project, or another read that `problems` names | changes no session of that project at steps 2 to 5, and reports the problem |
| the `mkdir` of the lock, for another reason than an existing folder | changes nothing, and shows the error |
| `yesmerge inbox --all --json` itself, or the read of the sections | changes nothing, and shows the error |
| the open, the title or the filing of one session | does not connect that session, reports the error, and goes on with the next task |
| the box, which the human closes or leaves alone, or a refusal of `set_remote_control` | reports the answer of the tool, and goes on with the next task |
| the turn-off of one session | leaves the session in its section, so that the next sync tries again |

A session that step 5 did not connect stands in its sync section without a link. When its task still
waits, the next sync connects it. When the task stopped waiting, the next sync turns it off, which
changes nothing, and moves it out.

Claude app 19.39161.4 starts no process for a session that it only shows, as the report found. No
try checked whether `set_remote_control` starts one. The app of 2026-12-17 started the process at
the open. When the tool refuses such a session, the report tells the human to send one message in
that session at the computer, which starts the process, and then to sync again. The first sync
checks this.

#### 3.6 One sync at a time

Two syncs at once could leave a session on the phone for good. An example is a sync that waits at a
box while a second sync, which read a newer list, moves the same session out of its section. The human
then presses the box, and the session is connected outside every sync section, where no later sync
finds it. So one sync runs at a time for each user of the computer:

- **The lock**: The skill runs `mkdir "/tmp/yesmerge-phone-sync-$(id -u)"` before step 1 of section
  3.4. The operating system lets only one `mkdir` create the folder. The sync that made the folder
  removes it with `rmdir` after step 6, and also when that sync stops early.
- **A held lock**: When the folder exists, the sync changes nothing. It tells the human the time at
  which the folder was made, and asks whether that sync still runs.
- **A lock left behind**: When the human says that no other sync runs, the skill removes the folder,
  and starts again at the `mkdir`.

The lock settles issue #26. It stands outside the folder of `database_path()` for two reasons. The
guard refuses a session that writes in `~/.local/state/yesmerge/`. The sidebar is also one per user,
whatever database `YESMERGE_DB` names, so two syncs with two databases need one lock. `runner_lock`
cannot do the job, because it lasts only as long as one process, and a skill makes many separate calls.
It would also make each runner pass skip while the human presses the boxes.

#### 3.7 No schedule

No runner pass runs the sync, and no key of the machine config turns the sync on, because the runner
cannot call the app's tools and nobody presses the box.

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 0 | a section of `plugin/skills/needs-me/SKILL.md` |

The design adds no module, no table and no service.

### 5. Terms

- waiting task: an entry of `tasks` of `yesmerge inbox --all --json`.
- the app: the Claude desktop app on the computer that runs YesMerge.
- sync section: a sidebar section of the app whose name starts with `Needs me · `.
- synced session: a session in a sync section.
- link: the Remote Control link of the session of a task. It is the `remote_control_url` inside
  `interactive_session` when the sync takes that session, and the task's own `remote_control_url`
  otherwise.
