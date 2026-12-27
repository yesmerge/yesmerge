# Keep the versions of the plugin and the program in step on each user's machine: design

## Head

### Problem

The plugin `yesmerge` and the program `yesmerge` reach a user's machine by two updaters, and no code
compares the versions.

- The plugin names 57 commands of the program. A newer plugin can name a command that the program
  lacks, as `yesmerge project worktrees-entry` did in #270. It can also make the guard refuse every
  call, when it passes a flag that the old program lacks.
- PyPI got three releases in four days. The user upgrades the program by hand.
- On native Windows, an install fails while any process of YesMerge runs, and leaves a broken
  program.
- Anthropic's directory updates its plugin by itself, ahead of the program.

### Proposal

The program moves first, only after your yes, and the plugin follows the program.

- Once a day, the first session after the daily check tells you about a newer release, with the link of
  its release notes, and asks whether to upgrade. "later" silences the question for 7 days, and
  "later 30" for the number of days that you name.
- On your "upgrade", the agent says what happens next. On macOS and Linux the upgrade runs at once,
  and the agent reports the outcome. On Windows it runs at your next sign-in: it stops the jobs of
  YesMerge, installs, and starts them again. Until you sign in again, the first session of each day
  reminds you that the upgrade waits. The next session then reports the outcome.
- `yesmerge project add` installs the plugin of the program's release tag, so the plugin never
  moves by itself.
- When the plugin and the program differ, YesMerge moves the plugin to the program's version, without
  a question.
- A directory plugin ahead of its program asks for the upgrade in each session until you say
  "upgrade", because its commands can fail until then.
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
  him if he wants to upgrade". It shares the install steps of the deploy, which installs from git.
- A one-time sign-in task runs the Windows upgrade, because "on the next windows sign-in, YesMerge
  will be updated". It runs the new version from uv's cache, so no running file of the tool blocks
  the install, as the jobs of `yesmerge service` would.
- The upgrade state file keeps the newest release, your snooze and your yes. The database cannot
  serve a session start without a project row.
- The limits are one check, one offer and one Windows reminder a day, a snooze of 7 days or of the
  days that you name, and a wait of 300 seconds for the tool's processes to end, within the install
  marker's life of 600 seconds.
- The file `plugin/program-version` holds the version that the plugin needs. The manifest's
  `version` would stop your machine's plugin from following `main`.

### Size

Five tasks, about 490 net source lines, no new table and no new service.

### Examples

What the agent says in the first session of a day after a release:

```text
YesMerge 0.1227.1 is available (you have 0.1220.1). What's new:
https://github.com/yesmerge/yesmerge/blob/v0.1227.1/CHANGELOG.md
Shall I upgrade? Say "upgrade", "later" (no question for 7 days), or "later <days>", such as
"later 30".
```

What the agent says on Windows after your "upgrade":

