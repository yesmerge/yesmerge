# Keep the versions of the plugin and the program in step on each user's machine: design

## Head

### Problem

The plugin `yesmerge` and the program `yesmerge` reach a user's machine by two updaters, and no code
compares the versions.

- The plugin names 57 commands of the program. A newer plugin can name a command that the program
  lacks, as `yesmerge project worktrees-entry` did in #270. A newer plugin can also make the guard
  refuse every call, or keep a turn going, when it passes a flag that the old program lacks.
- PyPI got three releases in four days. The user upgrades the program by hand.
- On native Windows, an install fails while any process of YesMerge runs, and leaves a broken
  program.
- Anthropic's directory updates its plugin by itself, ahead of the program.

### Proposal

The program moves first, only after your yes, and the plugin follows the program.

- Once a day, the first session that you open tells you about a newer release, with the link of
  its release notes, and asks whether to upgrade. "later" silences the question for 30 days.
- On your "upgrade", the agent says what happens next. On macOS and Linux the upgrade runs at once.
  On Windows it runs at your next sign-in, before anything else of YesMerge starts.
- After the upgrade, the next session tells you the outcome once, with the release notes of each
  new version.
- `yesmerge project add` installs the plugin of the program's release tag, so the plugin never
  moves by itself.
- When the plugin and the program differ, YesMerge moves the plugin to the program's version, without
  a question.
- A directory plugin ahead of its program asks for the upgrade in each session until you answer.
- Your machine keeps the program and the plugin of `main`.

### Architecture

```mermaid
flowchart LR
  H[session-start hook] -->|once a day| C[check of the newest GitHub release]
  C --> S[upgrade state file]
  S -->|newer release| A[agent asks you]
  A -->|upgrade| U[yesmerge upgrade]
  U -->|macOS, Linux: at once| I[install the program, then pin the plugin]
  U -->|Windows: one-time sign-in task| I
  I --> S
  H -->|plugin and program differ| P[pin the plugin to the program's tag]
```

### New parts

- The command `yesmerge upgrade` installs the release that you approved, because you asked to "ask
  him if he wants to upgrade". `reinstall` of `scripts/release.py` installs only your machine's git
  build.
- A one-time sign-in task of the Task Scheduler runs the Windows upgrade, because "on the next
  windows sign-in, YesMerge will be updated". The jobs of `yesmerge service` run the program, which
  the install replaces.
- The file `plugin/program-version` holds the version that the plugin needs. The manifest's
  `version` cannot hold it on `main`, because Claude Code would then stop following each commit of
  `main` on your machine.

### Size

Five tasks, about 470 net source lines, no new table and no new service.

### Examples

What the agent says in the first session of a day after a release:

```text
YesMerge 0.1227.1 is available (you have 0.1220.1). What's new:
https://github.com/yesmerge/yesmerge/releases/tag/v0.1227.1
Shall I upgrade? Say "upgrade" or "later" (later: no question for 30 days).
```

What the agent says on Windows after your "upgrade":

