# Changelog

This file lists the changes of each release of YesMerge on PyPI, the newest release first. Each
release has one section, with the heading `## [<version>] - <date>`, such as
`## [0.2.0] - 2027-02-01`.

YesMerge stays at version 0.x while its commands, its settings and its files still change. A
release that raises the middle number, such as 0.2.0, can change a command, a setting of
`yesmerge.toml` or a file that YesMerge writes. Its section names each such change under
**Changed**, with the step that a user takes.

Before a release, move the lines of *Unreleased* into a new section of the release's version. The
release workflow skips a tag whose version has no section here. Otherwise it publishes the section
as the notes of the GitHub release.

## [Unreleased]

### Added

- The first session that you open on a day offers a newer release of YesMerge, with the link of its
  release notes, when the program comes from PyPI. Answer "upgrade", "later", which stops the
  question for 7 days, or "later <days>". On macOS and Linux, `yesmerge upgrade <the version>` installs the release
  at once, keeps the add-ons of the tool, pauses the scheduled jobs, and moves the plugin to the new
  release. While an install runs, the plugin's guard holds each call until the install ends. On native Windows, the upgrade runs at your next Windows sign-in, or at once
  after "upgrade now", and the next session that you open tells you its outcome.
- An add-on can show a number beside the label of its dashboard tab, such as the count of unread
  reports, with the new optional field `count` of `AddonTab`.
- The weekly vendor check also reads the vendors' prompting, migration and best-practice guides, and
  looks for new features that would improve the project. It writes a report every week to
  `~/.local/share/yesmerge/vendor-reports/<owner>/<repo>/<report Sunday>.md`, and sends its notice also in
  a week without a change.
- `[release] steps` of `yesmerge.toml` opts a project into the weekly release. From Sunday 06:00,
  the runner pass files one issue a week with the label `release`, whose worker releases the project
  by the steps of the named document. YesMerge releases itself by `docs/releasing.md`.
- `yesmerge project trial` runs a coverage probe after its two rounds. The probe stages a new `.py`,
  `.ts` or `.js` source file that no test loads, runs the `tests` and the `coverage` commands, and
  warns when the coverage report leaves out the file. diff-cover skips such a file, so a PR that
  adds a source file without a test could pass `[checks] min_changed_line_coverage`.
  `yesmerge doctor --project` repeats the warning. It also warns on a stored trial that ran before
  the probe existed: run `yesmerge project trial <the project>` again.

- The guard warns when a command stops a scheduled job of YesMerge on macOS or Linux, such as
  `launchctl bootout gui/501/com.yesmerge.runner` or `systemctl --user disable yesmerge-runner.timer`.
  Until now, it warned only on such a command for the Task Scheduler of Windows.

### Changed

- Round 2 of `yesmerge project trial` runs the `[checks]` commands again before it runs the `[setup]`
  steps again. A worker runs the checks many times without the `[setup]` steps. So a `[setup]` step
  that removes what the tests left behind, such as `rm -rf .cart`, no longer hides a test that fails
  on its second run. The `[setup]` steps run again at the end of round 2, as a new launch of a
  worker runs them in the worktree of its branch. `yesmerge doctor --project` still counts a trial
  that passed with the old order: run `yesmerge project trial <the project>` again.
- A project whose `tests` command runs Node's test runner adds a test that loads each source file.
  Without that test, the coverage report leaves out a file that no test loads, and diff-cover skips
  that file. So a PR that adds a file without a test passed `[checks] min_changed_line_coverage`.
  *Set up a project* of the manual shows the test, and the setup guide checks for it.
- `yesmerge project add` adds the marketplace at the release tag of the installed program, such as
  `yesmerge/yesmerge#v0.1220.1`, so the plugin matches the program from PyPI. The README, the setup
  guide's sentence, the doctor and the plugin's links name the guide and the manual on the branch
  `release`, which holds the newest release.
- When the program comes from PyPI, each session start moves the plugin to the release of the
  program while the two differ, such as on a machine whose marketplace follows `main` or `release`.
  It runs `yesmerge upgrade --pin` in the background, and the session says so. The pin adds the
  marketplace again at the program's tag, and installs the plugin again at each scope where you had
  installed it. The new plugin loads at the next session or after `/reload-plugins`. After you
  install this release, the next session start moves a marketplace of `main` or `release` by itself.
- A hook of the plugin that finds no program names the install of the version that the plugin needs,
  such as `uv tool install --python 3.14 yesmerge==0.1220.1`.
- The development cycle runs the whole test suite fewer times. An agent measures the complexity and runs
  the end-to-end check before the suite, because each of the two can change the code. Between two review
  rounds the agent runs only the test files that a fix touches, and the suite runs again after the last
  round. `yesmerge review launch` therefore starts a later round without a run of the suite at the head.
  A merge still needs a passed suite at the head.
- `yesmerge board` and the dashboard name the backlog issue that holds the production check of a merged
  pull request, and the time before which its worker does not start, when the issue gives one. Until now, a delivery that waited
  for a weekly job read only as idle.

### Fixed

- The usage tables and the agent strips no longer show the work on a pull request as `design` when the
  pull request changes code and corrects a design spec. Only a pull request that changes a design spec
  and no code and no test code counts as design.
