# Split the analysis views into the add-ons insights and weekly-report: plan

## Design spec

`docs/specs/2026-12-14-addons-insights-weekly-report-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1: the module, the search, the commands and the doctor | section 3.2, *The module `yesmerge.addons`*, with the field `commands` only; section 3.3, *The search and the load failures*, for a command line and the doctor; section 3.4, *Commands*; the first bullet and the plugin bullet of section 3.10, *Tests and checks* | `Addon` with `commands`; `installed_addons()`; `usable_addons()` with the check of the command names; the add-on lines of the doctor; the sample add-on with one command; the import check | nothing |
| T2: the dashboard, the pass steps and the release | section 3.2, the other fields of `Addon`, with `PageSlotName`, `PageSlotContext`, `AddonPage` and `PassContext`; section 3.3 for the dashboard and the runner pass, with the check of the paths and `CORE_ROUTE_PATHS`; section 3.5, *The dashboard*; section 3.6, *The runner pass*; section 3.11, *The release*; the sample add-on of section 3.10; requirement S17, `docs/addons.md` | every extension point of the dashboard and the pass; the event `yesmerge:parts-read`; the release that installs each folder of `addons/`; the sample add-on that uses every extension point | `Addon`, `installed_addons()`, `usable_addons()` and the sample add-on of T1 |
| T3: the guard list | section 3.7, *The guard list* | the command `yesmerge confirmations`; a History tab without the guard list | nothing |
| T4: the workspace and `weekly-report` | section 3.1, *The workspace and the packages*; section 3.9, *weekly-report*; the second, the third and the last bullet of section 3.10; the parts rows of `[guard] protected_paths` and `[tiers] small_change_paths` | the uv workspace; the add-on `weekly-report` and its import test; `yesmerge weekly-report numbers`; the cursor row `repeated problems` | the commands of T1; the routes, the pass steps and the release of T2 |
| T5: the Reviews drill-down in `insights` | section 3.8, *insights*, the paragraph of the Reviews tab and its moved modules; the second and the third bullet of section 3.10 for `insights` | the add-on `insights` and its import test; the page slot `reviews.below_tiles` filled | the page slots and the scripts of T2; the workspace of T4 |
| T6: the History tab, the strips and the Usage tables in `insights` | section 3.8, *insights*, the rest; the third bullet of section 3.10; requirement S11 with the answer to question 1 | the core's week view of the Usage tab; the History tab, the strips and the Usage tables in `insights`; `usage.js` and `board.js` without their direct calls of the strip code, with a test that fails when a file under `src/yesmerge/dashboard/static/` names `drawUsageStrips`, `drawRowStrips`, `drawDetailStrip` or `agentStrips` | the tabs, the page slots and the event of T2; the History tab without the guard list of T3; the workspace of T4; the package `yesmerge_insights` of T5 |

## Tasks

```yaml
name: addons-insights-weekly-report
tasks:
  - id: T1
    title: Add the module yesmerge.addons, the search for add-ons, their commands and their lines in the doctor
    start_after: []
    forecast: 180
  - id: T2
    title: Let an add-on add dashboard tabs, routes and page slots and the last steps of a runner pass, and install each add-on in the release
    start_after: [T1]
    forecast: 245
  - id: T3
    title: Move the guard confirmations from the History tab to the command yesmerge confirmations
    start_after: []
    forecast: 40
  - id: T4
    title: Make the repository a uv workspace, and move the weekly report into the add-on weekly-report
    start_after: [T1, T2]
    forecast: 120
  - id: T5
    title: Move the drill-down of the Reviews tab into the add-on insights
    start_after: [T2, T4]
    forecast: 50
  - id: T6
    title: Move the History tab, the strips and the Usage tables into the add-on insights
    start_after: [T2, T3, T4, T5]
    forecast: 185
```

## Task 1

1. Add `src/yesmerge/addons.py` with:
   - the frozen model `Addon`, with the field `commands`, one entry per command with its name, its
     help and the function that fills its parser;
   - the model of a load failure, with the add-on's name and the error text;
   - `installed_addons()`, which loads the entry points of the group `yesmerge.addons` as
     section 3.3 says, and keeps the result for the life of the process. Take each add-on's name
     from its entry point.
2. Fail the load of an add-on whose call raises or whose object is no `Addon`.
3. Add `src/yesmerge/cli/addons.py` with `usable_addons()`. It calls `installed_addons()`, and checks
   the add-ons in name order. It fails each add-on with a command name of `command_parser()` or of
   an add-on that passed before it, before any of its commands is added. Only an add-on that passed
   reserves its names. It returns the add-ons that passed and every failure.
4. In `main` of `src/yesmerge/cli/__init__.py`, parse at once when the first argument names a
   command of `command_parser()`. Otherwise call `usable_addons()`, and add each command of each
   add-on that passed. Print each failure on standard error, in the form of section 3.3.
5. In `doctor` of `src/yesmerge/cli/doctor.py`, call `usable_addons()`. Print one line per add-on,
   after the line of the guard's hook entry: `add-on <name> <version>`, or
   `add-on <name> failed to load: <error>`. Read the version from the entry point's distribution.
   Leave the exit status as it is.
6. In `tests/test_imports.py`, fail when a module of `src/yesmerge` imports a module whose top name
   starts with `yesmerge_`. Fail also when a module under `src/yesmerge/hooks/` imports
   `yesmerge.addons`.
7. In the test plugin `clean_environment`, replace the result of `installed_addons()` with no
   add-on.
8. Add the sample add-on under `tests/sample_addon/`, with one command that prints one line. Add a
   fixture that writes a `.dist-info` folder with `entry_points.txt` into a temporary folder on
   `sys.path`, and clears the kept result of `installed_addons()`. Add a second sample whose call
   raises, a third whose second command is named `version`, and a fourth, later in name order, whose
   command has the name of the third's first command.
9. Add a system test that starts at `main` with the sample's command, and checks the printed line.
   Add a test that a core command, such as `yesmerge version`, never calls the search. Add a test of
   each load failure of steps 2 and 3: the core command still runs, the third sample adds neither
   of its commands, the fourth sample passes, and the doctor prints each failure.
10. In `docs/architecture.md`, name `src/yesmerge/addons.py` and `src/yesmerge/cli/addons.py` in
    *Where the code stands*.