```text
YesMerge installs 0.1227.1 at your next Windows sign-in, before its jobs start. Until then nothing
changes. To install now, say "upgrade now": open sessions then see refused calls for about a minute.
```

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `plugin/program-version` holds one line, the version `X.Y.Z` of the program that the plugin needs. |
| S2 | The release PR of each weekly and each urgent release writes the version of the release into `plugin/program-version`. |
| S3 | The job `build` of `release.yml` fails before the upload when `plugin/program-version` of the tag's commit differs from the tag's version. |
| S4 | The run of the plugin's SessionStart hook runs the steps of section 3.3 in a step of its own, before the export of the GitHub App and before it steps aside for the user settings entry. |
| S5 | The steps of S4 do nothing when the program does not come from the package index by uv, such as on the maintainer's machine. |
| S6 | `yesmerge project add` adds the marketplace `yesmerge` at `<home_repository>#v<the program's version>`, the release tag of the running program. |
| S7 | When the plugin of the marketplace `yesmerge` names a version other than the program's, or names none, the hook starts `yesmerge upgrade --pin` as a detached process. `--pin` moves the marketplace to the program's tag and installs that plugin in each registered project that enables it. No yes is needed, because the program does not change. |
| S8 | At most once in 24 hours, the hook starts `yesmerge upgrade --check` as a detached process. `--check` writes the newest non-draft GitHub release of `home_repository` into the upgrade state file. |
| S9 | In an interactive session, the hook offers a release newer than the program, in the first session of each day. It offers nothing while a snooze runs, or while a yes waits on Windows. The offer gives the agent the text of section 3.4. |
| S10 | A plugin of another marketplace, such as Anthropic's directory, whose version is newer than the program's, gets the offer of its own version in each interactive session, without the daily limit and the snooze. |
| S11 | `yesmerge upgrade --later` writes a snooze of 30 days. |
| S12 | `yesmerge upgrade <version>` records the yes. On macOS and Linux it installs the version at once, as section 3.5 says, and prints the outcome with the release notes link of each new version. On native Windows it registers the one-time sign-in task of section 3.6 and prints when the install runs. `--now` on Windows runs the task at once. |
| S13 | Before the agent runs `yesmerge upgrade <version>`, it tells the human what happens next, with the text of section 3.4 for the platform. |
| S14 | While the upgrade marker stands, the hook launcher refuses each guard call with the line "YesMerge is updating; retry in a minute", and each other hook exits 0. |
| S15 | The next interactive session after an upgrade shows its outcome once: the old and the new version and the release notes link of each new version, or the failure and its fix. |
| S16 | Only one install of the program runs on a machine at a time: an upgrade, a deploy of `scripts/release.py` or an install of `yesmerge service`. |
| S17 | When the program is missing, the hook launcher's line names `uv tool install --python 3.14 yesmerge==<the plugin's version>`. |
| S18 | The phase of `scripts/platform_check.py` of section 3.9 shows S7, S12 and S14 on Linux, macOS and native Windows. The tests of the tasks show the other requirements. |

### 2. Parts

| Part | What the design does with the part | Why |
|---|---|---|
| `plugin/program-version` | adds | S1. The manifest's `version` would pin the maintainer's plugin of `main` to one release, as the docstring of `scripts/directory_plugin.py` says. |
| `plugin/.claude-plugin/plugin.json` | keeps | the branch `plugin-directory` keeps its `version` from `scripts/directory_plugin.py`, which Anthropic's directory reads |
| `scripts/directory_plugin.py` and the job `plugin-directory` | keeps | they copy `plugin/`, so the directory's copy gets `program-version` too |
| the step "Install the wheel and check its version against the tag" of the job `build` of `.github/workflows/release.yml` | changes: adds one `test` of the file | S3 |
| `docs/releasing.md` of #310 | changes: the release PR writes the version | S2 |
| `src/yesmerge/hooks/session_start.py` | changes: adds the steps of section 3.3 | S4. The hook already runs once per session start, in the plugin's run. |
| `start_detached` of `src/yesmerge/origins/command.py` | reuses | S7, S8. It starts a process that outlives its parent on POSIX and on Windows. |
| the command `yesmerge upgrade`, in `src/yesmerge/cli/upgrade.py` | adds | S7, S8, S11, S12. `reinstall` of `scripts/release.py` installs from git, on the maintainer's machine only. |
| the upgrade state file, `upgrade.json` beside the database | adds | S8 to S12, S15. The hook needs the newest release without a network call, and the snooze and the yes outlive a session. |
| the receipt reading of `scripts/release.py`, `_addons`, `_ReceiptRequirement` and `_version_key` | moves into `src/yesmerge/origins/uv_tool.py` | S5 reads the source of the core, S12 the add-ons, and S7 to S10 compare versions |
| `install_marked` of `scripts/release.py` | moves into `src/yesmerge/entry.py`, beside `install_marker` | S12. It removes the marker on every exit. The guard logs its failures during an install at WARNING, and a review round waits for the install. |
| `MOVE_LOCK` and `move_locked` of `src/yesmerge/cli/service.py` | reuses | S16, and the writes of the state file |
| the update part of `_plugin_step`, and `_checkouts_that_enable_the_plugin`, of `scripts/release.py` | moves into `src/yesmerge/cli/plugin_check.py` | S7 installs the plugin in the same projects |
| `install_plugin` of `src/yesmerge/origins/claude.py` and `install` of `src/yesmerge/cli/plugin_check.py` | changes: the tag in place of `#release` | S6 |
| `src/yesmerge/origins/task_scheduler.py` | reuses its task writing | S12. It already writes tasks with a logon trigger. |
| the upgrade script, `src/yesmerge/scripts/upgrade.ps1` | adds | section 3.6. A Python process of the tool would lock the files that the install replaces. |
| `plugin/hooks/yesmerge-hook` | changes: the marker check and the missing-program line | S14, S17 |
| `append_log_line` of `src/yesmerge/store/logs.py`, with `HOOK_LOG` | reuses | the outcome lines of `upgrade` |
| `logged_failure` of `src/yesmerge/hooks/session_end.py` | reuses | the failure path of S4 |
| `scripts/platform_check.py` and the job `platform-check` of `tests.yml` | changes: adds the phase `upgrade` | S18 |
| S12 and section 3.6 of `docs/specs/2026-12-23-weekly-release-design.md` | changes: the tag in place of `#release` | S6. The challenger of #349 found the sentence on auto-update false. |

