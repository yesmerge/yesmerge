# File the machine reports of a public project in a private repository: design

## Head

### Problem

On 2026-12-17, the first runner pass of the public repository yesmerge/yesmerge filed three public
issues: the vendor check #1, the weekly health report #2 and the health review #3. The leak check
found the home folder on 16 lines of #2 and on 2 lines of #3.

These issues describe the maintainer's machine. In the 30 days to 2026-12-17,
msoikis/devcycle received 19 health reviews, 4 vendor checks and 4 weekly health reports. 3 of the
19 health reviews named another project of the machine in the title. Each step files in the
project's own repository.

The daily scan of #3091 replaces a leaked name in a public text, but GitHub keeps the old version
readable. On 2026-12-18 the human asked for a list of these: "replace by code and ask me to delete old
versions". A public list would point a stranger to each leak.

### Proposal

The health step, the vendor step and the weekly-report step of a project file their issues in the
repository that a new key of the machine config, `[health] issue_repos`, names for the project.

- The key lives in the machine config, because a committed `yesmerge.toml` would publish the
  private owner, a line of the names file.
- A step refuses to file in a public repository other than the project's own.
- The task of the add-on maps yesmerge/yesmerge to msoikis/devcycle, which is private today. A
  later step moves the key when #3040 creates a new private repository. The cutover of #3039
  ends the health step, the vendor check and the weekly report of msoikis/devcycle itself.
- The private project's runner starts the worker of each moved issue in the private checkout. The
  worker runs each command on the public project from the public primary checkout.
- For a change of the code, that worker files a backlog issue of the public repository, without
  names of the machine. A public worker builds it. 16 of the 19 health reviews ended in a PR, so
  the move adds about 16 worker runs a month.
- The health review stays open until its public task closes, so a lasting error files no second
  review.
- The daily scan `public-texts` of #3091 replaces each private name, home folder and secret that it
  finds in a public text. Its health review, which asks for the cause of the leak, moves as every
  other review does. The scan also files one issue for the human in the issue repository, with the
  link of each text whose old version the human deletes on GitHub's page.

### Architecture

```mermaid
flowchart LR
  P[runner pass of the public project] -->|health, vendor and weekly-report steps| I[issue in the issue repository]
  I --> R[runner pass of the private project]
  R --> W[worker in the private checkout]
  W -->|cd to the public checkout: read the numbers, file a task| T[backlog issue of the public repository]
  T --> PW[public worker and its PR]
```

### New parts

- The key `[health] issue_repos` of the machine config, from the human's request for "a setting,
  such as [health] issue_repo, that names the private repository for them". The closest part,
  `[health]` of `yesmerge.toml`, is committed, so the leak check refuses the private owner's name
  there. `[supervisor] home_repository` names one repository for the whole machine.
- The column `issue_repo` of `health_signatures`. The row's `issue_number` comes closest, but a
  number cannot say its repository after the key changes.
- The line `Public task:` on a moved health review, and the close of the review by the health step.
  The closest part is a sub-issue, whose parent `close_a_finished_parent` closes. `yesmerge backlog
  file --parent` takes only a parent of the same repository. The parent also closes as completed when
  one of its tasks was dropped, while its error can log on.

### Size

Four tasks, about +275 net source lines, one migration that adds a column, no new table or service.

### Questions

1. Where does the worker of a moved issue run? Recommendation: in the private checkout, as
   *Proposal* says. The other choice: the public project's runner also starts workers on the issues
   of the issue repository, in the public checkout. That saves the 16 runs a month, but 33 calls in
   18 modules read issue n of a branch `backlog/<n>` from the project's own repository, and the
   numbers of two repositories collide. Confidence: likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | `[health] issue_repos` of the machine config maps a project's repository to its issue repository, each as `<owner>/<name>`. A project that the table leaves out files in its own repository. |
