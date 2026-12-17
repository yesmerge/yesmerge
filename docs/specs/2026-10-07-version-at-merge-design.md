# The release version at merge time — design spec

The human reads the proposal page `docs/proposals/2026-10-07-version-at-merge.html`. This spec
carries the same design at the level the implementer needs. A difference between the page and this
spec is a defect of this spec.

## Terms

- **Version**: the number that `devcycle version` prints, such as 0.97.0. The three parts are the
  first, the middle and the last number.
- **Tag**: a git tag of the form `vX.Y.Z` on a commit of `main`, such as `v0.97.0`.
- **Newest tag**: the tag of the highest version among the tags that the commit in question
  reaches, as `git tag --merged <commit> --list 'v[0-9]*' --sort=-v:refname` lists them first.
- **Deploy step**: the command `uv run python scripts/release.py deploy`, the `deploy` step of
  `[deliver]` in `devcycle.toml`. `devcycle deliver` runs the step in the primary checkout right
  after the merge, and gives the merge commit in the variable `DEVCYCLE_MERGE_SHA`.
- **Verify step**: the command `uv run python scripts/release.py verify`, the `verify` step of
  `[deliver]`, which prints the probes of the installed tool.
- **Probe**: one check of the installed tool that the deploy step and the verify step run. The
  version probe compares the installed version with an expected version. The guard probe checks
  that the installed guard allows a harmless command.
- **Version check**: the function `check` of `scripts/release.py`. The test
  `test_this_tree_raises_the_version_when_it_changes_the_package` runs the version check on the
  tree. The version check fails when the tree changes `src/` and its version is not above the
  version of `origin/main`.
- **Package change**: a file under `src/`, or the file `pyproject.toml`, that differs between two
  commits. The installed tool is built from these files. The constant `PACKAGE` of
  `scripts/release.py` names `src/` alone today, and T1 adds `pyproject.toml`.
- **Build backend**: the package that turns the source into a wheel. devcycle uses `uv_build`
  today.
- **hatch-vcs**: the version plugin of the build backend `hatchling`. The plugin reads the version
  from the newest tag that `git describe` finds.

## 1. Problem

The version check refuses a PR that changes `src/` unless the PR raises the version in
`pyproject.toml` and `uv.lock` above the version of `main`. Every open PR raises the version to the
same next number. The first PR to merge takes that number, and every other open PR then conflicts on
both files. The worker of each such PR merges `main`, raises the version again, and reruns
pre-commit, the tests, the end-to-end check and the gate.

Since 2026-09-30, 219 of 1084 commits on every branch say that they raise the version. 90 of the
219 are merges of `main` into a branch that raise the version again.

## 2. Requirements

| Id | Requirement | Task |
|---|---|---|
| R1 | The deploy step reads no version from `pyproject.toml`. | T1 |
| R2 | When a tag `vX.Y.Z` names the merge commit, the deploy step installs that tag and creates no tag. | T1 |
| R3 | When the merge commit has no package change since the newest tag, the deploy step creates no tag, installs nothing, prints the newest tag and its commit, and exits 0. | T1 |
| R4 | Otherwise the deploy step tags the merge commit `vX.(Y+1).0`, where `vX.Y.Z` is the newest tag of the merge commit, pushes the tag, and installs the tag. | T1 |
| R5 | The deploy step's version probe expects the version of the tag that the step installed. The verify step's version probe expects the version of the newest tag of `HEAD`. | T1 |
| R6 | Until T2 merges, the version check passes a tree with a package change only when its version is the version of `origin/main` with the middle number raised by one and the last number set to 0. | T1 |
| R7 | `pyproject.toml` declares `dynamic = ["version"]`, holds no `version` line, and builds with `hatchling` and hatch-vcs. | T2 |
| R8 | `uv.lock` holds no `version` line for devcycle. | T2 |
| R9 | `uv sync` in a worktree builds devcycle again when the commit or the tags change. | T2 |
| R10 | The version check, its tests, and the test that runs the version check on the tree are deleted. | T2 |
| R11 | The wheel that `hatchling` builds holds the same files as the wheel that `uv_build` builds today. | T2 |
| R12 | The comment on `[guard] protected_paths` in `devcycle.toml`, and the section *Install a release* of the README, state the new rule, as section 3.4 says. | T2 |

## 3. Design

### 3.1 The deploy step chooses the version

The deploy step keeps its first part. The step pulls the checkout with `git pull --ff-only`,
fetches the tags with `git fetch --tags --force`, and stops when `HEAD` is not the merge commit.

The step then chooses the tag in this order.

1. The step lists the tags that name `HEAD` with `git tag --points-at HEAD --list 'v[0-9]*'`. When
   the list holds a tag, the step takes the tag of the highest version and goes to the install.
   This case is a rerun of a deploy step that tagged the commit and failed later.
2. The step finds the newest tag of `HEAD`. When `HEAD` reaches no tag, the step exits with an
   error that names the missing tag.
3. The step lists the package changes between the newest tag and `HEAD`. When the list is empty,
   the step prints that the package is unchanged since the newest tag at its commit, and exits 0.
4. The step adds one to the middle number of the newest tag and sets the last number to 0. The step
   creates that tag on `HEAD` and prints the tag and the commit.

The install keeps its present form. The step pushes the tag to `origin`, installs the tag with
`uv tool install --force git+https://github.com/msoikis/devcycle@<tag>`, runs the setup commands,
runs the probes against the version of the chosen tag, rolls back on a failure, and restarts the
dashboard.

The function `_kept_version` is deleted. Case 3 replaces the function. The present exit 1 for a
merge that changed the package and kept the version cannot happen, because case 4 always gives a
new version.

A delivery opens only after the probes of the last merged PR pass. Two deploy steps therefore never
run at once, and never choose the same tag.