### 3. Design

#### 3.1 The version that the plugin needs

`plugin/program-version` holds one line, such as `0.1220.1`, and a line end. Task T1 writes the
newest release into it.

- **A release (S2)**: Step 4 of `docs/releasing.md` writes the version of the release PR into the
  file, beside the section of `CHANGELOG.md`. A worker whose version was taken moves the file to the
  next free version too. The section *An urgent release* says the same for an urgent release.
- **The check (S3)**: The step "Install the wheel and check its version against the tag" of the job
  `build` gains one `test` that compares the file with `$version`. A deploy tag of
  `scripts/release.py` has no section, so the job never runs for it.
- **The copies**: The tag of a release holds the file. The job `plugin-directory` copies `plugin/`
  with the file. PyPI holds each version that a tag names, because the job `publish` runs first.

- **Failure path**: A failed check fails the run before `publish`, and nothing is published.
- **Two runs at once**: Two release PRs both change the file. The second meets a merge conflict, and
  the rule of a taken version of the release spec settles it.

#### 3.2 The plugin of the release tag

`install` of `src/yesmerge/cli/plugin_check.py` passes `<home_repository>#v<the program's version>`
to `install_plugin`. A tag never moves, so neither auto-update nor **Update marketplace** of
`/plugin` fetches a newer plugin. Claude Code accepts a tag after `#`, as the page *Discover
plugins* of its docs says. The maintainer's marketplace of `main` stays, because `install_plugin`
adds no marketplace when one exists, and S5 skips the rest.

Claude Code has no command that changes the source of a marketplace. So `upgrade --pin` runs
`claude plugin marketplace remove yesmerge` and `claude plugin marketplace add
<home_repository>#v<version>`. The removal uninstalls the plugin from every scope. So `--pin` then
runs `claude plugin install yesmerge@yesmerge --scope project` in the primary checkout of each
registered project whose committed settings enable the plugin.

T2 first checks on a scratch home folder that these steps keep `enabledPlugins` of each project's
`.claude/settings.json` unchanged. When they change the file, T2 stops with a decision brief.

- **Failure path**: A failed `marketplace add` leaves no marketplace. `--pin` logs the error at
  ERROR, and the next session start runs `--pin` again. Until then, the launcher's line of S17 shows
  in a project whose plugin is gone.
- **Two runs at once**: `--pin` holds `MOVE_LOCK` with a timeout of 0. A second `--pin` exits at
  once, and the next session start finds equal versions.

#### 3.3 The steps at a session start

`session_start` calls `upgrade_steps` in a `logged_failure` block of its own, before the existing
block. A run without `CLAUDE_PLUGIN_ROOT`, such as the run of the user settings entry, runs none.
`upgrade_steps` returns at once in each case of S5: the receipt of the tool names a source for the
core, such as `git` or `path`, or the machine has no receipt.

Then it takes these steps in order, and stops at the first that prints:

1. **Outcome (S15)**: When the state file holds an outcome not yet shown, print it, and mark it
   shown.
2. **Pin (S7)**: When the plugin root lies under the cache of the marketplace `yesmerge`, and its
   `program-version` differs from the program's version or is missing, start `upgrade --pin` and
   print the line of section 3.4.
3. **Directory (S10)**: When the plugin root lies under another marketplace and its version is newer
   than the program's, print the offer of that version.