| S2 | Before each filing in an issue repository other than the project's own, the step reads whether the issue repository is private. On a public one, or on a failed read, the step files nothing and prints why. |
| S3 | The health step files each new health review in the issue repository. The vendor step and the weekly-report step file their weekly issues there. Each of these two steps lists its weekly issues there too. |
| S4 | Each row of `health_signatures` keeps the repository of its issue, from the filing on. Each later read, label and comment of the row's issue uses the row's repository. A row from before the change uses the project's own repository. The step groups and finds rows by the repository and the number together. |
| S5 | Each text that names a row's issue writes `<owner>/<name>#<n>` when the row's repository differs from the repository of the text. The urgent notice names the row's repository. |
| S6 | The weekly report's numbers read the issues with the label `log-error` and the issues with the label `human-action` in the project's repository and, when it differs, in the issue repository. |
| S7 | When the issue repository differs, the text of each of the three issues names the project's repository and primary checkout. Each `yesmerge` command of the text that reads or files the public project runs in the form `cd <the primary checkout> && <the command>`. |
| S8 | When the issue repository differs, the steps of a health review tell the worker to file each change of the code from the public checkout, with `--label escape`, in words without a name of the machine. The worker then posts on the health review one line `Public task: <owner>/<name>#<m>` per filed task, removes the label `backlog` from the review, and leaves the review open. |
| S9 | When the issue repository differs, the weekly report files each task on a memory file from the public checkout, without the quote of the memory file. The task names the place of the rule, its new text and the memory file's name. |
| S10 | The health step closes a moved health review, and its rows, only when every public task that the review names has closed: as completed when every task closed as completed, and as not planned otherwise. |
| S11 | When the issue repository differs, each command of a moved text names the repository that it acts on: the public one for a search or a filing of a task, and the issue repository for the close of the moved issue itself. The weekly report names the public task of an incident whose review moved, in place of the PR that closed the review. |
| S12 | After a scan that replaced one text or more, `yesmerge health public-texts --replace` files one issue with the label `human-action` in a private issue repository other than the scanned one. Without such a repository, or after a failed filing, the scan prints one ERROR line instead. The issue holds the link of each replaced text, the label of what it held, and the steps that delete an old version on GitHub's page. It never holds the original words. |

### 2. Parts

| Part | What the design does | Why |
|---|---|---|
| `MachineConfig` of `src/yesmerge/config/__init__.py` | adds `[health] issue_repos` | S1 |
| a new function `issue_repository(project)` of the machine config | returns the mapped repository, or `project.repo` | one place answers S1 for the three steps |
| `repository_is_private` of `origins/github.py`, from #3079 | reused for S2 | it already reads whether a repository is private |
| `cli/health_monitor.py` | files in the issue repository, reads each row's issue in the row's repository, and closes a moved health review when its public tasks close | S2 to S5, S10 |
| `cli/weekly_issue.py` | files and lists in the issue repository | S2, S3 |
| `health_signatures` | adds the column `issue_repo`, by a migration | S4 |
| `store/health.py` and `models/health.py` | `mark_filing` and `mark_issued` write `issue_repo`, and `SignatureRow` carries it | S4 |
| `addons/weekly-report` `numbers.py`, `process.py`, `filing.py` and `prompts/weekly_report.md` | read both repositories, name a row's issue as S5 says, and fill the moved brief | S5, S6, S7, S9 |
| `domain/health.py` `pass_why`, `cli/vendor_check.py` and `prompts/vendors/weekly_check.md` | name the public project and its checkout when the issue repository differs | S7, S8 |
| `cli/public_text_source.py`, from #3091 | files the list of the replaced texts in the issue repository | S12 |
| `yesmerge backlog file`, `yesmerge weekly-report numbers`, `yesmerge inbox` | stay as they are; a moved brief runs them from the public checkout | each reads the project of the current folder |
| the runner's backlog launch | stays as it is | the private project's runner starts the worker of a moved issue; a moved health review without the label `backlog` gets no second worker |

### 3. Design

#### 3.1 The issue repository

The machine config gains the table `[health]` with the key `issue_repos`, a map from a project's
repository to its issue repository. The config model checks each name against the pattern
`<owner>/<name>`, so a malformed value fails the load of the machine config. The function
`issue_repository(project)` returns the mapped repository, or `project.repo`. The health step,
`file_weekly_issue` and the weekly report's numbers call it in place of `project.repo`.

The key lives in the machine config and not in `yesmerge.toml`, because the public repository
commits `yesmerge.toml`. Its leak check refuses the private owner's name, which is a line of the
names file. Trade-off: one machine config can map each project of the machine, but the key no
longer travels with a clone of the project.

Failure path: when `gh` cannot reach the issue repository, such as after a typo in the name, the
filing fails as a GitHub call fails today. The step prints the error, and the next pass tries
again. The state read of the health step raises, as today, so the pass reads no source with stale
row states.

