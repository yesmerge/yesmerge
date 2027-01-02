# YesMerge's building blocks

This file lists the parts that YesMerge already has, what each part is for, and where its code
stands. Before you add a part, look here for a part that already does the job.

`tests/test_architecture.py` fails when this file lacks a command, an action of a command, a
database table or a scheduled job. The test also fails when this file lacks a label that a
standard, a skill or a prompt gives to `--label`.

## Where the code stands

- `src/yesmerge/cli/`: one module per command group, such as `deliver.py` for `yesmerge deliver`.
- `src/yesmerge/addons.py`: the add-on interface, the one module that promises stability to an
  add-on, and the search for the add-ons that name an entry point in the group `yesmerge.addons`.
  An add-on extends four things: the tabs and routes of the dashboard, the four page slots of the
  dashboard's pages, the commands, and the last steps of a runner pass. `docs/addons.md` describes
  each one.
- `src/yesmerge/cli/addons.py`: the check of each add-on's command names and paths against the
  core's names and `CORE_ROUTE_PATHS`, which gives the add-ons that the core runs, and the add-on
  commands of a command line.
- `src/yesmerge/domain/`: the rules, such as the checks of the gate and the moves of a tier.
- `src/yesmerge/store/`: the database, one module per group of tables, and the migrations.
- `src/yesmerge/models/`: the Pydantic models that the other packages share.
- `src/yesmerge/platform.py`: the name of the platform that the tool runs on: `macos`, `linux`, `wsl`
  or `windows`. The module also holds the lookup of a program on the PATH, which leaves out the
  current folder on Windows. It holds the shell that runs a project's steps on each platform, the
  folder of a headless run's temporary folders, and the program `openssl`, on Windows the one of Git
  for Windows.
- `src/yesmerge/output.py`: the standard output and the standard error of each command, which keep the
  command running after its reader closed the pipe, such as `head` in `yesmerge complete | head`.
- `src/yesmerge/origins/`: one module per outside system, such as git, GitHub, Claude Code or
  launchd. `launchd.py`, `systemd.py` and `task_scheduler.py` are the schedulers of the scheduled
  jobs, behind the interface `Scheduler` of `src/yesmerge/cli/service.py`. `wsl.py` holds the task of
  Windows that keeps a WSL2 distribution running. `child_processes.py` starts,
  groups, detaches and ends child processes. It chooses `posix_children.py` or `windows_children.py`,
  and `command.py` runs each program through it. `windows_programs.py` finds the program that Windows
  starts for a command, such as node for the npm shim `codex.cmd`. `processes.py` reads the processes
  and the memory of the machine, and ends processes. It chooses `macos_processes.py`, or
  `psutil_processes.py` for Linux, WSL2 and Windows.
- `src/yesmerge/job_entry.py`: the program `yesmerge-job`, which runs each scheduled job of the Task
  Scheduler on Windows without a console window, and writes the job's output into its log files.
- `src/yesmerge/hooks/`: the Claude Code hooks, such as the guard.
- `src/yesmerge/dashboard/`: the dashboard server and its pages.
- `src/yesmerge/claude_config.py`: the user settings file of Claude Code that a session reads, with
  the standard library only, for the guard and the `MessageDisplay` hook.
- `src/yesmerge/project/`: the reader of a project's `yesmerge.toml`. `settings.py` reads the
  project's runner switch, backlog switch and daily cap from its row, and carries the file's values
  into a row from before migration 0045.
- `src/yesmerge/config/`: the reader of the machine config, `~/.config/yesmerge/config.toml`, which
  the human edits and `yesmerge config set` changes. `machine_edit.py` changes one key in the text of
  the file, and names the keys whose change needs the human's yes. `private_text.py` reads the private names of the maintainer's names file
  and the home folder. A name counts nowhere inside an allowed text of the names file, a line that
  starts with `!`, such as a public login that holds the name. The leak check refuses the names and
  the home folder in a commit, and each write of
  `src/yesmerge/origins/github.py` to a public repository writes an alias in place of each, such as
  `{private-3f9a1c2e}` for a name. `yesmerge comments` puts the names back. The key of the aliases
  is `private-names.key` beside the names file. A write to a public repository posts nothing when
  its text holds a secret of `private_text.py`, such as a token, or the value of a token, a webhook
  or the URL of the ntfy topic of the machine's own files. The guard's
  rule `public-text` warns on an agent's `gh` call that posts them to a public repository. The
  rule refuses the call when its text for a public repository holds such a secret or such a value.
  The health source `public-texts` finds them and a secret a day after the post, in a text that
  passed both, and writes a mask in their place. `github_apps.py` names the files of the GitHub App
  of each owner of repositories, such as `msoikis`, in the folder
  `~/.config/yesmerge/github-apps/<owner>/`: the App's ids, its private key, and gh's settings folder
  `gh/` with the App's current token. The guard refuses a write of the folder.
  `src/yesmerge/origins/github_app.py` signs each request of an App with `openssl`, and asks GitHub
  for the App, its installations and a token. The token lives one hour.
  `src/yesmerge/origins/github_app_token.py` renews it when less than 15 minutes of its life are
  left, asks GitHub once for two renewals at once, and keeps a live token when GitHub gives no answer.
  It gives the environment of an owner: `GH_CONFIG_DIR` of the App's `gh` folder and the git settings
  that push with its token, or, without an App of the owner, the environment without both. Each write
  of `src/yesmerge/origins/github.py` and each push of `src/yesmerge/origins/git.py` runs in the
  environment of the repository's owner. Each `gh` read of `github.py` and each read of the `origin`
  remote in `git.py` runs without every App, under the human's own sign-in of gh or git. A worker and a
  headless run get the App of their project's owner from `src/yesmerge/cli/worker_start.py`, and a
  session that the human opens gets it from the SessionStart hook, also when the session starts outside
  the repository and enters it later. The runner pass renews each token among its machine steps.