4. **Check (S8)**: When the state file's check is older than 24 hours, start `upgrade --check`. The
   offer of step 5 uses the answer of an earlier check.
5. **Offer (S9)**: In an interactive session, when the newest release is newer than the program,
   no snooze runs, no yes waits, and no session offered today, print the offer and record the day.

A session is interactive when `CLAUDE_CODE_ENTRYPOINT` does not start with `sdk-`, as
`message_display` already tests. A file whose line is no `X.Y.Z` raises, and the failure goes to the
hook log.

- **Failure path**: An unreadable state file counts as empty, logs a WARNING, and the next write
  replaces it. A start that fails goes to the hook log. The session goes on.
- **Two runs at once**: Two sessions that start in the same minute can both offer. The record of the
  day is a write under `MOVE_LOCK` with a short timeout, so at most a few sessions offer on one day.

#### 3.4 What the human and the agent see

Each hook process prints at most one JSON object. The line for the human goes into `systemMessage`.
The text for the agent goes into `hookSpecificOutput.additionalContext`, which Claude Code adds to
the model's context before the first prompt. When one process prints a line and
`UNEXPORTED_APP_LINE`, both go into its one object. The design rests on the agent's text, because
the docs do not say whether the Claude app shows `systemMessage`.

| Case | The agent's text |
|---|---|
| offer | tell the human the new version, the installed version and the release notes link of each version in between; ask "upgrade" or "later"; on "later" run `yesmerge upgrade --later`; on "upgrade" give the platform's explanation below, then run `yesmerge upgrade <version>` |
| explanation, macOS and Linux | YesMerge installs the version now, in about a minute; a command can fail while it installs; the new plugin loads at the next session or after `/reload-plugins` |
| explanation, Windows | YesMerge installs the version at the next Windows sign-in, before its jobs start; until then nothing changes; "upgrade now" runs `yesmerge upgrade <version> --now`, and open sessions then see refused calls for about a minute |
| pin | the plugin named X and the program is Y; YesMerge moves the plugin to Y in the background; the next session or `/reload-plugins` loads it |
| outcome | the upgrade from Y to X passed, with each release notes link; or it failed, with the error and the steps of *Install a release* of the manual |

The release notes link of a version is `https://github.com/<home_repository>/releases/tag/v<version>`.
The release workflow writes the section of `CHANGELOG.md` into each release.

- **Line frequency**: An offer, at most once a day while a release waits. An offer of S10, once per
  session until the yes. A pin line, once per session start until the pin passes. An outcome, once
  per upgrade.

#### 3.5 `yesmerge upgrade` on macOS and Linux

`upgrade <version>` runs in the foreground of the agent's Bash call:

1. Take `MOVE_LOCK` with a timeout of 0. When another install holds it, print so and exit 1.
2. Import each module that the later steps need, because uv rewrites the files of the running tool.
3. Inside `install_marked`, run `uv tool install --python 3.14 --force yesmerge==<version> --with
   <each add-on of the receipt>`. Keep an add-on from git, as the receipt reader of
   `scripts/release.py` does. An add-on in another form stops before uv runs.
4. Check that `<the tool's command> version` prints the version, and run `<the tool's command>
   standards install`.
5. Run the steps of `--pin` for the version.
6. Write the outcome into the state file, marked shown, and print it. Append one line to `HOOK_LOG`.

A guard call that starts while uv replaces the tool finds no program. In a project that chose
YesMerge it then refuses that one call, as the launcher does today.

- **Failure path**: uv answers with an error when PyPI does not serve the version, when the network
  is down, or when uv is missing. Then nothing changed, and `upgrade` prints the error at WARNING. A
  failed step 4 logs at ERROR, because the program may be broken, and the outcome names the steps of
  *Install a release*. Each `claude` and `uv` call has the time limit of 300 s that `install_plugin`
  uses.
- **Two runs at once (S16)**: The lock lets one upgrade, one deploy or one `yesmerge service`
  install run.

#### 3.6 `yesmerge upgrade` on Windows

`upgrade <version>` writes the yes into the state file, and registers the task `YesMerge upgrade`
through `task_scheduler.py`. The task has one logon trigger, runs `upgrade.ps1` with the version,
and is deleted by the script. The script lives in the package, and `upgrade` copies it beside the
state file, outside the tool folder, so that the install does not replace the running script.
`--now` registers the same task and starts it at once.