#### 3.2 The check that the repository is private

Before each filing in an issue repository other than `project.repo`, the step calls
`repository_is_private`. On `false`, the step prints `the issue repository <name> is public, so the
step files nothing`, and files nothing. On a failed read, the step prints the error. In both cases
the next pass tries again, so the line repeats once per pass while the key names a public
repository. The read adds one GitHub call per filing, about 27 a month by the counts of *Problem*.

#### 3.3 The repository of a row's issue

A migration adds the nullable column `issue_repo` to `health_signatures`. `mark_filing` writes the
repository of the filing with the filing's title, before the call to GitHub. `mark_issued` writes
the same repository with the number. After a failed filing, `_take_the_issue_of_a_failed_filing`
lists the open `log-error` issues in the row's repository, not in the current issue repository.

Each read of a row's issue uses the row's `issue_repo`, or `project.repo` when the column is null:
the state read, the urgent label, the recurrence comment and the line of an earlier issue.
`_read_the_issue_states` lists the label `log-error` once per repository that its rows name.
`_record_the_recurrences` groups the rows by the repository and the number together, because two
repositories can give the same number.

A text names a row's issue as `<owner>/<name>#<n>` when the row's repository differs from the
repository that holds the text, such as the line of an earlier issue in a new health review. The
urgent notice names the row's repository.

Two runs at once: the runner pass holds the runner's lock, so one pass of a project writes its
rows at a time. `mark_filing` and `mark_issued` each write the repository in the same statement as
the title or the number.

#### 3.3.1 The close of a moved health review

Today a health review closes when its PR merges. `close_row` then starts the grace of 6 hours of
`CLOSE_GRACE`, which covers the time until the fix runs in production. A moved health review has
no PR: its worker files a public task. A close at that filing would start the grace before a
public worker builds the fix. Each error that logs on would then file a second review after 6
hours, and a second public task.

So the worker leaves the review open, and posts one line `Public task: <owner>/<name>#<m>` per
filed task, as S8 says. The worker also removes the label `backlog` from the review. Without the
label, the review leaves the backlog line, and the runner starts no second worker on it after
the first worker ends without a PR.

For each `issued` row whose review is open and whose repository differs from `project.repo`, the
state read of the health step reads the comments of the review and finds these lines. It then
reads each named task in `project.repo`. A moved review that closed without a named task, such as one that its worker
dropped, acts on its row as every review does today.

- When every named task closed as completed, the step closes the review as completed, with a
  comment that names the tasks. It closes the row with the newest close time of the tasks, so
  the grace starts at the public merge, as today.
- When every named task closed, and one or more closed as not planned, the step closes the
  review as not planned. The row then only counts, as after a review that the human closed as
  not planned today.
- While a named task is open, or before the review names a task, the step leaves the review and
  the row as they are.

The step acts once per review, by its repository and number, and applies the outcome and the close
time to all rows of the review in one transaction. A deleted task counts as closed as not planned, as
a deleted review does today. A review that names tasks and is closed already takes the newest close
time of its tasks too, because GitHub can apply a close whose answer fails.

Failure path: a failed read of a comment or of a task that still exists raises, as each read of the state read does
today, so the pass reads no source with stale row states. A close that fails is printed, and
the next pass tries again, because the review is still open.

Line frequency: the step reads one list of comments per open moved review per pass, and one task
per named line. It writes one closing comment per moved review, about 16 a month.

#### 3.4 The texts of a moved issue

When the issue repository differs from `project.repo`, each text names the project's repository and
its primary checkout. Each `yesmerge` command of the text that reads or files the public project
runs as `cd <the primary checkout> && <the command>`. `yesmerge backlog file` then files into the
public repository. It names no PR in the line `**From:**`, because the primary checkout stands on
the default branch, which has no open PR.

- The health review: `pass_why` swaps the step "in one PR" for the step of S8. A worker in the
  private checkout cannot open a PR of the public code. The step also tells the worker to leave
  the review open, because section 3.3.1 closes it.
- The vendor check: the brief reads the pins under the public checkout, and files from there.
- The weekly report: the brief runs `yesmerge weekly-report numbers` and `yesmerge inbox` from the
  public checkout, and files each task from there. A task on a memory file leaves out the quote of
  the file, as S9 says, because the quote can hold details of the machine that no mask finds. The
  public worker of that task needs the place and the new text for its PR, and the file's name for
  the delete commands of its section "After the merge". The brief searches for an existing task in
  the public repository, closes the moved report in the issue repository, and names an incident's
  public task in place of the PR that closed its review, as S11 says.

