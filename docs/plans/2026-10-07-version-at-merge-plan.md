# Plan — the release version at merge time

This plan carries out the design spec `docs/specs/2026-10-07-version-at-merge-design.md`. This plan
calls that file "the spec". The page the human reads is
`docs/proposals/2026-10-07-version-at-merge.html`. A section number in this plan names a section of
the spec, and a requirement id names a requirement of section 2 of the spec.

Every term of this plan has the meaning that the list of terms of the spec gives.

## How the tasks run

- The plan has two tasks, each a task of the devcycle repository.
- The runner starts T1 when the spec PR has merged. The runner starts T2 when T1 has merged.
- A task's worker works in the worktree of the task's branch, `version-at-merge/<id>`.
- T1 raises the version in `pyproject.toml` and `uv.lock` above `main`, as section 3.5 says. T2
  raises no version.
- No end-to-end check runs the deploy step against the primary checkout or installs a release into
  `~/.local/bin`.
- The worker of T2 writes T2's detail at its own stage C, from the sections of the spec that the
  table below names.

## The tasks

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | sections 3.1 and 3.2, the constant `PACKAGE` and the version check of section 3.5, requirements R1 to R6 | a deploy step and a verify step that read the version from the tags, a package that includes `pyproject.toml`, a version check that demands the middle number raised by one | today's `scripts/release.py` |
| T2 | sections 3.3 and 3.4, requirements R7 to R12 | a `pyproject.toml` without a version, a `uv.lock` without a devcycle version, a `scripts/release.py` without the version check | T1's deploy step, which must be on `main` before T2 merges |

## T1 in detail

**What T1 builds.** Sections 3.1 and 3.2 carry every rule. T1 changes `scripts/release.py` and
`tests/test_release.py` only, apart from the version raise.

1. A function that returns the tag that names `HEAD`, or none. Case 1 of section 3.1 uses the
   function. When several tags name `HEAD`, the function returns the tag of the highest version.
2. A function that returns the newest tag of a commit. The function exits with an error when the
   commit reaches no tag. Case 2 of section 3.1 and the verify step use the function.
3. A function that returns the next tag of a tag, with the middle number raised by one and the
   last number set to 0. Case 4 of section 3.1 uses the function. The function reuses
   `_version_key` to read the numbers.
4. `deploy` in the order of section 3.1. `deploy` no longer calls `project_version`.
   `_kept_version` is deleted. `_package_changes` serves case 3.
5. `verify` passes the version of the newest tag of `HEAD` to `probes`.
6. `PACKAGE` becomes the two paths `src/` and `pyproject.toml`. `_package_changes` passes both
   paths to `git diff`. Case 3 of section 3.1 and the version check both read the two paths.
7. The version check passes a tree with a package change only when its version equals the next
   version of the version of `origin/main`, by the function of item 3, as requirement R6 says.
8. The module docstring states the order of section 3.1 in place of the sentences on the version
   of `pyproject.toml` and on a merge that kept the version.

**What T1 leaves alone.** `project_version` and `_version_in` stay for the version check until T2.
`main`, `probes`, `_install`, `_failures`, `_roll_back` and `_required` keep their behavior.

**T1's unit tests.** The tests extend the fake machine of `tests/test_release.py` with the tag
lists that the new git commands read. One test per case of section 3.1:

- case 1: a tag names `HEAD`, and the step installs that tag and creates none.
- case 2: `HEAD` reaches no tag, and the step exits with the error.
- case 3: no package change since the newest tag, and the step installs nothing and exits 0.
- case 4: a package change since `v0.97.0`, and the step creates and pushes `v0.98.0` and installs
  it. A parametrized test of the next-tag function covers `v0.97.0`, `v0.88.1` and `v0.9.0`.
- the verify step expects the version of the newest tag of `HEAD`.
- the version check passes a raise of the middle number, refuses a raise of the last number, and
  asks a raise for a change of `pyproject.toml` alone. The parametrized cases of today's version
  check change to these rules.

The tests of today on the install, the setup commands, the probes and the rollback keep passing.

**T1's end-to-end check.** The check builds a scratch repository in a temporary folder with a bare
`origin`, commits under `src/`, and tags `v0.97.0`. The check runs `release.deploy` with a run
function that runs `git` for real and records every other command. The check reads the tags of the
scratch repository and of its `origin` after each run.

1. A commit that changes `src/`: the check expects `v0.98.0` on `HEAD` and on `origin`, and the
   recorded `uv tool install` of `v0.98.0`.
2. A second run of the same commit: the check expects no new tag and the same install.
3. A commit that changes only `README.md`: the check expects no new tag, no install, and exit 0.
4. A commit that changes only `pyproject.toml`: the check expects `v0.99.0` and its install.

## Tasks

```yaml
archived: true
name: version-at-merge
spec_pr: 392
tasks:
  - id: T1
    title: The deploy step chooses the version from the tags
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: version-at-merge/T1
    start_after: []
    merge_after: []
    forecast: 25
  - id: T2
    title: Read the version from the tag, and delete the version check
    tier: auto
    tier_reason: "criterion 1: a task of an approved design and plan"
    branch: version-at-merge/T2
    start_after: [T1]
    merge_after: [T1]
    forecast: 0
```
