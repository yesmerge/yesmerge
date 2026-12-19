# Split the analysis views into the add-ons insights and weekly-report: design

## Head

### Problem

The export of #2732 leaves out the add-on folders, but the held-back views stand inside the core
package. The core has no extension point: no entry point, no plugin registry, no optional import.

- 14 files, with 3,249 lines, serve only the held-back views.
- One build feeds both the free usage chart and the held-back tables, so the chart waits on reads
  that only the tables need.
- The filing of the weekly report also opens the free direction checks of `repeated-problems`.

A search for add-ons takes 12 ms. The load of the command modules takes 150 ms.

### Proposal

Move the analysis views into two add-ons, and keep every view on your machine.

- Your machine installs the core with both add-ons, so every view, command and report stays. The
  guard confirmations leave the History tab for the command `yesmerge confirmations`.
- `yesmerge health numbers` becomes `yesmerge weekly-report numbers`.
- Without add-ons, the dashboard shows Tasks, the usage chart, the five score tiles and
  Terms, and the runner files no weekly report issue.
- `yesmerge doctor` lists each add-on with its version, or with its load error.
- The maintainer's private repository is a uv workspace, with `addons/insights/` and
  `addons/weekly-report/`. The public repository holds the core.
- The documented module `yesmerge.addons` defines an add-on: tabs, routes, four page slots,
  commands and last pass steps. The core finds add-ons through the entry point group
  `yesmerge.addons`.
- Tests prove that the core imports no add-on and runs without one.

### Architecture

```mermaid
flowchart LR
  EP[entry points of the group yesmerge.addons] --> A[yesmerge.addons: search, load, failures]
  A --> D[dashboard start: tabs, routes, four page slots]
  A --> R[runner pass: last steps]
  A --> C[a command that the core does not know]
  A --> DR[yesmerge doctor: names, versions, errors]
  I[addons/insights] --> EP
  W[addons/weekly-report] --> EP
```

### New parts

- The module `yesmerge.addons`, "one small documented module": no existing module defines an
  outside extension.
- The add-ons `insights` and `weekly-report`, named in the agreed split: the core package ships in
  public, and the health step stays free.
- The key `[tool.uv.workspace]` of `pyproject.toml` of the private repository, "a uv workspace": the
  one package of today cannot leave the add-ons out of the public repository.
- The command `yesmerge confirmations`, in place of "a free page": `yesmerge inbox` comes closest,
  but it prints only the count of the last 24 hours.
- The command `yesmerge weekly-report numbers` replaces `yesmerge health numbers`, because the
  core searches no add-on under the core command `health`.

### Size

Six tasks, about +820 net source lines, and no new table or service. The moves cover at least
3,249 lines of code and 2,395 lines of tests.

### Mockup

![The tabs with the core alone and with both add-ons](2026-12-14-addons-insights-weekly-report-tabs.svg)

### Questions

1. Neither list of the agreed split names the exchange rate tile and the table by time bucket of
   the Usage tab. Shall both go into `insights`? I recommend yes: both split the spend for
   analysis, and a public release cannot take them back later. Confidence: likely.

### Changed since we agreed

- *Proposal*: we agreed on a search at the dashboard's start and at an unknown command. The head
  also searches in the runner pass and the doctor, because add-ons extend the pass and the doctor
  lists them (S3).
- *New parts*: we agreed to hold back `health numbers`. The head renames it
  `weekly-report numbers`, because the core searches no add-on under a core command (S3).
- *Proposal*: we agreed to move the guard list to a free page. On 2026-12-16, at the review of task
  T3, the human chose to drop the page: "i prefer to drop this tab". The list moves to the command
  `yesmerge confirmations`, and the inbox line names the command.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | The public repository holds the core `yesmerge` at its root, and no add-on. The private repository is a uv workspace of the add-ons. Its folder `addons/insights/` holds the distribution `yesmerge-insights` with the module `yesmerge_insights`. `addons/weekly-report/` holds `yesmerge-weekly-report` with `yesmerge_weekly_report`. Each folder holds a `pyproject.toml`, a `src/` folder, a `tests/` folder and a `README.md`. |