- `src/yesmerge/workers/`: the settings files of the agent runs, and the code that fills the prompt
  of a worker.
- `src/yesmerge/standards/`, `plugin/skills/` and `src/yesmerge/prompts/`: the instructions
  that *The instructions of a session* lists.
- `plugin/`: the Claude Code plugin `yesmerge`, with its skills, its output styles, its hooks and
  the launcher `plugin/hooks/yesmerge-hook`, which finds the `yesmerge` program for each hook.
  `.claude-plugin/marketplace.json` makes this repository the marketplace `yesmerge`. The package's
  `skills` folder and its `message_display_hook.sh` are links into `plugin/`.
  A project's `.claude/settings.json` enables the plugin, and names its output style
  `yesmerge:yesmerge-standards`. `plugin/program-version` names the version of the program that the
  plugin needs.
- The pin, in `src/yesmerge/cli/upgrade.py`: it moves the marketplace `yesmerge` to the release tag
  of the installed program, and installs the plugin of that tag again at each scope. The
  SessionStart hook starts it, from `src/yesmerge/hooks/upgrade_steps.py`, while the plugin and a
  program from PyPI differ. The upgrade state file `upgrade.json` beside the database, of
  `src/yesmerge/store/upgrade_state.py`, keeps a pin that has not ended, the newest release of the
  daily check, the end of a snooze of the offer, the yes of a Windows upgrade that waits, and the
  outcome of the last Windows upgrade. A claim file beside it, such as `upgrade-offer-2026-12-24`,
  lets one session start of a day take the check or the offer, and one session show an outcome. The
  lock file `upgrade.lock` beside it lets one process change the state file at a time.
- The upgrade, in `src/yesmerge/cli/upgrade.py`: the SessionStart hook offers a newer release, and
  `yesmerge upgrade <version>` installs it with the install of `src/yesmerge/origins/uv_tool.py`.
  That install also serves the deploy of `scripts/release.py`. It pauses each loaded job with
  `paused` of the job's scheduler. The plugin's launcher, `plugin/hooks/yesmerge-hook`, holds each
  guard call while the install marker `installing` stands beside the database. The guard logs a
  marker older than its life once, at ERROR, in `src/yesmerge/hooks/stale_marker.py`.
- The upgrade of YesMerge on native Windows, in `src/yesmerge/cli/windows_upgrade.py`:
  `yesmerge upgrade <version>` registers the one-time task `\YesMerge\upgrade` of
  `src/yesmerge/origins/task_scheduler.py`. At the next sign-in, the task runs `from_cache` of this
  module from uv's cache, with `--from-cache`. `from_cache` calls `install_newer` of
  `src/yesmerge/cli/upgrade.py`.
- `scripts/write_plugin_styles.py`: writes the plugin's output styles from the standards.
- `docs/releasing.md`: the steps of the weekly and of the urgent release of YesMerge on PyPI, which
  the worker of the release issue follows. Only that worker moves the branch `release`, which points
  at the commit of the newest release.
- `scripts/release.py`: the `[deliver]` commands of this repository, which tag and install each
  merge on the maintainer's machine, with each add-on that the installed tool holds, and install or
  update the plugin in each project that enables it. Its command `reinstall` installs the installed
  release again with the newest commit of each add-on.
- `scripts/leak_check.py`: the leak check, which refuses a file, a path or a commit message that
  holds a name of the maintainer's names file or the home folder. Two pre-commit hooks run the script,
  one on the staged files and one on the commit message.
- `scripts/platform_check.py`: the check of a test day on one machine, one phase per call: a clean
  start, the install, each hook, the scheduled jobs, the jobs after a restart, the pin and the
  upgrade between two releases that it builds from the checkout, and an uninstall that leaves
  nothing behind. It prints one `pass` or `fail` line per case.
- `scripts/git_http.py`: a local server of git's smart HTTP protocol, from which the phase `upgrade`
  of `scripts/platform_check.py` serves the tags of its two releases to Claude Code.
- `scripts/linux_scenario.py`: scenario A of a release on Linux, and scenario B when the guide, the
  setup code or the checkup changed since the tag of `--since`. It starts a new Ubuntu container
  with systemd from `scripts/linux_scenario/Dockerfile` on the Mac, installs the prerequisites as a
  new user, runs the phases of `scripts/platform_check.py` and the drivers on the checkout's `HEAD`,
  prints their lines and `passed` or `failed: <the number of failed cases>`, and removes the
  container. After a pass, it deletes its own repositories and each repository of its scenarios
  that is more than 24 hours old.