```text
YesMerge installs 0.1227.1 at your next Windows sign-in. It first stops its own jobs, and a session
that you open in that minute sees waiting or failed calls until the install ends. Until the sign-in nothing
changes. To install now, say "upgrade now": the calls of open sessions then wait for about a minute.
```

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `plugin/program-version` holds one line, the version `X.Y.Z` of the program that the plugin needs. |
| S2 | The release PR of each weekly and each urgent release writes the version of the release into `plugin/program-version`. |
| S3 | The job `build` of `release.yml` fails before the upload when `plugin/program-version` of the tag's commit differs from the tag's version. |
| S4 | Each run of the SessionStart hook, of the plugin and of the user settings entry, runs the steps of section 3.3 in a step of its own, before the export of the GitHub App and before the plugin's run steps aside for the user settings entry. |
| S5 | The steps of S4 do nothing when the program does not come from the package index by uv, such as on the maintainer's machine. |
| S6 | `yesmerge project add` adds the marketplace `yesmerge` at `<home_repository>#v<the program's version>`, the release tag of the running program. |
| S7 | When Claude Code knows the marketplace `yesmerge`, and its source is not the program's tag or its plugin names another version, the hook starts `yesmerge upgrade --pin` as a detached process. The pin moves the marketplace to the program's tag. It then installs that plugin again for each install of `yesmerge@yesmerge` that `plugin_rows` lists, at the install's scope, such as a user install made by hand. No yes is needed, because the program does not change. |
| S8 | On the first session start of a day, the hook starts `yesmerge upgrade --check` as a detached process. The check writes the newest non-draft GitHub release of `home_repository` into the upgrade state file. |
| S9 | The first interactive session of a day that finds in the state file a release newer than the program offers it, with the agent's text of section 3.4. It offers nothing while a snooze runs or while a yes waits. While a Windows yes waits, the first interactive session of each day after the day of the yes reminds the human that the upgrade waits for the next sign-in. |
| S10 | A plugin of another marketplace, such as Anthropic's directory, whose version is newer than the program's, gets the offer of its own version in each interactive session while no yes waits, without the daily limit, the snooze and the answer "later". A plugin of another marketplace that is older than the program gets nothing. |
| S11 | `yesmerge upgrade --later` writes a snooze of 7 days, and `yesmerge upgrade --later <days>` a snooze of that whole number of days, at least 1. |
| S12 | `yesmerge upgrade <version>` records the yes. On macOS and Linux it installs the version at once, as section 3.5 says, and prints the outcome with the link of the release notes. On native Windows it registers the one-time sign-in task of section 3.6 and prints when the install runs. `--now` on Windows starts the task at once. |
| S13 | Before the agent runs `yesmerge upgrade <version>`, it tells the human what happens next, with the text of section 3.4 for the platform. |
| S14 | While the install marker stands, the hook launcher holds each guard call until the marker is gone or older than its life, for at most that life, and then runs the guard. Each other hook exits 0. Issue #453 replaced the refusal "YesMerge is updating; retry in a minute" with this wait. |
| S15 | The first interactive session after the Windows upgrade shows its outcome once: the old and the new version and the link of the release notes, or the failure and its fix. |
| S16 | Only one install of the program runs on a machine at a time: an upgrade, a deploy of `scripts/release.py` or an install of `yesmerge service`. No upgrade installs a version older than the installed one, except the rollback of a failed install. |
| S17 | When the program is missing and no install marker stands, the hook launcher's line names `uv tool install --python 3.14 yesmerge==<the plugin's version>`. |
| S18 | The phase of `scripts/platform_check.py` of section 3.9 shows S7 and S12 on Linux, macOS and native Windows, and S14 on native Windows. The tests of the tasks show the other requirements. |

### 2. Parts

| Part | What the design does with the part | Why |
|---|---|---|
| `plugin/program-version` | adds | S1. The manifest's `version` would pin the maintainer's plugin of `main` to one release, as the docstring of `scripts/directory_plugin.py` says. |
| `plugin/.claude-plugin/plugin.json` | keeps | the branch `plugin-directory` keeps its `version` from `scripts/directory_plugin.py`, which Anthropic's directory reads |
| `scripts/directory_plugin.py` and the job `plugin-directory` | keeps | they copy `plugin/`, so the directory's copy gets `program-version` too |
| the step "Install the wheel and check its version against the tag" of the job `build` of `.github/workflows/release.yml` | changes: adds one `test` of the file | S3 |
| `docs/releasing.md` of #310 | changes: the release PR writes the version | S2 |
| `src/yesmerge/hooks/session_start.py` | changes: adds the steps of section 3.3 | S4. The hook already runs once per session start. |
| `start_detached` of `src/yesmerge/origins/command.py` | reuses | S7, S8. It starts a process that outlives its parent on POSIX and on Windows. |
| the command `yesmerge upgrade`, in `src/yesmerge/cli/upgrade.py` | adds | S7, S8, S11, S12 |
| the upgrade state file, `upgrade.json`, and its claim files, in the folder of the database | adds | S8 to S12, S15. The hook needs the newest release without a network call. The table `notice_clocks` claims a notice once per project, and a session start of a project that YesMerge does not know has no project row. |
| `_install_checked`, `probes`, `_roll_back_unless_migrated`, `install_marked` and the receipt reading of `scripts/release.py` | move into `src/yesmerge/origins/uv_tool.py`, with the install source as a parameter | S12 and S16. The deploy passes `git+<repository>@<tag>`, and `upgrade` passes `yesmerge==<version>`. The moved steps keep the lock, the marker, the add-ons, `standards install`, the probes and the rollback. |
| `job_unloaded` of `scripts/release.py` | becomes `paused` of each scheduler origin, beside `loaded_jobs`, with a method of the same name in `Scheduler` of `src/yesmerge/cli/service.py` | the install pauses each loaded job on every platform. launchd unloads and loads the job, systemd stops and starts the unit, and the Task Scheduler ends, disables and enables the task. |
| `MOVE_LOCK` and `move_locked` of `src/yesmerge/cli/service.py` | reuses | S16 |
| `plugin_rows` of `src/yesmerge/origins/claude.py` | reuses | S7 lists each install of the plugin, with its scope and its folder, from its rows |
| `install_plugin` and `has_marketplace` of `src/yesmerge/origins/claude.py`, and `install` of `src/yesmerge/cli/plugin_check.py` | changes `install_plugin` and `install`: the tag in place of `#release`; reuses `has_marketplace` | S6, S7 |
| `_write_task` and `_register` of `src/yesmerge/origins/task_scheduler.py` | reuses in the new `install_upgrade_task`, with a uv action and one logon trigger | S12 on Windows. `install` writes the action of a service job and a repeated trigger. |
| `INSTALL_MARKER` and `INSTALL_MARKER_SECONDS` of `src/yesmerge/entry.py` | reuses | S14. The marker already means "an install of the tool runs". |
| `plugin/hooks/yesmerge-hook` | changes: the marker check and the missing-program line | S14, S17 |
| `append_log_line` of `src/yesmerge/store/logs.py`, with `HOOK_LOG` | reuses | the outcome lines of `upgrade` |
| `logged_failure` of `src/yesmerge/hooks/session_end.py` | reuses | the failure path of S4 |
| `scripts/platform_check.py` and the job `platform-check` of `tests.yml` | changes: adds the phase `upgrade` | S18 |
| `docs/specs/2026-12-23-weekly-release-design.md` | changes: each place that adds the marketplace at `#release` | S6. The challenger of #349 found the sentence on auto-update false. |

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