| S2 | An add-on names one entry point in the group `yesmerge.addons`. The entry point's name is the add-on's name. Its object is a function without arguments that returns an `Addon` of `yesmerge.addons`. |
| S3 | The core searches the group in four places: at the start of `yesmerge dashboard serve`, in each runner pass, in `yesmerge doctor`, and in a command line whose first word names no core command, such as `--help` or `weekly-report`. No other command searches, and no hook. |
| S4 | An add-on extends four things: tabs and routes of the dashboard, the four page slots of section 3.5, commands, and the last steps of a runner pass. |
| S5 | When an add-on fails to load, the core logs the failure and goes on without that add-on. A failed add-on adds nothing. |
| S6 | `yesmerge doctor` prints one line per add-on: its name and version, or its name and load error. The add-ons change no exit status of the doctor. |
| S7 | No module of `src/yesmerge` imports an add-on, and a test fails when one does. No add-on imports another add-on. |
| S8 | The core's tests run with no add-on installed. Each add-on has its own tests in its folder. A sample add-on in `tests/` uses every extension point. |
| S9 | The checks of the public repository run the core's tests. The checks of the private repository run the tests of each add-on against a release of the core. |
| S10 | The release installs the core with each add-on of `addons/` by `uv tool install --with`. A change under `addons/` starts a release, as a change under `src/` does. The release script of a merge before the first add-on already installs the add-ons. |
| S11 | `insights` holds the strips of the Tasks rows and of their detail pane, and the strips of the Usage tab. It holds the tables by role, by plan and by phase, the History tab with its detail pane, and the Reviews drill-down: triage, escapes by class, the reviewer comparison, cost and failures, and inventors. By question 1, it also holds the exchange rate tile and the table by time bucket. |
| S12 | `weekly-report` holds the filing of the weekly issue, its prompt, the command `yesmerge weekly-report numbers`, the report pages and the report notice. It files an issue only for a project with a `[health]` section, as today. |
| S13 | The core keeps the Tasks tab, the usage chart with the launch limit and the lanes of the refusal reasons, the category chips and the five score tiles, and the Terms tab. It keeps the health step, which files the `log-error` issues and opens the weekly direction checks of `repeated-problems`. It keeps every other command, such as `usage show`, `history` and `escapes`. |
| S14 | The guard confirmations leave the History tab. The core command `yesmerge confirmations` lists them, of the last 7 days or of `--days`, of every project or of `--project`. The line of `yesmerge inbox` names the command. |
| S15 | An add-on owns no table. It reads and writes the database only through the modules of `src/yesmerge/store`. |
| S16 | No add-on checks a license key, and no name or text says "paid" or "premium". |
| S17 | `docs/addons.md`, "Write an add-on", is marked experimental. It describes `yesmerge.addons`, the entry point, each extension point, and that an add-on runs with the user's full rights. |
| S18 | After the last task, the human's machine shows every view, command, issue and report that it shows today. Two things move: the guard list goes to `yesmerge confirmations`, and `health numbers` becomes `weekly-report numbers`. The weekly report names the same direction checks as today. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `src/yesmerge/addons.py` | added: the `Addon` model, the page slot names, the search and the load failures | S2 to S6 |
| `main` of `src/yesmerge/cli/__init__.py` | searches only for a first word that names no core command | S3 |
| `src/yesmerge/cli/addons.py` | added: `usable_addons()` and `CORE_ROUTE_PATHS`, the one check of the core's names | S5: every place drops the same add-ons |
| `doctor` of `src/yesmerge/cli/doctor.py` | prints the add-on lines of `usable_addons()` | S6 |
| `create_app` and `_Dashboard` of `src/yesmerge/dashboard/server.py` | mount each add-on's routes and static folder, list its tabs, render its page slots, frame its pages | S4 |
| `templates/_layout_nav.html` | lists each add-on tab before the Terms tab | S4 |
| `static/poll.js` and `static/board.js` | send the event `yesmerge:parts-read` after each read of page parts | section 3.5: an add-on script draws again |
| `_pass_enabled_project` of `src/yesmerge/cli/runner_pass.py` | runs each add-on step after the reviewer step, through `_run_a_last_step` | S4, S5 |
| `tests/test_imports.py` | adds the check that no core module imports an add-on | S7 |
| the test plugin `clean_environment` | pins the search to no add-on, unless a test installs the sample add-on | S8 |
| `history_view` of `src/yesmerge/dashboard/history.py` | split: the core keeps a week view of the chart, and `insights` builds the rest | S11, S13 |
| `reviews_view` of `src/yesmerge/dashboard/reviews.py` | keeps the tile facts; `insights` builds the grid facts and the inventors | S11, S13 |
| `_file_the_weekly_report` of `src/yesmerge/cli/health_monitor.py` | split: the core opens the direction checks; `weekly-report` files the issue | S12, S13 |
| `health_cursors` | gains the row `repeated problems`, beside the row `weekly report` | S13: the checks keep one opening per week without the add-on |
| `file_weekly_issue` of `src/yesmerge/cli/weekly_issue.py` | kept in the core; `weekly-report` calls it | the vendor step also calls it |
| `repeated_problems_firings` and `_open_check_of` of `src/yesmerge/cli/direction.py` | kept in the core; `weekly-report` calls both, and `_open_check_of` loses its underscore | S18 |
| `src/yesmerge/prompts/health/weekly_report.md` | moves to `weekly-report`, with its text unchanged except the command name | S12 |
| `[guard] protected_paths` and `[tiers] small_change_paths` of `yesmerge.toml` of the private repository | add the prompt folder of `weekly-report` | the moved prompt stays a process document |
| `_install` and `PACKAGE` of `scripts/release.py` | install each add-on with `--with`; add `addons/` | S10 |
| `[setup]` and `[checks] tests` of `yesmerge.toml` of the private repository | sync every add-on with a release of the core; run each add-on's tests | S8, S9 |
| the store, origins, models and shared domain modules | kept in the core, also where only an add-on calls them, such as `rows_of_project` of `store/health.py` | S15; both add-ons share `domain/inventor_numbers.py` and `domain/review_numbers.py` |

