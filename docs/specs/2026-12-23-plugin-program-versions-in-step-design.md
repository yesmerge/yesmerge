# Keep the versions of the plugin and the program in step on each user's machine: design

## Head

### Problem

The plugin `yesmerge` and the program `yesmerge` reach a user's machine by two updaters, and no code
compares their versions.

- The plugin names 57 commands of the program. A newer plugin can name a command that the program
  lacks, as `yesmerge project worktrees-entry` did in #270.
- PyPI got three releases in four days. The user upgrades the program by hand.
- Claude Code turns auto-update off for the marketplace of the setup guide, so that plugin never
  updates by itself. The release spec says the opposite, and this spec corrects it.
- Anthropic's directory turns auto-update on, so its plugin moves ahead of the program.

### Proposal

Each copy of the plugin names the one program version that it needs, and YesMerge brings the older
side up to the newer side at each session start.

- You do nothing after the first install. When the plugin is newer, YesMerge installs the plugin's
  version of the program. When the program is newer, YesMerge updates the plugin.
- YesMerge cannot stop uv or Claude Code from updating one side alone. It completes such an update
  instead, within the session start that follows it. It never installs an older program.
- `yesmerge project add` turns on auto-update of the marketplace `yesmerge`, so that the plugin, and
  then the program, follow each release. It prints how to turn auto-update off.
- On native Windows, an install fails while any process of YesMerge runs. There, YesMerge updates
  the plugin itself, and prints the manual's upgrade steps for the program.
- A session that finds a difference tells you and the agent. `yesmerge doctor` prints both
  versions.
- A release writes its version into the plugin, and the release workflow refuses a mismatched tag.
- Your machine keeps the program and the plugin of `main`, because YesMerge leaves a program that uv
  installed from git alone.

### Architecture

```mermaid
flowchart LR
  R[release PR] -->|plugin/program-version| B[branches release and plugin-directory]
  B -->|Claude Code auto-update| P[plugin in the plugin cache]
  P -->|CLAUDE_PLUGIN_ROOT| H[session-start hook]
  H -->|a difference: detached start| F[yesmerge program follow]
  F -->|plugin newer: uv tool install yesmerge==X.Y.Z| U[program]
  F -->|program newer: claude plugin update| P
```

### New parts

- The file `plugin/program-version` holds the version that the plugin needs. The manifest's
  `version` cannot hold it on `main`, because Claude Code would then stop following each commit of
  `main` on your machine.
- The command `yesmerge program follow` runs the repair after the hook exits, because the hook's
  limit is 10 seconds. `reinstall` of `scripts/release.py` installs only your machine's git build.

### Size

Five tasks, about 330 net source lines, no new table and no new service.

### Examples

What a session prints when the plugin is newer:

```text
yesmerge: the plugin needs the program 0.1227.1, and the program is 0.1220.1. YesMerge installs
0.1227.1 in the background. A command of the plugin can fail until the install ends.
```

The line of `yesmerge doctor`:

```text
plugin yesmerge@yesmerge: needs the program 0.1227.1; the program is 0.1227.1
```

### Questions

1. May `yesmerge project add` turn on auto-update of the marketplace `yesmerge` without asking? I
   recommend yes, with one printed line that says how to turn it off. You asked for an update
   without an action of the user. Confidence: very likely.
2. May the program on native Windows stay behind the plugin until the user runs the manual's steps?
   I recommend yes. There, a process of YesMerge that starts during an install breaks the program,
   and only an uninstall repairs it. Confidence: likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `plugin/program-version` holds one line, the version `X.Y.Z` of the program that the plugin needs. |
