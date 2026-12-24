# Keep the versions of the plugin and the program in step on each user's machine: plan

## Design spec

`docs/specs/2026-12-23-plugin-program-versions-in-step-design.md`

## Task table

| Task | Builds | Exposes | Consumes |
|---|---|---|---|
| T1 | S1 to S3; section 3.1, *The version that the plugin needs* | `plugin/program-version`; the step of `docs/releasing.md` that writes the file; the check of the job `build` of `release.yml` | `docs/releasing.md` of #310 |
| T2 | S5 to S7 and S17; section 3.2, *The plugin of the release tag*, step 2 of section 3.3, the pin line of section 3.4, the release spec's S12 and section 3.6, and the row of the first release in section 3.8 | `yesmerge upgrade --pin`; the session-start block `upgrade_steps` with its S5 skip; `src/yesmerge/origins/uv_tool.py`; the plugin step in `src/yesmerge/cli/plugin_check.py`; `project add` at the release tag | `plugin/program-version` of T1 |
| T3 | S8 to S13, S15 and S16 on macOS and Linux; steps 1, 3, 4 and 5 of section 3.3, section 3.4, section 3.5, *`yesmerge upgrade` on macOS and Linux*, and the manual's pages on updates | the upgrade state file; `yesmerge upgrade --check`, `--later` and `<version>`; `install_marked` in `src/yesmerge/entry.py`; the texts for the agent | `upgrade --pin` and `upgrade_steps` of T2 |
| T4 | S12 and S14 on native Windows; section 3.6, *`yesmerge upgrade` on Windows*, and section 3.7, *The upgrade marker in the launcher* | the sign-in task and `upgrade.ps1`; `--now`; the marker check of `plugin/hooks/yesmerge-hook` | the state file and the install step of T3 |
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
    where: [src/yesmerge/cli/upgrade.py, src/yesmerge/cli/parser.py, src/yesmerge/hooks/session_start.py, src/yesmerge/cli/plugin_check.py, src/yesmerge/origins/claude.py, src/yesmerge/origins/uv_tool.py, scripts/release.py, plugin/hooks/yesmerge-hook, tests/test_upgrade.py, tests/test_session_start_hook.py, tests/test_uv_tool.py, tests/test_release.py, tests/test_plugin.py, tests/test_claude.py, docs/specs/2026-12-23-weekly-release-design.md, docs/manual.md, docs/architecture.md, CHANGELOG.md]
  - id: T3
    title: Offer each new release once a day, and upgrade on macOS and Linux after the yes
    start_after: [T2]
    forecast: 140
    where: [src/yesmerge/cli/upgrade.py, src/yesmerge/hooks/session_start.py, src/yesmerge/entry.py, scripts/release.py, tests/test_upgrade.py, tests/test_session_start_hook.py, tests/test_release.py, docs/manual.md, docs/setup.md, CHANGELOG.md]
  - id: T4
    title: Upgrade on Windows at the next sign-in, with the launcher's upgrade marker
    start_after: [T3]
    forecast: 140
    where: [src/yesmerge/cli/upgrade.py, src/yesmerge/scripts/upgrade.ps1, src/yesmerge/origins/task_scheduler.py, plugin/hooks/yesmerge-hook, tests/test_upgrade.py, tests/test_plugin.py, docs/manual.md, CHANGELOG.md]
  - id: T5
    title: Test the pin and the upgrade on Linux, macOS and Windows
    start_after: [T4]
    forecast: 80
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
   the file with `yesmerge claude-file write` when Claude Code refuses the write.