### 3. Design

#### 3.1 The workspace and the packages

The root `pyproject.toml` of the private repository holds `[tool.uv.workspace] members = ["addons/*"]`.
The public repository has no workspace.

Each add-on's `pyproject.toml` names its distribution and its entry point. It takes its version
from the git tags of the private repository, by hatch-vcs with the repository root as `root`. It
depends on `yesmerge`. `[tool.uv.sources]` of the root `pyproject.toml` names the release of the
public repository that the checks use.

Each add-on's `README.md` describes the add-on's parts and moves the README text of its views,
such as the section on the History tab. `docs/architecture.md` names `yesmerge.addons` as the one
public extension interface, its four extension points, and the core's check module
`src/yesmerge/cli/addons.py`. It names no add-on, because the public repository holds the file.

#### 3.2 The module `yesmerge.addons`

The module is the only one that promises stability to a community add-on. The add-on's name is
the name of its entry point, so `Addon` holds no name. The module's parts:

- `Addon`: a frozen model with one field per extension point. Each field defaults to empty.
  - `tabs`: each tab's label, path and hint.
  - `routes`: each route's path and endpoint, a FastAPI endpoint function. Every route answers
    GET only.
  - `static_folder`: the folder that the core serves at `/addons/<name>/static/`.
  - `scripts`: the files of the static folder that each core page loads.
  - `page_slots`: a renderer per page slot name.
  - `commands`: one entry per command, with the command's name, its help and one function that
    fills the command's parser.
  - `pass_steps`: each step's name and function.
- `PageSlotName`: the four names of section 3.5.
- `PageSlotContext`: what a renderer gets. It holds the page slot's name, the chosen project, the
  week offset, the shown period, the category, and the rows of the projects that the Tasks tab
  shows, before the filters of its list.
- `AddonPage`: what a tab's endpoint returns. It holds the title, the HTML of the header choices,
  such as a project list and week links, the HTML of the page body, and the change count of the
  add-on's view.
- `PassContext`: what a pass step gets. It holds the repository, the primary checkout, the time,
  the dry run flag, the call timeout and whether the project has a `[health]` section. It also
  holds `gate_run`, the core's `GateRun`, marked unstable.
- `installed_addons()`: the loaded add-ons and the load failures, searched once per process,
  marked unstable. The core can still drop a loaded add-on, so only `usable_addons()` of the core
  gives the add-ons that the core runs.

