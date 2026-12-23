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

### Changed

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
