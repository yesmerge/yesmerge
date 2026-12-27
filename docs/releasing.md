# Releasing YesMerge

This document holds the steps of a release of YesMerge on PyPI. The worker of the week's release
issue follows the steps of *The weekly release*. A PR that repairs a broken setup, a security problem
or lost data follows *An urgent release*. A milestone, such as the alpha, waits for *The full test
day before a milestone*. Section 3 of `docs/specs/2026-12-23-weekly-release-design.md` gives the
reasons for each step of a release.

A merge to `main` publishes nothing by itself. Only a tag `v<the version>` whose version has a
section in `CHANGELOG.md` starts a release, as the paragraph of `docs/manual.md` that starts "A
release on PyPI is a tag" says. Push such a tag only by step 7, after the merge.

## The weekly release

Run each step in your worktree, after `git fetch origin --tags`. Issue n is the release issue.

1. Find the newest release, the version of the newest GitHub release without its `v`, which
   `gh release list --exclude-drafts --limit 1 --json tagName --jq '.[0].tagName | ltrimstr("v")'`
   prints. A draft counts as no GitHub release. The next version is the version of the newest tag of
   any kind, which `git tag --list 'v*' --sort=-v:refname | head -1 | cut -c2-` prints, with its last
   number raised by one.
   Then check each version that has a section in `CHANGELOG.md` of `origin/main`, a tag and no
   GitHub release:
   1. Find the run of its tag with
      `gh run list --workflow release.yml --branch v<the version> --limit 1 --json databaseId,status`.
      When the command finds no run, treat the version as a failed repair.
   2. Wait until the run's status is `completed`. Then read the conclusion of each job with
      `gh run view <the run> --json jobs --jq '.jobs[] | [.name, .conclusion]'`.
   3. When the job `publish` ended with `success` and the job `github-release` ended with any other
      conclusion, repair the version as the paragraph **A version without its GitHub release.**
      says. Then move the branch `release` to the tag as *Move the branch release* says, and find
      the newest release again.
2. Read the newest attempt of the push run of `tests.yml` on the head of `origin/main`, with
   `gh run list --workflow tests.yml --event push --commit <the head> --limit 1 --json databaseId,status,conclusion,url`.
   While its status is not `completed`, wait for it. Then act on its conclusion:
   - On `success`, go on at step 3.
   - On `failure`, read the conclusion of the job `results` with
     `gh run view <the run> --json jobs --jq '.jobs[] | select(.name == "results") | .conclusion'`.
     When the command prints `success`, go on at step 3. No job of the run failed then, but a job
     never started, such as a macOS job for which GitHub found no machine.
   - In every other case, run
     `yesmerge backlog drop <n> --reason "<the run's URL> ended with <the conclusion>"`.

   When `gh` fails twice in a row, drop issue n in the same way, and name the error in the reason.
3. When
   `git diff --quiet v<the newest release> <the head of step 2> -- src plugin pyproject.toml docs/setup.md docs/manual.md`
   exits 0, run `yesmerge backlog drop <n> --reason "no change since <the newest release>"`.
4. Open the release PR at tier auto, with the tier line `Tier: auto`. It changes only
   `CHANGELOG.md` and `plugin/program-version`:
   - Add the section `## [<the next version>] - <today>` below the section `## [Unreleased]`.
   - Move into it the lines of `[Unreleased]`, and the lines of each section whose version has no
     GitHub release. Remove each section whose lines moved.
   - Leave the section of a version whose repair failed at step 1.
   - Add a line for each other change since the newest release that a user sees, such as a new
     flag. Read the changes with `git log --merges --oneline v<the newest release>..origin/main`.
   - Write the next version into `plugin/program-version`, as one line with its line end. The file
     names the version of the program that the plugin needs. The job `build` of `release.yml` fails
     when the file differs from the version of the tag.
   - Write the commands of step 7 under "After the merge" of the PR body.
5. At stage D, check the PR head in three ways. Write the last lines of each check into the stage-D
   record. Run the three checks again at each new head of the release PR, such as after a review
   fix.
   - Read the newest attempt of the pull-request run of `tests.yml` whose head is the PR head, with
     `gh run list --workflow tests.yml --event pull_request --commit <the PR head> --limit 1 --json databaseId,status,conclusion`.
     Wait while its status is not `completed`. Its conclusion must be `success`.
   - Build the wheel, and install it in a new temporary tool folder:

     ```bash
     folder="$(mktemp -d)"
     uv build --wheel --out-dir "$folder/dist"
     UV_TOOL_DIR="$folder/tools" UV_TOOL_BIN_DIR="$folder/bin" uv tool install --python 3.14 "$folder"/dist/*.whl
     "$folder/bin/yesmerge" version
     ```

     The last command must print the version of the wheel's file name, such as
     `0.1220.2.dev1+g1a2b3c4`. A missing program in `$folder/bin` fails the check.
   - Push the head, because scenario B reads the guide of the head on GitHub. Then run
     `uv run python scripts/linux_scenario.py --since v<the newest release>` as a long job. Its last
     line must be `passed`. The script also runs scenario B when the guide, the setup code or the
     checkup changed since the newest release, and its first line says whether B runs.
