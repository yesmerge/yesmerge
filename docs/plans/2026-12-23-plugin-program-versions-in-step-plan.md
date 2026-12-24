# Keep the versions of the plugin and the program in step on each user's machine: plan

## Design spec

`docs/specs/2026-12-23-plugin-program-versions-in-step-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S3; section 3.1, *The version that the plugin needs* | `plugin/program-version`; the step of `docs/releasing.md` that writes the file; the check of the job `build` of `release.yml` | `docs/releasing.md` of #310 |
| T2 | S4 to S7 and S17; section 3.2, *The plugin of the release tag*, step 2 of section 3.3, the pin line of section 3.4, the rows of the pin in section 3.8, and each place of the release spec that adds the marketplace at `#release` | `yesmerge upgrade --pin`; the session-start block `upgrade_steps` with its S5 skip; the state file's pin record; the plugin step in `src/yesmerge/cli/plugin_check.py`; `project add` at the release tag | `plugin/program-version` of T1 |
| T3 | S8 to S14 and S16 on macOS and Linux; steps 3 to 5 of section 3.3, section 3.4, section 3.5, *The install*, section 3.7, *The install marker in the launcher*, and the manual's pages on updates | the upgrade state file and its claims; `yesmerge upgrade --check`, `--later` and `<version>`; the moved install in `src/yesmerge/origins/uv_tool.py`; `paused` in `Scheduler` and in each of the three scheduler origins; the marker check of `plugin/hooks/yesmerge-hook` | the pin and `upgrade_steps` of T2 |
| T4 | S12 and S15 on native Windows, and the Windows reminder of S9; step 1 of section 3.3, the reminder of step 5, and section 3.6, *The upgrade on Windows* | the sign-in task and `install_upgrade_task`; `--from-cache` and `--now` | the install and the state file of T3 |
| T5 | S18; section 3.9, *The test on three platforms* | the phase `upgrade` of `scripts/platform_check.py`, run by the job `platform-check` | `yesmerge upgrade` of T2, T3 and T4 |

## Tasks

```yaml
name: plugin-program-versions-in-step
tasks:
  - id: T1
    title: Name in the plugin the version of the program that it needs, and write it in each release
    start_after: []
    forecast: 0
    where: [plugin/program-version, docs/releasing.md, .github/workflows/release.yml]
  - id: T2
    title: Install the plugin of the program's release tag, and pin it to the program at each session start
    start_after: [T1]
    forecast: 110
    where: [src/yesmerge/cli/upgrade.py, src/yesmerge/cli/parser.py, src/yesmerge/hooks/session_start.py, src/yesmerge/cli/plugin_check.py, src/yesmerge/origins/claude.py, scripts/release.py, plugin/hooks/yesmerge-hook, tests/test_upgrade.py, tests/test_session_start_hook.py, tests/test_release.py, tests/test_plugin.py, tests/test_claude.py, docs/specs/2026-12-23-weekly-release-design.md, docs/manual.md, docs/architecture.md, CHANGELOG.md]
  - id: T3
    title: Offer each new release once a day, and upgrade on macOS and Linux after the yes
    start_after: [T2]
    forecast: 210
    where: [src/yesmerge/cli/upgrade.py, src/yesmerge/cli/parser.py, src/yesmerge/hooks/session_start.py, src/yesmerge/origins/uv_tool.py, src/yesmerge/origins/launchd.py, src/yesmerge/origins/systemd.py, src/yesmerge/origins/task_scheduler.py, src/yesmerge/cli/service.py, plugin/hooks/yesmerge-hook, tests/test_plugin.py, src/yesmerge/entry.py, scripts/release.py, tests/test_upgrade.py, tests/test_uv_tool.py, tests/test_session_start_hook.py, tests/test_release.py, docs/manual.md, docs/setup.md, docs/architecture.md, CHANGELOG.md]
  - id: T4
    title: Upgrade on Windows at the next sign-in
    start_after: [T3]
    forecast: 80
    where: [src/yesmerge/cli/upgrade.py, src/yesmerge/cli/parser.py, src/yesmerge/hooks/session_start.py, src/yesmerge/origins/task_scheduler.py, tests/test_upgrade.py, tests/test_task_scheduler.py, tests/test_plugin.py, docs/manual.md, CHANGELOG.md]
  - id: T5
    title: Test the pin and the upgrade on Linux, macOS and Windows
    start_after: [T4]
    forecast: 90
    where: [scripts/platform_check.py, tests/test_platform_check.py, .github/workflows/tests.yml]
```

T1 also waits for #310, which writes `docs/releasing.md`. Right after `yesmerge deliver` of the spec
PR files the tasks, the delivering session runs `yesmerge backlog after <the issue of T1> --add 310`.

## Task 1

1. Add `plugin/program-version` with the version of the newest GitHub release, as
   `gh release list --exclude-drafts --limit 1` prints it, without the `v`, and one line end.
2. In step 4 of `docs/releasing.md`, tell the worker to write the version of the release PR into
   `plugin/program-version`, beside the section of `CHANGELOG.md`. Add the same sentence to the rule
   of a taken version and to the section *An urgent release*.
3. In the step "Install the wheel and check its version against the tag" of the job `build` of
   `.github/workflows/release.yml`, add `test "$(cat plugin/program-version)" = "$version"`. Write
   `release.yml` with `yesmerge claude-file write` when Claude Code refuses the write.