The human's add-ons may also use the core's inner modules, such as `yesmerge.cli.weekly_issue`.

#### 3.3 The search and the load failures

`installed_addons()` reads `importlib.metadata.entry_points(group="yesmerge.addons")`. It loads
the entry points in name order and keeps the result for the life of the process. For each entry
point, it catches every exception of the load and of the call. A load fails with the error text
when one of these holds:

- the load or the call raises;
- the object is no `Addon`.

One function of the core, `usable_addons()` of `src/yesmerge/cli/addons.py`, checks the names of
each loaded add-on, in name order, before any part of the add-on is added. It checks an add-on
against the core's names and the names of the add-ons that passed before it, and only a passed
add-on reserves its names. Every place of the search calls it, so the dashboard, the runner pass,
a command line and the doctor get the same add-ons and failures. The check fails an add-on when one
of these holds:

- a command of the add-on names a command of `command_parser()` or of an add-on that passed;
- a route path or a tab path of the add-on names a path of `CORE_ROUTE_PATHS` or of an add-on
  that passed;
- such a path starts with the fixed part of a core route before its first parameter, such as
  `/api/detail/` of `/api/detail/{branch:path}`, or with the path of a core mount, such as
  `/static/`. The core adds its routes first, so such a route or mount would catch the request;
- the `fill_parser` of a command of the add-on raises on a new parser of its own, such as on
  `parser.add_argument("--help")`. The check fills a trial parser, so a failed add-on adds no
  command to the parser of `command_parser()`.

`CORE_ROUTE_PATHS` is a constant of the same module, which loads no web library. A test holds it
equal to the routes of `create_app` without add-ons. The same test takes one sample request per
core route and mount. It checks that the router of `create_app` catches the sample, and that
`usable_addons()` fails an add-on with the sample's path. `docs/addons.md` tells an author that a
path under the fixed part of any core route is taken, also where the core's parameter would not
match it.

The place of the search logs each failure:

- A command line prints `yesmerge: the add-on <name> failed to load: <error>` on standard error,
  once per run.
- The dashboard writes the same line as the runner pass to the log `runner-errors`, once per start.
  A failed name check has no traceback for the log `dashboard-stderr`, and the shared line gives
  the dashboard and the pass one signature, so one failure files one `log-error` issue.
- The runner pass writes one line per failed add-on to the log `runner-errors`, once per pass. The
  health step files one `log-error` issue for its signature, and counts the later lines.
- When the add-on's code raised, the dashboard and the runner pass also write the traceback to the
  log `runner-errors`, in a line at DEBUG. The health step reads no DEBUG line, so the signature
  stays one.
- The doctor prints the failure in its add-on line.

An exception of `entry_points` itself propagates, as the rule **Fail loud** asks.

#### 3.4 Commands

`main` builds the core's parser first. When the first argument names a core command, `main`
parses at once and never searches. Every hook is a core command, `yesmerge hook`, so no hook
searches. Otherwise `main` calls `usable_addons()`, and adds each command of each add-on that
passed. `weekly-report` adds `yesmerge weekly-report numbers [--week]`, which
runs what `yesmerge health numbers` runs today.

#### 3.5 The dashboard

At its start, `create_app` searches. For each add-on, it takes these steps:

- It mounts each route, as GET.
- It mounts the static folder at `/addons/<name>/static/`, apart from the core's `/static`.
- It adds each tab to the tab bar, in name order, before the Terms tab.

A tab's endpoint returns an `AddonPage`. The core wraps it in the page frame. The frame's header
holds the limit bars, the tabs, the page's header choices and the page's change count, as
`data-passes`. The add-on adds its own poll route, such as `/api/history/passes`, among its routes.

An add-on keeps its own views, such as a `KeptView`, so no core page waits on an add-on's build of a
week. The add-on keeps the view of a period that the human picked, such as a day of the Usage tab,
too. The page's request waits at most 5 seconds for the first build of that view. Then the page slot
shows the built view of a period with the same start whose end lies less than 5 minutes earlier, or
else a line that says that the tables are being computed.

The four page slots are named places in the core's pages. Each renders inside the part of its
page that the page's poll replaces:

| Page slot | Place | Context |
|---|---|---|
| `tasks.rows` | the end of the Tasks list | the rows of the shown projects, before the filters of the list |
| `tasks.detail` | the end of a row's detail pane | that row |
| `usage.below_chart` | under the chart of the Usage tab | the week, the day or the dragged period |
| `reviews.below_tiles` | under the five score tiles | the project and the category |

When an add-on fills `tasks.rows`, the core gives each row one empty cell with the row's
repository and branch.

**The browser side.** Each core page loads each add-on's `scripts` once, after its own scripts. A
browser runs no script of a part that a poll read put in the page. So the core sends the event
`yesmerge:parts-read` on `document` after each insertion of server HTML into a part that holds a
page slot. Examples are each read of page parts by `poll.js` and by `board.js`, and each detail
pane that `board.js` shows, at a row's click and at a poll of an open pane. `board.js` sends the
event after the pane is visible, because a hidden pane has no width. An add-on's script draws its
cells and panels at the page's load, at each such event and after a resize of the window. One poll
can send the event twice, so a listener must give the same result when it runs twice.
`docs/addons.md` says so.

When a renderer raises, the core logs the error at ERROR with its traceback and with the page
slot's and the add-on's names. It shows the line `the add-on <name> failed to show this part` in
place of the page slot, and the page still renders. A failing renderer logs once per render of
its page, at most once per poll of an open tab. The health step counts the repeats under one
signature.

#### 3.6 The runner pass

In `_pass_enabled_project`, after the reviewer step, the pass runs each add-on's steps in name
order. Each step runs through `_run_a_last_step`, so a failure is printed and logged. The failure
never fails the pass or the next step. A failing step logs one line per pass and project, so every
5 minutes while it fails, and the health step files one `log-error` issue for its signature. A dry
run passes `dry_run`, and each step prints what it would do. The runner's lock keeps one pass at a
time, so two steps never write the same cursor at once.

#### 3.7 The guard list

The History tab drops the list of guard confirmations, and the dashboard gets no tab in its place.
The core command `yesmerge confirmations` prints each confirmation of the last 7 days, newest
first, from `confirmations_between`. `--days` sets the window, and `--project` picks one project.
The inbox line "N guard confirmations in the last 24 hours" names the command, so the count still
reaches the human, and the command gives the detail.

#### 3.8 insights

The core keeps a week view of the Usage tab. It holds the samples, the chart with its launch limit,
its lanes and its merges, the offered weeks and the problems of these reads. The merges come from
the merge times of the work items, without the GitHub reads of `usage_rules`.

`insights` builds the rest of today's `history_view` in its own kept view. Task 6 removes every
core route under `/api/history/`, because the check of section 3.3 would otherwise fail
`insights`. It fills
`usage.below_chart`, `tasks.rows` and `tasks.detail`. It adds the History tab at `/history`, its
detail route and its poll route. On the Reviews tab, the core keeps the tile facts and the chips.
`insights` builds the grid facts and the inventors, and fills `reviews.below_tiles`.

These modules move whole: `dashboard/usage_strips.py`, `dashboard/inventors.py`,
`domain/review_panels.py`, `domain/reviewer_grid.py` and `domain/work_time.py`. The scripts
`agent_strips.js`, `usage_strips.js` and `history.js` move too, as do the History templates and the
strip code of `board.js`. `dashboard/review_panel.py` stays in the core, because the Tasks detail
pane uses it.

#### 3.9 weekly-report

The core's health step keeps `_open_the_direction_checks`. It runs once per report week, on the
cursor row `repeated problems` of `health_cursors`, at the place where the filing runs today. A
failed opening leaves the cursor, so the next pass opens again.

The step of `weekly-report` runs after the health step. It returns at once for a project without
a `[health]` section. It files the issue through `file_weekly_issue` on the row `weekly report`,
and only once the core's row `repeated problems` holds a week at or after the report week, as
`_cursor_week` compares. So the report never misses the checks of an opening that failed. A dry
run skips this condition, writes no cursor, and prints what it would file.

At the merge of task 4, the row `weekly report` can already hold the current week while the row
`repeated problems` is empty. So the first pass after the merge copies the week of the row
`weekly report` into the empty row `repeated problems`, and the core opens no week's checks twice.

