# How the gate, the guard and an approval decide

This page is for the human. The page explains three decisions of YesMerge: whether a PR may merge,
whether a command of a session may run, and which PRs a yes of the human covers.
The cycle standard says what an agent does. This page says what the code
decides, and names the code that decides each part.

The page copies no list that the code defines. Each section names the constant, the function or the
command that holds the list instead. Read the list there.

## The gate

`yesmerge gate check <pr>` prints one line per check, then the verdict at the PR's head. A PR merges
only when every check passes. `yesmerge deliver <pr>` runs the same checks before the merge.

- `src/yesmerge/cli/gate.py` reads the facts of the PR and runs the checks. The tuple `_CHECKS`
  of that file holds the checks after `tier_history`, in the order of the table.
- `src/yesmerge/domain/gate.py` holds one function per check. Each function takes its facts as
  arguments and returns a pass or a fail with a detail.
- A check whose read of GitHub, git or the database fails, fails with the error as its detail.
  `_outcome` of `src/yesmerge/cli/gate.py` makes that rule.
- `evaluate` of `src/yesmerge/cli/gate.py` runs `tier_history` first. A PR without a tier runs no
  other check.

### The tier that a check reads

Most checks read the PR's tier, the effective tier of its work item in the table `tier_changes`.
The checks `checkpoint`, `escalations_answered` and `direction` read the tier that `checked_tier`
of `src/yesmerge/cli/gate.py` gives instead:

- A tier-auto PR is read at tier auto.
- A tier-human PR whose every item a yes on an issue covers is read at tier auto too. No human read
  that PR, so the PR passes the checks of a tier-auto PR.
- Every other tier-human PR is read at tier human, and these three checks pass without reading a
  fact, since the human's yes on the PR answers them.

### Each check

| Check | What fails the check | The code |
|---|---|---|
| `tier_history` | a PR without a tier. The detail gives the first tier of the work item, the effective tier, the path of moves and the cause of a promotion. | `tier_history` of `domain/gate.py` |
| `intake_line` | a first line of the PR body that is no tier line of the work item's first tier | `intake_line` of `domain/gate.py`, `intake_problem` of `domain/intake.py` |
| `escape_line` | an escape PR without an escape line, a line that does not parse, or a line that names a PR that is not merged | `escape_line_check` of `domain/escapes.py` |
| `checkpoint` | read at tier auto, a PR that changes a `.py` file and holds no complexity checkpoint at its head, measured from its merge base with the default branch. A project whose `yesmerge.toml` has no `[complexity]` table needs no checkpoint. A tier-auto PR also fails on a binary file that it adds or modifies while item 11, "a binary file", is at `human`; the detail then prints the `yesmerge tier demote` command. A tier-human PR read at tier auto passes with a binary file. | `checkpoint` of `domain/gate.py` |
| `protected_paths` | at tier auto, a change to a protected path that is no small change, or a change to `yesmerge.toml` or to one of its protecting keys. The small-change check's `small` at the signal `protected-change` makes a markdown change of any size small. | `answered_protected_paths` of `domain/gate.py`, `protected_changes` of `domain/protected_paths.py` |
| `review_clean` | at every tier, an unresolved review thread whose first comment holds `must-fix` | `review_clean` of `domain/gate.py` |
| `escalations_answered` | at tier auto, an escalated finding of stage E without a challenger's answer that lets the PR merge | `escalations_answered` of `domain/gate.py` |
| `direction` | at tier auto, an event of a signal of the direction check without an answer that lets the PR merge | `direction` of `domain/gate.py`. `DIRECTION_CHECK_SIGNALS` of `domain/direction.py` names the signals. |
| `approval` | a hold of the PR or of an issue above the PR, at every tier. At tier human, also a missing yes that covers the PR. The section *An approval* of this page says which yes covers a PR. | `approval` of `domain/gate.py` |
| `evidence` | a PR that is not documentation-only and lacks a passed record of pre-commit, of the tests and of stage D at its head, or whose tests ran another command than `[checks] tests` of `yesmerge.toml`, or recorded a changed-line coverage below `[checks] min_changed_line_coverage` | `evidence` of `domain/gate.py`, `evidence_verdict` of `domain/evidence.py`, `is_documentation_only` of `domain/tiers.py` |
| `ci_jobs` | a job of `[checks] ci_jobs` of `yesmerge.toml` without a run at the PR's head, or with a run that did not end green, such as a skipped run or one that still runs. Each run of a matrix job counts, such as `tests (ubuntu-latest)`. A project that names no job passes. | `ci_jobs` of `domain/gate.py` |
| `manifest` | a plan document that the PR adds in `[project] plans_dir` with a task block that the plan reader refuses | `manifest` of `domain/gate.py`, `added_plans` of `domain/plans.py` |
| `migrations` | a PR that carries a migration file while the open delivery of another PR has not applied its own migration files | `migrations` of `domain/gate.py`, `owes_migration` of `domain/deliveries.py` |
| `mergeable` | a PR that targets another branch than the default branch, or is closed, a draft, in conflict with the default branch, or of a mergeability that GitHub has not settled. The check also fails a PR whose merge a rule of the default branch blocks, such as a required check of a ruleset. It fails a PR that a rule needs up to date with the default branch too. The board counts an unsettled mergeability as a pass. | `mergeable` of `domain/gate.py` |
| `previous_delivery` | the open delivery of another PR that is merged and whose probes have not passed | `previous_delivery` of `domain/gate.py`, `is_blocking` of `domain/deliveries.py` |