The pin, `upgrade --pin`, takes these steps:

1. When the state file holds a pin, resume it at the step that the record names, and skip step 2.
   A pin of another version than the program's, which an upgrade of the program stopped, starts
   again at "remove" with its installs and the installs that step 2 lists.
2. Do nothing when `has_marketplace` finds no marketplace `yesmerge`, such as on the machine of a
   directory user. Otherwise list the installs to restore: each install of `yesmerge@yesmerge` among the rows of
   `plugin_rows`, with its scope and its project folder. `plugin_rows` lists the installs of every
   folder and every scope, also a user install outside the registered projects. Write the pin, its
   version and its installs into the state file, at the step "remove".
3. **remove**: Run `claude plugin marketplace remove yesmerge`, and move the record to "add". When
   `has_marketplace` finds no marketplace `yesmerge`, skip the removal, because a killed pin can
   leave the record at this step after the removal passed.
   Claude Code has no command that changes the source of a marketplace, and the removal uninstalls
   the plugin from every scope.
4. **add**: Run `claude plugin marketplace add <home_repository>#v<version>`, and move the record to
   "install".
5. **install**: Run `claude plugin install yesmerge@yesmerge --scope <the scope>` for each install
   that the record still holds, in its project folder for a project or a local install, and in the
   home folder for a user install. Remove each install that passed. Remove without a run each
   project or local install whose folder no longer exists: Claude Code keeps the row of a removed
   folder, as 7 of the 11 rows on the maintainer's machine showed on 2026-12-24, and its install
   would fail at each session start.
6. Remove the pin from the state file when no install is left.

A pin resumes at the step of its record, so it runs step 3 only until the record moves to "add",
and an install that step 5 restored stays.

`project add` holds `MOVE_LOCK` while it adds the marketplace and installs the plugin, so no install
of `project add` falls between the list of step 2 and the removal of step 3.

The pin's steps take `MOVE_LOCK` only when `--pin` runs alone, with a timeout of 0. A held lock is a
normal outcome: the second pin logs it at INFO and exits 0. The install of section 3.5 runs the
pin's steps while it holds the lock, and so does each write of the state file by a process that
holds the lock.