- `scripts/container_tools.py`: the Docker helpers of `scripts/linux_scenario.py`. They are the calls
  of Docker, the wait for the container's systemd, the token files that the container gets, and the
  quote of a failed output. `scripts/platform_check.py` imports the quote for its case lines too.
- `scripts/scenario_driver.py`: the human's part in the four scenario issues of the Go sample on a
  test day. It files the issues, types the yes and the hold into interactive `claude` sessions when
  the gate waits for them, and prints one `pass` or `fail` line per check of the scenario.
- `tests/existing_projects/`: small existing projects in TypeScript, Bash and Python, some with a
  planted fault, such as tests that fail. `tests/test_existing_projects.py` runs `yesmerge init`,
  `yesmerge doctor --project`, `yesmerge project trial` and `yesmerge evidence run` on each one,
  without Claude, and checks that each fault gets the failure that names it. A project can start
  from the files of another project, so that the repository holds one copy of each shared file.
- `scripts/setup_scenario.py`: the human's part in the setup scenarios of a test day, B for a
  TypeScript project with planted faults and C for a project with a TypeScript part and a Python
  part. It pushes a project of `tests/existing_projects/` to a new repository, types the sentence of
  `docs/setup.md` and the scripted answers into an interactive `claude` session, types the pick of the
  checkup, and prints one `pass` or `fail` line per fact of the scenario. `tests/setup_scenarios/`
  holds each scenario's parts, its planted faults with their facts, its healthy parts, and the
  answers that the scenarios share. The driver reuses the session code of `scripts/scenario_driver.py`.
- `.github/workflows/release.yml`: the release to PyPI from a tag of the public repository, with the
  notes that `scripts/changelog.py` reads from `CHANGELOG.md`. Its last job pushes the release's plugin
  to the branch `plugin-directory`, which Anthropic's plugin directory follows.
- `scripts/directory_plugin.py`: writes the plugin of one release, with the version of its tag, for
  that branch.
- `docs/features.md`: the reference of the features, one section per feature. The README and
  `website/index.html` link to its sections, and `tests/test_features_document.py` checks the links.
- `docs/numbers.md`: how the numbers of the README and of `website/index.html` were counted.
- `website/`: the pages of `yesmerge.dev`, as plain HTML files. `style.css` styles every page.
  `home.css` and `cycle.js`, the wheel of the cycle, serve only the home page. The pictures in
  `website/demo/` are screenshots of the real dashboard over an invented project. Run
  `tests/website_demo.py` to take them again after a change of the dashboard's look. A post is the file
  `website/posts/<the post's name>/index.html`, with a link on the home page `website/index.html`.
  Links between the pages are relative, so that the site also works below `yesmerge.github.io/yesmerge/`.
  Each page holds the script of the visitor counter GoatCounter and the footer's sentence on what it
  counts, and `tests/test_website_counter.py` checks each page. The counts are at
  `yesmerge.goatcounter.com`. A link with `?utm_source=<the channel>`, such as
  `https://yesmerge.dev/?utm_source=reddit`, shows its channel there. GoatCounter leaves out a page on
  `localhost` and a browser that a program drives, such as by Playwright. To leave out your own browser,
  open `https://yesmerge.dev/#toggle-goatcounter` once. A second visit to this address counts the browser again.
- `.github/workflows/website.yml`: publishes `website/` to GitHub Pages at each push to main that
  changes the folder.

## The main loop

1. A GitHub issue with the label `backlog` holds one task. `yesmerge backlog file` files one.
2. The runner pass, `yesmerge runner pass`, starts a worker on each open PR that no session holds,
   and on a backlog issue that waits for work. *The scheduled jobs* lists the steps of the pass.
3. A worker builds one branch through the development cycle of the cycle standard, and opens a PR
   with a tier label.
4. At stage E, the worker starts the reviewer runs with `yesmerge review launch`.
5. `yesmerge gate check` prints the checks of the gate.
6. `yesmerge deliver` merges the PR through the gate, deploys the merge, and runs the probes, the
   project's own checks of production after a deploy. It then closes the issue of the branch, unless
   the section "After the merge" of the PR body holds a command.
7. `yesmerge complete` closes the delivery after the change works in production, and the issue of the
   branch when the issue is still open.

## The agent runs

Each run below starts a headless session with its own prompt, from a folder of
`src/yesmerge/prompts/`.

- worker: builds one branch through the development cycle. The runner pass and
  `yesmerge runner launch` start it.
- reviewer: reviews one PR at one head, and edits no file. `yesmerge review launch` starts the
  reviewer runs of a round. The reuse reviewer asks of each part that a design adds whether an
  existing part already does the job.
- challenger: answers keep or change on the direction of a PR or a file. `yesmerge challenge pr`
  and `yesmerge challenge file` start it.
- small-change check: answers small or not small on whether a PR's edit of a process document is a
  small change. `yesmerge challenge pr --signal protected-change` starts it, with the run, the
  retries and the table `challenges` of the challenger, which stores `keep` and `change`. A
  `not small` demotes the PR with the trigger `list-item` on item 8 of the tier-human list.
- inventor and the judge of the designs: each inventor proposes other designs for one path, such as
  a folder, and the judge ranks the designs. `yesmerge challenge designs` starts them.
