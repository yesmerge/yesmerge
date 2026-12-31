# Release YesMerge weekly, test each release by its kind, and let the guide and the plugin follow the release: design

## Head

### Problem

A user's program comes from PyPI, but the setup guide and the plugin come from `main`.

- PR #245 merged 63 minutes after the release 0.1209.1, on 2026-12-21. For 37 hours, the guide named
  `yesmerge project worktrees-entry`, which no release held, so a new user's setup failed (#270).
- The maintainer released by hand on 2026-12-20, 2026-12-21 and 2026-12-23, with 32 merge commits
  between the last two.
- The release workflow installs on Linux only, and no scenario runs before a release.
- The README and the plugin link the guide on `main`, and the marketplace serves the plugin of `main`.

### Proposal

YesMerge releases weekly by itself, tests each release by its kind, and gives users the guide and the
plugin of the newest release.

- Your yes on this spec approves the weekly release once. Each Sunday, a worker releases without
  asking you when `main` holds unreleased changes and its tests pass.
- The weekly release runs scenario A in a new Linux container on your Mac, with the token files of the
  test days. Scenario B joins after #273. A failed scenario holds the week's release.
- After a passed `uninstall`, the scenario deletes its own repositories and each
  `tasklist-go-linux-*` and `cart-linux-*` repository of the test account that is more than 24 hours
  old, also one of a Linux test day. A scenario that fails before that step keeps its repositories. The test account's
  token needs the scope `delete_repo`, and a repository that it cannot delete stays with a warning.
- A repair of a broken setup, a security problem or lost data releases at once.
- The tag goes on the commit that the scenario tested. Before the tag, YesMerge installs on Linux,
  macOS and Windows, and a test checks each command of the guide.
- A new branch `release` always points at the commit of the newest release. After each release,
  the worker pushes the branch forward to that commit. The guide's links, the README and the
  plugin's links read the branch, so a user reads the guide of the program that PyPI serves, not
  of `main`. `yesmerge project add` installs the plugin of the program's release tag.
- The release workflow uploads to PyPI first and creates the GitHub release page last. When that
  last step fails, the worker creates the page itself from the files that the workflow built. The
  next release reads the pages to learn which versions are out, so a missing page would make it
  treat the version as unreleased.
- Your machine keeps the plugin of `main`, because your program also comes from `main`. A user who
  installed the plugin before this change also follows `main`. Once that user installs a release
  with the pin of `docs/specs/2026-12-23-plugin-program-versions-in-step-design.md`, the next
  session start moves the marketplace to the program's tag.

### Architecture

```mermaid
flowchart LR
  S[release step of the runner pass] -->|each Sunday: the release issue| W[worker]
  W -->|scripts/linux_scenario.py| C[new Linux container: scenario A]
  W -->|release PR: the section in CHANGELOG.md| M[main]
  W -->|PR head: install on the Mac, tests.yml of the PR| T[checks of the head]
  W -->|after the merge: the tag vX.Y.Z on the PR head| R[release.yml]
  R --> P[PyPI]
  R --> D[branch plugin-directory]
  W -->|after the GitHub release: forward only| B[branch release]
  B --> G[the guide and the manual of a user]
  P --> L[marketplace at the program's tag, yesmerge/yesmerge#vX.Y.Z]
```

### New parts

- The release step files the release issue: "Once a week, YesMerge releases automatically". It
  reuses the weekly filing of the vendor step, which files only the vendor check.
- `scripts/linux_scenario.py` starts the container: "a worker runs it on the maintainer's Mac, in a
  container". `platform_check.py` and `scenario_driver.py` run inside a machine, and start none.
- The branch `release`: "one new branch `release` for both". `plugin-directory` holds only the plugin.
- `[release] steps` names the release document, and the label `release` marks the issue. `[vendors]`
  and `vendor-check` serve only the vendor check.

### Size

Five tasks, about 275 net source lines, no new table and no new service.

### Examples

The first release issue: `Weekly release of yesmerge/yesmerge, 2026-12-27`. The setting of this
repository:

```toml
[release]
steps = "docs/releasing.md"
```

The plugin README's lines for a user who installs only the plugin:

```text
/plugin marketplace add yesmerge/yesmerge#release
/plugin install yesmerge@yesmerge
```

### Questions

1. Where does scenario A on Linux run? I recommend a new Docker container on your Mac, because the
   scenario needs your Claude token and the test account's token, which GitHub's machines should not
   hold. Confidence: very likely.
2. What do the guide and the plugin follow? I recommend one new branch `release` for both.
   `plugin-directory` stays for Anthropic's directory. Confidence: very likely.

## Agent part

### 1. Requirements

| Id | Requirement |
|---|---|
| S1 | From Sunday 06:00, the runner pass files the week's release issue once for each project whose runner switch is on and whose `yesmerge.toml` holds `[release]`. The issue has the label `release`. Its body tells the worker to follow the file that `[release] steps` names. |
| S2 | The worker drops the release issue when no file under `src/` or `plugin/`, and neither `pyproject.toml`, `docs/setup.md` nor `docs/manual.md`, changed since the newest release. |
| S3 | The worker drops the release issue when the push run of `tests.yml` on the head of `main` ends with a conclusion other than `success`, and names the run. A run that ended with `failure` only because a job never started, such as a macOS job without a machine, drops nothing. |
| S4 | Otherwise the worker opens the release PR at tier auto. The PR moves the lines of *Unreleased* and of each section whose version has no GitHub release into the section of the next version of `CHANGELOG.md`. It leaves the section of a version whose repair of S17 failed. It adds a line for each other change since the newest release that a user sees. |
| S5 | Stage D of the release PR checks the PR head: scenario A in a new Linux container on the Mac, an install of its wheel in a scratch tool folder on the Mac, and the pull-request run of `tests.yml`. |
| S6 | Once #273 has built scenario B, stage D also runs scenario B in such a container when the guide, the setup code or the checkup changed since the newest release. |
| S7 | A failed check of stage D holds the week's release. The worker closes the release PR without a merge, and drops the release issue. It files each defect of a merged PR with the label `escape`, and each other failure with the label `cleanup`. A Docker daemon that does not answer gets no issue, and the completion note names it. |
| S8 | The tag target is the head of the release PR that stage D tested, which `yesmerge deliver` keeps as the second parent of the merge commit. So the tagged tree is the tree that stage D checked. |
| S9 | After the merge, the worker pushes the tag of the version on the target. Its production check reads the run of `release.yml`, the GitHub release, and the branch `release`. |
| S10 | Once the GitHub release of the tag exists, created by `release.yml` or by the repair of S17, the worker of the release moves the branch `release` to the commit of the tag, only forward. A release older than the branch's commit leaves the branch as it is. |
| S11 | The guide's sentence in `README.md` and `docs/setup.md`, the links to the guide and the manual in `README.md` and `plugin/README.md`, and `documentationUrl` and `privacyPolicyUrl` of `plugin/.claude-plugin/plugin.json` name the branch `release`. |
| S12 | `yesmerge project add` adds the marketplace `<[supervisor] home_repository>#v<the program's version>`, as S6 of `docs/specs/2026-12-23-plugin-program-versions-in-step-design.md` says. It adds no marketplace when the machine has the marketplace `yesmerge` already. |
| S13 | The phase `install` of `scripts/platform_check.py` adds the marketplace from the checkout of YesMerge before `yesmerge project add`, so that CI and the scenario test the plugin of that checkout. |
| S14 | A PR that repairs a broken setup, a security problem or lost data adds the section of its release, and pushes the tag after the merge, as S8 and S9 say. Its stage D checks the repaired step on the wheel of the PR head, and checks the head as S5 says, without the scenario. |
| S15 | The maintainer's machine keeps the marketplace of `main`. |
| S16 | A merge to `main` publishes nothing by itself. |
| S17 | When the job `publish` of a tag's run of `release.yml` passed and its job `github-release` failed, the worker creates the GitHub release of the tag from the files of the run. The worker of that release does so at step 7. The worker of the next release, weekly or urgent, does so before S4 reads which versions have a GitHub release. |

### 2. Parts