T2 first checks on a scratch home folder that these steps keep `enabledPlugins` of each project's
`.claude/settings.json` unchanged. When they change the file, T2 stops with a decision brief.

- **Failure path**: A failed step logs the error at ERROR and leaves the pin in the state file. A
  removed plugin runs no hook, so the session-start run of the user settings entry, which
  `standards install` writes, finds the pin, resumes it, and prints the pin line of section 3.4.
- **Two runs at once**: The lock keeps one pin at a time. The next session start finds the pin done.

#### 3.3 The steps at a session start

`session_start` calls `upgrade_steps` in a `logged_failure` block of its own, before the existing
block. `upgrade_steps` returns at once in each case of S5: the receipt of the tool names a source for
the core, such as `git` or `path`, or the machine has no receipt.

The run of the user settings entry takes only step 2, from the state file. While the user settings
file holds that entry and the state file holds a pin, the plugin's run leaves the pin to the
entry's run, so the session shows the pin line once. The plugin's run then takes no step that
prints, and still takes step 4. Otherwise the plugin's run takes step 4 always, and the other steps in order, until the first that
prints:

1. **Outcome (S15)**: In an interactive session, when the claim of the outcome succeeds, print the
   outcome.
2. **Pin (S7)**: When the state file holds a pin, or when the marketplace `yesmerge` differs from the
   program as S7 says, start `upgrade --pin` and print the line of section 3.4.
3. **Directory (S10)**: In an interactive session, when the plugin root lies under another
   marketplace, its version is newer than the program's, and no yes waits, print the directory offer
   of that version.
4. **Check (S8)**: When the claim of the day's check succeeds, start `upgrade --check`.
5. **Offer (S9)**: In an interactive session, when the state file names a release newer than the
   program, no snooze runs, no yes waits, and the claim of the day's offer succeeds, print the offer.
   When a Windows yes waits from an earlier day and the same claim succeeds, print the reminder.

A session is interactive when `CLAUDE_CODE_ENTRYPOINT` does not start with `sdk-`, as
`message_display` already tests. A `program-version` whose line is no `X.Y.Z` raises, and the
failure goes to the hook log.

A claim is a file in the folder of the database, which the step creates with `O_CREAT | O_EXCL`.
The operating system lets only one creation pass. The claim of the day's check and of the day's
offer holds the date, such as `upgrade-offer-2026-12-24`. The claim of an outcome holds the
outcome's id, which the Windows upgrade writes with the outcome, so a newer outcome gets a claim of
its own. A start of the check that fails deletes the claim of the day, and so does a check that
fails, so the next session start tries again. The check, `--later` and `upgrade` write the state
file to a new file and rename it over the old one. Each write holds the lock file `upgrade.lock`
beside the state file from its read to its rename. `MOVE_LOCK` alone cannot guard the state file,
because the Windows upgrade also writes its outcome when another run holds `MOVE_LOCK`.

- **Failure path**: An unreadable state file counts as empty, logs a WARNING, and the next write
  replaces it. A start that fails goes to the hook log. The session goes on.
- **Two runs at once**: The claims and the lock above keep each record to one writer.

#### 3.4 What the human and the agent see

Each hook process prints at most one JSON object. The line for the human goes into `systemMessage`.
The text for the agent goes into `hookSpecificOutput.additionalContext`, which Claude Code adds to
the model's context before the first prompt. When one process prints a line and
`UNEXPORTED_APP_LINE`, both go into its one object. The design rests on the agent's text, because
the docs do not say whether the Claude app shows `systemMessage`.

