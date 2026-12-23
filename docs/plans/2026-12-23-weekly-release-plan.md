# Release YesMerge weekly, test each release by its kind, and let the guide and the plugin follow the release: plan

## Design spec

`docs/specs/2026-12-23-weekly-release-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S10, and the trigger of S5; section 3.4, *The checks of a release*, for `tests.yml`, and section 3.5, *The branch `release`* | the job `release-branch` of `release.yml`; the branch `release` at the newest release; `gh workflow run tests.yml --ref <branch>` with `platform-check` on three platforms | nothing |
| T2 | S11, S12, S13 and S15; section 3.6, *The guide and the plugin follow the release* | the links that name `release`; the marketplace `<home_repository>#release` of `yesmerge project add`; the marketplace of the checkout in the phase `install` of `scripts/platform_check.py` | the branch `release` of T1 |
| T3 | S5; section 3.3, *The Linux scenario* | `scripts/linux_scenario.py`, its lines and its exit code; `scripts/linux_scenario/Dockerfile` | the phase `install` of T2, which tests the plugin of the cloned checkout |
| T4 | S1 to S4, S7 to S9, S14 and S16; section 3.1, *The release step*, section 3.2, *The release document*, section 3.4, *The checks of a release*, section 3.7, *The urgent release*, and the last bullet of section 3.9 | the release step; `[release] steps`; the label `release`; the prompt `release/weekly_release.md`; `docs/releasing.md`; the sentence of `AGENTS.md`; the pointer of the platform spec | `release.yml` of T1, the links of T2, `scripts/linux_scenario.py` of T3 |
| T5 | S6; section 3.8, *Scenario B* | `scripts/linux_scenario.py --scenario B`; the condition of B in step 5 of `docs/releasing.md` | T3, T4, and scenario B of #273 |

## Tasks

```yaml
name: weekly-release
tasks:
  - id: T1
    title: Move the branch release to each release that reaches PyPI, and let tests.yml run on three platforms by hand
    start_after: []
    forecast: 0
    where: [.github/workflows/release.yml, .github/workflows/tests.yml, docs/manual.md]
  - id: T2
    title: Let the guide, the plugin links and the marketplace of project add follow the branch release
    start_after: [T1]
    forecast: 15
    where: [README.md, docs/setup.md, docs/manual.md, plugin/README.md, plugin/.claude-plugin/plugin.json, src/yesmerge/names.py, src/yesmerge/origins/claude.py, src/yesmerge/cli/plugin_check.py, scripts/platform_check.py, tests/test_claude.py, tests/test_project.py, tests/test_platform_check.py, CHANGELOG.md]
  - id: T3
    title: Run scenario A in a new Linux container on the Mac
    start_after: [T2]
    forecast: 170
    where: [scripts/linux_scenario.py, scripts/linux_scenario/Dockerfile, tests/test_linux_scenario.py]
  - id: T4
    title: File a weekly release issue, and write the steps of the weekly and the urgent release
    start_after: [T1, T2, T3]
    forecast: 65
    where: [src/yesmerge/project/__init__.py, src/yesmerge/cli/release_step.py, src/yesmerge/cli/runner_pass.py, src/yesmerge/prompts/release/weekly_release.md, tests/test_release_step.py, docs/releasing.md, docs/manual.md, docs/architecture.md, docs/specs/2026-12-14-linux-and-windows-design.md, AGENTS.md, yesmerge.toml]
  - id: T5
    title: Run scenario B in the weekly release when the guide, the setup code or the checkup changed
    start_after: [T3, T4]
    forecast: 25
    where: [scripts/linux_scenario.py, tests/test_linux_scenario.py, docs/releasing.md]
```

T5 also waits for #273, which builds scenario B. Right after `yesmerge deliver` of the spec PR files
the tasks, the delivering session runs `yesmerge backlog after <the issue of T5> --add 273`, which keeps the
waits for T3 and T4.

## Task 1

1. In `.github/workflows/release.yml`, add the job `release-branch` of section 3.5, after `publish`.
   Take the fetch, the loop and the push of the job `plugin-directory` as the model.
2. In `.github/workflows/tests.yml`, add the trigger `workflow_dispatch`, and run the matrix on macOS
   for every event other than `pull_request`, as section 3.4 says. Update the comment at the head of
   the file.
3. Update the comment at the head of `release.yml`, and the paragraph of `docs/manual.md` on the
   branch `plugin-directory`, with the branch `release`.
4. Check the job's three cases on a scratch repository with a missing branch, a branch behind the
   tag and a branch ahead of the tag, such as by running the job's script with a local `origin`.
5. At stage D, start `gh workflow run tests.yml --ref backlog/<n>` on the PR head, and check that
   the run holds a job `platform-check (macos-latest)`.
6. Under "After the merge" of the PR body, write the command that creates the branch `release` at the
   newest release, with a line above it that says so:

   ```bash
   git push origin "$(git rev-parse 'v<the newest release>^{commit}')":refs/heads/release
   ```