- shadow run of the designs: does the jobs of the inventor and of the judge in one run, in each
  case of `yesmerge challenge designs --challenge` until `shadow_rankings` holds six rows. A case
  that already runs then still stores its row. Its ranked list waits unread beside
  the judge's, for a comparison with the human's choice.
- first turn of the human's step: reads an issue with the label `human-action`, and names the human's first
  step. It has no tools and no hooks, and it ends after one answer. A click on Your step of the dashboard
  starts it through `src/yesmerge/dashboard/step_session.py`, and the Claude app then opens its session.
- rule test: tests whether the rules of an instruction document change what a session writes.
  `yesmerge challenge rule` runs one rule test, and `yesmerge challenge suite` runs the cases of
  `tests/rule_suite.toml`.

## The instructions of a session

`yesmerge standards install` writes the standards and the skills below the home folder. The Claude
Code plugin `yesmerge@yesmerge` in `plugin/` carries the skills, the output styles and the hooks
into each session of a project that enables the plugin.

- the standards: the cycle standard, the writing standard and the coding standard, from
  `src/yesmerge/standards/`, installed to `~/.local/share/yesmerge/`.
- the output styles, in `plugin/output-styles/`, which a session names `yesmerge:<the style>`. An
  output style gives a headless Claude Code session a file from outside the project, because a
  headless session does not follow an `@` import of such a file.
  - `yesmerge-standards` holds the three standards, for a worker and a desktop session.
  - `yesmerge-reader` holds the writing standard and the coding standard, for a reviewer
    run, a challenger, an inventor and each judge.
  - `plain-writing` holds the writing standard, for a session outside a YesMerge project.
- `AGENTS.md` and `CLAUDE.md` of a project: `yesmerge init` writes both from
  `src/yesmerge/prompts/init/`. `AGENTS.md` lists the standards for a session without an output
  style, such as a reviewer run, and stops a Codex or an Antigravity session that is no agent run.
- the skills: one folder per skill in `plugin/skills/`, which a session names `yesmerge:<the skill>`.
  The install links each skill into `~/.codex/skills/` and `~/.gemini/skills/` when the PATH of the
  install finds `codex` and `agy`.
- the prompts: one folder of `src/yesmerge/prompts/` for each kind of agent run, such as
  `reviewer/`, or for each text that YesMerge writes, such as an issue body. The docstring of
  `src/yesmerge/prompts/__init__.py` lists the folders.

## The records

GitHub holds the work. The database at `~/.local/state/yesmerge/yesmerge.db` holds YesMerge's own
facts. The logs hold what happened.

GitHub issues and labels:

- `backlog`: the issue of one task, which a worker builds.
- `escape` and `log-error`: the issue of an escape, and the issue that the health step files for
  the new error signatures of a log.
- `human-action`: a step that only the human can take. The runner starts no worker on it.
- `cleanup`: a cleanup that the task of a PR did not ask for.
- `hold`: an issue that the human held. The runner starts no worker on it.
- `urgent`: an issue that the runner pass starts before every other issue.
- `direction`: the issue of a direction check on one file.
- `vendor-check`: the issue of the week's check of the AI companies whose models the project uses,
  which the vendor step files.
- `release`: the issue of the week's release of a project, which the release step files.
- `tier:auto` and `tier:human`: the tier of a PR, which `yesmerge tier` moves.

Parent issues and plans:

- A parent issue holds the tasks of one plan as its GitHub sub-issues. The runner starts a worker
  only on an issue without sub-issues.
- `yesmerge backlog split` files the task block of a plan as sub-issues. `yesmerge deliver` does
  the same for each plan that a PR adds. The plan reader is `src/yesmerge/domain/plans.py`.
- The After line of an issue holds back its worker until each named item closes.
- The checkup issue, the backlog issue titled `Checkup of the project`, holds the human's picks of a
  checkup as its sub-issues. Its title sends its worker to the skill `project-checkup`, through the
  prompt `worker/checkup_issue.md`.
- The Forecast line of a sub-issue, `**Forecast:** <count> code lines`, holds the forecast
  size of the task in code lines, which the direction check reads.

Database tables, by group:

- projects: `projects`, one row per registered repository, with the project's runner switch, backlog
  switch and daily start cap on this machine, which `yesmerge project set` changes.
- work: `work_items` holds the work items, and `leases` holds the leases.
- runner: `launch_notes` holds the launch notes. `launch_blocks` holds each span of time in which
  the runner held back its launches, with the cause, such as low memory or `offline`, a Mac without
  the internet.
- the human: `notice_clocks` holds when YesMerge last sent the notice of each item that waits for
  the human. `approvals` and `issue_approvals` hold the human's yes and hold of a PR and of an
  issue. `human_answers` holds each answer of the human that `yesmerge answer` posted for a worker.
- tiers: `tier_changes`, the first tier of a PR and every later move.
- checks: `evidence_checks` holds the results of the checks at a head, and
  `complexity_checkpoints` holds the complexity measurements.