- The review-fix alarm compares the head with the state before the review. Until now, `yesmerge
  evidence run` wrote a new `feature` checkpoint at the head right before each measurement, so the alarm
  read +0. The run after the last round keeps the measured cost of the review too, unless it merges the
  default branch.
- A Claude run of `yesmerge review replay` loads the plugin of the project's checkout, as a reviewer run
  of `yesmerge review launch` does. Until now the run had neither the skill `clean-code-review` nor the
  reviewer's output style. Replay into a new `--out` folder, because a replay keeps earlier findings.

## [0.1220.1] - 2026-12-23

### Added

- `yesmerge project worktrees-entry <the project's folder>` adds the worktrees folder of the project
  to `permissions.additionalDirectories` of the Claude Code user settings. The setup guide and the
  doctor name the command in place of a hand edit of the file.
- `yesmerge project trial <the project>`, the readiness trial, runs the `[setup]` steps and the
  `[checks]` commands in a new worktree, in two rounds. A round stops at its first failed command.
  The trial reports each failure and each command that did not run. `yesmerge doctor --project`
  names the trial as a setup step of the project.
- `precommit` and `coverage` of `[checks]` accept `"none"` for a project without such a command.
  `yesmerge doctor --project` warns on each `"none"`.

### Changed

- The glob patterns of the test files moved from `[complexity] test_paths` to `[project] test_paths`
  of `yesmerge.toml`. The old key still works, and `yesmerge doctor --project` warns while the file
  sets it. Move the value to the new key. YesMerge refuses a file that sets both keys.
- The Tasks tab of the dashboard shows the board at once after a start, from the GitHub copies that
  the database saved, and then reads GitHub.
- The coding standard holds only rules for every language. Its test rules now stand under *Code in
  every language*. The Python rules moved into the template
  `yesmerge/project/templates/conventions/python.md` of the installed package. In a project with
  Python code, copy the rules of the template into the file that `[review] coding_standards` of
  `yesmerge.toml` names. While the key is not set, write a new file, such as `docs/conventions.md`,
  and name it in the key. `yesmerge doctor --project .` prints the template's full path while the
  checkout holds a Python file and the key is not set.
- The file that `[review] coding_standards` of `yesmerge.toml` names is a process document of
  item 8 of the tier-human list, and the key is a protecting key. The gate's check
  `protected_paths` now runs the small-change check on a tier-auto PR that edits the markdown file,
  and holds a PR that adds the file or changes the key for your yes. A file under a path of
  `[guard] protected_paths` stays as protected as before. No step is needed.

### Fixed

- The install command of the README, the manual, the setup guide and the plugin names
  `--python 3.14`. Without it, a machine with Python 3.12 or 3.13 installed the empty release 0.0.0,
  and the install failed.
- The board no longer refuses to show when one branch holds two PRs. The row of the branch shows the
  PR of its open delivery, else its open PR, else its newest merged PR. The row keeps the ask of a
  later PR of the branch beside the ask of the delivery.
- The guard's rule `public-text` reads the texts from which a call writes the file of
  `--body-file`, `-F` or `--notes-file` before the post, such as the file that `cat` copies into it.

## [0.1209.1] - 2026-12-21

### Added

- `docs/setup.md`, the setup guide of a machine and a project. The manual and the READMEs point to it.
- `yesmerge config worker-token` writes the token of `claude setup-token` into `worker.env`. It keeps
  a line that you save into `worker.env` during its sign-in.
- `yesmerge config notices` reads each notice address from a hidden prompt, tests the address and
  writes `notices.env`.
- `yesmerge doctor` prints the setup steps in order, with the one next step. On a clone of a set-up
  project, it leaves out the scheduled jobs.
- `yesmerge doctor --project` checks the trust of the primary checkout. It and `yesmerge project add`
  warn while `[checks]`, the output style or the import of `AGENTS.md` is missing.
- `yesmerge init` merges its templates into the files of an existing project, and writes each missing
  template file at the target of a broken link.
- The gate and the delivery name each check and each probe that did not run.

### Changed

- GitHub no longer closes the issue of a PR at the merge. `yesmerge deliver` closes the issue after
  the deploy and the probes. When the PR body holds commands under "After the merge",
  `yesmerge complete` closes the issue after the production check.
- The gate refuses a PR of a branch `backlog/<n>` whose title, body or commit message closes issue n
  at the merge, by a word such as `Closes`. It also refuses a PR that so closes the parent issue of a
  plan that the PR adds. Remove each such closing word, and write `Issue: #<n>` in the PR body.
- A production check counts a job run only after the last command of "After the merge".
- The runner counts no launch that started no worker toward the day's relaunches.
- `yesmerge board` reads its GitHub copies in parallel, so it ends sooner.
- The gate's check `mergeable` fails on a PR that a rule of GitHub blocks, such as a ruleset.

### Fixed

- A `worker.env` that Windows PowerShell wrote as UTF-16 or with a byte order mark now reads.
- A command whose reader closed the output pipe, such as `yesmerge complete | head`, now finishes
  without an error.
- The names check keeps a private name whole inside an allowed text of the names file.
- The plugin's launcher no longer raises the credential finding of the plugin directory.
- The README and the docs say how to install YesMerge on native Windows, on a new Linux machine, and
  which Python `uv` fetches on a Mac.

## [0.1188.1] - 2026-12-20

### Added

- The first public release. Install YesMerge with `uv tool install yesmerge`.
