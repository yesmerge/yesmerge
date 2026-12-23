# Release YesMerge weekly, test each release by its kind, and let the guide and the plugin follow the release: plan

## Design spec

`docs/specs/2026-12-23-weekly-release-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S9 and S10; section 3.4, *The install check of the release workflow*, and section 3.5, *The branch `release`* | `scripts/guide_commands.py`; the jobs `install-check` and `release-branch` of `release.yml`; the branch `release` at the newest release | nothing |
| T2 | S11, S12, S13 and S15; section 3.6, *The guide and the plugin follow the release* | the links that name `release`; the marketplace `<home_repository>#release` of `yesmerge project add`; the marketplace of the checkout in the phase `install` of `scripts/platform_check.py` | the branch `release` of T1 |
| T3 | S5; section 3.3, *The Linux scenario* | `scripts/linux_scenario.py <the wheel>`, its lines and its exit code; `scripts/linux_scenario/Dockerfile` | the phase `install` of T2, which tests the plugin of the copied checkout |
| T4 | S1 to S4, S7, S8, S14 and S16; section 3.1, *The release step*, section 3.2, *The release document*, and section 3.7, *The urgent release* | the release step; `[release] steps`; the label `release`; the prompt `release/weekly_release.md`; `docs/releasing.md`; the sentence of `AGENTS.md` | `release.yml` of T1, the links of T2, `scripts/linux_scenario.py` of T3 |
| T5 | S6; section 3.8, *Scenario B* | `scripts/linux_scenario.py --scenario B`; the condition of B in step 5 of `docs/releasing.md` | T3, T4, and scenario B of #273 |

## Tasks

```yaml
name: weekly-release
tasks:
  - id: T1
    title: Install each release on three platforms before PyPI gets it, and move the branch release to it
    start_after: []
    forecast: 45
    where: [scripts/guide_commands.py, tests/test_guide_commands.py, .github/workflows/release.yml, docs/manual.md]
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
    where: [src/yesmerge/project/__init__.py, src/yesmerge/cli/release_step.py, src/yesmerge/cli/runner_pass.py, src/yesmerge/prompts/release/weekly_release.md, tests/test_release_step.py, docs/releasing.md, docs/manual.md, docs/architecture.md, AGENTS.md, yesmerge.toml]
  - id: T5
    title: Run scenario B in the weekly release when the guide, the setup code or the checkup changed
    start_after: [T3, T4]
    forecast: 25
    where: [scripts/linux_scenario.py, tests/test_linux_scenario.py, docs/releasing.md]
```

T5 also waits for #273, which builds scenario B. Right after `yesmerge deliver` of the spec PR files
the tasks, the delivering session runs `yesmerge backlog after <the issue of T5> --on 273`.

## Task 1

1. Write `scripts/guide_commands.py` as section 3.4 says, with the standard library only. Give it one
   function that returns the unique commands of a guide's text, and a `main` that takes the guide's
   path and the path of the program.
2. Write `tests/test_guide_commands.py`:
   - One parametrized test of the function, with a command in a code block, a command in a code span,
     a command of two words, a flag after one word, `yesmerge.toml`, the word `yesmerge` in plain text,
     and a guide without a command.
   - One test of `main` with a fake program that fails for one command, which checks the lines and the
     exit code 1.
3. In `.github/workflows/release.yml`, add the job `install-check` of section 3.4. Copy the Windows
   step of the tool folders from the job `platform-check` of `tests.yml`. Let `publish` need
   `install-check`. Remove the install and the version check from `build`, and keep its check of the
   source archive.
4. Add the job `release-branch` of section 3.5, after `publish`. Take the fetch, the loop and the
   push of the job `plugin-directory` as the model.
5. Update the comment at the head of `release.yml`, and the paragraphs of `docs/manual.md` on a
   release on PyPI and on the branch `plugin-directory`.
6. At stage D, run the script against `docs/setup.md` with the `yesmerge` of this checkout, and against
   a wheel of 0.1209.1 from PyPI. The second run must print `missing: project worktrees-entry`.
7. Under "After the merge" of the PR body, write the command that creates the branch `release` at the
   newest release, with a line above it that says so:

   ```bash
   git push origin "$(git rev-parse '<the newest release>^{commit}')":refs/heads/release
   ```