| Part | What the design does with the part | Why |
|---|---|---|
| `src/yesmerge/cli/weekly_issue.py` | reuses `file_weekly_issue` | it files the weekly issue of a step once, with a cursor row and a title check |
| the vendor step, `src/yesmerge/cli/vendor_check.py` | keeps it, and copies its shape | the release step files a weekly issue in the same way |
| the release step, `src/yesmerge/cli/release_step.py` | adds | S1 |
| the last steps of `_pass_enabled_project` in `src/yesmerge/cli/runner_pass.py` | changes: adds the release step | S1 |
| `[release] steps` of `yesmerge.toml`, the model `ReleaseSection` | adds | each project names its own release document. A pass step of an add-on, `pass_steps` of `src/yesmerge/addons.py`, could file the issue too, but would keep the release of YesMerge outside its public repository. |
| the label `release` | adds | `file_weekly_issue` lists the issues of the step's label |
| the prompt `src/yesmerge/prompts/release/weekly_release.md` | adds | the body of the release issue, as `vendors/weekly_check.md` is the body of the vendor check |
| `docs/releasing.md` | adds | the release steps of YesMerge, which the paragraph of the manual on a PyPI release holds today |
| `AGENTS.md` | adds one sentence on the urgent release | every session in this repository reads the file |
| the paragraph of the platform spec that starts "After the launch of #2734", the end of its S20, and the bullet of its proposal that starts "The scenario runs once per platform" | changes: points to `docs/releasing.md` | the three ask for the scenario on each platform before each release, which item 4 of the agreed direction keeps for a milestone only |
| the jobs `tests` and `platform-check` of `.github/workflows/tests.yml` | reuses | a pull-request run installs a wheel on Linux and Windows, and runs `tests/test_setup_guide.py`; a push to `main` adds macOS |
| `tests/test_setup_guide.py` | reuses | it checks each command and each flag that `docs/setup.md` names against the parser of the same commit |
| `.github/workflows/release.yml` | keeps | GitHub refuses its token a push whose commits change a file under `.github/workflows/`, so the worker moves the branch `release` (S10). A worker cannot rerun a failed job of the workflow, so the worker does the step of the job `github-release` itself (S17). |
| `scripts/linux_scenario.py` and `scripts/linux_scenario/Dockerfile` | adds | S5, S6 |
| `scripts/platform_check.py` and `scripts/scenario_driver.py` | reuses inside the container; `platform_check.py` gains S13 | the phases and the driver of the test days |
| `~/.config/yesmerge/test-account.env` and the line `CLAUDE_CODE_OAUTH_TOKEN` of `~/.config/yesmerge/worker.env` | reuses | the identities of section 3.10 of the platform spec |
| the branch `release` | adds | S10 |
| the branch `plugin-directory` and its job | keeps | Anthropic's plugin directory reads only that branch |
| `install` of `src/yesmerge/cli/plugin_check.py` | changes: passes the program's release tag | S12 |
| `install_plugin` and `has_marketplace` of `src/yesmerge/origins/claude.py` | changes `install_plugin`, reuses `has_marketplace` | S12 |
| `_plugin_step` of `scripts/release.py` | keeps | S15 |
| `src/yesmerge/names.py` | adds `RELEASE_BRANCH` | one place for the branch's name |
| `CHANGELOG.md` and `scripts/changelog.py` | reuses | `release.yml` skips a tag without a section, and writes the section as the notes |

### 3. Design

#### 3.1 The release step

`ReleaseSection` holds one required key, `steps`, the path of the release document relative to the
checkout. `check_release` of `src/yesmerge/cli/release_step.py` works as `check_vendors`:

- A project without `[release]` is left alone.
- It files the week's issue with `file_weekly_issue`, with the label `release` and the title
  `Weekly release of <the repository>, <the report day>`. Its cursor row of `health_cursors` is
  `weekly release`, in a constant beside the step, because the space keeps the row apart from the
  row of each health source.
- The body is the prompt `release/weekly_release.md`, filled with the repository and the path of
  `[release] steps`. The prompt tells the worker to follow that file.
- The step lists and files in the project's own repository, also when `[health] issue_repos` maps
  the project to another repository, because the worker opens the release PR there.