- review: `review_runs` and `review_findings`, the reviewer runs and their findings.
- direction: `challenges` holds each run of the direction check that answered, such as a
  challenger, an inventor or a judge. `failed_challenge_runs` holds each such run that failed. The
  judge's ranked list of `yesmerge challenge designs` lives in `judged_reports`, each report that a
  judge read with the counts of its claims, `ranked_entries`, each entry of the list, and
  `ranked_entry_reports`, each report that proposed an entry, with the place that the report gave
  the entry. `ranked_choices` holds the entry of a judge's list that the human chose, which
  `yesmerge challenge close` and `yesmerge challenge choice` record. `shadow_rankings` holds the
  report and the first entry of each shadow run of the designs, beside the judge's row of its case.
- delivery: `deliveries` holds each delivery. `escapes` holds the escape line of each PR that
  repairs an escape.
- guard: `guard_confirmations`, each warning of the guard and its confirmation.
- usage: `usage_samples`, `usage_attributions` and `usage_cursors`, the subscription's usage and
  the tokens of each work item.
- health: `health_signatures`, `health_signature_days` and `health_cursors`, the error signatures
  of a project's logs with the repository and the number of each signature's issue, and the newest
  week of each weekly issue.
- cache: `obs_github`, the cached GitHub answers, which the human can delete at any time.
  `src/yesmerge/services/github_cache.py` reads and writes it.

Logs: one JSON line per event in `~/.local/state/yesmerge/logs/<the log's name>-<year>-<month>.jsonl`,
such as the log `guard`. The scheduled jobs write their own output logs in the same folder.
`src/yesmerge/store/logs.py` writes the logs. The key `sources` of `[health]` of YesMerge's own
`yesmerge.toml` names the logs that the health step reads. The log `tool-runs` holds one line for
each long run of the wrappers of `src/yesmerge/origins/command.py` and
`src/yesmerge/project/commands.py`, such as a reviewer run, and for each timeout and each kill by a
signal of a short call, such as a call of `gh`. `src/yesmerge/store/tool_runs.py` writes it. The
Usage tab of the dashboard reads it to draw the checks and the steps of each task. The log
`quarantine-flags` holds one line for each quarantine flag that the start check of an agent CLI
removed from a program file of the CLI, and for each such file that failed its signature check.
`src/yesmerge/store/quarantine_flags.py` writes it. The log `heartbeat-stalls` holds one line for
each heartbeat of a long job whose log stayed unchanged for two heartbeats while the job still ran.
`src/yesmerge/cli/heartbeat.py` writes it. The log `checkup-picks` holds one line at INFO for each
finding of a checkup, with the keys `repo`, `issue`, `finding`, `title`, `dimension`, `kind` and
`picked` beside `at` and `level`. `src/yesmerge/cli/checkup_picks.py` writes it. A rerun writes each line again, so a reader
keeps the newest line of each `repo`, `issue` and `finding`. The log `claude-files` holds one line for each file
that `yesmerge claude-file write` wrote, at WARNING, so the health step counts the writes. The log
`github-apps` holds one line at WARNING for each renewal of a GitHub App's token that kept the live
token, because GitHub gave no answer. `src/yesmerge/origins/github_app_token.py` writes it. The log
`dropped-github-items` holds one line at WARNING for each item, such as a comment or an issue of a
list, that a read of `src/yesmerge/origins/github.py` dropped because its author has an untrusted
role. The line names the read, the item's number or id, and the number of the PR or the issue whose
items the read lists. It also names the author's login and role.
`src/yesmerge/store/dropped_github_items.py` writes it. The log `masked-github-texts` holds one line
at WARNING for each text that `src/yesmerge/origins/github.py` masked before a write to a public
repository. A write that GitHub then refuses keeps its line. The line names the write, its issue, PR
or comment, and the label of each masked term, never the term. `src/yesmerge/store/masked_github_texts.py` writes it.

Pace of the GitHub writes: the writes of `src/yesmerge/origins/github.py` run one after another for
all processes of one home folder, each at least one second after the one before it ended. `paced_write` of
`src/yesmerge/store/github_write_pace.py` holds the lock file
`~/.local/state/yesmerge/github-writes.lock` for each write, whatever database the process uses. A
`gh` command that an agent runs itself does not wait.

Slots: a slot caps how many jobs of one kind run at once on the machine, such as the sessions of a
rule test. `src/yesmerge/store/slot_locks.py` holds those slots. The machine has one test slot for
full runs of `[checks] tests`, the lock file `test-slots/tests.lock` beside the database file.
`src/yesmerge/cli/test_slots.py` holds it. The runs that wait for the test slot queue in the folder
`test-slots/queue/`, one locked ticket per run, and the merge-result rerun of `yesmerge deliver`
goes before each waiting run of `yesmerge evidence run`. A waiting run prints its place in the
queue. The run in the slot writes its holder line into the lock file: its program, its PR, its
checkout, its process id and its start time. A run that waits 60 minutes for the slot fails, and
its error names the holder line. A run that waited one second or longer for the test slot writes
the wait to the log of tool runs, and the strips of the add-on `insights` draw the wait as an
outline.

## The scheduled jobs

`yesmerge service install` writes these jobs, under launchd on macOS, under systemd on Linux
and WSL2, and under the Task Scheduler on Windows. The names below are the jobs' launchd labels.
Under systemd, the job `runner` is the user units `yesmerge-runner.service` and
`yesmerge-runner.timer`. Under the Task Scheduler, it is the task `\YesMerge\runner`, which runs
only while the user is signed in. Under both, the variable `YESMERGE_JOB` names the job in its
process. In WSL2, `service install` also registers the task `\YesMerge\wsl-<the distribution>` of
the Task Scheduler of Windows, which keeps the distribution running, as `keep_running` of
`src/yesmerge/origins/wsl.py` says. Add a recurring task as a step of the runner pass, such as the health step,
in place of a new job.