The script takes these steps:

1. Write the upgrade marker beside the database.
2. End and disable the tasks `runner`, `backup` and `dashboard`.
3. Wait until no process runs from the tool's `Scripts` folder for 5 seconds in a row, for at most
   10 minutes.
4. Run the install of section 3.5 step 3, check the version, and run `standards install`.
5. Run `yesmerge upgrade --pin`.
6. Enable and start the three tasks, remove the marker, write the outcome into the state file, and
   delete the task.

The Task Scheduler gives no order between logon tasks, so the Claude app or a job can start during
step 1 or 2. A hook then meets the marker of S14, and step 3 waits for a process that started
before the marker.

- **Failure path**: When step 3 passes its 10 minutes, the script skips the install, keeps the task
  for the next sign-in, and writes the outcome. When step 4 fails, the script installs the version
  from before. When that fails too, the outcome names the steps of *Install a release*. Step 6 runs
  on every exit, and a marker older than `INSTALL_MARKER_SECONDS` counts no more.
- **Two runs at once**: The script holds `MOVE_LOCK` from step 1 to step 6.

#### 3.7 The upgrade marker in the launcher

The launcher tests whether the file `upgrading` beside the database exists and is younger than 600
seconds, before it looks for the program. A guard call then prints the line of S14 on standard
error and exits 2. Every other hook exits 0. An agent's `yesmerge` Bash command passes the guard
first, so the guard refuses it too.

#### 3.8 What each case does

| Case | What happens |
|---|---|
| a guide user, after a release | the next first session of a day offers it |
| a guide user ran `uv tool upgrade` | the program moved, so step 2 of section 3.3 pins the plugin to it |
| a guide user moved the plugin to `#release` by hand | step 2 pins it back |
| a directory user, after a release | the directory updates the plugin; step 3 offers its version in each session |
| the first release with this change | the program lacks the steps, so the user installs the release by hand, as its section of `CHANGELOG.md` says. The next session pins the marketplace at `#release` to the tag. |
| two projects hold two versions of the plugin | the pin installs the program's version in each |
| no network at the check | the check logs a WARNING; the next session start tries again |
| the maintainer's machine | S5 skips it |

#### 3.9 The test on three platforms

The phase `upgrade` of `scripts/platform_check.py` tests the code of the checkout:

1. Build two wheels of the checkout, with the versions `0.0.1` and `0.0.2` set by
   `SETUPTOOLS_SCM_PRETEND_VERSION`, into a new folder. Set `UV_FIND_LINKS` to that folder for each
   later step.
2. Install `yesmerge==0.0.1`, and check that its receipt names no source for the core.
3. Write a plugin folder whose `program-version` holds `0.0.2`, run the hook with
   `CLAUDE_PLUGIN_ROOT` set to it, and check the pin line of S7.
4. Run `yesmerge upgrade 0.0.2`. On Linux and macOS, check that `yesmerge version` prints `0.0.2`.
   On native Windows, add `--now`, wait for the outcome in the state file for at most 600 seconds,
   and check the version. While the script runs, check that a guard call meets the line of S14.

The job `platform-check` of `tests.yml` runs the phase on the three platforms.

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 0 | `plugin/program-version` |
| T2 | 110 | `src/yesmerge/cli/upgrade.py`, `src/yesmerge/origins/uv_tool.py` |
| T3 | 140 | none |
| T4 | 140 | `src/yesmerge/scripts/upgrade.ps1` |
| T5 | 80 | none |

Each count holds the docstrings, the comments and the blank lines of the task. T2 and T3 count the code
that moves out of `scripts/release.py` as removed there and added in the package. T4 counts the
Python lines only. The sum is 470 net source lines. The design adds no table and no service.

### 5. Terms

- release spec: `docs/specs/2026-12-23-weekly-release-design.md`.
- upgrade state file: `upgrade.json` beside the database. It holds the newest release and the time
  of its check, the day of the last offer, the end of a snooze, a yes that waits, and the outcome of
  the last upgrade with whether a session showed it.
- upgrade marker: the file `upgrading` beside the database, which the Windows upgrade writes.
- `--pin`: `yesmerge upgrade --pin`, which moves the marketplace `yesmerge` to the program's tag.