- The step gets its label as the vendor step gets `vendor-check`.

The runner pass runs the step after the vendor step, as a `_LastStep`. A last step runs only for a
project whose runner switch is on, and the manual says so in the paragraph of `[release]`.

- **Failure path**: A failed GitHub call prints a line, and the next pass tries again, as
  `file_weekly_issue` does. A missing file of `[release] steps` stops the worker with a decision
  brief that names the path.
- **Two runs at once**: A pass holds the runner's lock, so two passes never run the step at once. The
  title check of `file_weekly_issue` files no second issue of the week.
- **Line frequency**: The step prints one `filed` line per project once a week. A failed filing prints
  one line at each pass until a filing passes.

#### 3.2 The release document

`docs/releasing.md` holds the steps that the worker of the release issue follows. The paragraph of
`docs/manual.md` that starts "A release on PyPI is a tag" keeps its facts about the workflow. T4
removes its steps, from "To release" to "on the merge commit", and the paragraph points to the file.
Step 7 alone names the tag target.

1. **The newest release**: the version of the newest GitHub release, which `release.yml` creates
   after the upload to PyPI, as `gh release list --exclude-drafts --limit 1` prints it. A draft
   release counts as no GitHub release in this design. The next version is the
   newest tag of any kind with its last number raised by one, as the manual says today.
   - Then check each version that has a section in `CHANGELOG.md` of `origin/main`, a tag and no
     GitHub release, which are the versions whose lines S4 would move. Find the run of its tag with
     `gh run list --workflow release.yml --branch v<the version> --limit 1`. Wait until the run's
     status is `completed`, then read the result of each job with
     `gh run view <the run> --json jobs`.
   - When the job `publish` of that run passed and the job `github-release` failed, create the
     GitHub release as the paragraph **A version without its GitHub release.** says. Then move the
     branch `release` to the tag, as section 3.5 says (S17), and read the newest release again.