6. When a check of step 5 fails, hold the week's release:
   1. File each defect of a merged PR with `--label escape`, and each other failure with
      `--label cleanup`. A line `fail docker: <the error>` of the scenario means that the Docker
      daemon did not answer. File no issue for it, and name it in the completion note.
   2. Close the release PR without a merge, with `gh pr close <the PR>`.
   3. Run `yesmerge backlog drop <n> --reason "<each filed issue, or the Docker daemon>"`. The next
      week tries again.
7. After the merge, take these steps in their order. The tag target is the head of the release PR
   that step 5 tested, which `yesmerge deliver` keeps as the second parent of the merge commit:
   `git rev-parse <the merge commit>^2`.
   1. Run `git fetch origin --tags`, and read the newest tag again. When a tag took the version,
      follow the rule of a taken version of the paragraph **Two runs at once.**
   2. Check that `git show <the target>:CHANGELOG.md` holds the heading of the version's section.
   3. Push the tag with `git tag v<the version> <the target> && git push origin v<the version>`.
   4. Wait until the run of `release.yml` for the tag ends, and read the conclusion of each job, as
      step 1 reads them.
   5. When the job `publish` ended with `success` and the job `github-release` ended with any other
      conclusion, repair the version as the paragraph **A version without its GitHub release.**
      says.
   6. Check that `gh release view v<the version> --json isDraft --jq .isDraft` prints `false`. Only
      a passed job `publish` lets the job `github-release` or the repair run, so the answer shows
      that PyPI holds the version.
   7. Move the branch `release` to the target, as *Move the branch release* says. Then check that
      the commit that `git ls-remote origin release` prints is the target or descends from it.
   8. Check that every other job of the run, such as `plugin-directory`, ended with `success`.

**A failed step after the merge.** File each failure of step 7 with `--label escape` when a merged
PR caused it, and with `--label cleanup` otherwise. When the check of step 7.2 fails, take no later
step of step 7. When the check of step 7.6 fails, skip step 7.7, the move of the branch.

- A job of `release.yml` that fails before `publish` ends publishes nothing, and its tag gets no
  GitHub release. The next release carries the lines of its section.
- A job `github-release` that fails after `publish` gets the repair of the paragraph **A version
  without its GitHub release.**
- A failed job after the GitHub release, such as `plugin-directory`, leaves the move of the branch
  `release` as step 7 does it.
- A failed move of the branch leaves `release` one release behind PyPI.

**Two runs at once.** An urgent release and the weekly release can take the same version. The rule
of a taken version settles each such case: the section of a version with a GitHub release never
changes.

- **Before the merge**: When `yesmerge evidence run` or `yesmerge deliver` meets a conflict in
  `CHANGELOG.md` because another release took your version, move only your own lines into the
  section of the next free version. Write the next free version into `plugin/program-version`, and
  go on with your PR. When the other release already holds
  each line of a weekly worker, that worker closes the PR as step 6 does, and drops issue n.
- **A weekly worker at step 7.1**: Push no tag, and leave your lines to the next week.
- **An urgent worker at step 7.1**: Open a new PR at once that moves only your own lines into the
  section of the next free version, and writes that version into `plugin/program-version`. Take the
  new PR through *An urgent release*.

**A version without its GitHub release.** In this paragraph, "the job `github-release` failed"
means that the job `publish` ended with `success` and the job `github-release` with any other
conclusion, such as `failure` or `cancelled`. PyPI then holds the version, but GitHub holds no
release of it. You cannot rerun the failed job, because the token of the agents' GitHub App reads
Actions and does not write them. So do the job's step yourself:

1. Download the files of the run into a new temporary folder with
   `gh run download <the run> --name dist --name notes --dir <the folder>`.
2. Create the release with the command of the job `github-release`:
   `gh release create v<the version> <the folder>/dist/* --repo yesmerge/yesmerge --verify-tag --title v<the version> --notes-file <the folder>/notes/notes.md`.
   Leave each draft of the tag as it is.
3. Check that `gh release view v<the version> --json isDraft --jq .isDraft` prints `false`, also
   after a failed command. Any other output fails the repair.
4. Name the run and the created release in the completion note. File the failed job
   `github-release` as the paragraph **A failed step after the merge.** says, also after a repair
   that passed.