- `com.yesmerge.runner`: `yesmerge runner pass` every 300 seconds, in
  `src/yesmerge/cli/runner_pass.py`. The pass first runs the connection check of
  `src/yesmerge/origins/connection.py`. While the Mac has no internet, the pass holds the block
  `offline` open, and runs only the steps without the network: the tailer, the job check, the
  footprint log, the cache prune and the heartbeat. Online, the pass takes these
  steps, in this order:
  1. The sweep ends each lease whose session has ended, and gives each open PR a work item.
  2. The pass reads the limits of
     the Codex subscription and of each group of models of the Gemini subscription, and stores the
     tokens of each work item. The job check of a pass of this job logs to the log `runner-errors` each
     job of this list that the scheduler has not loaded, each job without a running process whose last
     run failed, an always-on job without a running process, and a backup job that wrote no copy
     for two days. While the install marker of a release stands, the job check logs nothing,
     because the install pauses the jobs.
  3. When a worker fails on its sign-in token, the pass holds back the launches of every project
     until the sign-in check of the workers passes. The pass then stops the background host of the
     Claude CLI and keeps its sessions, because a worker gets the environment of the host, not of its
     `claude --bg` call. Each call also gives its worker the variables of the machine's and the
     project's environment files, the token among them, in the `env` of a settings file of its own.
     The pass then stops each wedged worker and each worker that sat idle too long. While the
     project's backlog switch is on, the pass also files a new issue in place of each open backlog
     issue whose PR merged, in `src/yesmerge/cli/replacement.py`.
  4. Before its first launch, the pass takes a usage sample, the Claude subscription's usage at
     this moment, from one Haiku turn of `claude -p`. The sample of a headless run, such as a
     reviewer run, holds back that turn by the sampler's shortest gap, as the sampler's own row does. The pass starts a worker on each open PR that
     no session holds. While the project's backlog switch is on, the pass also starts one backlog
     issue.
  5. The supervisor step, the health step, the vendor step, the release step and the reviewer step
     run. The reviewer
     step sends a notice when a reviewer vendor failed on more than a quarter of its runs in the
     last 24 hours.
- `com.yesmerge.dashboard`: `yesmerge dashboard serve`, always on. Its watchdog restarts the runner
  job when no pass ended in time.
- `com.yesmerge.backup`: `yesmerge backup` every day at 03:00.

## The commands

Each line names a command group, what to use the group for, and each action of the group.
`yesmerge <command> <action> --help` lists the arguments of an action.

Commands a worker calls:

- `yesmerge work`: `start` claims a branch and readies its worktree, and `close` closes the work
  item.
- `yesmerge backlog`: `file` opens an issue, `after` names what the issue waits for, and
  `not-before` sets the time from which the runner can start the issue. `split` files a task block
  as sub-issues, `seen` records that the problem of the issue happened again, and `drop` closes
  the issue as not planned. `done` closes an issue of the human's step as completed, in any
  registered project. `picks` logs each finding of a checkup and whether the human picked it.
- `yesmerge evidence`: `run` runs the checks of a PR and records them, `record stage_d` records
  stage D, and `show` prints the checks at a head. At a head that changes only comment lines, blank
  lines and docstrings of Python files since an earlier head with passed tests, `run` runs only
  pre-commit. It then records the tests result of the earlier head at the new head.
  `src/yesmerge/domain/code_change.py` decides which changes keep the code.
  A test that searches the source of a Python file searches what `code_change.code_tree` returns:
  the syntax tree of the file without comments and without the docstrings that hold no doctest.
- `yesmerge complexity`: `checkpoint` measures the complexity of a head, and `fix` measures one
  review fix. `delta`, `report` and `summary` print the measurements of a PR.
- `yesmerge review`: `launch` runs a round, and `record` stores one reviewer run and its findings.
  `transcript` gives a later round the earlier findings, and `status` says whether a reviewer run
  finished. `later-reviewer` picks the model of a later round, and `reviewer-settings` prints the
  path of the settings file. `fill-places` fills the file and the line of each older finding from
  its comment. `replay` runs round 1 again on merged PRs, posts nothing, and writes the findings under
  ids that hide the reviewer, for a blind comparison of reviewers.
- `yesmerge challenge`: `pr` and `file` start the direction check, and `close` closes a direction
  issue. `list` prints the earlier keep answers of a file. `designs` starts the inventors and the
  judge, and `choice` records the entry of the judge's list that the human chose. `rule` runs a
  rule test, and `suite` runs the cases of the rule test.
- `yesmerge tier`: `demote`, `promote` and `show` move and print the tier of a PR. `set` sets the
  tier, and only the human runs it.
- `yesmerge gate`: `check` prints the checks of the gate for a PR.
- `yesmerge deliver`, `yesmerge complete` and `yesmerge resolve`: `deliver` merges a PR through the
  gate. `complete` closes its delivery when the change works in production. `resolve` closes a
  failed delivery with its cause, and files the commands of "After the merge" as `human-action`
  sub-issues of the branch's issue for a delivery whose probes have not passed. The issue of the
  branch stays open until its last sub-issue closes. The commands become issues without a parent when
  that issue is closed.