| S2 | The release PR of each weekly and each urgent release writes the version of the release into `plugin/program-version`. |
| S3 | The job `build` of `release.yml` fails before the upload when `plugin/program-version` of the tag's commit differs from the tag's version. |
| S4 | The run of the plugin's SessionStart hook compares the version of `$CLAUDE_PLUGIN_ROOT/program-version` with the version of the running program. It compares before it steps aside for the user settings entry. |
| S5 | The comparison does nothing when the program does not come from the package index by uv, such as on the maintainer's machine, when either version is no `X.Y.Z`, or when the file is missing. |
| S6 | On a difference, the hook starts `yesmerge program follow` as a detached process, prints the line of section 3.3 for the agent and for the human, and exits within its 10 seconds. |
| S7 | When the plugin's version is newer, `follow` installs that exact version with uv, with each add-on of the tool's receipt, while it holds the install marker. |
| S8 | When the program's version is newer, `follow` updates the marketplace `yesmerge` and the plugin in each registered project that enables the plugin. |
| S9 | `follow` never installs a program older than the installed one. |
| S10 | Only one `follow` runs on a machine at a time. A second one exits at once. |
| S11 | On native Windows, `follow` installs no program. The hook's line names the steps of *Install a release* of the manual instead. S8 runs on Windows too. |
| S12 | `follow` appends one line with its outcome to the month's hook log. |
| S13 | `yesmerge doctor` prints the version that the plugin needs and the version of the program. |
| S14 | `yesmerge project add` turns on auto-update of the marketplace `yesmerge`, when it adds the marketplace or finds it at the source `<home_repository>#release`, and prints one line that says how to turn it off. |
| S15 | When the program is missing, the hook launcher's line names `uv tool install --python 3.14 yesmerge==<the plugin's version>`. |
| S16 | The phase of `scripts/platform_check.py` of section 3.7 shows S4 to S12 on Linux, macOS and native Windows. |

### 2. Parts

| Part | What the design does with the part | Why |
|---|---|---|
| `plugin/program-version` | adds | S1. The manifest's `version` would pin the maintainer's plugin of `main` to one release, as the docstring of `scripts/directory_plugin.py` says. |
| `plugin/.claude-plugin/plugin.json` | keeps | the branch `plugin-directory` keeps its `version` from `scripts/directory_plugin.py`, which Anthropic's directory reads |
| `scripts/directory_plugin.py` and the job `plugin-directory` | keeps | they copy `plugin/`, so the directory's copy gets `program-version` too |
| the job `build` of `.github/workflows/release.yml` | changes: adds the check of S3 | S3 |
| `docs/releasing.md` of #310 | changes: the release PR writes the version | S2 |
| `src/yesmerge/hooks/session_start.py` | changes: adds the comparison | S4, S6. The hook already runs once per session start, in the plugin's run. |
| the command `yesmerge program follow`, in `src/yesmerge/cli/program_follow.py` | adds | S7 to S12. The hook's time limit is 10 s. `reinstall` of `scripts/release.py` installs from git, on the maintainer's machine only. |
| `_plugin_step` and `_checkouts_that_enable_the_plugin` of `scripts/release.py` | moves into `src/yesmerge/cli/plugin_check.py`, and `scripts/release.py` calls them there | S8 needs the same update of the marketplace and of each project's plugin |
| the receipt reading of `scripts/release.py`, `_addons` and `_ReceiptRequirement` | moves into `src/yesmerge/origins/uv_tool.py` | S5 reads the source of the core, and S7 the add-ons |
| `install_marker` and `installing` of `src/yesmerge/entry.py` | reuses | the guard logs its failures during an install at WARNING, and a review round waits for the install |
| `take_lock` of `src/yesmerge/store/connection.py` | reuses | S10, a lock that the operating system holds on both POSIX and Windows |
| `logged_failure` of `src/yesmerge/hooks/session_end.py` and the month's hook log | reuses | S12 |
| `cache_line` of `src/yesmerge/cli/plugin_check.py` | changes: adds the two versions | S13 |
| `install_plugin` of `src/yesmerge/origins/claude.py` and `install` of `plugin_check.py` | changes | S14 |
| `plugin/hooks/yesmerge-hook` | changes its missing-program line | S15 |
| `scripts/platform_check.py` and the job `platform-check` of `tests.yml` | changes: adds the phase `follow` | S16 |
| the branch `release` and the branch `plugin-directory` | keeps both | the setup guide reads the whole repository at `release`, and the directory reads only `plugin-directory` |
| section 3.6 of `docs/specs/2026-12-23-weekly-release-design.md` | changes its sentence on updates | the challenger of #349 found it false |

### 3. Design

#### 3.1 The version that the plugin needs

`plugin/program-version` holds one line, such as `0.1220.1`, and a line end. Task T1 writes the
newest release into it.

- **A release (S2)**: Step 4 of `docs/releasing.md` writes the version of the release PR into the
  file, beside the section of `CHANGELOG.md`. A worker whose version was taken moves the file to the
  next free version too. The section *An urgent release* says the same for an urgent release.
- **The check (S3)**: A step of the job `build` compares the file with the tag's version, after the
  job `section`. A deploy tag of `scripts/release.py` has no section, so the check never runs for it.
- **The copies**: The branch `release` holds the file at the tag's commit. The job
  `plugin-directory` copies `plugin/` with the file. So each copy that a user can install names the
  version of its release, and PyPI already holds that version, because the job `publish` ran first.
- **`main`**: Between two releases, the file on `main` names the newest release. The maintainer's
  program comes from git, so S5 skips it.
- **The doctor (S13)**: `cache_line` reads the file under `install_path` of the plugin's row, and
  prints the line of the head's *Examples*. A row without the path, or a folder without the file,
  keeps today's line. The doctor prints the line once per run, as today.

- **Failure path**: A failed check fails the run before `publish`, and nothing is published. The
  release worker reads the failed job, as step 7 of `docs/releasing.md` says.
- **Two runs at once**: Two release PRs both change the file. The second meets a merge conflict, and
  the rule of a taken version of the release spec settles it.

#### 3.2 The comparison at a session start

`session_start` of `src/yesmerge/hooks/session_start.py` calls `compare_versions` first, inside
`logged_failure`, before the check `user_entry_runs`. A run without `CLAUDE_PLUGIN_ROOT`, such as the
run of the user settings entry, compares nothing.

`compare_versions` returns at once in each case of S5:

- The receipt of the tool names a source for the core `yesmerge`, such as `git` or `path`. The
  maintainer's install, a scenario's wheel and an editable install all have one.
- The machine has no receipt, such as an install by pip.
- The file `program-version` is missing, such as in a plugin older than T1.
- Either version is no `X.Y.Z` of three numbers, such as `0.1220.2.dev1+g1a2b3c4`.

Otherwise it compares the two versions as tuples of numbers. On equal versions it prints nothing. On
a difference it starts `yesmerge program follow --plugin-root <the root>` by the path of the tool's
command, in a new session of the operating system, with standard input, output and error closed.
Then it prints the line of section 3.3. The hook does not wait for the process.

The hook reads one file and the receipt. It starts one process only on a difference.

- **Failure path**: A file that cannot be read, or a start that fails, goes to the month's hook log,
  as each failed step of the hook does. The session goes on.
- **Two runs at once**: Each session start compares on its own. Section 3.4 keeps one `follow` at a
  time.

#### 3.3 What the human and the agent see

The hook prints one JSON object, with the line in `systemMessage` for the human and in
`hookSpecificOutput.additionalContext` for the agent. `UNEXPORTED_APP_LINE` joins the same object.

| Case | Line |
|---|---|
| plugin newer, POSIX | the plugin needs X, the program is Y, YesMerge installs X in the background, and a command of the plugin can fail until the install ends |
| plugin newer, native Windows | the plugin needs X, the program is Y, and the steps of *Install a release* of the manual install X |
| program newer | the program is Y, the plugin needs X, YesMerge updates the plugin in the background, and the next session or `/reload-plugins` loads it |

- **Line frequency**: Once per session start with a difference. After a release, that is one line in
  each session that starts before `follow` ends. A `follow` that fails repeats the line at each
  session start, until a repair passes.

#### 3.4 `yesmerge program follow`

`follow` takes `--plugin-root`, and runs these steps:

1. Take the lock file `program-follow.lock` beside the database with `take_lock`, without waiting.
   When another process holds it, log `program follow: another run holds the lock` and exit 0.
2. Read the two versions again: the file under the root, and the version that
   `<the tool's command> version` prints. Another `follow` may have ended since the hook compared.
   Stop when they match.