| Case | The agent's text |
|---|---|
| offer | tell the human the new version, the installed version and the link of the release notes; ask "upgrade", "later" for 7 days, or "later <days>", such as "later 30"; on "later" run `yesmerge upgrade --later`, and on "later <days>" run `yesmerge upgrade --later <days>`; on "upgrade" give the platform's explanation below, then run `yesmerge upgrade <version>` |
| Windows reminder | the upgrade to X waits for the next Windows sign-in; "upgrade now" runs `yesmerge upgrade <version> --now`, and the calls of open sessions then wait for about a minute |
| directory offer | as the offer, without "later" and "later <days>"; say that a command of the plugin can fail until the upgrade; when the guard refuses `yesmerge upgrade <version>`, ask the human to run it in a terminal |
| explanation, macOS and Linux | YesMerge installs the version now, in about a minute; a command of a session meanwhile waits until the install ends; the new plugin loads at the next session or after `/reload-plugins` |
| explanation, Windows | the text of the head's second example |
| pin | the plugin named X and the program is Y; YesMerge moves the plugin to Y in the background; the next session or `/reload-plugins` loads it |
| outcome | the upgrade from Y to X passed, with the link of the release notes; or it failed, with the error and the steps of *Install a release* of the manual |

The link of the release notes of version X is
`https://github.com/<home_repository>/blob/vX/CHANGELOG.md`. The file at the tag holds the section of
each release, also of each release between the installed version and X. The link works as soon as
the tag exists, also when the job `plugin-directory` ran before the job `github-release`.

- **Line frequency**: An offer, at most once a day while a release waits. A Windows reminder, at
  most once a day from the day after the yes until the sign-in. A directory offer, once
  per interactive session until the yes. A pin line, once per session start until the pin ends. An
  outcome, once per Windows upgrade.

#### 3.5 The install

The moved install of `uv_tool.py` takes the steps of `_install_checked` today, for a source. Steps
3 to 6 widen the pause and the marker of today, which end after the uv call, to the probes and the
rollback:

1. Take `MOVE_LOCK`, and write the install marker.
2. For `upgrade`, read the installed version, and stop when it is newer than the version of the
   source or equal to it. The deploy's `reinstall` of the same version skips this step.
3. Pause the jobs `runner`, `backup` and `dashboard` that `loaded_jobs` reports, with `paused` of
   the platform's scheduler, for at most 300 seconds:
   - launchd unloads the job after its running process ends, as `job_unloaded` does today.
   - systemd stops the job's timer, waits until its service is inactive, and stops the dashboard's
     service.
   - The Task Scheduler ends and disables the task.
4. Write the install marker again, so that its 600 seconds count from here. Run
   `uv tool install --python 3.14 --force <the source> --with <each add-on of the receipt>`.
   An add-on from git stays, and an add-on in another form stops the install before uv runs.
5. Run `standards install` and the probes of the new program. On a failure, roll back unless the
   database schema moved, as `_roll_back_unless_migrated` does. The rollback writes the install
   marker again before its uv call, with a plain write of the file, so that step 6 alone removes the
   marker.
6. On every exit, resume each paused job to the state that it had before, and remove the marker.
7. For `upgrade`, after an install whose probes passed, run the pin's steps for the version. The pin
   changes only Claude Code's marketplace, so it needs neither the pause nor the marker.

`upgrade <version>` on macOS and Linux runs this install in the foreground of the agent's Bash call.
It prints the outcome with the link of the release notes, and appends one line to `HOOK_LOG`. The
process imports each module that it needs before step 4, because uv rewrites the files of the
running tool.

- **Failure path**: uv answers with an error when PyPI does not serve the version, when the network
  is down, or when uv is missing. uv fetches every package before it removes one, so the tool stays
  as it was, and `upgrade` prints the error at WARNING. A failed step 5 logs at ERROR. Each `uv`
  call of the install, and each `claude` call of the pin that changes the marketplace or the plugin,
  has the time limit of 300 s that `install_plugin` uses. The reads of the pin keep
  `call_timeout_seconds` of the machine config. A uv call of step 4 that passes its time limit
  logs at ERROR, because uv may have rewritten part of the tool. The install then skips the setups
  and the probes of step 5, and rolls back as after a failed step 5. Step 6 removes the marker. A process that a
  signal kills during the install, such as at the timeout of the deploy step, logs nothing and
  leaves the marker, which counts no more after `INSTALL_MARKER_SECONDS`, 600 seconds.
- **Two runs at once (S16)**: The lock lets one upgrade, one deploy or one `yesmerge service`
  install run. Step 2 stops a second upgrade of the same version.

#### 3.6 The upgrade on Windows