Every path in the table's column "The code" is under `src/yesmerge/`.

A documentation-only PR is a PR whose every changed file is an added, modified or removed `.md`
file under `docs/`, outside each path of `[checks] tested_documents` of `yesmerge.toml`.
`is_documentation_only` of `src/yesmerge/domain/tiers.py` decides it. A rename makes a PR not
documentation-only. The setting names the documents that a test reads, such as
`docs/architecture.md`, so that a PR that changes such a document runs its tests.

## The guard

The guard is the Claude Code hook `yesmerge hook guard`, which judges each tool call of a session
before the call runs. `src/yesmerge/hooks/guard.py` reads the call and the facts, and the functions
of `src/yesmerge/domain/guard/` hold the rules.

### The three verdicts

The guard gives each call one of three verdicts. `Verdict` of
`src/yesmerge/domain/guard/verdicts.py` holds the verdict.

- An allow lets the call run.
- A warning stops the call and prints a code, in blocking mode. The session runs
  `yesmerge confirm <code> --reason "<why the task needs the call>"`. The guard then lets one repeat
  of the same call by the same session run. `CONFIRMATION_WINDOW` of `src/yesmerge/models/guard.py`
  sets how long the code takes a confirmation, and how long the confirmed repeat may wait.
- A refusal stops the call in every mode. No session can lift a refusal, so only the human runs a
  refused command.

The mode is `guard_mode` of the machine's settings file, `~/.config/yesmerge/config.toml`. In the
mode `blocking`, the default, a warning stops the call until the session confirms the warning. In
the mode `advisory`, the guard logs a warning and lets the call run. `refuses` of
`src/yesmerge/domain/guard/verdicts.py` decides whether a verdict stops the call in a mode.

### How the guard judges a call

- `judge_call` of `src/yesmerge/domain/guard/__init__.py` judges a shell call of the tools in
  `COMMAND_TOOLS` and a file write of the tools in `FILE_TOOLS`. The guard allows a call of every
  other tool.
- `judge_command` splits a shell command into simple commands. The guard judges each simple command
  in the folder where the simple command runs, so a `cd` moves the folder for the parts after it.
- `_judge_simple` runs every rule on one simple command. The list of rules in that function is the
  list of the guard's rules for a shell command.
- `strongest` of `verdicts.py` picks the strongest verdict. A refusal beats a warning, and a warning
  beats an allow. A warning that wins names the rules of the other warnings of the call, and one
  confirmation covers all of them.
- A simple command that holds `--help` draws no warning. The refusing rules still judge the command.
- The guard allows a command that it cannot split into words, and logs the allow under the rule
  `guard-unread`.
- The guard allows at once a call in a folder of no registered project.
- The guard allows a call when the guard itself fails, and logs the failure. The guard fails open
  on purpose, so that a bug of the guard does not stop every session. One exception holds: when
  another writer's lock keeps the guard from writing the row of a call that the guard already
  stopped, the call stays stopped.

Each verdict that names a rule goes to the log `guard`, under
`~/.local/state/yesmerge/logs/`. The table `guard_confirmations` holds each warning of blocking mode
and its confirmation.

### The rules

Each file of `src/yesmerge/domain/guard/` holds one group of rules. The name of a rule is the
constant or the string that the rule passes to `warn` or `refuse`.