- `yesmerge approve`, `yesmerge hold` and `yesmerge approval`: record the human's yes and hold.
  `approval show` prints whether a PR still has the human's yes.
- `yesmerge answer`: posts the human's answer to a worker's decision brief on an issue or a PR of
  any registered project, with the quote check of `yesmerge approve`, and records the comment, which
  `yesmerge comments` then marks as the human's words. A launch then takes over the worker that rests
  at the answered stop.
- `yesmerge comments`: prints an issue or a PR with its body and only the comments and the reviews
  of the repository's owner, members and collaborators, each with its link. The guard sends a `gh`
  read of comments or reviews here. The GitHub origin keeps only the text of these authors, except
  in the titles of the history tab. Its lists of the backlog, of a label's issues and of the open
  PRs leave out a stranger's item, so a runner pass never picks a stranger's issue or PR from them.
  The list of sub-issues, the list of open items and the read of one issue or PR keep a stranger's
  item, with a note in place of its title, and of its body where the read gives one.
- `yesmerge confirm`: gives the reason for a command that the guard warned on.
- `yesmerge heartbeat`: waits for a long job, and prints the newest line of its log, and a stall
  when the log stayed unchanged for two heartbeats.
- `yesmerge links`: `check` prints each markdown link of a message that leads nowhere in the Claude
  app, such as a file only on a branch or a path that starts with `~`.
- `yesmerge config`: `set` changes one key of the machine config, in place of a write of the file,
  which the guard refuses. The command validates the change, keeps a backup of the file and sends the
  human a notice. `worker-token` runs `claude setup-token` in the human's own terminal, and writes its
  token into the worker environment file, so that the token passes through no chat. `notices` reads
  the ntfy topic and each Slack webhook from a hidden prompt in the human's own terminal, sends a test
  notice to each, and writes the machine's notices file when every test notice went out.
- `yesmerge claude-file`: `write` writes `.pre-commit-config.yaml`, a file below `.github/`, or a
  skill, a command or a subagent below `.claude/` in the worktree of a feature branch, for a worker
  whose own write Claude Code refuses. The rules of the write live in
  `src/yesmerge/domain/claude_files.py`.
- `yesmerge note`: `put` writes a launch note, and `show` and `list` print the launch notes.
  `settle` and `clear` remove launch notes, and only the human runs `clear`.
- `yesmerge attention`: `notify` sends the notice of an item that waits for the human.

Commands of the runner and the jobs:

- `yesmerge runner`: `pass` runs one pass, and `launch` starts one worker now.
- `yesmerge lease`: `bind` writes the session id of a new worker onto its lease, `end` gives this
  session's lease back, and `sweep` runs the sweep alone.
- `yesmerge takeover`: stops the holder of a branch and takes its lease.
- `yesmerge usage`: `usage sample` takes a usage sample, `show` and `allowance` print the samples and the
  week's allowance, and `attribute` stores the tokens of each work item.
- `yesmerge hook`: `guard`, `stop`, `session-start`, `session-end` and `message-display` are the Claude Code hooks.
- `yesmerge health`: `contract-tests` runs the tests of the outside systems that YesMerge reads, such as GitHub, and
  `agent-cli-upgrades` and `agent-cli-sign-ins` upgrade the agent CLIs, such as Codex, and run one
  headless prompt on each. `public-texts` scans the new texts of a public repository once a day for a
  private name, the home folder and a secret. With `--replace`, it writes a mask in their place, and
  files the list of the old versions for the human in the private issue repository. `repository-traffic`
  copies the GitHub traffic of a repository into the log `repository-traffic` once a week, with a token
  of its own that has only the permission `administration: read`.
- `yesmerge backup`: the daily copy of the database, which also trims the output logs of the
  scheduled jobs. With `--to`, it writes one copy to a file that the caller names, and nothing else.
- `yesmerge dashboard`: `serve` serves the dashboard.
- `yesmerge service`: `service install` and `service uninstall` load and remove the scheduled jobs.

Commands that read, print or set up:

- `yesmerge board` and `yesmerge inbox`: `yesmerge board` prints the state of every task and PR,
  and `yesmerge inbox` prints what waits for the human. `yesmerge inbox --json` of
  `src/yesmerge/cli/inbox.py` prints the tasks of the dashboard's group Needs you as JSON, of one
  project or with `--all` of every project. It builds them by the dashboard's own functions. It
  reads the current project's board with `project_board`, or with `--all` every board with
  `every_project_board`, both of `src/yesmerge/dashboard/board.py`. Then it calls `with_page_reads`
  of the same file, and `project_rows` and `board_page` of `src/yesmerge/dashboard/tasks.py`.
  `src/yesmerge/cli/inbox_tree.py` writes the same tasks as the markdown tree of
  `yesmerge inbox --tree`.
  `yesmerge inbox open <task>` opens the session of one task in the Claude app, or prints its
  `claude --resume` command. The command and the dashboard's server share
  `src/yesmerge/cli/session_open.py`, which finds the newest session of a branch, refuses the open
  while another interactive session works in the branch's worktree, and stops a session's live worker.
  The skill `needs-me` shows the tree to the human in a session, opens the session of the task that the
  human picks, and turns on its Remote Control with a tool of the Claude desktop app.