The step builds the text of `$direction_checks` as today's opening prints it. For each firing of
`repeated_problems_firings(run, week)`, the text names the file, the signal's line and the lowest
open direction issue of the file, which `_open_check_of` reads. That issue can come from an
earlier week or from another signal, as today. A failed GitHub read raises, so the step files no
issue, and the next pass tries again.

These parts move to `weekly-report`:

- `cli/health_numbers.py`, `domain/skill_loads.py`, and `read_process_facts` and `process_tables`
  of `cli/health_process.py`;
- the report functions of `domain/health.py`, such as `report_file`;
- the prompt, filled from the add-on's own folder;
- the route `/health-reports/<owner>/<repo>/<file>` and `health_report.html`.

The prompt names `yesmerge weekly-report numbers`. An issue that is open at the deploy of task 4
can still name `yesmerge health numbers`, and its worker would fail. So the section "After the
merge" of task 4's PR holds one command that rewrites the old command to the new one in each open
issue of the label `health-report`. The command runs after the deploy, so it also covers an issue
that the old runner filed during the deploy. A worker that started before the rewrite keeps the old
brief. So the worker of task 4 also runs `yesmerge deliver` only while no open issue of the label
names `yesmerge health numbers`. The report notice keeps its
key `health-report:<first day>`, and the class `REPORT` stays in the core, because the vendor check
uses it.

#### 3.10 Tests and checks

- `tests/test_imports.py` fails when a module of `src/yesmerge` imports a module whose top name
  starts with `yesmerge_`.
- Each add-on's tests fail when it imports another add-on.
- Each task that moves a module splits each core test file that imports the module. A check of the
  moved code goes into the add-on's tests. A check of core behavior stays in the core, with data of
  its own in place of the import. For example, `tests/test_reviews.py` and
  `tests/test_transcripts.py` import `RESULT_MARKS` of `skill_loads` only as data, so both checks
  stay in the core in task 4.
- The test plugin `clean_environment` replaces the result of the search with no add-on. A test
  that needs an add-on installs the sample add-on: a fixture writes a `.dist-info` folder with
  `entry_points.txt` into a temporary folder on `sys.path`. So the search runs through the real
  `importlib.metadata`.
- The sample add-on lives in `tests/sample_addon/`. It has one tab, one route, one script, all four
  page slots, one command and one pass step, and its tests cover each one. A second sample fails
  to load, to cover S5.
- In the public repository, `[setup]` runs `uv sync`, and `[checks] tests` runs the core's tests. In
  the private repository, `[setup]` runs `uv sync --all-packages` and checks out the core's release
  for its test helpers. Its `[checks] tests` runs each add-on's tests, and appends the coverage.

#### 3.11 The release

The deploy of a merge runs the release script of the commit before the merge. So task 2 changes
the release script, before task 4 adds the first add-on.

`_install` of `scripts/release.py` adds `--with git+<repository>@<tag>#subdirectory=addons/<name>`
for each folder under `addons/` that holds a `pyproject.toml` at the tag. `PACKAGE` adds
`addons/`. The public repository has no `addons/`, so its release installs the core alone.

When an add-on fails to build, `uv tool install` fails before it changes the installed tool. A test
on 2026-12-14 showed this with uv 0.9.30 and a `--with` package whose build raised. `_required`
then stops the deploy with the error, as a failed build of the core does today, and the release
before stays installed and runs.

### 4. Size forecast

| Task | Net source lines | Added modules |
|---|---|---|
| T1: the module, the search, the commands and the doctor | +180 | `src/yesmerge/addons.py`, `src/yesmerge/cli/addons.py` |
| T2: the dashboard, the pass steps and the release | +245 | none |
| T3: the guard list | +40 | none |
| T4: the workspace and `weekly-report` | +120 | the package `yesmerge_weekly_report` |
| T5: the Reviews drill-down in `insights` | +50 | the package `yesmerge_insights` |
| T6: the History tab, the strips and the Usage tables in `insights` | +185 | none |

The forecasts count a moved line twice, once removed and once added, so a move nets about zero. No
task adds a table or a service.

### 5. Terms

- add-on: a Python package that names one entry point in the group `yesmerge.addons`.
- page slot: a named place in a core page, where an add-on's renderer puts HTML.
- core: the distribution `yesmerge`, without any add-on.