| File | What its rules judge |
|---|---|
| `paths.py` | writes to a protected path of `[guard] protected_paths` on the default branch or a detached head, to a path of `[guard] primary_checkout_live_paths` in the primary checkout, to a launchd agent, and to the `.git` entry of a checkout |
| `git_and_github.py` | a commit or a push to the default branch, a forced push of another branch than the checkout's own, a merge outside `yesmerge deliver`, and a by-hand change of a tier label |
| `production.py` | a command that reaches production as the owner role, a production migration, a write to the production database, a drop of the production database and a destructive docker command, as `[guard.production]` of `yesmerge.toml` names them. A production read, a command of `[guard.production] read_commands`, gets no warning of these rules |
| `state.py` | a write to YesMerge's records or to the installed tool, a deletion of a folder that holds the records, the transcripts or a path of `[guard.state] paths`, an edit that removes the guard's entry from the Claude Code settings or disables the plugin in a project's settings, a `claude plugin` command that disables or removes the plugin, an install of a YesMerge build that is not a release of the source the installed tool came from, such as a git tag or PyPI, an `sqlite3` write to the live database, and a request to the dashboard's approve route |
| `scheduled_jobs.py` | a `schtasks` or a PowerShell command that replaces, changes or deletes a scheduled job of YesMerge in the Task Scheduler of Windows, a `launchctl` command that unloads or disables such a job of launchd, and a `systemctl --user` command that stops, disables or masks such a job of systemd |
| `__init__.py` | `lease_held`: a write into a branch whose lease another session holds while that session is in a turn, or while the session list cannot be read |

`[guard]` of `yesmerge.toml` gives the project's own values to these rules. `GuardSection` of
`src/yesmerge/models/guard.py` defines the table. The general rules apply whatever the table says.

## An approval

The human's yes and hold live in two tables. `approvals` holds the rows of a PR, and
`issue_approvals` holds the rows of an issue. `yesmerge approve` and `yesmerge hold` write them.

### The recording of a yes

`yesmerge approve` records a yes only when the quote is a whole message that the human typed.
`matching_messages`, `split_by_place` and `the_quoted_message` of
`src/yesmerge/domain/approvals.py` decide:

- The quote must equal the whole message, with each run of whitespace read as one space.
- The message must be said within `QUOTE_WINDOW` before the recording.
- A message that the transcript of the calling session holds counts, whatever its folder. The
  transcript of a forked session also holds the messages that it copied from the first session.
- A message of another session counts only in a folder of a checkout of the command's projects. This
  rule stops an agent from using a yes that the human gave in an unrelated project. The refusal of
  such a message names its folder.
- A message of a background session never counts as the human's words.
- When the words match several messages of the human, the command refuses and lists each message,
  and `--said-at` names one.

### What decides a PR's approval

`approval_resolution` of `src/yesmerge/domain/approvals.py` decides from the PR's own rows and from
the newest row of each issue above the PR. The rows decide in this order:

1. A hold of the PR itself.
2. A hold of any issue of the walk.
3. The PR's own yes.
4. The yes of the nearest issue of the walk whose yes covers one item or more.
5. Nothing, when no row of the four kinds above exists.

The newest row of the PR decides whether the PR's own yes or hold stands. A later yes lifts a hold.

### The walk up the parents

`walked_issues` of `src/yesmerge/domain/approvals.py` walks the issues above a PR of a branch
`backlog/<n>`. `resolution_of` of `src/yesmerge/cli/approvals.py` starts the walk.

- The walk starts at issue n and follows each GitHub parent issue, nearest first.
- The walk follows a parent into the repository of any registered YesMerge project.
- The walk stops at a parent in any other repository, at an issue without a parent, and at an issue
  already walked.
- A PR of a branch of another name has no walk, so only the PR's own rows decide.
- The gate's merge decision and the delivery read every issue of the walk live from GitHub. The
  board reads the walk through its cache.

### What a yes on a PR covers

The check `approval` of the gate passes a tier-human PR on its own yes, as `_own_yes` of
`src/yesmerge/domain/gate.py` decides:

- The yes names the head that the human approved.
- The yes stands at that head and at every later head.
- The yes stops standing when an answer `change` of the challenger was recorded after the human
  said the yes. The table `challenges` holds the time of each answer.
- The yes stops standing when a migration file that the PR carries changed since the approved head.
  `[deliver] migrations` of `yesmerge.toml` gives the glob of the migration files.

A tier-auto PR needs no yes. A hold fails the check at every tier.

### What a yes on an issue covers