`upgrade <version>` on Windows first runs `uv tool run --python 3.14 --from yesmerge==<version>
yesmerge version`. That run checks that PyPI serves the version, and fills uv's cache. Then it
registers the task `YesMerge upgrade` with `install_upgrade_task`, a new function of
`task_scheduler.py` beside `install`. The function reuses `_write_task` and `_register`, with an
action that runs uv and one logon trigger, without the repeated trigger of a service job. Only when
both pass does it write the yes into the state file. Otherwise it prints the error, and the next
day's offer asks again. `upgrade` holds `MOVE_LOCK` from the test for the task to the write of the
yes. When the task exists already, it registers nothing and prints that the upgrade waits.

The task runs `uv tool run --python 3.14 --from yesmerge==<version> yesmerge upgrade <version>
--from-cache`. This process runs the new version from uv's cache, outside the tool folder, so it
holds no file that the install replaces. When `UV_FIND_LINKS` is set at the yes, the task passes its
value twice: as `--find-links` of the outer `uv tool run`, and as `--find-links` of `--from-cache`,
which sets `UV_FIND_LINKS` for each uv call that it makes. The test of section 3.9 needs both.

`--from-cache` runs the install of section 3.5 with the source `yesmerge==<version>`. Before step 4,
it also waits until no process runs from the tool's `Scripts` folder for 5 seconds in a row, within
the 300 seconds of step 3. After a uv call of step 4 that fails, the process runs `<the tool's
command> version`. When it prints the version before, the tool is whole. Otherwise uv removed files,
and the tool is partial: the process waits again for the processes to end, runs `uv tool uninstall
yesmerge`, and installs `yesmerge==<the version before>` with the add-ons that it read in step 2, as
*Install a release* of the manual repairs a partial tool. The failed call, the version check, the
second wait and the uninstall can each take 300 seconds, and any two in a row reach the marker's 600
seconds. So the process writes the install marker again before the version check, the second wait and
the uninstall.

- **The state after each exit**: After an install that ran, passed or failed, and after step 2 of
  section 3.5 found the version installed already, the process writes
  the outcome with its id, clears the yes, and deletes the task with `schtasks /Delete /F`, which
  leaves its own running action. A wait that passes its 300 seconds, also the wait for `MOVE_LOCK`,
  installs nothing, keeps the yes and the task for the next sign-in, and writes that outcome.
- **`--now`**: It starts the task with `schtasks /Run`, which leaves a running action as it is. A
  task that runs already prints that the upgrade runs.
- **What can still start**: The Task Scheduler gives no order between logon tasks, so the Claude app
  or a job can start before the process. A hook of the plugin then meets the marker of S14. A hook
  entry of the user settings, such as the Windows guard, starts the tool's own program, which the
  marker does not stop. Such a process can fail or be refused while the install runs, and it can
  make step 4 fail, which the recovery above repairs.
- **Failure path**: When the recovery fails too, the outcome names the steps of *Install a release*.
- **Two runs at once**: The process holds `MOVE_LOCK` as the install of section 3.5 does, and runs
  the pin's steps inside it, as section 3.2 says.

#### 3.7 The install marker in the launcher

Before the launcher looks for the program, it tests whether the file `installing` exists in the
folder of the database and changed within the last 10 minutes, with `find -mmin -10`. The folder is
the folder of `YESMERGE_DB` when the variable is set, and otherwise the default folder of the
database. While the marker stands, a guard call reads the marker again each second, and runs the
guard when the marker is gone or older than 10 minutes, or 10 minutes after the call. Every other hook exits 0. An agent's
`yesmerge` Bash command passes the guard first, so it waits too. The deploy of `scripts/release.py`
writes the same marker, so a session on the maintainer's machine waits during a deploy too.

#### 3.8 What each case does