- `yesmerge awaiting` and `yesmerge deliveries`: print the delivery that blocks the next merge, and
  every delivery of the project.
- `yesmerge history`, `yesmerge escapes`, `yesmerge confirmations` and `yesmerge sessions`: closed
  work, escapes, the confirmed warnings of the guard, live sessions. `yesmerge escapes trace` prints the review rounds, the findings and the blame of the
  lines behind one escape. `yesmerge escapes classify` writes the review class of rows whose escape
  line names none.
- `yesmerge sql`: one read-only SQL statement over the database.
- `yesmerge terms`: the glossary, each term of the *Terms* sections of the instructions and of
  this file.
- `yesmerge version`, `yesmerge model` and `yesmerge doctor`: print the installed version, print
  the model of a role, and check the setup of YesMerge and of a project.
- `yesmerge github-app`: `add` checks on GitHub a GitHub App that an owner of repositories installed,
  and stores it in place of the owner's earlier App.
- `yesmerge init`: writes `yesmerge.toml`, `.claude/settings.json`, `CLAUDE.md` and `AGENTS.md`
  into a new project, and merges the last three into the files of an existing project.
- `yesmerge project`: `add` installs the Claude Code plugin in a repository's primary checkout
  and registers the repository. `list` lists the registered repositories with their values on this
  machine, and `set` changes the runner switch, the backlog switch or the daily cap of one of them.
  `worktrees-entry` adds the project's worktrees folder to the additional directories of the Claude
  Code user settings, and runs only in the human's own terminal. `trial` is the readiness trial of
  `src/yesmerge/cli/readiness_trial.py`: it runs each `[setup]` step and each `[checks]` command twice in
  a new worktree, as a worker runs them, then runs the coverage probe, which tests whether the
  coverage report lists a new source file that no test loads. It stores the result that
  `yesmerge doctor --project` reads as a setup step and for the warning of the probe.
- `yesmerge sample`: `create` writes the sample project of `src/yesmerge/project/templates/sample/`,
  a small task list, into a new git repository, and `issues` files its two backlog issues: a small
  fix and a schema migration. `create --language go` writes the Go sample of
  `src/yesmerge/project/templates/sample_go/`, whose `issues` are the four scenario issues of the
  platform tests.
- `yesmerge standards`: `install` writes the instructions below the home folder, and `link` prints
  the markdown link of a named place of the instructions.
- `yesmerge uninstall`: lists what YesMerge wrote on the machine, and removes it with `--yes`. Only
  the human runs `yesmerge uninstall --yes`.
- `yesmerge upgrade`: `<version>` installs a newer release from PyPI, on native Windows at the next
  sign-in or at once with `--now`, `--from-cache` is the install of the Windows sign-in task, `--check`
  writes the newest release into the upgrade state file, `--later` stops the offer for some days, and
  `--pin` moves the marketplace `yesmerge` to the release tag of the program, and installs the plugin
  of that tag again at each scope where it was installed.

## Terms

- lease: the record of the one session that holds a branch at a time.
- work item: the record of one branch of one project, from the start of the work to its close by
  `yesmerge work close`.
- launch note: the record of why the runner did not start a worker on a branch.
- round: one review of one PR head by the reviewer runs of one `--review-number`.
- reviewer run: one session of the Claude, the Codex or the Gemini reviewer of a round on one PR
  head, other than the run of the reuse reviewer.
- task block: the list of the tasks of a plan, one fenced `yaml` block under the heading
  `## Tasks`, in the form that `yesmerge backlog split --help` shows.
- output style: a file whose text Claude Code adds to the system prompt of a session.
- wedged worker: a worker in a turn that runs no job, such as a Bash call, and whose session has
  been silent for the time that `STALL` of `src/yesmerge/domain/wedge.py` sets.
- the guard: the hook `yesmerge hook guard`, which judges each command of a session before the
  command runs.
- After line: the line `**After:**` of an issue body, such as `**After:** #12, #15`, which names
  the items that the issue waits for.
- error signature: an error line of a log without its paths, ids and numbers, such as
  `api: cannot open <path> after <n> tries`.
- direction check: a challenger's keep or change on the direction of a PR or a file. A signal
  starts the check, a measured event such as `failed-fixes` at the third failed fix of one failure.
- supervisor step: the step of the pass that gives every branch a state, such as `stuck delivery`,
  and runs the state's action or sends its notice.
- health step: the step of the pass that reads the project's logs into error signatures, files one
  `log-error` issue for the new error signatures, and once a week files the direction issues of the
  signal `repeated-problems` of the week before.
- vendor step: the step of the pass, after the health step, that files the weekly `vendor-check`
  issue of each project whose `yesmerge.toml` holds a `[vendors]` section. The issue's worker writes the
  week's vendor report, `~/.local/share/yesmerge/vendor-reports/<owner>/<repo>/<report Sunday>.md`.
- release step: the step of the pass, after the vendor step, that files the weekly `release` issue of
  each project whose `yesmerge.toml` holds a `[release]` section. Its worker follows the document
  that `[release] steps` names, which is `docs/releasing.md` in this repository.