3. **Plugin newer (S7)**: On native Windows, log the skip and stop (S11). Otherwise import each
   module that the later steps need, then write the install marker. Run
   `uv tool install --python 3.14 --force yesmerge==<X> --with <each add-on of the receipt>`, then
   remove the marker. Check that `<the tool's command> version` prints X.
4. **Program newer (S8)**: Run the moved plugin step: `claude plugin marketplace update yesmerge`,
   then `claude plugin update yesmerge@yesmerge --scope project` in the primary checkout of each
   registered project whose committed settings enable the plugin. Then read the file of the plugin
   cache, from `install_path` of `plugin_row`. When it still names a version older than the
   program, log it and stop. The program stays (S9).
5. Log one line: the outcome, the two versions, and the error of a failed step.

Step 3 imports every module before the install, because uv rewrites the files of the running tool.
After the install, the process starts only other programs.

- **Failure path**: uv answers with an error when PyPI does not serve X yet, when the network is
  down, or when uv is missing. Then `follow` logs the error at WARNING, removes the marker, and the
  next session start tries again. A failed check of step 3 logs at ERROR, because the program may be
  broken. A failed plugin update logs at WARNING. Each `claude` and `uv` call has the time limit of
  300 s that `install_plugin` uses. A `follow` that is killed leaves the marker, which counts no
  more after `INSTALL_MARKER_SECONDS`.