2. **The tests of main (S3)**: Read the newest attempt of the push run of `tests.yml` on the head
   of `origin/main`. While its status is not `completed`, wait for it. Go on after the conclusion
   `success`, and after the conclusion `failure` when the job `results` of the run ended with
   `success`. On any other result, drop the issue and name the run. When `gh` fails twice in a row,
   drop the issue and name the error.
   - GitHub cancels a macOS job that finds no machine within 15 minutes. Before #555, the run then
     ended with `failure`. That was the only cause of the 24 failed runs among the 40 push runs before
     2026-12-27 (#512). Since #555, `continue-on-error` is meant to keep such a run green. The case
     `failure` with a passed job `results` stays for a Linux or a Windows job that never started, and
     for a macOS job that `continue-on-error` does not cover. The job `results` fails when a job of
     the run failed, and passes when a job only never started.
   - The release then goes on without the macOS result of that job. `yesmerge evidence run` runs the
     test suite of the release PR on the maintainer's Mac, and step 5 installs its wheel there. Step 5
     also needs a passed run of the PR head on Linux and Windows.
   - A run that a person cancels ends with `cancelled`, so it drops the issue.
3. **Nothing to release (S2)**: When
   `git diff --quiet v<the newest release> <the head of step 2> -- src plugin pyproject.toml docs/setup.md docs/manual.md`
   exits 0, run `yesmerge backlog drop <n> --reason "no change since <the newest release>"`.
4. **The release PR (S4)**: Write the section as S4 says, and remove each section whose lines moved.
   Write the commands of step 7 under "After the merge".
5. **Stage D (S5)**: Check the PR head in three ways, and record the lines of each in the
   stage-D record:
   - Read the newest attempt of the pull-request run of `tests.yml` whose head is the PR head. Wait
     while its status is not `completed`. Its conclusion must be `success`.
   - Build the wheel with `uv build`, and install it with `uv tool install --python 3.14` while
     `UV_TOOL_DIR` and `UV_TOOL_BIN_DIR` name a new temporary folder. Check that
     `"$UV_TOOL_BIN_DIR/yesmerge" version` prints the version of the wheel's file name, such as
     `0.1220.2.dev1+g1a2b3c4`. A missing program in that folder fails the check.
   - Run `uv run python scripts/linux_scenario.py --since v<the newest release>` as a long job.

   Each new head of the release PR, such as after a review fix, runs the three checks again.
6. **A failed check (S7)**: File each failure as S7 says. Close the release PR without a merge, and
   drop the release issue. The drop reason names each filed issue, or the Docker daemon. The next
   week tries again.
7. **After the merge (S8, S9)**: The tag target is the head of the release PR that stage D
   tested, the second parent of the merge commit.
   - Read the newest tag again. When a tag took the version, follow the rule of a taken version in
     the paragraph **Two runs at once.** below.
   - Check that the target holds the section of the version.
   - Push the tag on the target. Wait until the run of `release.yml` ends, and read the result of
     each job with `gh run view <the run> --json jobs`.
   - When the job `publish` passed and the job `github-release` failed, create the GitHub release
     as the paragraph **A version without its GitHub release.** says (S17).
   - Check that `gh release view v<the version> --json isDraft --jq .isDraft` prints `false`. The
     job `github-release` and the step of S17 both run only after `publish` passed, so the answer
     shows that PyPI holds the version.
   - Move the branch `release` to the target, as section 3.5 says. Then check that the commit of
     `git ls-remote origin release` is the target or descends from it.
   - Check that the other jobs of the run, such as `plugin-directory`, passed.

- **Failure path**: A failed job of `release.yml` before the upload publishes nothing, and its tag
  gets no GitHub release, so the next release carries its lines. A failed job `github-release`
  after the upload gets the repair of the paragraph **A version without its GitHub release.** below.
  A failed job after the GitHub release, such as `plugin-directory`, leaves the move of the branch
  as it is. A failed move of the branch leaves `release` one release behind PyPI. The guide then
  lacks the newest commands but names no missing one. The worker files each such failure with the
  label `escape` when a merged PR caused it, and with `cleanup` otherwise.
- **Two runs at once**: An urgent release and the weekly release can take the same version. Step 7
  reads the tag again before the push. Two release PRs change the same lines of `CHANGELOG.md`, so the
  second one meets a merge conflict at `yesmerge deliver` or at `yesmerge evidence run`. The rule of a
  taken version settles each such case: the section of a version with a GitHub release never changes.
  A worker whose version was taken moves only its own lines into the section of the next free
  version. A weekly worker pushes no tag and leaves those lines to the next week. An urgent worker
  opens the PR of section 3.7 at once. The scenario runs at stage D, before the merge, so no open
  delivery holds the next merge for its 120 minutes.
- **Line frequency**: The worker writes one release PR or one drop reason per week.

**A version without its GitHub release.** When the job `publish` of a run ended with `success` and
the job `github-release` ended with any other conclusion, such as `failure` or `cancelled`, PyPI
holds the version, but GitHub holds no release of it. In this design, "the job `github-release`
failed" means such a conclusion. When `gh run list` finds no run for the tag, the upload stays
unknown, and the worker treats the version as a failed repair. Without a repair, step 1 of the next
release would find an older newest release, and S4 would move the version's lines into the next
section. A worker cannot rerun the failed job, because the token of
the agents' GitHub App reads Actions and does not write them. That token writes contents, so the
worker does the job's step itself:

1. Download the files of the run into a new temporary folder with
   `gh run download <the run> --name dist --name notes --dir <the folder>`.
2. Create the release with the command of the job `github-release`:
   `gh release create v<the version> <the folder>/dist/* --repo <the repository> --verify-tag --title v<the version> --notes-file <the folder>/notes/notes.md`.
   A draft of the tag that a stopped job left stays as it is, because GitHub lets a published
   release share its tag with a draft.
3. Check that `gh release view v<the version> --json isDraft --jq .isDraft` prints `false`, also
   after a failed command. Any other output fails the repair.
4. Name the run and the created release in the completion note. File the failed job
   `github-release` also after a repair that passed, as the failure path above says.

- **Failure path**: At step 7, a failed read of the run, a failed download or a failed release
  leaves the branch `release` as it is, and the worker files the failure with the label `cleanup`.
  Step 1 of the next release tries again. Before S4 of a weekly or an urgent release, the same
  failure leaves the section of that version as it is, outside S4. The worker files the failure
  and goes on with its own release, and the next release tries again. The download fails also when
  GitHub removed the files of a run after the retention days of the repository, 90 by default. The
  issue of the failure then names that cause.
- **Two runs at once**: An urgent worker and a weekly worker can both create the release of one
  version. GitHub refuses the second release of a tag, and the check of step 3 then finds the
  first release.
- **Line frequency**: The repair adds one line to the completion note and files one issue, only
  after a failed job `github-release`.

#### 3.3 The Linux scenario

`scripts/linux_scenario.py` runs scenario A on the checkout's `HEAD` in a new container, in these
steps:

1. Read `~/.config/yesmerge/test-account.env` and the line `CLAUDE_CODE_OAUTH_TOKEN` of
   `~/.config/yesmerge/worker.env`, and print neither value. A missing file or line exits 1 with
   the file's name.
2. Build the image of `scripts/linux_scenario/Dockerfile`: Ubuntu 24.04 with systemd as its first
   process, and the user `yesmerge-test`, without any prerequisite of YesMerge. Start a new container
   `yesmerge-scenario-<six random letters>` from it.
3. Copy into the container a `git bundle` of `HEAD` with its tags, `test-account.env`, and a
   `worker.env` with the one token line. Each copied token file is readable only by its owner.
4. As `yesmerge-test`, clone the bundle. Then run steps 2 to 5 and 7 of **The order of a test day.**
   of the platform spec, without `after-restart`, with these points:
   - Install each prerequisite by the manual's route for a new user, plus Go.
   - At step 3 of that order, build the wheel from the clone with `uv build`, whose tags give
     hatch-vcs the version, and install it. The phase `install` later builds and installs the
     same commit again, before its setup checks.
   - Create the sample's repository under the test account, named `tasklist-go-linux-<the date>-<six
     random letters>`.
   - Run the phase `install` with the marketplace of the clone (S13).
5. Print each line of the phases and the driver. Stop at the first failed phase. After a passed
   `uninstall`, the step `delete repositories` prints one line `deleted <name>` or
   `warning delete <name>: <the error>` per repository, as the bullet **Old sample repositories**
   says.
6. Remove the container with `docker rm --force`, also after a failure. A failed removal counts as
   one failed case. Keep the image, so that the next week builds it from Docker's cache.
7. Print one last line `passed` or `failed: <the number of failed cases>`. Exit 1 when a case
   fails.

The token values reach the container, as they reached the machine of each test day. The script makes
no other copy.

- **Failure path**: A Docker daemon that does not answer exits 1 before any container starts, with
  the line `fail docker: <the error>`. The worker then holds the week's release as step 6 of section
  3.2 says, files no issue, and names the daemon in its completion note. The driver's own time limit,
  120 minutes by default, ends a hung scenario.
- **Two runs at once**: The random names keep two containers and two sample repositories apart.
- **Old sample repositories**: A run that fails before its step `delete repositories` keeps its
  sample repository, for a look at its issues and PRs. That step runs after a passed `uninstall`. It
  deletes the run's own repositories, and each `tasklist-go-linux-*` and `cart-linux-*` repository
  that is more than 24 hours old. A Linux test day names its repositories with the same prefixes. The 24 hours cover a
  release run, which the driver's limit of 120 minutes bounds, and a Linux test day, which fits in
  one working day. The repositories of earlier test days took at most 2 hours 21 minutes from their
  creation to their last push. A run that still runs after 24 hours, such as on a hung `gh` call,
  can lose its repository. The token of the test account needs the scope `delete_repo` for the deletion. A
  repository that the token cannot delete prints a `warning` line, and the run still passes. A
  failed read of the account or of its repository list fails the run, as a failed GitHub call of
  the driver does.
- **Line frequency**: One run prints its lines once a week.

#### 3.4 The checks of a release

A release adds no install job and no workflow run. Step 5 of section 3.2 checks the head that step
7 tags on each platform, by a route that already exists:

- **Linux**: The container of section 3.3 builds and installs the wheel of the head, and runs the
  scenario on it.
- **macOS**: The worker runs on the maintainer's Mac, and installs the wheel of the head in a new
  temporary tool folder, beside the machine's own tool. When GitHub found a macOS machine, the push
  run of step 2 also installed on macOS, but on the head of `main` at step 2, which lacks the PRs
  that merged later.
- **Windows**: The pull-request run of `tests.yml` runs the job `platform-check` on Windows. The
  job checks out the PR head, not GitHub's merge of the head with the newest `main`, so it installs
  the wheel of the head that step 7 tags (#293).
- **The guide**: The job `tests` runs `tests/test_setup_guide.py`, which checks each command and
  each flag of the guide against the parser of the same commit. After S11, a user reads the guide of
  the tag's commit, so that test covers the defect of #270.

A worker cannot start a run of `tests.yml` on a branch, because the token of the agents' GitHub App
reads Actions and does not write them. The wheel that `release.yml` builds from the tag differs from
the wheels of stage D only in its version. The job `build` of `release.yml` keeps its install and its
version check on Linux.

- **Failure path**: A pull-request run that ends with another conclusion than `success`, such as
  after a cancelled job, fails stage D. The next push of the release PR starts a new run.
- **Two runs at once**: A new push to the branch of the release PR starts its own run of
  `tests.yml`. Step 5 reads the run whose head is the PR head.

#### 3.5 The branch `release`

The worker of a release moves the branch at step 7 of section 3.2, once the check of a published
release in that step passes. Step 1 of section 3.2 also moves the branch after the
repair of a version without its GitHub release. The worker pushes with the credential that pushes
its own branches. The token of `release.yml` cannot push the branch: GitHub refuses that token a push whose commits change a file
under `.github/workflows/`, and the branch holds the whole repository. The job `plugin-directory`
can push with that token, because its branch holds only the plugin. The worker compares the
branch's commit with the target:

- When the branch is missing, push the target as the new branch.
- When the target descends from the branch's commit, push the target to `refs/heads/release`.
- When the branch's commit descends from the target, leave the branch, and say so in the
  completion note.
- Otherwise, stop with a decision brief that names both commits.

Only the worker of a release moves the branch. A tag that someone pushes outside the steps of
`docs/releasing.md` leaves the branch as it is, unless step 1 of section 3.2 repairs its release.
Task T1 creates the branch at the newest release in its section "After the merge", so that the
links of section 3.6 work at once.

- **Failure path**: When GitHub refuses the push, the worker fetches the branch again and compares
  again. A push that GitHub refuses while the branch's commit stays the same stops the worker with
  a decision brief.
- **Two runs at once**: An urgent release and the weekly release push in turn. The second one
  fetches the new commit, and either moves the branch forward or leaves it.
- **Line frequency**: The move adds one line to the completion note of each release.

#### 3.6 The guide and the plugin follow the release

- `src/yesmerge/names.py` gains `RELEASE_BRANCH = "release"`.
- `install` of `src/yesmerge/cli/plugin_check.py` passes `<home_repository>#v<the program's version>`
  to `install_plugin`. `install_plugin` adds the marketplace only when `has_marketplace` answers no.
  The maintainer's machine has the marketplace of `main` already, so S15 needs no other change.
- The phase `install` of `scripts/platform_check.py` runs `claude plugin marketplace add <the
  checkout of YesMerge>` before `yesmerge project add`.
- The links of S11 name `blob/release/`. `supportUrl` keeps the issues of the repository. The plugin
  README gives the two lines of the head's *Examples*. `docs/manual.md` says that the marketplace
  stays at the program's release tag.
- The task tests, on a scratch home folder, how a machine with the marketplace of `main` moves to
  `#release` and keeps each project's plugin key. It writes those steps under **Changed** of
  *Unreleased* in `CHANGELOG.md`. `claude plugin marketplace remove` uninstalls the plugin from every
  scope, so the steps must restore the key. The pin now takes those steps at a session start, and
  `CHANGELOG.md` names the pin in their place.

Claude Code turns auto-update off by default for a third-party marketplace, such as one added at
the branch `release`. So a move of the branch updates the plugin only on a machine that turned
auto-update on. Section 3.2 of `docs/specs/2026-12-23-plugin-program-versions-in-step-design.md`
replaces the branch with the release tag of the installed program, and its pin moves a marketplace
at `#release`, such as one that a user added by the plugin README, to that tag at the next session
start.

Until the first release after this task, the branch `release` holds the guide and the `project add`
of the release before. That guide's sentence still names the guide on `main`, and its `project add`
still adds the marketplace of `main`. The README on `main` already sends a reader to the guide on
`release`, which matches the program on PyPI. The first weekly release after this task ends the gap.

- **Failure path**: A failed `marketplace add`, such as for a fork without the program's release tag, stops
  `project add`, which prints the error and registers no project, as today.
- **Two runs at once**: Two `project add` runs at once can both find no marketplace and both add it.
  The second add of the same source changes nothing, as `install_plugin` says today.

#### 3.7 The urgent release

`AGENTS.md` gains one sentence: a PR that repairs a broken setup, a security problem or lost data
releases at once, as the section *An urgent release* of `docs/releasing.md` says. That section says:

- First check and repair each version as step 1 of section 3.2 says. Then add the section of the
  next version to `CHANGELOG.md` in the repair PR, as S4 says.
- At stage D, build a wheel at the PR head with that version, such as with
  `SETUPTOOLS_SCM_PRETEND_VERSION`, install it, and check the repaired step, as #279 did. Check the
  head also as step 5 of section 3.2 says, without the scenario.
- Write the commands of step 7 of section 3.2 under "After the merge".
- When another tag took the version, open a new PR that moves the repair's lines as the rule of a
  taken version in section 3.2 says, and take it through the cycle with these steps. An urgent
  repair waits for no weekly release.

#### 3.8 Scenario B

#273 builds scenario B and its driver. The option `--since` of step 5 of section 3.2 makes the script
run B after the driver of A, in the same container, when
`git diff --quiet v<the newest release> HEAD -- <the paths of the guide, the setup code and the checkup>`
exits 1. The constant `SETUP_PATHS` of the script holds those paths, and a test checks that each path
exists. B reads the guide at `HEAD` on GitHub, so that a release tests the guide that it ships.

#### 3.9 What stays and what changes elsewhere

- `_plugin_step` of `scripts/release.py` adds `home_repository` without a branch, so the
  maintainer's machine follows `main` (S15).
- `release.yml` skips each tag without a section in `CHANGELOG.md`, and `deploy` of
  `scripts/release.py` never writes a section, so a merge publishes nothing (S16).
- T4 replaces the paragraph of the platform spec that starts "After the launch of #2734", the words
  "then once per release" of its S20 and of the proposal's bullet that starts "The scenario runs once
  per platform", with a pointer to `docs/releasing.md`. #122 then writes
  the full test day before a milestone into `docs/releasing.md`.

### 4. Size forecast

| Task | Net source lines | Adds |
|---|---|---|
| T1 | 0 | the branch `release` at the newest release |
| T2 | 15 | none |
| T3 | 170 | `scripts/linux_scenario.py`, `scripts/linux_scenario/Dockerfile` |
| T4 | 65 | `src/yesmerge/cli/release_step.py`, the prompt `release/weekly_release.md`, `docs/releasing.md` |
| T5 | 25 | none |

Each count holds the docstrings, the comments and the blank lines of the task. The sum is 275 net
source lines. The design adds no table and no service.

### 5. Terms

- newest release: the version of the newest GitHub release of the repository.
- platform spec: `docs/specs/2026-12-14-linux-and-windows-design.md`, the design of Linux and
  Windows, whose section 3.10 holds the test days.
- release issue: the week's backlog issue with the label `release`, which the release step files.
- release PR: the PR of the worker of a release issue, which adds the section of the next version
  to `CHANGELOG.md`.
- scenario A: the Go sample with its four issues and `scripts/scenario_driver.py`.
- scenario B: the existing TypeScript project with planted faults that #273 builds.
- urgent release: the release of a PR that repairs a broken setup, a security problem or lost data.