### 3.2 The probes

The function `probes` keeps its arguments. The deploy step passes the version of the chosen tag.
The verify step passes the version of the newest tag of `HEAD`. The function `project_version`
leaves the deploy step and the verify step. The version check keeps the function until T2 deletes
the version check.

### 3.3 The version comes from the tag

T2 changes `pyproject.toml` in these places.

- `[project]` replaces the line `version = "…"` with `dynamic = ["version"]`.
- `[build-system]` requires `hatchling` and `hatch-vcs`, and names the backend `hatchling.build`.
- `[tool.hatch.version]` sets `source = "vcs"`.
- `[tool.uv]` sets `cache-keys` to the file `pyproject.toml` and to the git commit and tags.

T2 runs `uv lock`. The lock then holds no version line for devcycle.

An install of a tag reports the tag's version. A worktree reports a development version past the
newest tag, such as `0.97.1.dev3+g1a2b3c4`. Nothing in devcycle compares a worktree's version with
anything.

### 3.4 The version check goes

T2 deletes the function `check` of `scripts/release.py`, its two tests in `tests/test_release.py`,
and the test `test_this_tree_raises_the_version_when_it_changes_the_package`. T2 deletes each
helper that only the version check used. The docstring of `scripts/release.py` loses the paragraph
on `check`, and its paragraph on `deploy` states the order of section 3.1.

The comment on `[guard] protected_paths` in `devcycle.toml` says today that `pyproject.toml` stays
out because every PR raises its version. T2 deletes that sentence. The list of protected paths does
not change.

The section *Install a release* of the README gains one paragraph. The paragraph says that the
deploy step tags each merge that changes `src/` or `pyproject.toml` with the next version, that the
next version raises the middle number of the newest tag, and that a PR never edits the version.

The default `ignored_paths` of `[direction]` keeps `pyproject.toml` and `uv.lock`. The default
serves every project that devcycle manages, and other projects still raise a version in each PR.

### 3.5 The change ships in two tasks

`devcycle deliver` runs the deploy step that the primary checkout holds before the step's own pull.
The deploy step at a merge is therefore the script that `main` held before that merge. The deploy
step of `main` today reads the version from `pyproject.toml`, and fails on a `pyproject.toml` without
a version line.

- T1 changes the deploy step, the verify step, the constant `PACKAGE` and the version check. T1
  raises the version in `pyproject.toml` above `main`, as every PR does today. The deploy step of
  today runs at T1's merge.
- T2 changes `pyproject.toml`, `uv.lock`, the version check and the text of section 3.4. The deploy
  step of T1 runs at T2's merge, and reads no version from `pyproject.toml`. T2 changes
  `pyproject.toml`, so T2's merge takes case 4 of section 3.1. The deploy step tags T2's merge
  commit and installs the first release that `hatchling` builds. The version probe of that delivery
  checks that build.
- T2 merges only after T1, through `merge_after` in the plan.

Between T1's merge and T2's merge, `pyproject.toml` still holds a version line. The deploy step of T1
chooses the newest tag plus one in the middle number. The installed tool reports the version of
`pyproject.toml`. Three rules keep the two equal.

- A merge that changes `pyproject.toml` is a package change, so the deploy step tags every merge
  that raises the version. The version of `main` therefore always equals the newest tag.
- R6 makes the version check demand the version of `main` with the middle number raised by one.
- A PR without a package change keeps the version line, as the version check allows today.

## 4. Decisions

### 4.1 The deploy step always raises the middle number

The human chose this at the proposal gate. A PR label for a different kind of release is left out
until the human asks for one. The trade-off is that a fix release now raises the middle number too.
Of the 213 tags on 2026-10-07, 116 raised only the last number, so the middle number grows about
twice as fast as before.

### 4.2 The build backend becomes `hatchling` with hatch-vcs

The human chose this at the proposal gate. `uv_build` reads the version only from
`pyproject.toml`. A wheel that `hatchling` builds from the tree of this branch holds the same 273
files as the wheel of `uv_build`, apart from the folder entries that `uv_build` writes and
`hatchling` does not. An install of `git+file://…@v0.6.0` of a sample package built with hatch-vcs
reports 0.6.0. The trade-off is two build-time packages and a build that needs the git history.

### 4.3 The deploy step tags only a merge with a package change

Today a merge without a change under `src/` gets no new version. Section 3.1 keeps that rule, and
adds `pyproject.toml` to the package, because a change of a dependency or of the build changes the
installed tool. A merge of documents or tests therefore installs nothing and restarts nothing.

## 5. Risks

- `uv tool install` from GitHub over HTTPS must fetch the tags for hatch-vcs. The test of section
  4.2 used a local `file://` repository. T2's end-to-end check installs the branch from GitHub over
  HTTPS and reads the version, before T2's own delivery repeats the check on the machine.
- A revert of T2 after a later release brings back a version line that is below the newest tag. The
  next deploy step would then install a tool whose version differs from the tag, and roll back. The
  PR that reverts T2 also sets the version line of `pyproject.toml` to the newest tag with the
  middle number raised by one.

## 6. Testing

- T1's unit tests in `tests/test_release.py` drive `deploy` with the fake machine of that file, one
  test per case of section 3.1, and one test of the verify step's expected version.
- T1's unit tests of the version check cover a raise of the middle number, a raise of the last
  number, and a change of `pyproject.toml` alone.
- T1's end-to-end check runs `deploy` against a scratch repository with tags, with real git and a
  run function that records the install, the setup commands and `launchctl` instead of running them.
  The check reads the tags of the scratch repository after each run.
- T2's end-to-end check builds both wheels and compares their files, installs the branch head from
  GitHub over HTTPS into a scratch tool folder and reads `devcycle version`, and reads `uv.lock`.