A yes on an issue covers items of the tier-human list.

- `APPROVABLE_ITEMS` of `src/yesmerge/domain/approvals.py` lists the built-in items that a yes on
  an issue may cover. Only the human's yes on the PR settles every other built-in item.
- `DEFAULT_ITEMS` of the same file lists the items that every yes through `yesmerge approve --issue`
  covers.
- `BUILT_IN_ITEMS` of `src/yesmerge/domain/human_list.py` gives each item's coverage, from which the
  two lists come.
- A yes on an issue that covers one item or more covers every own item of the effective list.
- `yesmerge approve --help` prints `DEFAULT_ITEMS` and the item of each flag that adds an item.
- `--include-destructive` adds item 6 and `--include-secrets` adds item 7, the two items that a yes
  covers only when named. `NAMED_ITEM_FLAGS` of `src/yesmerge/domain/approvals.py` maps each flag to
  its item.

`approval_items` of `src/yesmerge/domain/gate.py` gives the built-in items at `human` that a PR
matches, in the effective list of the project:

- the item that the PR's tier line quotes, when it is a built-in item,
- item 5, "schema migrations, backfills and other one-off writes to production data", when the PR
  carries a migration file,
- item 6, "destructive or irreversible operations", when the PR body's section "After the merge"
  holds the mark `(destructive)` or a command with `DROP TABLE`, `DROP DATABASE`, `DROP SCHEMA`,
  `DROP COLUMN`, `DELETE FROM` or `TRUNCATE`,
- item 8, "the process documents and the protecting keys of `yesmerge.toml`", when the PR changes a
  protected path, even by a small change,
- item 11, "a binary file", when the PR adds or modifies a binary file.

`_issue_yes` of `src/yesmerge/domain/gate.py` passes the PR when the yes on the issue covers every
item of the PR. A PR whose tier line quotes no item, quotes an item at `auto`, or quotes an item that
only the PR's own yes settles, needs a yes of its own.

### When the gate reads the approval again

`yesmerge deliver` runs the check `approval` once more right before the merge, with the tier and
the rows read again. `_read_the_approval_again` of `src/yesmerge/cli/deliver.py` makes that read. A
hold that the human recorded during the delivery, or a parent issue that moved during the delivery,
then stops the merge.

## Terms

- PR: a GitHub pull request.
- the human: the person who directs the agents of a project and approves their work.
- tier: the label of a PR that says whether the PR merges without the human, at tier auto, or waits
  for the human's yes, at tier human.
- tier-human list: the list of items that put a PR at tier human. `BUILT_IN_ITEMS` of
  `src/yesmerge/domain/human_list.py` holds the built-in items, and `yesmerge doctor --project .`
  prints the effective list of a project.
- effective list: the items of the tier-human list with their values for one project, built from
  the table of built-in items, the machine config and `yesmerge.toml`.
- own item: an item that a user adds to the tier-human list in `[tiers.human.own]`, numbered from
  12.
- tier line: the first line of a PR body, which names the PR's tier.
- work item: the database row of one branch of work, in the table `work_items`.
- escape PR: the PR of a branch `backlog/<n>` whose issue n has the label `escape` or `log-error`.
  YesMerge's health monitor gives the label `log-error` to each issue that it files for the error
  lines of a log.
- challenger: a new headless session that reads the pull request or the file on which a signal
  fired, and answers whether to keep its direction or to change it.
- signal: a measured event that can show that something is wrong in a pull request or in a file,
  such as three failed fixes of one failure.
- delivery: one merge of a PR by `yesmerge deliver`, from its start to its close by
  `yesmerge complete` or `yesmerge resolve`.
- protected path: a file whose path starts with a prefix of `[guard] protected_paths` of
  `yesmerge.toml`, or the file that `[review] coding_standards` names, except a file named
  `README.md` or `__init__.py`.
- small change: a change to a protected path that changes an existing `.md` file under a path of
  `[tiers] small_change_paths`, or the `.md` file that `[review] coding_standards` names outside
  `[guard] protected_paths`, and on which the small-change check answers `small`. A change is
  never small when it alters one of three things: when an agent asks the human, what the human
  approves, and which commands the guard lets an agent run.
- simple command: one command of a shell line, between the operators that join commands, such as
  `&&`, `|` and `;`.
- lease: the record of the one session that holds a branch at a time.
- blocking mode and advisory mode: the two values of `guard_mode`, which decide whether a warning
  of the guard stops the call.