- **Processes during the install**: A guard call that fails during the install allows the call,
  and logs `guard-error-during-install` at WARNING. A review round waits while the marker stands.
  A runner pass that fails during the install fails once, and the next pass runs the new program.
- **Two runs at once (S10)**: The lock lets one `follow` run. A second exits at once. After the
  first ends, step 2 of the next one finds equal versions.
- **Line frequency**: One log line per run, normally once per release on each machine.

#### 3.5 Turning auto-update on

`install_plugin` writes `extraKnownMarketplaces.yesmerge` into the user settings file, with the
source of the marketplace and `autoUpdate: true`, when it adds the marketplace. It writes the same
entry when `claude plugin marketplace list --json` shows the marketplace at
`<home_repository>#release` and the file holds no entry `yesmerge`. A file that holds the entry
already stays as it is, so the human's own choice wins. The maintainer's marketplace of `main` gets
no entry. `install` prints `turned on auto-update of the marketplace yesmerge; set autoUpdate to
false under extraKnownMarketplaces.yesmerge of <the file> to turn it off`.

Claude Code refreshes such a marketplace after a session starts, and the next session loads the new
plugin. Section 3.2 then brings the program up.

T4 checks on a scratch home folder that Claude Code reads the entry for a marketplace that
`claude plugin marketplace add` added. When it does not, T4 stops with a decision brief.

- **Failure path**: A settings file that is no JSON object stops `project add` with the error, as
  each write of `write_settings` does.
- **Two runs at once**: `write_settings` replaces the file whole. Two `project add` runs write the
  same entry.
- **Line frequency**: One line at each `project add` that writes the entry.

#### 3.6 What each case does

| Case | What happens |
|---|---|
| a user of the guide, after a release | auto-update fetches the plugin of the branch `release`; the next session installs its version |
| a user of the directory, after a release | the same, from the branch `plugin-directory` |
| a user ran `uv tool upgrade` | the next session updates the plugin; when the branch `release` lags behind PyPI, the newer program stays and the line repeats |
| two projects hold two versions of the plugin | the older one updates the plugin in every project; the program never goes down |
| a plugin without the program | the launcher's line names the exact version (S15) |
| the program without the plugin | nothing to compare; `project add` installs the plugin of the newest release |
| a machine without uv | `follow` logs the missing uv; the line repeats |
| a broken release | the next urgent release repairs it. A user who must go back adds the marketplace at the tag of the older release, then installs that version by hand. |
| the maintainer's machine | S5 skips it |

#### 3.7 The test on three platforms

The phase `follow` of `scripts/platform_check.py` installs the previous release from PyPI, writes a
plugin folder whose `program-version` names the newest release, and runs `yesmerge hook
session-start --plugin` with `CLAUDE_PLUGIN_ROOT` set to it. On Linux and macOS it waits for the lock
to be free, then checks that `yesmerge version` prints the newest release. On native Windows it
checks the line of S11 and that the program stays. The job `platform-check` of `tests.yml` runs the
phase on the three platforms.

#### 3.8 The correction of the release spec

Section 3.6 of the release spec says that Claude Code updates a marketplace added at a branch to the
newest commit of the branch. The Claude Code docs turn auto-update off for a third-party marketplace.
The spec PR replaces the sentence with the fact and a pointer to section 3.5 of this spec. S12 of the
release spec stays true: it says only where `project add` adds the marketplace.

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 40 | `plugin/program-version` |
| T2 | 0 | none |
| T3 | 190 | `src/yesmerge/cli/program_follow.py`, `src/yesmerge/origins/uv_tool.py` |
| T4 | 40 | none |
| T5 | 60 | none |

Each count holds the docstrings, the comments and the blank lines of the task. T3 counts the code
that moves out of `scripts/release.py` as removed there and added in the package. The sum is 330 net
source lines. The design adds no table and no service.

### 5. Terms

- release spec: `docs/specs/2026-12-23-weekly-release-design.md`.
- `follow`: the command `yesmerge program follow` of section 3.4.
- the plugin's version: the version that `program-version` of the loaded plugin names.