`yesmerge attention notify` stays in the worker's own checkout. Without an `[attention]` section in
either project, both projects send to the machine's notice channels.

Line frequency: each issue text is written once per filing: about 19 health reviews, 4 vendor checks
and 4 weekly reports a month, by the counts of *Problem*. The public tasks that the workers file
replace the PRs that the health reviews open today, about 16 a month.

The text of each public task passes through `origins/github.py`, which masks a private name and the
home folder since #3079.

#### 3.5 The private project and the order of the work

The plan builds the core in T1 and T2, and the add-on `weekly-report` in T3, in msoikis/devcycle,
where the add-on stands today. No task of the plan waits for #3040. #3040 waits for #3039, which
waits for #3078, and #3078 closes only after the tasks of this plan close.

The section "After the merge" of the PR of T3 holds the command that sets `[health] issue_repos`
of the machine config, from yesmerge/yesmerge to msoikis/devcycle. msoikis/devcycle is private and
registered today, and its runner starts backlog workers. T3 starts after T2, so the key takes
effect only after every text of a moved issue is built. Until then no project maps an issue
repository, so a moved issue cannot meet an old brief.

T4 changes a module that PR #3106 of #3091 adds. So the implementer delivers this spec PR, which files
T4, only after PR #3106 merged.

#3040 moves the add-on into the private repository, which is a new repository or msoikis/devcycle
itself, as step 2 of #3035 allows. So the worker of T3 files a later step with `--after` #3040 and
no parent. When #3040 created a new repository, that step registers it with `yesmerge project add`,
unless #3040 registered it, with no `[health]` and no `[vendors]` section. The step then turns on the
runner switch and the backlog switch of the new project's row with
`yesmerge project set <the new repository> --runner on --backlog on`, and goes on only after the
command passed. The step then changes the key to the new repository. When
msoikis/devcycle stays the private repository, the step closes with no change.

The runner of yesmerge/yesmerge stays off until the cutover of #3039, and a pass skips every step of a
project whose runner is off. So only one of the two projects files reports at any time. The cutover
removes `[health]` and `[vendors]` from the `yesmerge.toml` of msoikis/devcycle before it turns that
runner on. Otherwise the health steps of both projects read the same logs of the machine, and file each error
twice into msoikis/devcycle. After the cutover, the health sources and the vendor pins belong to
yesmerge/yesmerge, and a weekly report of msoikis/devcycle would count only the work on the
add-ons. At the delivery of this spec PR, the implementer posts this paragraph on #3039.

#### 3.6 The list of the old versions

GitHub shows the old version of an edited text to every reader, and I found no call of its API that
deletes one. So the human deletes each old version on GitHub's page. A health review shows only its
signature, without a link, so it cannot carry the list.

After the replacements, the scan files the issue of S12 with `file_issue`. The scan runs once a day, so
it files at most one such issue a day, and none on a day without a replacement. Each entry of the list
has the link of the text and the labels of the terms. An entry with a secret comes first, and tells the
human to revoke the secret before anything else.

The scan files only in a private issue repository other than the scanned one, as section 3.2 says. A
public issue would point each reader to the old version. Without such a repository, and after a failed
filing, the scan prints one ERROR line that names the log `masked-github-texts`, which holds every link.
The scan goes on, because an exit with an error would lose its other lines: the texts are already
replaced, so a second scan finds nothing.

Line frequency: no count exists, because the scan has not run on a public repository yet.

### 4. Size forecast

- T1, the issue repository, the check that it is private, and the column: +120 net source lines,
  one migration file that adds a column.
- T2, the core texts of a moved issue and the close of a moved health review: +65 net source
  lines, and the edit of one prompt.
- T3, the add-on's numbers and its brief: +50 net source lines, and the edit of one prompt.
- T4, the list of the old versions: +40 net source lines.

No new module, table or service.

### 5. Terms

- issue repository: the repository in which the three steps of a project file their issues, which
  `[health] issue_repos` of the machine config names, or the project's own repository.
- moved issue: an issue of the health step, the vendor step or the weekly-report step that the
  issue repository holds, when the issue repository differs from the project's repository.