A failed read of the run, a failed download or a failed release fails the repair. File the failure
with `--label cleanup`. GitHub removes the files of a run after the retention days of the
repository, 90 by default, so name that cause in the issue when the download finds no files.

- **At step 7**: Leave the branch `release` as it is. Step 1 of the next release tries again.
- **At step 1**: Leave the section of that version as it is, and go on with your own release.

## Move the branch release

The branch `release` points at the commit of the newest release. The guide, the README, the plugin's
links and the marketplace of `yesmerge project add` read the branch. Only the worker of a release
moves the branch, at step 7 or at step 1. Push with the credential that pushes your own branches,
because GitHub refuses the token of `release.yml` a push whose commits change a workflow file.

Run `git fetch origin release`, and compare the branch's commit with the target:

- **No branch**: Push the target as the new branch, with
  `git push origin <the target>:refs/heads/release`.
- **The target descends from the branch**: `git merge-base --is-ancestor origin/release <the target>`
  exits 0. Push the target with the same command.
- **The branch descends from the target**: `git merge-base --is-ancestor <the target> origin/release`
  exits 0. Leave the branch, and say so in the completion note.
- **Otherwise**: Stop with a decision brief that names both commits.

When GitHub refuses the push, fetch the branch again and compare again. When GitHub refuses the push
while the branch's commit stays the same, stop with a decision brief.

## An urgent release

The worker of the repair PR of an urgent release takes these steps beside the development cycle,
and waits for no weekly release:

1. Check and repair each version as step 1 of *The weekly release* says.
2. Add the section of the next version to `CHANGELOG.md` in the repair PR, and write the next
   version into `plugin/program-version`, as step 4 says.
3. At stage D, build a wheel of the PR head with the next version, and install it in a new temporary
   tool folder, as step 5 does:

   ```bash
   SETUPTOOLS_SCM_PRETEND_VERSION=<the next version> uv build --wheel --out-dir "$folder/dist"
   ```

   Check the repaired step on that install. Check the head also by the first two checks of step 5,
   without the scenario.
4. Write the commands of step 7 under "After the merge" of the PR body, and take step 7 after the
   merge.
5. When another tag took the version, follow the rule of a taken version in the paragraph **Two runs
   at once.**

## The full test day before a milestone

A milestone is the alpha of #113, the launch of #120, or a release that raises the first number of
the version, such as 1.0.0. The checks of step 5 run scenario A on Linux only. So a release can pass
them with a defect that only another platform shows, such as the typed yes on native Windows. A
milestone therefore goes out only after a full test day passes on the release that the milestone
gives to users.

The full test day runs the test days T10, T16, T11 and T12 of section 3.10 of
`docs/specs/2026-12-14-linux-and-windows-design.md` again, in that order and with their steps.
Together the four days run these scenarios:

| Scenario | Platforms |
|---|---|
| A, the Go sample with `scripts/scenario_driver.py` | Linux, macOS, native Windows, WSL2 and the Desktop app |
| B, the TypeScript project with planted faults, with `scripts/setup_scenario.py` | Linux, macOS and native Windows |
| C, the project with a TypeScript part and a Python part, with `scripts/setup_scenario.py` | Linux |

Take these steps for each milestone:

1. File the test-day issue of the milestone with `yesmerge backlog file`. Then make the milestone's
   issue wait for it with
   `yesmerge backlog after <the milestone's issue> --add <the test-day issue>`. For a release that
   raises the first number, the issue of that release waits for the test-day issue in the same way.
2. The worker of the test-day issue checks out the tag `v<the newest release>`, which step 1 of
   *The weekly release* finds. The worker runs each test day from that checkout, and builds the
   wheel of the day from it.
3. The worker posts the lines of each day on the test-day issue. It files each failure with
   `--label escape` when a merged PR caused it, and with `--label cleanup` otherwise. Then it runs
   `yesmerge backlog after <the test-day issue> --add <each filed issue> --blocked "<the failed cases>"`.
4. When the runner starts the worker again, the worker checks that the newest release holds the
   repair of each filed issue, such as with
   `git merge-base --is-ancestor <the merge commit of the repair> v<the newest release>`. When a
   repair is missing, the worker runs
   `yesmerge backlog not-before <the test-day issue> "<the Monday after the next Sunday> 00:00"`,
   because the weekly release starts on Sunday. Then the worker ends the turn with `GATE: done`.
5. Otherwise the worker runs each test day with a failed case again, on the newest release. When a
   case fails again, the worker goes on at step 3.
6. The worker closes the test-day issue when every case of the four days has passed. The comment
   that closes the issue names the release of each day.

The rule accepts one risk: a weekly release after the full test day ships with the checks of step 5
only, so the milestone can give users a version that the full test day did not run.