| Case | What happens |
|---|---|
| a guide user, after a release | the first session of the next day, after the check, offers it |
| a guide user ran `uv tool upgrade` | the program moved, so step 2 of section 3.3 pins the plugin to it |
| a guide user moved the marketplace to `#release` by hand | its source is no tag, so step 2 pins it back |
| a human installed `yesmerge@yesmerge` at user scope by hand, then installed a newer program with `uv tool install --force` | a session start in any folder, also outside the registered projects, finds the marketplace at the old tag; the pin installs the plugin again at user scope in the home folder |
| a directory user, after a release | the directory updates the plugin; step 3 offers its version in each session; the upgrade's pin does nothing, because no marketplace `yesmerge` exists |
| a directory user ran `uv tool upgrade` | the plugin is older; a newer program keeps each command of the older plugin, and the directory brings the plugin up. The pin leaves the directory's copy `yesmerge@synced` as it is, because `plugin_rows` lists only `yesmerge@yesmerge` and no step runs `claude plugin update` |
| the first release with this change | the program lacks the steps, so the user installs the release by hand, as its section of `CHANGELOG.md` says. The next session pins the marketplace at `#release` to the tag. |
| two projects hold two versions of the plugin | the pin installs the program's version in each |
| no network at the check | the check logs a WARNING and deletes its claim; the next session start tries again |
| the maintainer's machine | S5 skips it |

#### 3.9 The test on three platforms

The phase `upgrade` of `scripts/platform_check.py` tests the code of the checkout:

1. Build two wheels of the checkout, with the versions `0.0.1` and `0.0.2` set by
   `SETUPTOOLS_SCM_PRETEND_VERSION`, into a new folder. Set `UV_FIND_LINKS` to that folder for each
   later step.
2. Make a local git repository of the checkout's marketplace, with the tags `v0.0.1` and `v0.0.2`,
   whose `plugin/program-version` names `0.0.1` and `0.0.2`. Claude Code refuses a local path and a
   `file://` address with a tag after `#`. So `scripts/git_http.py` serves the repository on a local
   `http://` address, which Claude Code takes. Set `home_repository` of the machine config to that
   address.
3. Install `yesmerge==0.0.1`, check that its receipt names no source for the core, and run
   `yesmerge project add` on the project of `--project`, the sample project of the earlier phases.
   `project add` needs a GitHub repository whose labels `gh` can edit.
4. Move the marketplace to `#v0.0.2` by hand, run the plugin's SessionStart hook, wait for the
   detached pin for at most 300 seconds, and check that the marketplace names `v0.0.1` again and
   that the project's plugin names `0.0.1`.
5. Run `yesmerge upgrade 0.0.2`. On native Windows, add `--now`. While the task holds the marker,
   run the plugin's guard on an allowed call, and check that it exits 0 after the marker is gone. Then
   wait for the outcome in the state file for at most 900 seconds.
6. Check that `yesmerge version` prints `0.0.2`, that the marketplace's source names `v0.0.2`, and
   that the project's plugin names `0.0.2`.

The job `platform-check` of `tests.yml` runs the phase on the three platforms. GitHub runs its
Windows job in a process that UAC elevated, which `yesmerge upgrade` refuses. So that job checks
in step 5 only the refusal, and that no upgrade task exists. Each Windows test day runs steps 5 and
6 in a process that is not elevated, as step 7 of **The order of a test day.** in
`docs/specs/2026-12-14-linux-and-windows-design.md` says. The human chose this split on PR #400.

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 0 | `plugin/program-version` |
| T2 | 110 | `src/yesmerge/cli/upgrade.py` |
| T3 | 210 | `src/yesmerge/origins/uv_tool.py` |
| T4 | 80 | none |
| T5 | 90 | none |

Each count holds the docstrings, the comments and the blank lines of the task. T2 and T3 count the
code that moves out of `scripts/release.py` as removed there and added in the package. The sum is
490 net source lines. The design adds no table and no service.

### 5. Terms

- release spec: `docs/specs/2026-12-23-weekly-release-design.md`.
- upgrade state file: `upgrade.json` in the folder of the database. It holds the newest release, the
  end of a snooze, a yes that waits with its day, a pin that waits with its projects, and the outcome of the last
  Windows upgrade with whether a session showed it.
- install marker: the file `installing` of `INSTALL_MARKER` in the folder of the database.
- pin: `yesmerge upgrade --pin`, which moves the marketplace `yesmerge` to the program's tag.
- offer: the agent's text of section 3.4 that asks the human whether to upgrade.
